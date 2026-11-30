import Foundation
import CryptoKit
import Security

/// PushKit token enrolment. Token bytes are kept only in device-only Keychain;
/// only their SHA-256 digest is stored in diagnostics/preferences.
final class NativePushRegistrar {
    private static let service = "\(Bundle.main.bundleIdentifier ?? "network.privateness.nesssuite").native-push"
    private static let account = "apns-voip-token-v1"

    static func storeVoIPToken(_ token: Data) throws {
        guard token.count >= 16, token.count <= 128 else { throw NSError(domain: "NESSNativePush", code: 1) }
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
            kSecValueData as String: token
        ]
        let status = SecItemAdd(query as CFDictionary, nil)
        if status == errSecDuplicateItem {
            let updateQuery: [String: Any] = [
                kSecClass as String: kSecClassGenericPassword,
                kSecAttrService as String: service,
                kSecAttrAccount as String: account
            ]
            let update = SecItemUpdate(updateQuery as CFDictionary, [kSecValueData as String: token] as CFDictionary)
            guard update == errSecSuccess else { throw NSError(domain: "NESSNativePush", code: Int(update)) }
        } else if status != errSecSuccess {
            throw NSError(domain: "NESSNativePush", code: Int(status))
        }
    }

    static func clearVoIPToken() {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(query as CFDictionary)
        UserDefaults.standard.removeObject(forKey: "ness_native_voip_token_hash")
    }

    static func registerStoredVoIPToken() {
        DispatchQueue.global(qos: .utility).async {
            do {
                let query: [String: Any] = [
                    kSecClass as String: kSecClassGenericPassword,
                    kSecAttrService as String: service,
                    kSecAttrAccount as String: account,
                    kSecReturnData as String: true,
                    kSecMatchLimit as String: kSecMatchLimitOne
                ]
                var result: CFTypeRef?
                let status = SecItemCopyMatching(query as CFDictionary, &result)
                guard status == errSecSuccess, let token = result as? Data else { return }
                try register(token: token)
            } catch {
                UserDefaults.standard.set("error", forKey: "ness_native_push_registration_state")
            }
        }
    }

    /// Fetches authoritative server state for an already-presented CallKit
    /// invitation. Called only by the native coordinator; not exposed to JS.
    static func fetchCallStatus(callID: String, completion: @escaping (String?) -> Void) {
        DispatchQueue.global(qos: .utility).async {
            do {
                guard callID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
                      let deviceID = UserDefaults.standard.string(forKey: "ness_native_paired_device_id"),
                      deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
                      let originText = Bundle.main.object(forInfoDictionaryKey: "NESS_SERVER_ORIGIN") as? String,
                      let origin = URL(string: originText), origin.scheme == "https", origin.host != nil else {
                    completion(nil); return
                }
                let nonceBytes = (0..<24).map { _ in UInt8.random(in: 0...255) }
                let nonce = base64URL(Data(nonceBytes))
                let timestamp = Int64(Date().timeIntervalSince1970)
                let signed = try NativeDeviceIdentity.signCallStatusRequest([
                    "deviceId": deviceID, "callId": callID, "nonce": nonce, "timestamp": timestamp
                ])
                guard let signature = signed["device_signature"] as? String else {
                    completion(nil); return
                }
                let response = try post(origin: origin, path: "/api/voip/native/device/call-status", body: [
                    "device_id": deviceID, "call_id": callID, "nonce": nonce,
                    "device_timestamp": timestamp, "device_signature": signature
                ])
                guard (response["call_id"] as? String) == callID,
                      let state = response["state"] as? String,
                      ["ringing", "accepted", "connected", "rejected", "cancelled", "missed", "ended", "failed"].contains(state) else {
                    completion(nil); return
                }
                completion(state)
            } catch {
                completion(nil)
            }
        }
    }

    private static func register(token: Data) throws {
        let defaults = UserDefaults.standard
        guard let walletID = defaults.string(forKey: "ness_native_paired_wallet_id"),
              walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let deviceID = defaults.string(forKey: "ness_native_paired_device_id"),
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil else { return }
        guard let originText = Bundle.main.object(forInfoDictionaryKey: "NESS_SERVER_ORIGIN") as? String,
              let origin = URL(string: originText), origin.scheme == "https", origin.host != nil else {
            throw NSError(domain: "NESSNativePush", code: 2)
        }
        let tokenHex = token.map { String(format: "%02x", $0) }.joined()
        let tokenHash = SHA256.hash(data: Data(tokenHex.utf8)).map { String(format: "%02x", $0) }.joined()
        let nonceBytes = (0..<24).map { _ in UInt8.random(in: 0...255) }
        let nonce = base64URL(Data(nonceBytes))
        let timestamp = Int64(Date().timeIntervalSince1970)
        let proofRequest: [String: Any] = [
            "deviceId": deviceID, "purpose": "push_token", "provider": "apns_voip",
            "tokenHash": tokenHash, "nonce": nonce, "timestamp": timestamp
        ]
        let signed = try NativeDeviceIdentity.signProofChallengeRequest(proofRequest)
        guard let deviceSignature = signed["device_signature"] as? String else { throw NSError(domain: "NESSNativePush", code: 3) }
        let challengeResponse = try post(origin: origin, path: "/api/voip/native/device/proof-challenge", body: [
            "device_id": deviceID, "purpose": "push_token", "provider": "apns_voip",
            "token_hash": tokenHash, "nonce": nonce, "device_timestamp": timestamp,
            "device_signature": deviceSignature
        ])
        guard let challengeID = challengeResponse["challenge_id"] as? String,
              let challenge = challengeResponse["challenge"] as? String,
              let expiresAt = challengeResponse["expires_at"] as? Int else {
            throw NSError(domain: "NESSNativePush", code: 4)
        }
        let tokenProof = try NativeDeviceIdentity.signPushTokenProof([
            "walletId": walletID, "deviceId": deviceID, "challengeId": challengeID,
            "challenge": challenge, "expiresAt": expiresAt, "provider": "apns_voip", "tokenHash": tokenHash
        ])
        guard let finalSignature = tokenProof["device_signature"] as? String else { throw NSError(domain: "NESSNativePush", code: 5) }
        let registration = try post(origin: origin, path: "/api/voip/native/device/push-token", body: [
            "device_id": deviceID, "challenge_id": challengeID, "challenge": challenge,
            "expires_at": expiresAt, "provider": "apns_voip", "token": tokenHex,
            "device_signature": finalSignature
        ])
        guard (registration["registered"] as? Bool) == true,
              (registration["token_hash"] as? String) == tokenHash else {
            throw NSError(domain: "NESSNativePush", code: 6)
        }
        defaults.set("registered", forKey: "ness_native_push_registration_state")
        defaults.set(tokenHash, forKey: "ness_native_voip_token_hash")
        defaults.set(Date().timeIntervalSince1970, forKey: "ness_native_push_registered_at")
    }

    private static func post(origin: URL, path: String, body: [String: Any]) throws -> [String: Any] {
        guard let url = URL(string: path, relativeTo: origin)?.absoluteURL,
              url.scheme == "https", url.host == origin.host else { throw NSError(domain: "NESSNativePush", code: 7) }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 5)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.httpBody = try JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
        let semaphore = DispatchSemaphore(value: 0)
        let redirectGuard = SameOriginRedirectGuard(origin: origin)
        let session = URLSession(configuration: .ephemeral, delegate: redirectGuard, delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        var outcome: Result<(Data, URLResponse), Error>!
        session.dataTask(with: request) { data, response, error in
            if let error { outcome = .failure(error) }
            else if let data, let response { outcome = .success((data, response)) }
            else { outcome = .failure(NSError(domain: "NESSNativePush", code: 8)) }
            semaphore.signal()
        }.resume()
        guard semaphore.wait(timeout: .now() + 6) == .success else { throw NSError(domain: "NESSNativePush", code: 9) }
        let (data, response) = try outcome.get()
        guard data.count <= 16_384, let http = response as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              let json = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              (json["success"] as? Bool) == true else { throw NSError(domain: "NESSNativePush", code: 10) }
        return json
    }

    private static func base64URL(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
}

private final class SameOriginRedirectGuard: NSObject, URLSessionTaskDelegate {
    private let origin: URL
    init(origin: URL) { self.origin = origin }
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        guard let url = request.url, url.scheme == "https",
              url.host?.caseInsensitiveCompare(origin.host ?? "") == .orderedSame,
              (url.port ?? 443) == (origin.port ?? 443) else {
            completionHandler(nil)
            return
        }
        completionHandler(request)
    }
}
