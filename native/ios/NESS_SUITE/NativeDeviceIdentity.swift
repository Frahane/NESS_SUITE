import Foundation
import CryptoKit
import Security

/// Per-install NESS SUITE signing identity.
/// Secure Enclave is preferred where available; software P-256 keys are stored
/// in the device-only Keychain only on hardware without Secure Enclave support.
/// This is key protection, not App Attest or hardware attestation to the server.
final class NativeDeviceIdentity {
    struct Identity {
        let deviceID: String
        let platform: String
        let appID: String
        let appVersion: String
        let publicJWK: [String: String]
        let keyFingerprint: String
        let keyStorageClaim: String
        let hardwareAttestation: Bool
    }

    private enum KeyMaterial {
        case secureEnclave(SecureEnclave.P256.Signing.PrivateKey)
        case keychain(P256.Signing.PrivateKey)

        var publicKey: P256.Signing.PublicKey {
            switch self {
            case .secureEnclave(let key): return key.publicKey
            case .keychain(let key): return key.publicKey
            }
        }

        var storageClaim: String {
            switch self {
            case .secureEnclave: return "apple_secure_enclave"
            case .keychain: return "apple_keychain"
            }
        }

        func sign(_ message: Data) throws -> Data {
            switch self {
            case .secureEnclave(let key):
                return try key.signature(for: message).rawRepresentation
            case .keychain(let key):
                return try key.signature(for: message).rawRepresentation
            }
        }
    }

    private static let account = "native-device-p256-signing-v1"
    private static let lock = NSLock()

    static func identity() throws -> Identity {
        try identity(for: loadOrCreateKey())
    }

    static func existingIdentity() throws -> Identity? {
        guard let key = try loadExistingKey() else { return nil }
        return try identity(for: key)
    }

    private static func identity(for key: KeyMaterial) throws -> Identity {
        let raw = key.publicKey.rawRepresentation
        guard raw.count == 65, raw.first == 0x04 else {
            throw NSError(domain: "NESSNativeIdentity", code: 1)
        }
        let x = raw[1..<33].base64URLEncodedString()
        let y = raw[33..<65].base64URLEncodedString()
        let jwk: [String: String] = ["crv": "P-256", "kty": "EC", "x": x, "y": y]
        let canonical = "{\"crv\":\"P-256\",\"kty\":\"EC\",\"x\":\"\(x)\",\"y\":\"\(y)\"}"
        let appID = Bundle.main.bundleIdentifier ?? ""
        guard !appID.isEmpty else { throw NSError(domain: "NESSNativeIdentity", code: 2) }
        let appVersion = (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String) ?? "0.2.0"
        let deviceID = try deriveDeviceID(platform: "ios", appID: appID, canonicalJWK: canonical)
        return Identity(
            deviceID: deviceID,
            platform: "ios",
            appID: appID,
            appVersion: appVersion,
            publicJWK: jwk,
            keyFingerprint: try fingerprint(canonical),
            keyStorageClaim: key.storageClaim,
            hardwareAttestation: false
        )
    }

    static func signPairingChallenge(_ payload: [String: Any]) throws -> [String: Any] {
        let expected: Set<String> = ["walletId", "deviceId", "challengeId", "challenge", "expiresAt"]
        guard Set(payload.keys) == expected,
              let walletID = payload["walletId"] as? String,
              walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let suppliedDeviceID = payload["deviceId"] as? String,
              let challengeID = payload["challengeId"] as? String,
              challengeID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              let challenge = payload["challenge"] as? String,
              challenge.range(of: "^[A-Za-z0-9_-]+$", options: .regularExpression) != nil,
              let challengeBytes = Data(base64URL: challenge), challengeBytes.count == 32,
              let expiryNumber = payload["expiresAt"] as? NSNumber else {
            throw NSError(domain: "NESSNativeIdentity", code: 3)
        }
        let expiryValue = expiryNumber.doubleValue
        let expiry = expiryNumber.int64Value
        let now = Int64(Date().timeIntervalSince1970)
        guard expiryValue.isFinite, expiryValue == Double(expiry), expiry >= now, expiry <= now + 120 else {
            throw NSError(domain: "NESSNativeIdentity", code: 4)
        }
        guard let current = try existingIdentity(), current.deviceID == suppliedDeviceID,
              let key = try loadExistingKey() else {
            throw NSError(domain: "NESSNativeIdentity", code: 5)
        }
        let message = "NESS-VOICE-NATIVE-PAIR-v1\n\(walletID)\n\(current.deviceID)\n\(challengeID)\n\(challenge)\n\(expiry)"
        let signature = try key.sign(Data(message.utf8))
        return [
            "success": true,
            "device_id": current.deviceID,
            "device_signature": signature.base64URLEncodedString()
        ]
    }

    /// Signs a read-only call-state request with the paired installation key.
    /// This capability cannot mutate call state, accept calls or authorize NCH.
    static func signCallStatusRequest(_ payload: [String: Any]) throws -> [String: Any] {
        guard Set(payload.keys) == Set(["deviceId", "callId", "nonce", "timestamp"]),
              let deviceID = payload["deviceId"] as? String,
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let callID = payload["callId"] as? String,
              callID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              let nonce = payload["nonce"] as? String,
              let nonceData = Data(base64URL: nonce), nonceData.count == 24,
              let timestampNumber = payload["timestamp"] as? NSNumber else {
            throw NSError(domain: "NESSNativeIdentity", code: 20)
        }
        let timestampValue = timestampNumber.doubleValue
        let timestamp = timestampNumber.int64Value
        let now = Int64(Date().timeIntervalSince1970)
        guard timestampValue.isFinite, timestampValue == Double(timestamp),
              timestamp >= now - 90 && timestamp <= now + 90,
              let current = try existingIdentity(), current.deviceID == deviceID,
              let key = try loadExistingKey() else {
            throw NSError(domain: "NESSNativeIdentity", code: 21)
        }
        let walletID = UserDefaults.standard.string(forKey: "ness_native_paired_wallet_id") ?? ""
        guard walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil else {
            throw NSError(domain: "NESSNativeIdentity", code: 22)
        }
        let message = "NESS-VOICE-NATIVE-CALL-STATUS-v1\n\(walletID)\n\(deviceID)\n\(callID)\n\(nonce)\n\(timestamp)"
        return ["success": true, "device_id": deviceID,
                "device_signature": try key.sign(Data(message.utf8)).base64URLEncodedString()]
    }

    /// Internal native-only signer for server challenge issuance. It is not
    /// exposed through WKScriptMessageHandler and accepts only fixed schemas.
    static func signProofChallengeRequest(_ payload: [String: Any]) throws -> [String: Any] {
        guard let purpose = payload["purpose"] as? String,
              let deviceID = payload["deviceId"] as? String,
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let nonce = payload["nonce"] as? String,
              nonce.range(of: "^[A-Za-z0-9_-]+$", options: .regularExpression) != nil,
              let nonceData = Data(base64URL: nonce), nonceData.count == 24,
              let timestampNumber = payload["timestamp"] as? NSNumber else {
            throw NSError(domain: "NESSNativeIdentity", code: 6)
        }
        let timestampValue = timestampNumber.doubleValue
        let timestamp = timestampNumber.int64Value
        let now = Int64(Date().timeIntervalSince1970)
        guard timestampValue.isFinite, timestampValue == Double(timestamp), timestamp >= now - 120 && timestamp <= now + 120 else {
            throw NSError(domain: "NESSNativeIdentity", code: 7)
        }

        var provider = "", tokenHash = "", receiptType = "", objectID = ""
        if purpose == "push_token" {
            guard Set(payload.keys) == Set(["deviceId", "purpose", "provider", "tokenHash", "nonce", "timestamp"]),
                  let rawProvider = payload["provider"] as? String, rawProvider == "apns_voip",
                  let rawHash = payload["tokenHash"] as? String,
                  rawHash.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil else {
                throw NSError(domain: "NESSNativeIdentity", code: 8)
            }
            provider = rawProvider
            tokenHash = rawHash
        } else if purpose == "receipt" {
            guard Set(payload.keys) == Set(["deviceId", "purpose", "receiptType", "objectId", "nonce", "timestamp"]),
                  let rawType = payload["receiptType"] as? String,
                  ["push_received", "notification_presented", "alert_started", "alert_stopped"].contains(rawType),
                  let rawObject = payload["objectId"] as? String,
                  rawObject.range(of: "^[A-Za-z0-9_-]{12,96}$", options: .regularExpression) != nil else {
                throw NSError(domain: "NESSNativeIdentity", code: 9)
            }
            receiptType = rawType
            objectID = rawObject
        } else {
            throw NSError(domain: "NESSNativeIdentity", code: 10)
        }
        guard let current = try existingIdentity(), current.deviceID == deviceID,
              let key = try loadExistingKey() else {
            throw NSError(domain: "NESSNativeIdentity", code: 11)
        }
        let message = "NESS-VOICE-NATIVE-PROOF-CHALLENGE-REQUEST-v1\n\(deviceID)\n\(purpose)\n" +
            "\(provider.isEmpty ? "-" : provider)\n\(tokenHash.isEmpty ? "-" : tokenHash)\n" +
            "\(receiptType.isEmpty ? "-" : receiptType)\n\(objectID.isEmpty ? "-" : objectID)\n" +
            "\(nonce)\n\(timestamp)"
        return [
            "success": true,
            "device_id": deviceID,
            "device_signature": try key.sign(Data(message.utf8)).base64URLEncodedString()
        ]
    }

    /// Signs only the server's fixed-schema push-token registration challenge.
    /// The raw APNs token is never part of the signature message or diagnostics;
    /// its SHA-256 digest binds the server-issued challenge to this token.
    static func signPushTokenProof(_ payload: [String: Any]) throws -> [String: Any] {
        let expected: Set<String> = ["walletId", "deviceId", "challengeId", "challenge", "expiresAt", "provider", "tokenHash"]
        guard Set(payload.keys) == expected,
              let walletID = payload["walletId"] as? String,
              walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let deviceID = payload["deviceId"] as? String,
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let challengeID = payload["challengeId"] as? String,
              challengeID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              let challenge = payload["challenge"] as? String,
              let challengeData = Data(base64URL: challenge), challengeData.count == 32,
              let expiresNumber = payload["expiresAt"] as? NSNumber,
              let provider = payload["provider"] as? String, provider == "apns_voip",
              let tokenHash = payload["tokenHash"] as? String,
              tokenHash.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil else {
            throw NSError(domain: "NESSNativeIdentity", code: 12)
        }
        let expiryValue = expiresNumber.doubleValue
        let expiry = expiresNumber.int64Value
        let now = Int64(Date().timeIntervalSince1970)
        guard expiryValue.isFinite, expiryValue == Double(expiry), expiry >= now, expiry <= now + 120,
              let current = try existingIdentity(), current.deviceID == deviceID,
              let key = try loadExistingKey() else {
            throw NSError(domain: "NESSNativeIdentity", code: 13)
        }
        let message = "NESS-VOICE-NATIVE-PUSH-TOKEN-v1\n\(walletID)\n\(deviceID)\n" +
            "\(challengeID)\n\(challenge)\n\(expiry)\n\(provider)\n\(tokenHash)"
        return ["success": true, "device_id": deviceID,
                "device_signature": try key.sign(Data(message.utf8)).base64URLEncodedString()]
    }

    /// Domain-separated proof for ordinary APNs Suite service-alert enrolment.
    /// This signer is intentionally independent from PushKit/Voice token proofs.
    static func signSuitePushChallengeRequest(_ payload: [String: Any]) throws -> [String: Any] {
        let expected: Set<String> = ["deviceId", "provider", "tokenHash", "servicesHash", "consentVersion", "nonce", "timestamp"]
        guard Set(payload.keys) == expected,
              let deviceID = payload["deviceId"] as? String,
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let provider = payload["provider"] as? String, provider == "apns",
              let tokenHash = payload["tokenHash"] as? String,
              tokenHash.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil,
              let servicesHash = payload["servicesHash"] as? String,
              servicesHash.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil,
              let consentVersion = payload["consentVersion"] as? String, consentVersion == "suite-alerts-v1",
              let nonce = payload["nonce"] as? String,
              let nonceData = Data(base64URL: nonce), nonceData.count == 24,
              let timestampNumber = payload["timestamp"] as? NSNumber else {
            throw NSError(domain: "NESSNativeIdentity", code: 30)
        }
        let timestampValue = timestampNumber.doubleValue
        let timestamp = timestampNumber.int64Value
        let now = Int64(Date().timeIntervalSince1970)
        guard timestampValue.isFinite, timestampValue == Double(timestamp),
              timestamp >= now - 120 && timestamp <= now + 120,
              let current = try existingIdentity(), current.deviceID == deviceID,
              let key = try loadExistingKey() else {
            throw NSError(domain: "NESSNativeIdentity", code: 31)
        }
        let message = "NESS-SUITE-NATIVE-PUSH-CHALLENGE-v1\n" +
            "\(deviceID)\n\(provider)\n\(tokenHash)\n\(servicesHash)\n" +
            "\(consentVersion)\n\(nonce)\n\(timestamp)"
        return ["success": true, "device_id": deviceID,
                "device_signature": try key.sign(Data(message.utf8)).base64URLEncodedString()]
    }

    /// Signs the exact server-issued ordinary APNs registration challenge.
    static func signSuitePushRegistration(_ payload: [String: Any]) throws -> [String: Any] {
        let expected: Set<String> = ["walletId", "deviceId", "challengeId", "challenge", "expiresAt", "provider", "tokenHash", "servicesHash", "consentVersion"]
        guard Set(payload.keys) == expected,
              let walletID = payload["walletId"] as? String,
              walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let deviceID = payload["deviceId"] as? String,
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let challengeID = payload["challengeId"] as? String,
              challengeID.range(of: "^[A-Za-z0-9_-]{20,80}$", options: .regularExpression) != nil,
              let challenge = payload["challenge"] as? String,
              let challengeData = Data(base64URL: challenge), challengeData.count == 32,
              let expiryNumber = payload["expiresAt"] as? NSNumber,
              let provider = payload["provider"] as? String, provider == "apns",
              let tokenHash = payload["tokenHash"] as? String,
              tokenHash.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil,
              let servicesHash = payload["servicesHash"] as? String,
              servicesHash.range(of: "^[0-9a-f]{64}$", options: .regularExpression) != nil,
              let consentVersion = payload["consentVersion"] as? String, consentVersion == "suite-alerts-v1" else {
            throw NSError(domain: "NESSNativeIdentity", code: 32)
        }
        let expiryValue = expiryNumber.doubleValue
        let expiry = expiryNumber.int64Value
        let now = Int64(Date().timeIntervalSince1970)
        guard expiryValue.isFinite, expiryValue == Double(expiry), expiry >= now, expiry <= now + 120,
              let current = try existingIdentity(), current.deviceID == deviceID,
              let key = try loadExistingKey() else {
            throw NSError(domain: "NESSNativeIdentity", code: 33)
        }
        let message = "NESS-SUITE-NATIVE-PUSH-REGISTER-v1\n" +
            "\(walletID)\n\(deviceID)\n\(challengeID)\n\(challenge)\n\(expiry)\n" +
            "\(provider)\n\(tokenHash)\n\(servicesHash)\n\(consentVersion)"
        return ["success": true, "device_id": deviceID,
                "device_signature": try key.sign(Data(message.utf8)).base64URLEncodedString()]
    }

    /// Signs an idempotent Suite-only revocation even after local pairing metadata is cleared.
    static func signSuitePushRevocation(deviceID: String, nonce: String, timestamp: Int64) throws -> [String: Any] {
        guard deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              let nonceData = Data(base64URL: nonce), nonceData.count == 24 else {
            throw NSError(domain: "NESSNativeIdentity", code: 34)
        }
        let now = Int64(Date().timeIntervalSince1970)
        guard timestamp >= now - 120 && timestamp <= now + 120,
              let current = try existingIdentity(), current.deviceID == deviceID,
              let key = try loadExistingKey() else {
            throw NSError(domain: "NESSNativeIdentity", code: 35)
        }
        let message = "NESS-SUITE-NATIVE-PUSH-REVOKE-v1\n\(deviceID)\n\(nonce)\n\(timestamp)"
        return ["success": true, "device_id": deviceID,
                "device_signature": try key.sign(Data(message.utf8)).base64URLEncodedString()]
    }

    /// Signs a device-app callback only. It cannot attest that iOS displayed an alert.
    static func signSuitePushAcknowledgement(walletID: String, deviceID: String, eventID: String,
                                             provider: String, ackType: String, nonce: String,
                                             timestamp: Int64) throws -> [String: Any] {
        guard walletID.range(of: "^nv_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              deviceID.range(of: "^nd_[A-Za-z0-9_-]{27}$", options: .regularExpression) != nil,
              eventID.range(of: "^[A-Za-z0-9_-]{16,96}$", options: .regularExpression) != nil,
              provider == "apns", ["received", "opened"].contains(ackType),
              let nonceData = Data(base64URL: nonce), nonceData.count == 24 else {
            throw NSError(domain: "NESSNativeIdentity", code: 36)
        }
        let now = Int64(Date().timeIntervalSince1970)
        guard timestamp >= now - 120 && timestamp <= now + 120,
              prefsWalletID == walletID,
              let current = try existingIdentity(), current.deviceID == deviceID,
              let key = try loadExistingKey() else {
            throw NSError(domain: "NESSNativeIdentity", code: 37)
        }
        let message = "NESS-SUITE-NATIVE-PUSH-ACK-v1\n\(walletID)\n\(deviceID)\n" +
            "\(eventID)\n\(provider)\n\(ackType)\n\(nonce)\n\(timestamp)"
        return ["success": true, "device_id": deviceID,
                "device_signature": try key.sign(Data(message.utf8)).base64URLEncodedString()]
    }

    private static var prefsWalletID: String {
        UserDefaults.standard.string(forKey: "ness_native_paired_wallet_id") ?? ""
    }

    private static func loadExistingKey() throws -> KeyMaterial? {
        lock.lock()
        defer { lock.unlock() }
        guard let stored = try readKeychainData() else { return nil }
        if SecureEnclave.isAvailable {
            return .secureEnclave(try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: stored))
        }
        return .keychain(try P256.Signing.PrivateKey(rawRepresentation: stored))
    }

    private static func loadOrCreateKey() throws -> KeyMaterial {
        lock.lock()
        defer { lock.unlock() }

        let stored = try readKeychainData()
        if SecureEnclave.isAvailable {
            if let stored {
                // A malformed or mismatched enclave representation is a hard
                // error. Never silently downgrade an existing hardware key.
                return .secureEnclave(try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: stored))
            }
            let key = try SecureEnclave.P256.Signing.PrivateKey()
            try saveKeychainData(key.dataRepresentation)
            return .secureEnclave(key)
        }

        if let stored {
            return .keychain(try P256.Signing.PrivateKey(rawRepresentation: stored))
        }
        let key = P256.Signing.PrivateKey()
        try saveKeychainData(key.rawRepresentation)
        return .keychain(key)
    }

    private static func readKeychainData() throws -> Data? {
        var query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        query.removeAll(keepingCapacity: false)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = result as? Data else {
            throw NSError(domain: "NESSNativeIdentityKeychain", code: Int(status))
        }
        return data
    }

    private static func saveKeychainData(_ data: Data) throws {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
            kSecValueData as String: data
        ]
        let status = SecItemAdd(query as CFDictionary, nil)
        guard status == errSecSuccess else {
            // A parallel creator may have won the race; accept only if a usable
            // key can now be loaded. All other Keychain failures remain fatal.
            if status == errSecDuplicateItem,
               let existing = try readKeychainData(),
               existing == data {
                return
            }
            // A concurrent creator may have stored a different key. Returning
            // the newly generated key would desynchronize this process from the
            // persistent identity; fail closed instead.
            throw NSError(domain: "NESSNativeIdentityKeychain", code: Int(status))
        }
    }

    private static var keychainService: String {
        "\(Bundle.main.bundleIdentifier ?? "network.privateness.nesssuite").native-device"
    }

    private static func deriveDeviceID(platform: String, appID: String, canonicalJWK: String) throws -> String {
        let material = "NESS-NATIVE-DEVICE-ID-v1\n\(platform)\n\(appID)\n\(canonicalJWK)"
        let digest = Data(SHA256.hash(data: Data(material.utf8)).prefix(20))
        return "nd_" + digest.base64URLEncodedString()
    }

    private static func fingerprint(_ canonicalJWK: String) throws -> String {
        let digest = Data(SHA256.hash(data: Data(canonicalJWK.utf8)))
        let hex = digest.map { String(format: "%02X", $0) }.joined()
        var groups: [String] = []
        var index = hex.startIndex
        while index < hex.endIndex {
            let end = hex.index(index, offsetBy: 4, limitedBy: hex.endIndex) ?? hex.endIndex
            groups.append(String(hex[index..<end]))
            index = end
        }
        return groups.joined(separator: " ")
    }
}

private extension Data {
    init?(base64URL value: String) {
        var normalized = value.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        let remainder = normalized.count % 4
        if remainder != 0 { normalized += String(repeating: "=", count: 4 - remainder) }
        self.init(base64Encoded: normalized)
    }

    func base64URLEncodedString() -> String {
        base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }
}
