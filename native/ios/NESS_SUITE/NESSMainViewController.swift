import UIKit
import WebKit
import UserNotifications

private final class WeakScriptMessageHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?

    init(target: WKScriptMessageHandler) {
        self.target = target
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        target?.userContentController(userContentController, didReceive: message)
    }
}

final class NESSMainViewController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    private let bridgeName = "nessSuiteNativeHost"
    private let maxMessageCharacters = 8_192
    private let maxRequestsPerMinute = 120
    private let requestIdPattern = "^[A-Za-z0-9_-]{16,80}$"

    private var webView: WKWebView!
    private var trustedOrigin: URLComponents!
    private var recentRequestIds = Set<String>()
    private var recentRequestOrder: [String] = []
    private var requestTimes: [TimeInterval] = []
    private let backgroundColor = UIColor(red: 8.0 / 255.0, green: 11.0 / 255.0, blue: 16.0 / 255.0, alpha: 1)
    private var errorLabel: UILabel?
    private var retryButton: UIButton?
    private var pendingNativeAction: (String, String, String, Int64)?
    private var pendingNativeServiceRoute: String?

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = backgroundColor
        view.insetsLayoutMarginsFromSafeArea = true

        guard
            let originText = Bundle.main.object(forInfoDictionaryKey: "NESS_SERVER_ORIGIN") as? String,
            let origin = URLComponents(string: originText),
            origin.scheme == "https",
            let host = origin.host, !host.isEmpty,
            origin.user == nil, origin.password == nil,
            (origin.path.isEmpty || origin.path == "/"),
            origin.query == nil, origin.fragment == nil
        else {
            showFatal("NESS SUITE cannot start because its trusted server origin is not configured.")
            return
        }
        trustedOrigin = origin

        let contentController = WKUserContentController()
        contentController.add(WeakScriptMessageHandler(target: self), contentWorld: .page, name: bridgeName)

        let configuration = WKWebViewConfiguration()
        configuration.userContentController = contentController
        configuration.websiteDataStore = .default()
        configuration.allowsInlineMediaPlayback = true
        configuration.mediaTypesRequiringUserActionForPlayback = []

        let webView = WKWebView(frame: .zero, configuration: configuration)
        self.webView = webView
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.backgroundColor = backgroundColor
        webView.isOpaque = false
        webView.scrollView.backgroundColor = backgroundColor
        webView.scrollView.contentInsetAdjustmentBehavior = .automatic
        webView.allowsBackForwardNavigationGestures = true
        if #available(iOS 16.4, *) {
            webView.isInspectable = _isDebugAssertConfiguration()
        }

        view.addSubview(webView)
        webView.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            webView.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor),
            webView.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            webView.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor)
        ])

        guard let startURL = URL(string: originText + "/suite") else {
            showFatal("NESS SUITE's start address is invalid.")
            return
        }
        webView.load(URLRequest(url: startURL, cachePolicy: .useProtocolCachePolicy, timeoutInterval: 30))
        DispatchQueue.main.async { [weak self] in
            self?.consumePendingNativeAction()
            self?.consumePendingNativeServiceRoute()
        }
    }

    private func sameTrustedOrigin(_ url: URL?) -> Bool {
        guard let url, let candidate = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return false }
        return candidate.scheme == "https" &&
            candidate.host?.caseInsensitiveCompare(trustedOrigin.host ?? "") == .orderedSame &&
            (candidate.port ?? 443) == (trustedOrigin.port ?? 443) &&
            candidate.user == nil && candidate.password == nil
    }

    private func sameTrustedOrigin(_ origin: WKSecurityOrigin) -> Bool {
        origin.protocol == "https" &&
            origin.host.caseInsensitiveCompare(trustedOrigin.host ?? "") == .orderedSame &&
            origin.port == (trustedOrigin.port ?? 443)
    }

    private func isTrustedVoiceURL(_ url: URL?) -> Bool {
        guard sameTrustedOrigin(url), let path = url?.path else { return false }
        return path == "/voip" || path == "/voip/"
    }

    /// Suite preferences are available on first-party product pages only.
    /// These paths mirror Android's narrow allowlist; arbitrary same-origin
    /// pages and subframes do not gain native bridge access.
    private func isTrustedSuiteProductURL(_ url: URL?) -> Bool {
        guard sameTrustedOrigin(url), let path = url?.path else { return false }
        let exact = ["/", "/suite", "/burn", "/invoice", "/ssh-access", "/storage",
                     "/wormhole", "/wormhole/dpo", "/wormhole/offline", "/console", "/voip"]
        if exact.contains(path) { return true }
        let patterns = [
            "^/burn/d/[A-Za-z0-9_-]{12,256}$",
            "^/invoice/i/[A-Za-z0-9_-]{12,256}$",
            "^/storage/o/[A-Za-z0-9_-]{12,256}$"
        ]
        return patterns.contains { path.range(of: $0, options: .regularExpression) != nil }
    }

    private func isTrustedNativeBridgeURL(_ url: URL?) -> Bool {
        isTrustedVoiceURL(url) || isTrustedSuiteProductURL(url)
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == bridgeName,
              message.webView === webView,
              message.frameInfo.isMainFrame,
              sameTrustedOrigin(message.frameInfo.securityOrigin),
              isTrustedNativeBridgeURL(message.frameInfo.request.url),
              isTrustedNativeBridgeURL(webView.url),
              let raw = message.body as? String,
              !raw.isEmpty,
              raw.count <= maxMessageCharacters else {
            return
        }

        let response = dispatchNativeRequest(raw, pageURL: webView.url)
        send(response: response)
    }

    private func dispatchNativeRequest(_ raw: String, pageURL: URL?) -> [String: Any] {
        guard consumeRequestBudget() else {
            return failureEnvelope(nil, "native_request_rate_limited")
        }

        guard let data = raw.data(using: .utf8),
              let request = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              Set(request.keys) == Set(["protocolVersion", "requestId", "method", "payload"]),
              let protocolVersion = request["protocolVersion"] as? Int, protocolVersion == 1,
              let parsedRequestId = request["requestId"] as? String,
              parsedRequestId.range(of: requestIdPattern, options: .regularExpression) != nil,
              let method = request["method"] as? String,
              let payload = request["payload"] as? [String: Any] else {
            return failureEnvelope(nil, "invalid_native_request_envelope")
        }
        let requestId = parsedRequestId
        let suitePreferenceMethod = method == "getNativeSuiteNotificationPreferences" ||
            method == "setNativeSuiteNotificationPreferences"
        guard suitePreferenceMethod ? isTrustedSuiteProductURL(pageURL) : isTrustedVoiceURL(pageURL) else {
            return failureEnvelope(requestId, "native_method_not_allowed_for_page")
        }
        guard recentRequestIds.insert(requestId).inserted else {
            return failureEnvelope(requestId, "native_request_replayed")
        }
        recentRequestOrder.append(requestId)
        if recentRequestOrder.count > 256 {
            let oldest = recentRequestOrder.removeFirst()
            recentRequestIds.remove(oldest)
        }

        let result: [String: Any]
        switch method {
        case "getNativeSuiteNotificationPreferences":
            guard payload.isEmpty else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = NativeSuiteNotificationRegistrar.preferenceStatus()
        case "setNativeSuiteNotificationPreferences":
            guard Set(payload.keys) == Set(["services"]),
                  let services = payload["services"] as? [Any] else {
                return failureEnvelope(requestId, "invalid_native_payload")
            }
            result = NativeSuiteNotificationRegistrar.savePreferences(services, application: UIApplication.shared)
        case "getRuntimeInfo":
            guard payload.isEmpty else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = runtimeInfo()
        case "getDeviceIdentity":
            guard payload.isEmpty else { return failureEnvelope(requestId, "invalid_native_payload") }
            do {
                guard let identity = try NativeDeviceIdentity.existingIdentity() else {
                    result = operationFailure("native_device_identity_not_initialized")
                    break
                }
                result = nativeIdentityPayload(identity)
            } catch {
                result = operationFailure("native_device_identity_unavailable")
            }
        case "createDeviceIdentity":
            guard payload.isEmpty else { return failureEnvelope(requestId, "invalid_native_payload") }
            do {
                result = nativeIdentityPayload(try NativeDeviceIdentity.identity())
            } catch {
                result = operationFailure("native_device_identity_unavailable")
            }
        case "signPairingChallenge":
            let expected: Set<String> = ["walletId", "deviceId", "challengeId", "challenge", "expiresAt"]
            guard Set(payload.keys) == expected else { return failureEnvelope(requestId, "invalid_native_payload") }
            do {
                result = try NativeDeviceIdentity.signPairingChallenge(payload)
            } catch {
                result = operationFailure("native_device_proof_failed")
            }
        case "markDevicePaired":
            guard Set(payload.keys) == Set(["walletId", "deviceId"]) else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = markDevicePaired(payload)
        case "clearDevicePairing":
            guard Set(payload.keys) == Set(["deviceId"]) else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = clearDevicePairing(payload)
        case "registerCallAlertTransport":
            guard payload.isEmpty else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = registerCallAlertTransport()
        case "requestCallAlertPermissions":
            guard payload.isEmpty else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = requestCallAlertPermissions()
        case "getCallAlertDiagnostics":
            guard payload.isEmpty else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = getCallAlertDiagnostics()
        case "completeCallKitAction":
            guard Set(payload.keys) == Set(["callId", "action", "success"]),
                  let callID = payload["callId"] as? String,
                  callID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
                  let action = payload["action"] as? String, ["answer", "decline", "end"].contains(action),
                  let success = payload["success"] as? Bool else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = NESSCallCoordinator.shared.completeWebAction(callID: callID, operation: action, success: success)
        case "startIncomingCallAlert":
            guard isValidStartAlertPayload(payload) else { return failureEnvelope(requestId, "invalid_native_payload") }
            // Only PushKit-originated, server-authored events may create an
            // incoming call. A page request is never an authority to ring.
            result = operationFailure("push_invitation_required")
        case "stopIncomingCallAlert":
            guard isValidStopAlertPayload(payload),
                  let callID = payload["callId"] as? String,
                  let reason = payload["reason"] as? String else { return failureEnvelope(requestId, "invalid_native_payload") }
            NESSCallCoordinator.shared.stopCall(callID: callID, reason: reason)
            result = ["stopped": true]
        case "prepareCallMediaSession":
            guard Set(payload.keys) == Set(["callId"]), let callID = payload["callId"] as? String else {
                return failureEnvelope(requestId, "invalid_native_payload")
            }
            result = NESSNativeMediaSession.shared.prepare(
                callID: callID, managedByCallKit: NESSCallCoordinator.shared.callKitOwnsAudioSession(callID: callID)
            )
        case "startCallMediaSession":
            guard Set(payload.keys) == Set(["callId"]), let callID = payload["callId"] as? String else {
                return failureEnvelope(requestId, "invalid_native_payload")
            }
            result = NESSNativeMediaSession.shared.start(callID: callID)
        case "renewCallMediaSession":
            guard Set(payload.keys) == Set(["callId"]), let callID = payload["callId"] as? String else {
                return failureEnvelope(requestId, "invalid_native_payload")
            }
            result = NESSNativeMediaSession.shared.renew(callID: callID)
        case "stopCallMediaSession":
            guard Set(payload.keys) == Set(["callId", "reason"]),
                  let callID = payload["callId"] as? String,
                  let reason = payload["reason"] as? String,
                  ["ended", "failed", "cancelled", "media_setup_failed", "user_ended", "lease_lost", "unknown"].contains(reason) else {
                return failureEnvelope(requestId, "invalid_native_payload")
            }
            result = NESSNativeMediaSession.shared.stop(callID: callID, reason: reason)
        case "getCallMediaDiagnostics":
            guard payload.isEmpty else { return failureEnvelope(requestId, "invalid_native_payload") }
            result = NESSNativeMediaSession.shared.diagnostics()
        default:
            return failureEnvelope(requestId, "native_method_not_allowed")
        }

        return [
            "protocolVersion": 1,
            "requestId": requestId,
            "success": true,
            "result": result
        ]
    }


    private func isValidStartAlertPayload(_ payload: [String: Any]) -> Bool {
        guard Set(payload.keys) == Set(["callId", "eventId", "expiresAt", "opaqueAlertToken"]),
              let callId = payload["callId"] as? String,
              callId.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              let eventId = payload["eventId"] as? String,
              eventId.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil,
              let token = payload["opaqueAlertToken"] as? String,
              token.range(of: "^[A-Za-z0-9._~-]{16,2048}$", options: .regularExpression) != nil,
              let expiry = payload["expiresAt"] as? NSNumber else { return false }
        let expiryMilliseconds = expiry.doubleValue
        let nowMilliseconds = Date().timeIntervalSince1970 * 1000
        return expiryMilliseconds.isFinite && expiryMilliseconds.rounded(.towardZero) == expiryMilliseconds &&
            expiryMilliseconds > nowMilliseconds && expiryMilliseconds <= nowMilliseconds + 90_000
    }

    private func isValidStopAlertPayload(_ payload: [String: Any]) -> Bool {
        let allowedKeys: Set<String> = ["callId", "eventId", "reason"]
        guard Set(payload.keys).isSubset(of: allowedKeys),
              Set(payload.keys).contains("callId"), Set(payload.keys).contains("reason"),
              let callId = payload["callId"] as? String,
              callId.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              let reason = payload["reason"] as? String,
              ["answered", "rejected", "cancelled", "expired", "ended", "revoked", "user_dismissed", "superseded", "unknown"].contains(reason) else {
            return false
        }
        if let eventId = payload["eventId"], !(eventId is NSNull) {
            guard let value = eventId as? String,
                  value.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil else { return false }
        }
        return true
    }

    private func nativeIdentityPayload(_ identity: NativeDeviceIdentity.Identity) -> [String: Any] {
        [
            "success": true,
            "device_id": identity.deviceID,
            "platform": identity.platform,
            "app_id": identity.appID,
            "app_version": identity.appVersion,
            "public_jwk": identity.publicJWK,
            "key_fingerprint": identity.keyFingerprint,
            "key_storage_claim": identity.keyStorageClaim,
            "hardware_attestation": identity.hardwareAttestation
        ]
    }

    private func runtimeInfo() -> [String: Any] {
        let appId = Bundle.main.bundleIdentifier ?? "network.privateness.nesssuite.unconfigured"
        let appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.2.0"
        return [
            "productId": "ness-suite",
            "protocolVersion": 1,
            "nativeShell": true,
            "platform": "ios",
            "appId": appId,
            "appVersion": appVersion,
            "capabilities": [
                "incomingCallAlerts": true,
                "nativePushRegistration": true,
                "callAlertDiagnostics": true,
                "nativeDeviceIdentity": true,
                "nativeCallMediaLifecycle": true,
                "nativeWebRTCMedia": false
            ]
        ]
    }

    private func markDevicePaired(_ payload: [String: Any]) -> [String: Any] {
        guard let walletID = payload["walletId"] as? String,
              walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let deviceID = payload["deviceId"] as? String,
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil else {
            return operationFailure("invalid_pairing_identity")
        }
        do {
            guard let identity = try NativeDeviceIdentity.existingIdentity(), identity.deviceID == deviceID else {
                return operationFailure("device_identity_mismatch")
            }
        } catch { return operationFailure("native_device_identity_unavailable") }
        UserDefaults.standard.set(walletID, forKey: "ness_native_paired_wallet_id")
        UserDefaults.standard.set(deviceID, forKey: "ness_native_paired_device_id")
        NativePushRegistrar.registerStoredVoIPToken()
        NativeSuiteNotificationRegistrar.pairedDeviceDidChange()
        return ["success": true, "paired": true, "registrationState": UserDefaults.standard.string(forKey: "ness_native_push_registration_state") ?? "pending"]
    }

    private func clearDevicePairing(_ payload: [String: Any]) -> [String: Any] {
        guard let deviceID = payload["deviceId"] as? String,
              UserDefaults.standard.string(forKey: "ness_native_paired_device_id") == deviceID else {
            return operationFailure("paired_device_mismatch")
        }
        // Persist Suite revocation while the identity key and paired device ID
        // are still available to sign the server-side revoke operation.
        NativeSuiteNotificationRegistrar.prepareRevocation()
        UserDefaults.standard.removeObject(forKey: "ness_native_paired_wallet_id")
        UserDefaults.standard.removeObject(forKey: "ness_native_paired_device_id")
        UserDefaults.standard.set("unregistered", forKey: "ness_native_push_registration_state")
        return ["success": true, "paired": false]
    }

    private func requestCallAlertPermissions() -> [String: Any] {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { granted, error in
            UserDefaults.standard.set(granted ? "granted" : "denied", forKey: "ness_native_notification_permission")
            if granted { NativePushRegistrar.registerStoredVoIPToken() }
        }
        return ["success": true, "permissionState": "requesting", "systemCallUI": "CallKit"]
    }

    private func registerCallAlertTransport() -> [String: Any] {
        guard UserDefaults.standard.string(forKey: "ness_native_paired_device_id") != nil,
              UserDefaults.standard.string(forKey: "ness_native_paired_wallet_id") != nil else {
            return operationFailure("native_device_not_paired")
        }
        NativePushRegistrar.registerStoredVoIPToken()
        return ["success": true, "registrationState": UserDefaults.standard.string(forKey: "ness_native_push_registration_state") ?? "pending"]
    }

    private func getCallAlertDiagnostics() -> [String: Any] {
        [
            "success": true,
            "platform": "ios",
            "pushRegistrationState": UserDefaults.standard.string(forKey: "ness_native_push_registration_state") ?? "unregistered",
            "notificationPermission": UserDefaults.standard.string(forKey: "ness_native_notification_permission") ?? "unknown",
            "voipTokenAvailable": UserDefaults.standard.string(forKey: "ness_native_voip_token_hash") != nil,
            "paired": UserDefaults.standard.string(forKey: "ness_native_paired_device_id") != nil,
            "activeCallCount": NESSCallCoordinator.shared.activeCallCount
        ]
    }

    func handleNativeCallAction(_ action: String, callID: String, eventID: String, expiresAt: Int64) {
        guard ["answer", "decline", "end"].contains(action),
              callID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              eventID.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil,
              expiresAt > Int64(Date().timeIntervalSince1970) else { return }
        guard let originText = Bundle.main.object(forInfoDictionaryKey: "NESS_SERVER_ORIGIN") as? String,
              var components = URLComponents(string: originText) else { return }
        components.path = "/voip"
        components.queryItems = [
            URLQueryItem(name: "native_action", value: action),
            URLQueryItem(name: "native_call_id", value: callID),
            URLQueryItem(name: "native_event_id", value: eventID),
            URLQueryItem(name: "native_expires_at", value: String(expiresAt))
        ]
        guard let url = components.url else { return }
        guard webView != nil else {
            pendingNativeAction = (action, callID, eventID, expiresAt)
            return
        }
        pendingNativeAction = nil
        webView.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30))
    }

    private func consumePendingNativeAction() {
        guard let pending = pendingNativeAction else { return }
        handleNativeCallAction(pending.0, callID: pending.1, eventID: pending.2, expiresAt: pending.3)
    }

    /// Opens only a fixed first-party product landing route from a validated
    /// ordinary APNs notification. No payload-supplied URL or query is accepted.
    func openNativeServiceNotification(route: String) {
        let allowed = ["/", "/burn", "/invoice", "/ssh-access", "/storage", "/wormhole"]
        guard allowed.contains(route), var components = trustedOrigin else { return }
        components.path = route
        components.query = nil
        components.fragment = nil
        guard let url = components.url, sameTrustedOrigin(url) else { return }
        guard webView != nil else {
            pendingNativeServiceRoute = route
            return
        }
        pendingNativeServiceRoute = nil
        webView.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30))
    }

    private func consumePendingNativeServiceRoute() {
        guard let route = pendingNativeServiceRoute else { return }
        openNativeServiceNotification(route: route)
    }

    private func operationFailure(_ reason: String) -> [String: Any] {
        ["success": false, "reason": reason]
    }

    private func failureEnvelope(_ requestId: String?, _ reason: String) -> [String: Any] {
        var result: [String: Any] = [
            "protocolVersion": 1,
            "success": false,
            "reason": reason
        ]
        if let requestId, requestId.range(of: requestIdPattern, options: .regularExpression) != nil {
            result["requestId"] = requestId
        }
        return result
    }

    private func consumeRequestBudget() -> Bool {
        let now = ProcessInfo.processInfo.systemUptime
        requestTimes.removeAll { now - $0 > 60 }
        guard requestTimes.count < maxRequestsPerMinute else { return false }
        requestTimes.append(now)
        return true
    }

    private func send(response: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: response, options: [.sortedKeys]) else { return }
        let encoded = data.base64EncodedString()
        // Base64 keeps all page-controlled values outside the generated JavaScript source.
        let script = "window.__NESS_NATIVE_RESPONSE_B64 && window.__NESS_NATIVE_RESPONSE_B64('\\(encoded)');"
        webView.evaluateJavaScript(script, completionHandler: nil)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if sameTrustedOrigin(url) {
            decisionHandler(.allow)
            return
        }
        if navigationAction.navigationType == .linkActivated,
           url.scheme == "https" || url.scheme == "mailto" || url.scheme == "tel" {
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
        }
        // Redirects, subframes and unknown schemes never inherit the app's trust boundary.
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if navigationAction.navigationType == .linkActivated,
           let url = navigationAction.request.url,
           sameTrustedOrigin(url) {
            webView.load(URLRequest(url: url))
        } else if navigationAction.navigationType == .linkActivated,
                  let url = navigationAction.request.url,
                  url.scheme == "https" {
            UIApplication.shared.open(url, options: [:], completionHandler: nil)
        }
        return nil
    }

    @available(iOS 15.0, *)
    func webView(_ webView: WKWebView,
                 requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        guard frame.isMainFrame,
              isTrustedVoiceURL(frame.request.url),
              isTrustedVoiceURL(webView.url),
              origin.protocol == "https",
              origin.host.caseInsensitiveCompare(trustedOrigin.host ?? "") == .orderedSame,
              origin.port == (trustedOrigin.port ?? 443),
              type == .microphone else {
            decisionHandler(.deny)
            return
        }
        // Let the OS own the microphone permission prompt; never silently grant or bypass it.
        decisionHandler(.prompt)
    }

    private func showFatal(_ message: String) {
        let label = errorLabel ?? UILabel()
        errorLabel = label
        label.translatesAutoresizingMaskIntoConstraints = false
        label.backgroundColor = backgroundColor
        label.textColor = .white
        label.textAlignment = .center
        label.numberOfLines = 0
        label.font = UIFont.systemFont(ofSize: 16, weight: .medium)
        label.text = "NESS SUITE\n\n\(message)"
        if label.superview == nil {
            view.addSubview(label)
            NSLayoutConstraint.activate([
                label.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor, constant: 24),
                label.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor, constant: -24),
                label.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 24),
                label.bottomAnchor.constraint(lessThanOrEqualTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -88)
            ])
        }

        let button = retryButton ?? UIButton(type: .system)
        retryButton = button
        button.translatesAutoresizingMaskIntoConstraints = false
        button.setTitle("Retry", for: .normal)
        button.setTitleColor(.white, for: .normal)
        button.titleLabel?.font = UIFont.systemFont(ofSize: 16, weight: .semibold)
        button.backgroundColor = UIColor(red: 36.0 / 255.0, green: 134.0 / 255.0, blue: 200.0 / 255.0, alpha: 1)
        button.layer.cornerRadius = 12
        button.addTarget(self, action: #selector(reloadTrustedEntry), for: .touchUpInside)
        if button.superview == nil {
            view.addSubview(button)
            NSLayoutConstraint.activate([
                button.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor, constant: 32),
                button.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor, constant: -32),
                button.topAnchor.constraint(equalTo: label.bottomAnchor, constant: 18),
                button.heightAnchor.constraint(equalToConstant: 48),
                button.bottomAnchor.constraint(lessThanOrEqualTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -24)
            ])
        }
        label.isHidden = false
        button.isHidden = false
    }

    @objc private func reloadTrustedEntry() {
        guard let webView else { return }
        errorLabel?.isHidden = true
        retryButton?.isHidden = true
        guard let origin = URL(string: (Bundle.main.object(forInfoDictionaryKey: "NESS_SERVER_ORIGIN") as? String ?? "") + "/suite") else {
            showFatal("NESS SUITE's trusted server address is invalid.")
            return
        }
        webView.load(URLRequest(url: origin, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30))
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let nsError = error as NSError
        guard nsError.code != NSURLErrorCancelled else { return }
        showFatal("NESS SUITE could not load its trusted server. Check your connection and TLS configuration, then retry.")
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        let nsError = error as NSError
        guard nsError.code != NSURLErrorCancelled else { return }
        showFatal("NESS SUITE navigation failed. Check your connection, then retry.")
    }
}
