import Foundation
import UIKit
import PushKit
import CallKit
import AVFoundation
import CryptoKit

/// The OS-facing VoIP entry point. PushKit is used only for genuine incoming
/// call invitations. Call state is reconciled over an authenticated device-key
/// request; answer/decline/end remain NESS Voice server operations.
final class NESSCallCoordinator: NSObject, PKPushRegistryDelegate, CXProviderDelegate {
    static let shared = NESSCallCoordinator()

    typealias WebActionHandler = (_ action: String, _ callID: String, _ eventID: String, _ expiresAt: Int64) -> Void
    var onWebAction: WebActionHandler?

    private struct ActiveCall {
        let uuid: UUID
        let eventID: String
        let expiresAt: Int64
        var answered: Bool
    }
    private struct PendingAction {
        let action: CXAction
        let operation: String
    }

    private let provider: CXProvider
    private var registry: PKPushRegistry?
    private var callsByID: [String: ActiveCall] = [:]
    private var callIDByUUID: [UUID: String] = [:]
    private var pendingActions: [String: PendingAction] = [:]
    private var statusChecksInFlight: Set<String> = []
    private var callKitManagedAudioCalls: Set<String> = []
    private var acceptedObservationStartedAt: [String: Int64] = [:]
    private var statusTimer: DispatchSourceTimer?
    private var started = false
    private let persistenceKey = "ness_native_active_call_records_v1"

    private override init() {
        let configuration = CXProviderConfiguration(localizedName: "NESS Voice")
        configuration.supportsVideo = false
        configuration.maximumCallGroups = 1
        configuration.maximumCallsPerCallGroup = 1
        configuration.supportedHandleTypes = [.generic]
        configuration.includesCallsInRecents = false
        provider = CXProvider(configuration: configuration)
        super.init()
        provider.setDelegate(self, queue: .main)
    }

    func start() {
        guard !started else { return }
        started = true
        restorePersistedCalls()
        let registry = PKPushRegistry(queue: .main)
        registry.delegate = self
        registry.desiredPushTypes = [.voIP]
        self.registry = registry
        // PushKit token values can remain unchanged across process restarts;
        // re-submit the stored token after pairing without waiting for a new
        // delegate token-rotation callback.
        if UserDefaults.standard.string(forKey: "ness_native_paired_device_id") != nil {
            NativePushRegistrar.registerStoredVoIPToken()
        }
        startStatusMonitoringIfNeeded()
    }

    var pushTokenRegistered: Bool {
        UserDefaults.standard.string(forKey: "ness_native_push_registration_state") == "registered"
    }
    var activeCallCount: Int { callsByID.count }

    func completeWebAction(callID: String, operation: String, success: Bool) -> [String: Any] {
        guard let current = callsByID[callID],
              ["answer", "decline", "end"].contains(operation) else {
            return ["success": false, "reason": "native_call_not_active"]
        }
        let pending = pendingActions[callID]
        if let pending, pending.operation != operation {
            return ["success": false, "reason": "callkit_action_mismatch"]
        }
        pendingActions.removeValue(forKey: callID)
        guard success, current.expiresAt > Int64(Date().timeIntervalSince1970) else {
            pending?.action.fail()
            return ["success": false, "reason": success ? "call_expired" : "voice_server_action_failed"]
        }

        if operation == "answer" {
            if pending != nil {
                callKitManagedAudioCalls.insert(callID)
                // Configure the VoIP audio category before fulfilling the
                // CXAnswerCallAction. CallKit then remains the only activator.
                // The later WebView prepare call is idempotent for this call ID.
                _ = NESSNativeMediaSession.shared.prepare(callID: callID, managedByCallKit: true)
            }
            var updated = current
            updated.answered = true
            callsByID[callID] = updated
            acceptedObservationStartedAt.removeValue(forKey: callID)
            persistActiveCalls()
            pending?.action.fulfill()
            startStatusMonitoringIfNeeded()
            return ["success": true, "completed": true]
        }
        // A web UI accept/decline can race the system CallKit action path. If
        // there is no pending CXAction, the authenticated WebView operation is
        // still authoritative and the OS call surface must be reconciled.
        finishCall(callID: callID,
                   reason: operation == "decline" ? .unanswered : .remoteEnded,
                   reportToProvider: pending == nil,
                   notifyWeb: false)
        pending?.action.fulfill()
        return ["success": true, "completed": true]
    }

    func stopCall(callID: String, reason: String) {
        let endedReason: CXCallEndedReason = reason == "expired" || reason == "missed" ? .unanswered : .remoteEnded
        finishCall(callID: callID, reason: endedReason, reportToProvider: true, notifyWeb: false)
    }

    // MARK: PushKit registration and delivery

    func pushRegistry(_ registry: PKPushRegistry, didUpdate pushCredentials: PKPushCredentials, for type: PKPushType) {
        guard type == .voIP else { return }
        do {
            try NativePushRegistrar.storeVoIPToken(pushCredentials.token)
            if UserDefaults.standard.string(forKey: "ness_native_paired_device_id") != nil {
                NativePushRegistrar.registerStoredVoIPToken()
            }
        } catch {
            UserDefaults.standard.set("error", forKey: "ness_native_push_registration_state")
        }
    }

    func pushRegistry(_ registry: PKPushRegistry, didInvalidatePushTokenFor type: PKPushType) {
        guard type == .voIP else { return }
        NativePushRegistrar.clearVoIPToken()
        UserDefaults.standard.set("unregistered", forKey: "ness_native_push_registration_state")
    }

    func pushRegistry(_ registry: PKPushRegistry, didReceiveIncomingPushWith payload: PKPushPayload,
                      for type: PKPushType, completion: @escaping () -> Void) {
        guard type == .voIP,
              let ness = payload.dictionaryPayload["ness"] as? [String: Any],
              (ness["type"] as? String) == "incoming_call",
              let callID = ness["call_id"] as? String,
              callID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              let eventID = ness["event_id"] as? String,
              eventID.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil,
              let expiryNumber = ness["expires_at"] as? NSNumber else {
            // In particular, a call_stopped payload is never accepted over
            // PushKit. Apple reserves VoIP pushes for actual incoming calls.
            completion()
            return
        }
        let expiry = expiryNumber.int64Value
        let now = Int64(Date().timeIntervalSince1970)
        guard expiryNumber.doubleValue == Double(expiry), expiry > now, expiry <= now + 90 else {
            completion()
            return
        }
        // Report promptly to CallKit; no network preflight delays the OS call UI.
        reportIncoming(callID: callID, eventID: eventID, expiresAt: expiry, completion: completion)
    }

    private func reportIncoming(callID: String, eventID: String, expiresAt: Int64, completion: @escaping () -> Void) {
        if callsByID[callID] != nil { completion(); return }
        // NESS Voice enforces one active call per identity. Fail closed locally
        // if an out-of-order duplicate invitation attempts to create another.
        if callsByID.values.contains(where: { $0.expiresAt > Int64(Date().timeIntervalSince1970) }) {
            completion()
            return
        }

        let uuid = deterministicUUID(for: callID)
        let update = CXCallUpdate()
        update.remoteHandle = CXHandle(type: .generic, value: "NESS Voice")
        update.localizedCallerName = "NESS Voice"
        update.hasVideo = false
        update.supportsDTMF = false
        update.supportsHolding = false
        update.supportsGrouping = false
        update.supportsUngrouping = false

        callsByID[callID] = ActiveCall(uuid: uuid, eventID: eventID, expiresAt: expiresAt, answered: false)
        callIDByUUID[uuid] = callID
        persistActiveCalls()
        provider.reportNewIncomingCall(with: uuid, update: update) { [weak self] error in
            guard let self else { completion(); return }
            if error != nil {
                self.callsByID.removeValue(forKey: callID)
                self.callIDByUUID.removeValue(forKey: uuid)
                self.persistActiveCalls()
                self.startStatusMonitoringIfNeeded()
                completion()
                return
            }
            let delay = max(1, expiresAt - Int64(Date().timeIntervalSince1970))
            DispatchQueue.main.asyncAfter(deadline: .now() + .seconds(Int(delay))) { [weak self] in
                guard let self, let call = self.callsByID[callID], !call.answered,
                      call.expiresAt <= Int64(Date().timeIntervalSince1970) else { return }
                self.finishCall(callID: callID, reason: .unanswered, reportToProvider: true, notifyWeb: false)
            }
            self.startStatusMonitoringIfNeeded()
            completion()
        }
    }

    // MARK: Authenticated server-state reconciliation

    private func startStatusMonitoringIfNeeded() {
        // Keep reconciling answered CallKit calls too: a remote hang-up must
        // clear the OS call surface even when the WebView has been suspended.
        let now = Int64(Date().timeIntervalSince1970)
        let needsMonitoring = callsByID.contains { $0.value.answered || $0.value.expiresAt > now }
        guard needsMonitoring else {
            statusTimer?.cancel()
            statusTimer = nil
            return
        }
        guard statusTimer == nil else { return }
        let timer = DispatchSource.makeTimerSource(queue: .main)
        timer.schedule(deadline: .now() + .seconds(2), repeating: .seconds(3), leeway: .milliseconds(400))
        timer.setEventHandler { [weak self] in self?.reconcileActiveCalls() }
        statusTimer = timer
        timer.resume()
        reconcileActiveCalls()
    }

    private func reconcileActiveCalls() {
        let now = Int64(Date().timeIntervalSince1970)
        for (callID, call) in Array(callsByID) {
            if !call.answered && call.expiresAt <= now {
                finishCall(callID: callID, reason: .unanswered, reportToProvider: true, notifyWeb: false)
                continue
            }
            guard !statusChecksInFlight.contains(callID) else { continue }
            statusChecksInFlight.insert(callID)
            NativePushRegistrar.fetchCallStatus(callID: callID) { [weak self] state in
                DispatchQueue.main.async {
                    guard let self else { return }
                    self.statusChecksInFlight.remove(callID)
                    guard let active = self.callsByID[callID] else { return }
                    guard let state else { return } // Offline: bounded expiry remains the safety net.
                    let now = Int64(Date().timeIntervalSince1970)
                    let acceptedState = state == "accepted" || state == "connected"
                    let validState: Bool
                    if active.answered {
                        validState = acceptedState
                    } else if state == "ringing" {
                        self.acceptedObservationStartedAt.removeValue(forKey: callID)
                        validState = true
                    } else if acceptedState {
                        // The WebView's signed /accept may commit just before
                        // its bridge completion reaches CallKit. Allow a short
                        // reconciliation grace; an acceptance by another tab
                        // is then dismissed if this installation never confirms.
                        let firstSeen = self.acceptedObservationStartedAt[callID] ?? now
                        self.acceptedObservationStartedAt[callID] = firstSeen
                        validState = self.pendingActions[callID]?.operation == "answer" || now - firstSeen < 9
                    } else {
                        validState = false
                    }
                    if !validState {
                        self.acceptedObservationStartedAt.removeValue(forKey: callID)
                        self.stopCall(callID: callID, reason: state == "missed" ? "expired" : state)
                    }
                }
            }
        }
        startStatusMonitoringIfNeeded()
    }

    // MARK: CallKit actions

    func provider(_ provider: CXProvider, perform action: CXAnswerCallAction) {
        guard let callID = callIDByUUID[action.callUUID],
              let call = callsByID[callID],
              call.expiresAt > Int64(Date().timeIntervalSince1970) else {
            action.fail()
            return
        }
        enqueueWebAction(operation: "answer", callID: callID, call: call, action: action)
    }

    func provider(_ provider: CXProvider, perform action: CXEndCallAction) {
        guard let callID = callIDByUUID[action.callUUID], let call = callsByID[callID] else {
            action.fulfill()
            return
        }
        let operation = call.answered ? "end" : "decline"
        enqueueWebAction(operation: operation, callID: callID, call: call, action: action)
    }

    private func enqueueWebAction(operation: String, callID: String, call: ActiveCall, action: CXAction) {
        pendingActions[callID]?.action.fail()
        pendingActions[callID] = PendingAction(action: action, operation: operation)
        guard let onWebAction else {
            pendingActions.removeValue(forKey: callID)
            action.fail()
            return
        }
        onWebAction(operation, callID, call.eventID, call.expiresAt)
        DispatchQueue.main.asyncAfter(deadline: .now() + 22) { [weak self, weak action] in
            guard let self, let current = self.pendingActions[callID], current.action === action else { return }
            self.pendingActions.removeValue(forKey: callID)
            action?.fail()
        }
    }

    func providerDidReset(_ provider: CXProvider) {
        for (_, pending) in pendingActions { pending.action.fail() }
        pendingActions.removeAll()
        let ids = Array(callsByID.keys)
        for id in ids { finishCall(callID: id, reason: .failed, reportToProvider: false, notifyWeb: false) }
    }

    func callKitOwnsAudioSession(callID: String) -> Bool {
        callKitManagedAudioCalls.contains(callID)
    }

    func provider(_ provider: CXProvider, didActivate audioSession: AVAudioSession) {
        // CallKit is the sole activator for system-answered calls.
        NESSNativeMediaSession.shared.callKitDidActivate()
    }

    func provider(_ provider: CXProvider, didDeactivate audioSession: AVAudioSession) {
        NESSNativeMediaSession.shared.callKitDidDeactivate()
    }

    private func finishCall(callID: String, reason: CXCallEndedReason,
                             reportToProvider: Bool, notifyWeb: Bool) {
        guard let call = callsByID.removeValue(forKey: callID) else { return }
        callIDByUUID.removeValue(forKey: call.uuid)
        statusChecksInFlight.remove(callID)
        acceptedObservationStartedAt.removeValue(forKey: callID)
        callKitManagedAudioCalls.remove(callID)
        if let pending = pendingActions.removeValue(forKey: callID) { pending.action.fail() }
        // Release the matching AVAudioSession owner even when the WebView is
        // suspended or CallKit resets. Duplicate JS teardown is intentionally safe.
        _ = NESSNativeMediaSession.shared.stop(callID: callID, reason: "ended")
        if reportToProvider {
            provider.reportCall(with: call.uuid, endedAt: Date(), reason: reason)
        }
        persistActiveCalls()
        startStatusMonitoringIfNeeded()
        if notifyWeb { onWebAction?("end", callID, call.eventID, call.expiresAt) }
    }

    // MARK: Bounded process-restart recovery

    private func persistActiveCalls() {
        let now = Int64(Date().timeIntervalSince1970)
        let records: [[String: Any]] = callsByID.compactMap { entry in
            let callID = entry.key
            let call = entry.value
            guard call.answered || call.expiresAt > now else { return nil }
            return ["call_id": callID, "event_id": call.eventID,
                    "expires_at": call.expiresAt, "answered": call.answered]
        }.prefix(4).map { $0 }
        UserDefaults.standard.set(records, forKey: persistenceKey)
    }

    private func restorePersistedCalls() {
        let stored = UserDefaults.standard.array(forKey: persistenceKey) as? [[String: Any]] ?? []
        let now = Int64(Date().timeIntervalSince1970)
        for record in stored.prefix(4) {
            guard let callID = record["call_id"] as? String,
                  callID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
                  let eventID = record["event_id"] as? String,
                  eventID.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil,
                  let expiryNumber = record["expires_at"] as? NSNumber else { continue }
            let expiry = expiryNumber.int64Value
            let uuid = deterministicUUID(for: callID)
            let answered = record["answered"] as? Bool ?? false
            if expiry <= now && !answered {
                provider.reportCall(with: uuid, endedAt: Date(), reason: .unanswered)
                continue
            }
            callsByID[callID] = ActiveCall(uuid: uuid, eventID: eventID, expiresAt: expiry, answered: answered)
            callIDByUUID[uuid] = callID
        }
        persistActiveCalls()
    }

    private func deterministicUUID(for value: String) -> UUID {
        var bytes = Array(SHA256.hash(data: Data(value.utf8)).prefix(16))
        bytes[6] = (bytes[6] & 0x0f) | 0x50
        bytes[8] = (bytes[8] & 0x3f) | 0x80
        return UUID(uuid: (bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
                           bytes[8], bytes[9], bytes[10], bytes[11], bytes[12], bytes[13], bytes[14], bytes[15]))
    }
}
