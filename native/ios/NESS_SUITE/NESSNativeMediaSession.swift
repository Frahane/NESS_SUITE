import AVFoundation
import Foundation

/// Owns AVAudioSession policy for the existing WKWebView WebRTC engine.
/// It does not implement RTP, capture tracks, signaling, or call authorization.
final class NESSNativeMediaSession {
    static let shared = NESSNativeMediaSession()

    private static let leaseDuration: TimeInterval = 60
    private let lock = NSLock()
    private var callID: String?
    private var prepared = false
    private var mediaStarted = false
    private var callKitManaged = false
    private var callKitAudioActive = false
    private var interrupted = false
    private var activationFailed = false
    private var lastRenewal = Date.distantPast
    private var leaseTimer: DispatchSourceTimer?
    private var observers: [NSObjectProtocol] = []

    private init() {
        let center = NotificationCenter.default
        observers.append(center.addObserver(
            forName: AVAudioSession.interruptionNotification,
            object: AVAudioSession.sharedInstance(), queue: .main
        ) { [weak self] notification in
            guard let self,
                  let raw = notification.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
                  let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
            let optionsRaw = notification.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0
            let options = AVAudioSession.InterruptionOptions(rawValue: optionsRaw)
            self.lock.lock()
            self.interrupted = type == .began
            let shouldReactivate = type == .ended && options.contains(.shouldResume) &&
                self.mediaStarted && !self.callKitManaged
            let mustFailClosed = type == .ended && !options.contains(.shouldResume) &&
                self.mediaStarted && !self.callKitManaged
            self.lock.unlock()

            if shouldReactivate {
                do {
                    try AVAudioSession.sharedInstance().setActive(true)
                    self.lock.lock()
                    self.activationFailed = false
                    self.lock.unlock()
                } catch {
                    self.lock.lock()
                    self.activationFailed = true
                    self.lock.unlock()
                }
            } else if mustFailClosed {
                self.lock.lock()
                self.activationFailed = true
                self.lock.unlock()
            }
        })
    }

    deinit {
        leaseTimer?.cancel()
        for observer in observers { NotificationCenter.default.removeObserver(observer) }
    }

    func prepare(callID requestedCallID: String, managedByCallKit: Bool) -> [String: Any] {
        guard Self.valid(callID: requestedCallID) else { return failure("invalid_call_id") }
        lock.lock()
        defer { lock.unlock() }
        if let existing = callID {
            if existing != requestedCallID { return failure("another_media_session_active") }
            if prepared { return ["success": true, "state": currentStateLocked()] }
        }

        do {
            let session = AVAudioSession.sharedInstance()
            var options: AVAudioSession.CategoryOptions = []
            if #available(iOS 17.0, *) { options.insert(.allowBluetoothHFP) }
            else { options.insert(.allowBluetooth) }
            try session.setCategory(.playAndRecord, mode: .voiceChat, options: options)
            callID = requestedCallID
            prepared = true
            mediaStarted = false
            callKitManaged = managedByCallKit
            // CallKit may activate AVAudioSession before the WebView finishes
            // microphone setup. Preserve the delegate's actual activation state.
            if !managedByCallKit { callKitAudioActive = false }
            interrupted = false
            activationFailed = false
            lastRenewal = Date()
            cancelLeaseLocked()
            // When CallKit owns this call, CallKit alone activates/deactivates
            // AVAudioSession through CXProviderDelegate. Otherwise this is an
            // outgoing or in-app accepted call and the native shell activates it.
            if !managedByCallKit {
                try session.setActive(true)
            }
            return ["success": true, "state": managedByCallKit ? "prepared_waiting_for_callkit" : "prepared"]
        } catch {
            callID = nil
            prepared = false
            mediaStarted = false
            callKitManaged = false
            cancelLeaseLocked()
            return failure("audio_session_prepare_failed")
        }
    }

    func start(callID requestedCallID: String) -> [String: Any] {
        lock.lock()
        defer { lock.unlock() }
        guard callID == requestedCallID, prepared else { return failure("media_session_not_prepared") }
        if !callKitManaged {
            do { try AVAudioSession.sharedInstance().setActive(true) }
            catch { activationFailed = true; return failure("audio_session_activation_failed") }
        }
        mediaStarted = true
        activationFailed = false
        lastRenewal = Date()
        armLeaseLocked()
        let state = currentStateLocked()
        return ["success": true, "state": state]
    }

    func renew(callID requestedCallID: String) -> [String: Any] {
        lock.lock()
        defer { lock.unlock() }
        guard callID == requestedCallID, mediaStarted else { return failure("media_session_not_active") }
        lastRenewal = Date()
        armLeaseLocked()
        return ["success": true, "state": currentStateLocked()]
    }

    func stop(callID requestedCallID: String, reason: String) -> [String: Any] {
        lock.lock()
        guard callID == requestedCallID else {
            lock.unlock()
            return ["success": true, "state": "already_inactive"]
        }
        let wasCallKitManaged = callKitManaged
        clearLocked()
        lock.unlock()
        if !wasCallKitManaged {
            do {
                try AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
            } catch {
                // Call teardown remains idempotent; OS route/interruption state is authoritative.
            }
        }
        return ["success": true, "state": "stopped"]
    }

    func callKitDidActivate() {
        lock.lock()
        callKitAudioActive = true
        interrupted = false
        activationFailed = false
        lock.unlock()
    }

    func callKitDidDeactivate() {
        lock.lock()
        callKitAudioActive = false
        if callKitManaged && mediaStarted { activationFailed = true }
        lock.unlock()
    }

    func diagnostics() -> [String: Any] {
        lock.lock()
        let currentState = currentStateLocked()
        let callKitActive = callKitAudioActive
        lock.unlock()

        let output = AVAudioSession.sharedInstance().currentRoute.outputs.first?.portType
        let route: String
        switch output {
        case .builtInSpeaker?: route = "speaker"
        case .builtInReceiver?: route = "receiver"
        case .bluetoothHFP?, .bluetoothA2DP?, .bluetoothLE?: route = "bluetooth"
        case .headphones?, .headsetMic?, .lineOut?: route = "wired"
        case .none: route = "unknown"
        default: route = "other"
        }
        return ["success": true, "diagnostics": [
            "state": currentState,
            "route": route,
            "interruption": currentState == "interrupted",
            "callKitAudioActive": callKitActive
        ]]
    }

    private func currentStateLocked() -> String {
        if interrupted { return "interrupted" }
        if activationFailed { return "activation_failed" }
        if mediaStarted && callKitManaged && !callKitAudioActive { return "waiting_for_callkit_audio" }
        if mediaStarted { return "active" }
        if prepared { return "prepared" }
        return "inactive"
    }

    private func armLeaseLocked() {
        cancelLeaseLocked()
        let timer = DispatchSource.makeTimerSource(queue: .main)
        timer.schedule(deadline: .now() + Self.leaseDuration, leeway: .seconds(2))
        timer.setEventHandler { [weak self] in self?.expireLease() }
        leaseTimer = timer
        timer.resume()
    }

    private func cancelLeaseLocked() {
        leaseTimer?.setEventHandler {}
        leaseTimer?.cancel()
        leaseTimer = nil
    }

    private func expireLease() {
        lock.lock()
        guard mediaStarted, Date().timeIntervalSince(lastRenewal) >= Self.leaseDuration else {
            lock.unlock()
            return
        }
        let wasCallKitManaged = callKitManaged
        clearLocked()
        lock.unlock()
        if !wasCallKitManaged {
            try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
        }
    }

    private func clearLocked() {
        cancelLeaseLocked()
        callID = nil
        prepared = false
        mediaStarted = false
        callKitManaged = false
        callKitAudioActive = false
        interrupted = false
        activationFailed = false
        lastRenewal = .distantPast
    }

    private static func valid(callID: String) -> Bool {
        callID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil
    }

    private func failure(_ reason: String) -> [String: Any] {
        ["success": false, "reason": reason]
    }
}
