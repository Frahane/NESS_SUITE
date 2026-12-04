import Foundation
import UIKit
import UserNotifications
import CryptoKit
import Security

/// Ordinary APNs alert registration for NESS SUITE product events.
/// This is deliberately separate from NativePushRegistrar/PushKit, which is
/// reserved for genuine NESS Voice incoming-call invitations.
final class NativeSuiteNotificationRegistrar {
    private static let consentVersion = "suite-alerts-v1"
    private static let provider = "apns"
    private static let services = ["tempmail", "burn", "pay", "ssh", "storage", "wormhole"]
    private static let keychainService = "\(Bundle.main.bundleIdentifier ?? "network.privateness.nesssuite").native-suite-push"
    private static let tokenAccount = "apns-suite-token-v1"
    private static let workerQueue = DispatchQueue(label: "network.privateness.nesssuite.native-suite-push", qos: .utility)
    private static let connectTimeout: TimeInterval = 5
    private static let resourceTimeout: TimeInterval = 9

    private final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask,
                        willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest,
                        completionHandler: @escaping (URLRequest?) -> Void) {
            // Never forward signed identity or provider tokens to another origin.
            completionHandler(nil)
        }
    }

    private static var prefs: UserDefaults { .standard }

    /// An APNs alert can still arrive after provider acceptance and local opt-out.
    /// Enforce local consent before foreground presentation or navigation.
    static func allowsNotification(_ userInfo: [AnyHashable: Any]) -> Bool {
        guard prefs.bool(forKey: "ness_suite_native_alerts_consented"),
              let service = NativeSuiteNotificationContract.service(from: userInfo) else { return false }
        return storedServices().contains(service)
    }

    private static func removeDeliveredNotifications(for services: Set<String>) {
        guard !services.isEmpty else { return }
        UNUserNotificationCenter.current().getDeliveredNotifications { notifications in
            let identifiers = notifications.compactMap { notification -> String? in
                guard let service = NativeSuiteNotificationContract.service(
                    from: notification.request.content.userInfo, allowExpired: true
                ), services.contains(service) else { return nil }
                return notification.request.identifier
            }
            if !identifiers.isEmpty {
                UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: identifiers)
            }
        }
    }

    static func preferenceStatus() -> [String: Any] {
        let pair = prefs.string(forKey: "ness_native_paired_device_id") ?? ""
        let wallet = prefs.string(forKey: "ness_native_paired_wallet_id") ?? ""
        let paired = pair.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil &&
            wallet.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil
        let selected = storedServices()
        let consented = prefs.bool(forKey: "ness_suite_native_alerts_consented") && !selected.isEmpty
        let permission = prefs.string(forKey: "ness_suite_native_alerts_permission") ?? "unknown"
        let permissionGranted = ["authorized", "provisional", "ephemeral"].contains(permission)
        let state = prefs.string(forKey: "ness_suite_native_alerts_state") ?? (consented ? "pending_registration" : "disabled")
        return [
            "platform": "ios",
            "supported": true,
            "paired": paired,
            "consented": consented,
            "registered": prefs.bool(forKey: "ness_suite_native_alerts_server_active") && state == "registered",
            "services": selected,
            "state": state,
            "permissionRequired": consented && !permissionGranted,
            "permissionState": permission,
            "provider": provider
        ]
    }

    /// Stores the explicit service selection before doing any network operation.
    /// Registration is asynchronous and does not report active until the server
    /// confirms the signed challenge + token binding.
    static func savePreferences(_ requested: [Any], application: UIApplication) -> [String: Any] {
        guard let selected = validatedServices(requested) else {
            return ["saved": false, "reason": "invalid_suite_services"]
        }
        guard pairedIdentityAvailable() else {
            return ["saved": false, "reason": "device_not_paired"]
        }

        let previous = storedServices()
        let removedServices = Set(previous).subtracting(selected)
        let unchanged = previous == selected
        let oldState = prefs.string(forKey: "ness_suite_native_alerts_state") ?? ""
        let potentiallyRegistered = prefs.bool(forKey: "ness_suite_native_alerts_server_active") ||
            prefs.bool(forKey: "ness_suite_native_alerts_revocation_pending") ||
            !previous.isEmpty || oldState == "registered"
        let needsRevoke = prefs.bool(forKey: "ness_suite_native_alerts_revocation_pending") ||
            (potentiallyRegistered && (!unchanged || selected.isEmpty))
        let revision = prefs.integer(forKey: "ness_suite_native_alerts_revision") + 1
        let deviceID = prefs.string(forKey: "ness_native_paired_device_id") ?? ""

        prefs.set(selected, forKey: "ness_suite_native_alerts_services")
        prefs.set(!selected.isEmpty, forKey: "ness_suite_native_alerts_consented")
        prefs.set(deviceID, forKey: "ness_suite_native_alerts_device_id_for_revoke")
        prefs.set(revision, forKey: "ness_suite_native_alerts_revision")
        prefs.set(needsRevoke, forKey: "ness_suite_native_alerts_revocation_pending")
        discardPendingAcknowledgements(for: removedServices)
        removeDeliveredNotifications(for: removedServices)
        if needsRevoke {
            prefs.set("revocation_pending", forKey: "ness_suite_native_alerts_state")
        } else if selected.isEmpty {
            prefs.set("disabled", forKey: "ness_suite_native_alerts_state")
            prefs.set(false, forKey: "ness_suite_native_alerts_server_active")
        } else if unchanged && prefs.bool(forKey: "ness_suite_native_alerts_server_active") && oldState == "registered" {
            prefs.set("registered", forKey: "ness_suite_native_alerts_state")
        } else {
            prefs.set("pending_registration", forKey: "ness_suite_native_alerts_state")
        }

        // Empty selection means revoke the previous grant; it never calls APNs
        // authorization and never leaves an active server subscription behind.
        if selected.isEmpty {
            scheduleProcessing()
        } else {
            requestPermissionIfNeeded(application: application)
        }

        let permission = prefs.string(forKey: "ness_suite_native_alerts_permission") ?? "unknown"
        return [
            "saved": true,
            "consented": !selected.isEmpty,
            "services": selected,
            "registered": !needsRevoke && prefs.bool(forKey: "ness_suite_native_alerts_server_active"),
            "state": prefs.string(forKey: "ness_suite_native_alerts_state") ?? "pending_registration",
            "permissionRequired": !selected.isEmpty && !["authorized", "provisional", "ephemeral"].contains(permission),
            "permissionState": permission
        ]
    }

    /// Called before local pairing metadata is removed. The signed revocation is
    /// retried after restart if the network is unavailable during unpairing.
    @discardableResult
    static func prepareRevocation() -> Bool {
        let pairDevice = prefs.string(forKey: "ness_native_paired_device_id") ?? ""
        let previousDevice = prefs.string(forKey: "ness_suite_native_alerts_device_id_for_revoke") ?? ""
        let deviceID = pairDevice.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil ? pairDevice : previousDevice
        let oldState = prefs.string(forKey: "ness_suite_native_alerts_state") ?? ""
        let previousServices = Set(storedServices())
        let potentiallyActive = prefs.bool(forKey: "ness_suite_native_alerts_server_active") ||
            prefs.bool(forKey: "ness_suite_native_alerts_revocation_pending") ||
            prefs.bool(forKey: "ness_suite_native_alerts_consented") ||
            !storedServices().isEmpty || oldState == "registered"
        let validDevice = deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil
        prefs.set([], forKey: "ness_suite_native_alerts_services")
        prefs.set(false, forKey: "ness_suite_native_alerts_consented")
        // Unpairing invalidates the identity used to sign pending callbacks.
        // Drop the entire local queue; it must never be replayed by a later pairing.
        prefs.set([], forKey: "ness_suite_native_alerts_ack_queue_v1")
        removeDeliveredNotifications(for: previousServices)
        prefs.set(validDevice ? deviceID : "", forKey: "ness_suite_native_alerts_device_id_for_revoke")
        prefs.set(potentiallyActive, forKey: "ness_suite_native_alerts_revocation_pending")
        prefs.set(prefs.integer(forKey: "ness_suite_native_alerts_revision") + 1,
                  forKey: "ness_suite_native_alerts_revision")
        prefs.set(potentiallyActive ? "revocation_pending" : "disabled", forKey: "ness_suite_native_alerts_state")
        if potentiallyActive { scheduleProcessing() }
        return potentiallyActive
    }

    static func pairedDeviceDidChange() {
        if prefs.bool(forKey: "ness_suite_native_alerts_consented") { scheduleProcessing() }
    }

    static func refreshPermissionState(application: UIApplication) {
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            let state = permissionState(settings.authorizationStatus)
            prefs.set(state, forKey: "ness_suite_native_alerts_permission")
            if ["authorized", "provisional", "ephemeral"].contains(state),
               prefs.bool(forKey: "ness_suite_native_alerts_consented") {
                DispatchQueue.main.async {
                    if !application.isRegisteredForRemoteNotifications {
                        application.registerForRemoteNotifications()
                    }
                }
                scheduleProcessing()
            } else if state == "denied", prefs.bool(forKey: "ness_suite_native_alerts_consented") {
                prefs.set("permission_required", forKey: "ness_suite_native_alerts_state")
            }
        }
    }

    static func didRegisterForRemoteNotifications(deviceToken: Data) {
        // A late OS callback must not repopulate the token after the user opted
        // out or unpaired while registerForRemoteNotifications was in flight.
        guard prefs.bool(forKey: "ness_suite_native_alerts_consented") else {
            deleteAPNSToken()
            return
        }
        do {
            try storeAPNSToken(deviceToken)
            prefs.set("registered_with_apns", forKey: "ness_suite_native_alerts_apns_state")
            scheduleProcessing()
        } catch {
            prefs.set("error", forKey: "ness_suite_native_alerts_state")
            prefs.set("keychain_write_failed", forKey: "ness_suite_native_alerts_last_error")
        }
    }

    static func didFailToRegisterForRemoteNotifications(_ error: Error) {
        // Do not log the error description: provider and device metadata may be
        // included by system frameworks. Keep only a non-sensitive state code.
        prefs.set("error", forKey: "ness_suite_native_alerts_state")
        prefs.set("apns_registration_failed", forKey: "ness_suite_native_alerts_last_error")
    }

    static func scheduleProcessing() {
        workerQueue.async {
            processRegistrationState()
            flushAcknowledgements()
        }
    }

    /// Called only after the APNs payload has passed the local consent and event allowlist.
    /// `received` means the app callback ran; `opened` means the user tapped the alert.
    static func acknowledge(userInfo: [AnyHashable: Any], ackType: String) {
        guard ["received", "opened"].contains(ackType), allowsNotification(userInfo),
              let service = NativeSuiteNotificationContract.service(from: userInfo),
              let payload = userInfo["ness"] as? [String: Any],
              let eventID = payload["event_id"] as? String,
              let expiryText = payload["expires_at"] as? String,
              let expiresAt = Int64(expiryText),
              expiresAt > Int64(Date().timeIntervalSince1970),
              expiresAt <= Int64(Date().timeIntervalSince1970) + 7 * 86_400,
              eventID.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil else { return }
        workerQueue.async {
            var queue = pendingAcknowledgements()
            if let index = queue.firstIndex(where: { ($0["event_id"] as? String) == eventID }) {
                if ackType == "opened" { queue[index]["ack_type"] = "opened" }
                queue[index]["service"] = service
                queue[index]["expires_at"] = expiryText
            } else {
                queue.append(["event_id": eventID, "service": service, "expires_at": expiryText,
                              "ack_type": ackType, "queued_at": Date().timeIntervalSince1970])
            }
            if queue.count > 64 { queue.removeFirst(queue.count - 64) }
            prefs.set(queue, forKey: "ness_suite_native_alerts_ack_queue_v1")
            flushAcknowledgements()
        }
    }

    private static func pendingAcknowledgements() -> [[String: Any]] {
        prefs.array(forKey: "ness_suite_native_alerts_ack_queue_v1") as? [[String: Any]] ?? []
    }

    private static func discardPendingAcknowledgements(for services: Set<String>) {
        guard !services.isEmpty else { return }
        let remaining = pendingAcknowledgements().filter { item in
            guard let service = item["service"] as? String else { return false }
            return !services.contains(service)
        }
        prefs.set(remaining, forKey: "ness_suite_native_alerts_ack_queue_v1")
    }

    private static func flushAcknowledgements() {
        guard prefs.bool(forKey: "ness_suite_native_alerts_consented"),
              prefs.bool(forKey: "ness_suite_native_alerts_server_active"),
              let deviceID = prefs.string(forKey: "ness_native_paired_device_id"),
              let walletID = prefs.string(forKey: "ness_native_paired_wallet_id"),
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil else { return }
        var queue = pendingAcknowledgements()
        guard !queue.isEmpty else { return }
        let selected = Set(storedServices())
        var remaining: [[String: Any]] = []
        for (index, item) in queue.enumerated() {
            guard let eventID = item["event_id"] as? String,
                  eventID.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil,
                  let service = item["service"] as? String, selected.contains(service),
                  let expiryText = item["expires_at"] as? String, let expiresAt = Int64(expiryText),
                  expiresAt > Int64(Date().timeIntervalSince1970),
                  let ackType = item["ack_type"] as? String, ["received", "opened"].contains(ackType) else {
                continue
            }
            do {
                let nonce = randomBase64URL(count: 24)
                let timestamp = Int64(Date().timeIntervalSince1970)
                let proof = try NativeDeviceIdentity.signSuitePushAcknowledgement(
                    walletID: walletID, deviceID: deviceID, eventID: eventID,
                    provider: provider, ackType: ackType, nonce: nonce, timestamp: timestamp
                )
                guard let signature = proof["device_signature"] as? String else {
                    remaining.append(item)
                    remaining.append(contentsOf: queue.dropFirst(index + 1))
                    break
                }
                let response = try post(path: "/api/notifications/native/acknowledge", body: [
                    "device_id": deviceID, "event_id": eventID, "provider": provider,
                    "ack_type": ackType, "nonce": nonce, "device_timestamp": timestamp,
                    "device_signature": signature
                ])
                guard (response["success"] as? Bool) == true,
                      (response["acknowledged"] as? Bool) == true else {
                    remaining.append(item)
                    remaining.append(contentsOf: queue.dropFirst(index + 1))
                    break
                }
            } catch let error as NSError where error.domain == "NESSNativeSuitePush" &&
                (400...499).contains(error.code) && error.code != 429 {
                continue // Permanent event/identity rejection; discard this receipt only.
            } catch {
                remaining.append(item)
                remaining.append(contentsOf: queue.dropFirst(index + 1))
                break // Preserve order and retry the rest on the next app activation.
            }
        }
        prefs.set(remaining, forKey: "ness_suite_native_alerts_ack_queue_v1")
    }

    private static func requestPermissionIfNeeded(application: UIApplication) {
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            let state = permissionState(settings.authorizationStatus)
            prefs.set(state, forKey: "ness_suite_native_alerts_permission")
            switch settings.authorizationStatus {
            case .authorized, .provisional, .ephemeral:
                DispatchQueue.main.async {
                    if !application.isRegisteredForRemoteNotifications {
                        application.registerForRemoteNotifications()
                    }
                }
                scheduleProcessing()
            case .notDetermined:
                UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { granted, _ in
                    prefs.set(granted ? "authorized" : "denied", forKey: "ness_suite_native_alerts_permission")
                    if granted {
                        DispatchQueue.main.async { application.registerForRemoteNotifications() }
                        scheduleProcessing()
                    } else {
                        prefs.set("permission_required", forKey: "ness_suite_native_alerts_state")
                    }
                }
            case .denied:
                prefs.set("denied", forKey: "ness_suite_native_alerts_permission")
                prefs.set("permission_required", forKey: "ness_suite_native_alerts_state")
            @unknown default:
                prefs.set("unknown", forKey: "ness_suite_native_alerts_permission")
                prefs.set("permission_required", forKey: "ness_suite_native_alerts_state")
            }
        }
    }

    private static func processRegistrationState() {
        if prefs.bool(forKey: "ness_suite_native_alerts_revocation_pending") {
            guard revokeStoredRegistration() else {
                prefs.set("revocation_pending", forKey: "ness_suite_native_alerts_state")
                return
            }
            prefs.set(false, forKey: "ness_suite_native_alerts_server_active")
            prefs.set(false, forKey: "ness_suite_native_alerts_revocation_pending")
            prefs.set("revoked", forKey: "ness_suite_native_alerts_state")
            if !prefs.bool(forKey: "ness_suite_native_alerts_consented") {
                deleteAPNSToken()
                prefs.removeObject(forKey: "ness_suite_native_alerts_token_hash")
                prefs.removeObject(forKey: "ness_suite_native_alerts_device_id_for_revoke")
            }
        }

        guard prefs.bool(forKey: "ness_suite_native_alerts_consented") else {
            prefs.set("disabled", forKey: "ness_suite_native_alerts_state")
            return
        }
        let permission = prefs.string(forKey: "ness_suite_native_alerts_permission") ?? "unknown"
        guard ["authorized", "provisional", "ephemeral"].contains(permission) else {
            prefs.set("permission_required", forKey: "ness_suite_native_alerts_state")
            return
        }
        guard let deviceID = prefs.string(forKey: "ness_native_paired_device_id"),
              let walletID = prefs.string(forKey: "ness_native_paired_wallet_id"),
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil else {
            prefs.set("unpaired", forKey: "ness_suite_native_alerts_state")
            return
        }
        let selected = storedServices()
        guard !selected.isEmpty else {
            prefs.set("disabled", forKey: "ness_suite_native_alerts_state")
            return
        }
        do {
            guard let token = try loadAPNSToken() else {
                prefs.set("pending_registration", forKey: "ness_suite_native_alerts_state")
                return
            }
            let revision = prefs.integer(forKey: "ness_suite_native_alerts_revision")
            try register(token: token, walletID: walletID, deviceID: deviceID, selected: selected)
            let currentServices = storedServices()
            let currentRevision = prefs.integer(forKey: "ness_suite_native_alerts_revision")
            let stillConsented = prefs.bool(forKey: "ness_suite_native_alerts_consented")
            guard currentRevision == revision, stillConsented, currentServices == selected else {
                // A user changed consent while the provider round-trip was in
                // flight. Revoke the just-created server grant before retrying.
                prefs.set(true, forKey: "ness_suite_native_alerts_revocation_pending")
                prefs.set("revocation_pending", forKey: "ness_suite_native_alerts_state")
                scheduleProcessing()
                return
            }
            prefs.set(true, forKey: "ness_suite_native_alerts_server_active")
            prefs.set(false, forKey: "ness_suite_native_alerts_revocation_pending")
            prefs.set("registered", forKey: "ness_suite_native_alerts_state")
            prefs.set(sha256(tokenHex(token)), forKey: "ness_suite_native_alerts_token_hash")
            prefs.set(Date().timeIntervalSince1970, forKey: "ness_suite_native_alerts_registered_at")
            prefs.removeObject(forKey: "ness_suite_native_alerts_last_error")
        } catch {
            if prefs.bool(forKey: "ness_suite_native_alerts_revocation_pending") { return }
            prefs.set("error", forKey: "ness_suite_native_alerts_state")
            prefs.set("server_registration_failed", forKey: "ness_suite_native_alerts_last_error")
        }
    }

    private static func register(token: Data, walletID: String, deviceID: String, selected: [String]) throws {
        let tokenString = tokenHex(token)
        let tokenHash = sha256(tokenString)
        let servicesHash = sha256(selected.joined(separator: ","))
        let nonce = randomBase64URL(count: 24)
        let timestamp = Int64(Date().timeIntervalSince1970)
        let challengeProof = try NativeDeviceIdentity.signSuitePushChallengeRequest([
            "deviceId": deviceID, "provider": provider, "tokenHash": tokenHash,
            "servicesHash": servicesHash, "consentVersion": consentVersion,
            "nonce": nonce, "timestamp": timestamp
        ])
        guard let challengeSignature = challengeProof["device_signature"] as? String else {
            throw NSError(domain: "NESSNativeSuitePush", code: 1)
        }
        let challengeResponse = try post(path: "/api/notifications/native/challenge", body: [
            "device_id": deviceID, "provider": provider, "token_hash": tokenHash,
            "services": selected, "consent_version": consentVersion, "nonce": nonce,
            "device_timestamp": timestamp, "device_signature": challengeSignature
        ])
        guard (challengeResponse["success"] as? Bool) == true,
              let challengeID = challengeResponse["challenge_id"] as? String,
              challengeID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              let challenge = challengeResponse["challenge"] as? String,
              let challengeBytes = Data(base64URL: challenge), challengeBytes.count == 32,
              let expiry = challengeResponse["expires_at"] as? Int,
              (challengeResponse["device_id"] as? String) == deviceID,
              (challengeResponse["provider"] as? String) == provider,
              (challengeResponse["token_hash"] as? String) == tokenHash,
              (challengeResponse["services_hash"] as? String) == servicesHash,
              (challengeResponse["consent_version"] as? String) == consentVersion else {
            throw NSError(domain: "NESSNativeSuitePush", code: 2)
        }
        let registrationProof = try NativeDeviceIdentity.signSuitePushRegistration([
            "walletId": walletID, "deviceId": deviceID, "challengeId": challengeID,
            "challenge": challenge, "expiresAt": expiry, "provider": provider,
            "tokenHash": tokenHash, "servicesHash": servicesHash, "consentVersion": consentVersion
        ])
        guard let registrationSignature = registrationProof["device_signature"] as? String else {
            throw NSError(domain: "NESSNativeSuitePush", code: 3)
        }
        let registrationResponse = try post(path: "/api/notifications/native/register", body: [
            "device_id": deviceID, "challenge_id": challengeID, "challenge": challenge,
            "expires_at": expiry, "provider": provider, "token": tokenString,
            "services": selected, "consent_version": consentVersion,
            "device_signature": registrationSignature
        ])
        guard (registrationResponse["success"] as? Bool) == true,
              (registrationResponse["registered"] as? Bool) == true,
              (registrationResponse["provider"] as? String) == provider,
              (registrationResponse["token_hash"] as? String) == tokenHash,
              (registrationResponse["services"] as? [String]) == selected,
              (registrationResponse["consent_version"] as? String) == consentVersion,
              (registrationResponse["state"] as? String) == "active" else {
            throw NSError(domain: "NESSNativeSuitePush", code: 4)
        }
    }

    private static func revokeStoredRegistration() -> Bool {
        let pairedDevice = prefs.string(forKey: "ness_native_paired_device_id") ?? ""
        let storedDevice = prefs.string(forKey: "ness_suite_native_alerts_device_id_for_revoke") ?? ""
        let deviceID = pairedDevice.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil ? pairedDevice : storedDevice
        guard deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil else {
            let expectedActive = prefs.bool(forKey: "ness_suite_native_alerts_server_active") ||
                prefs.bool(forKey: "ness_suite_native_alerts_revocation_pending") ||
                prefs.string(forKey: "ness_suite_native_alerts_state") == "registered"
            return !expectedActive
        }
        do {
            let nonce = randomBase64URL(count: 24)
            let timestamp = Int64(Date().timeIntervalSince1970)
            let proof = try NativeDeviceIdentity.signSuitePushRevocation(deviceID: deviceID, nonce: nonce, timestamp: timestamp)
            guard let signature = proof["device_signature"] as? String else { return false }
            let response = try post(path: "/api/notifications/native/revoke", body: [
                "device_id": deviceID, "nonce": nonce,
                "device_timestamp": timestamp, "device_signature": signature
            ])
            return (response["success"] as? Bool) == true && (response["revoked"] as? Bool) == true
        } catch {
            return false
        }
    }

    private static func post(path: String, body: [String: Any]) throws -> [String: Any] {
        guard path.hasPrefix("/api/notifications/native/"),
              let originText = Bundle.main.object(forInfoDictionaryKey: "NESS_SERVER_ORIGIN") as? String,
              let origin = URL(string: originText), origin.scheme == "https", origin.host != nil,
              origin.user == nil, origin.password == nil,
              origin.query == nil, origin.fragment == nil,
              origin.path.isEmpty || origin.path == "/",
              let url = URL(string: path, relativeTo: origin)?.absoluteURL,
              url.scheme == "https", url.host?.caseInsensitiveCompare(origin.host ?? "") == .orderedSame,
              (url.port ?? 443) == (origin.port ?? 443) else {
            throw NSError(domain: "NESSNativeSuitePush", code: 5)
        }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData,
                                 timeoutInterval: resourceTimeout)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("XMLHttpRequest", forHTTPHeaderField: "X-Requested-With")
        request.httpBody = try JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])

        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = connectTimeout
        configuration.timeoutIntervalForResource = resourceTimeout
        configuration.httpCookieStorage = nil
        configuration.urlCache = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        let delegate = NoRedirectDelegate()
        let session = URLSession(configuration: configuration, delegate: delegate, delegateQueue: nil)
        defer { session.invalidateAndCancel() }

        let semaphore = DispatchSemaphore(value: 0)
        var responseData: Data?
        var responseObject: URLResponse?
        var requestError: Error?
        let task = session.dataTask(with: request) { data, response, error in
            responseData = data
            responseObject = response
            requestError = error
            semaphore.signal()
        }
        task.resume()
        guard semaphore.wait(timeout: .now() + resourceTimeout) == .success else {
            task.cancel()
            throw NSError(domain: "NESSNativeSuitePush", code: 6)
        }
        if requestError != nil { throw NSError(domain: "NESSNativeSuitePush", code: 7) }
        guard let http = responseObject as? HTTPURLResponse,
              (200...299).contains(http.statusCode),
              let responseData, responseData.count <= 32_768,
              let object = try JSONSerialization.jsonObject(with: responseData) as? [String: Any] else {
            throw NSError(domain: "NESSNativeSuitePush", code: (responseObject as? HTTPURLResponse)?.statusCode ?? 8)
        }
        return object
    }

    private static func pairedIdentityAvailable() -> Bool {
        guard let walletID = prefs.string(forKey: "ness_native_paired_wallet_id"),
              walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let deviceID = prefs.string(forKey: "ness_native_paired_device_id"),
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let identity = try? NativeDeviceIdentity.existingIdentity() else { return false }
        return identity.deviceID == deviceID
    }

    private static func validatedServices(_ input: [Any]) -> [String]? {
        guard input.count <= services.count else { return nil }
        var selected: [String] = []
        for item in input {
            guard let value = item as? String, services.contains(value), !selected.contains(value) else { return nil }
            selected.append(value)
        }
        return selected.sorted()
    }

    private static func storedServices() -> [String] {
        guard let raw = prefs.array(forKey: "ness_suite_native_alerts_services"),
              let selected = validatedServices(raw) else { return [] }
        return selected
    }

    private static func permissionState(_ status: UNAuthorizationStatus) -> String {
        switch status {
        case .notDetermined: return "not_determined"
        case .denied: return "denied"
        case .authorized: return "authorized"
        case .provisional: return "provisional"
        case .ephemeral: return "ephemeral"
        @unknown default: return "unknown"
        }
    }

    private static func storeAPNSToken(_ token: Data) throws {
        guard token.count >= 16, token.count <= 128 else {
            throw NSError(domain: "NESSNativeSuitePushKeychain", code: 1)
        }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: tokenAccount,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
            kSecValueData as String: token
        ]
        let status = SecItemAdd(query as CFDictionary, nil)
        if status == errSecDuplicateItem {
            let updateQuery: [String: Any] = [
                kSecClass as String: kSecClassGenericPassword,
                kSecAttrService as String: keychainService,
                kSecAttrAccount as String: tokenAccount
            ]
            let update = SecItemUpdate(updateQuery as CFDictionary,
                                       [kSecValueData as String: token] as CFDictionary)
            guard update == errSecSuccess else {
                throw NSError(domain: "NESSNativeSuitePushKeychain", code: Int(update))
            }
        } else if status != errSecSuccess {
            throw NSError(domain: "NESSNativeSuitePushKeychain", code: Int(status))
        }
    }

    private static func loadAPNSToken() throws -> Data? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: tokenAccount,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let token = result as? Data,
              token.count >= 16, token.count <= 128 else {
            throw NSError(domain: "NESSNativeSuitePushKeychain", code: Int(status))
        }
        return token
    }

    private static func deleteAPNSToken() {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: tokenAccount
        ]
        let status = SecItemDelete(query as CFDictionary)
        // errSecItemNotFound is already the desired terminal state.
        if status != errSecSuccess && status != errSecItemNotFound {
            prefs.set("keychain_delete_failed", forKey: "ness_suite_native_alerts_last_error")
        }
    }

    private static func tokenHex(_ token: Data) -> String {
        token.map { String(format: "%02x", $0) }.joined()
    }

    private static func sha256(_ value: String) -> String {
        SHA256.hash(data: Data(value.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    private static func randomBase64URL(count: Int) -> String {
        var bytes = [UInt8](repeating: 0, count: count)
        let status = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        guard status == errSecSuccess else { return "" }
        return Data(bytes).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}

private extension Data {
    init?(base64URL value: String) {
        var normalized = value.replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        let remainder = normalized.count % 4
        if remainder != 0 { normalized += String(repeating: "=", count: 4 - remainder) }
        self.init(base64Encoded: normalized)
    }
}
