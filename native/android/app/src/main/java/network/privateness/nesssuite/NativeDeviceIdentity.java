package network.privateness.nesssuite;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.os.Build;
import android.util.Base64;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyInfo;
import android.security.keystore.KeyProperties;

import org.json.JSONException;
import org.json.JSONObject;

import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.PrivateKey;
import java.security.Signature;
import java.security.interfaces.ECPublicKey;
import java.security.spec.ECGenParameterSpec;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * Per-install NESS SUITE device identity.
 * The EC private key is generated and retained by Android Keystore; only a
 * public JWK and domain-separated signatures may leave this class.
 *
 * The `key_storage_claim` is diagnostic metadata, not remote attestation.
 */
final class NativeDeviceIdentity {
    private static final String KEY_ALIAS = "ness_suite_native_device_p256_v1";
    private static final Pattern DEVICE_ID = Pattern.compile("^nd_[A-Za-z0-9_-]{27}$");
    private static final Pattern WALLET_ID = Pattern.compile("^nv_[A-Za-z0-9_-]{27}$");
    private static final Pattern CHALLENGE_ID = Pattern.compile("^[A-Za-z0-9_-]{20,80}$");
    private static final Pattern BASE64URL = Pattern.compile("^[A-Za-z0-9_-]+$");

    private NativeDeviceIdentity() {}

    static JSONObject getIdentity(Context activity) throws Exception {
        return identityForPair(activity, loadOrCreateKeyPair());
    }

    static JSONObject getExistingIdentity(Context activity) throws Exception {
        KeyPair pair = loadExistingKeyPair();
        if (pair == null) {
            JSONObject result = new JSONObject();
            result.put("success", false);
            result.put("reason", "native_device_identity_not_initialized");
            return result;
        }
        return identityForPair(activity, pair);
    }

    private static JSONObject identityForPair(Context activity, KeyPair pair) throws Exception {
        ECPublicKey publicKey = (ECPublicKey) pair.getPublic();
        String x = base64Url(unsigned32(publicKey.getW().getAffineX()));
        String y = base64Url(unsigned32(publicKey.getW().getAffineY()));
        JSONObject jwk = new JSONObject();
        // The canonical order here intentionally matches voip._json(sort_keys=True).
        jwk.put("crv", "P-256");
        jwk.put("kty", "EC");
        jwk.put("x", x);
        jwk.put("y", y);
        String canonicalJwk = "{\"crv\":\"P-256\",\"kty\":\"EC\",\"x\":\"" + x + "\",\"y\":\"" + y + "\"}";
        String appId = activity.getPackageName();
        String deviceId = deriveDeviceId("android", appId, canonicalJwk);
        String keyStorageClaim = getKeyStorageClaim(pair.getPrivate());

        PackageInfo packageInfo;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            packageInfo = activity.getPackageManager().getPackageInfo(
                appId, PackageManager.PackageInfoFlags.of(0)
            );
        } else {
            //noinspection deprecation
            packageInfo = activity.getPackageManager().getPackageInfo(appId, 0);
        }

        JSONObject result = new JSONObject();
        result.put("success", true);
        result.put("device_id", deviceId);
        result.put("platform", "android");
        result.put("app_id", appId);
        result.put("app_version", packageInfo.versionName == null ? "0.2.1" : packageInfo.versionName);
        result.put("public_jwk", jwk);
        result.put("key_fingerprint", fingerprint(canonicalJwk));
        result.put("key_storage_claim", keyStorageClaim);
        result.put("hardware_attestation", false);
        return result;
    }

    static JSONObject signPairingChallenge(Context activity, JSONObject payload) throws Exception {
        if (payload == null || payload.length() != 5 ||
            !payload.has("walletId") || !payload.has("deviceId") || !payload.has("challengeId") ||
            !payload.has("challenge") || !payload.has("expiresAt")) {
            throw new IllegalArgumentException("invalid_pairing_payload");
        }
        String walletId = payload.getString("walletId");
        String suppliedDeviceId = payload.getString("deviceId");
        String challengeId = payload.getString("challengeId");
        String challenge = payload.getString("challenge");
        Object expiryValue = payload.get("expiresAt");
        if (!(expiryValue instanceof Number)) throw new IllegalArgumentException("invalid_pairing_expiry");
        long expiresAt = ((Number) expiryValue).longValue();
        long now = System.currentTimeMillis() / 1000L;
        if (!WALLET_ID.matcher(walletId).matches() || !CHALLENGE_ID.matcher(challengeId).matches() ||
            !BASE64URL.matcher(challenge).matches() || decodeBase64Url(challenge).length != 32 ||
            expiresAt < now || expiresAt > now + 120 || ((Number) expiryValue).doubleValue() != (double) expiresAt) {
            throw new IllegalArgumentException("invalid_pairing_challenge");
        }

        JSONObject identity = getExistingIdentity(activity);
        if (!identity.optBoolean("success", false)) {
            throw new IllegalStateException("native_device_identity_not_initialized");
        }
        String localDeviceId = identity.getString("device_id");
        if (!localDeviceId.equals(suppliedDeviceId)) throw new SecurityException("native_device_id_mismatch");
        String message = "NESS-VOICE-NATIVE-PAIR-v1\n" + walletId + "\n" + localDeviceId + "\n" +
            challengeId + "\n" + challenge + "\n" + expiresAt;
        String signature = signMessageWithExistingKey(message.getBytes(StandardCharsets.US_ASCII));
        JSONObject result = new JSONObject();
        result.put("success", true);
        result.put("device_id", localDeviceId);
        result.put("device_signature", signature);
        return result;
    }

    /**
     * Internal native-only signer for server challenge issuance. It is not
     * registered in the JavaScript bridge and accepts only two fixed schemas.
     */
    static JSONObject signProofChallengeRequest(Context activity, JSONObject payload) throws Exception {
        if (payload == null) throw new IllegalArgumentException("invalid_native_proof_request");
        String purpose = payload.optString("purpose", "");
        String deviceId = payload.optString("deviceId", "");
        String nonce = payload.optString("nonce", "");
        Object timestampValue = payload.opt("timestamp");
        if (!(timestampValue instanceof Number) || !DEVICE_ID.matcher(deviceId).matches() ||
            !BASE64URL.matcher(nonce).matches() || decodeBase64Url(nonce).length != 24) {
            throw new IllegalArgumentException("invalid_native_proof_request");
        }
        long timestamp = ((Number) timestampValue).longValue();
        long now = System.currentTimeMillis() / 1000L;
        if (((Number) timestampValue).doubleValue() != (double) timestamp || (timestamp < now - 120 || timestamp > now + 120)) {
            throw new IllegalArgumentException("invalid_native_proof_timestamp");
        }

        String provider = "", tokenHash = "", receiptType = "", objectId = "";
        if ("push_token".equals(purpose)) {
            if (payload.length() != 6 || !payload.has("provider") || !payload.has("tokenHash")) {
                throw new IllegalArgumentException("invalid_native_push_proof_request");
            }
            provider = payload.getString("provider");
            tokenHash = payload.getString("tokenHash");
            if (!"fcm".equals(provider) || !tokenHash.matches("^[0-9a-f]{64}$")) {
                throw new IllegalArgumentException("invalid_native_push_proof_request");
            }
        } else if ("receipt".equals(purpose)) {
            if (payload.length() != 6 || !payload.has("receiptType") || !payload.has("objectId")) {
                throw new IllegalArgumentException("invalid_native_receipt_proof_request");
            }
            receiptType = payload.getString("receiptType");
            objectId = payload.getString("objectId");
            if (!("push_received".equals(receiptType) || "notification_presented".equals(receiptType) ||
                  "alert_started".equals(receiptType) || "alert_stopped".equals(receiptType)) ||
                !objectId.matches("^[A-Za-z0-9_-]{12,96}$")) {
                throw new IllegalArgumentException("invalid_native_receipt_proof_request");
            }
        } else {
            throw new IllegalArgumentException("invalid_native_proof_purpose");
        }

        JSONObject identity = getExistingIdentity(activity);
        if (!identity.optBoolean("success", false) || !deviceId.equals(identity.getString("device_id"))) {
            throw new SecurityException("native_device_identity_mismatch");
        }
        String message = "NESS-VOICE-NATIVE-PROOF-CHALLENGE-REQUEST-v1\n" + deviceId + "\n" + purpose + "\n" +
            (provider.isEmpty() ? "-" : provider) + "\n" + (tokenHash.isEmpty() ? "-" : tokenHash) + "\n" +
            (receiptType.isEmpty() ? "-" : receiptType) + "\n" + (objectId.isEmpty() ? "-" : objectId) + "\n" +
            nonce + "\n" + timestamp;
        JSONObject result = new JSONObject();
        result.put("success", true);
        result.put("device_id", deviceId);
        result.put("device_signature", signMessageWithExistingKey(message.getBytes(StandardCharsets.US_ASCII)));
        return result;
    }

    /** Domain-separated signature for one server-issued native push-token challenge. */
    static JSONObject signPushTokenProof(Context context, JSONObject payload) throws Exception {
        if (payload == null || payload.length() != 7 ||
            !payload.has("walletId") || !payload.has("deviceId") || !payload.has("challengeId") ||
            !payload.has("challenge") || !payload.has("expiresAt") || !payload.has("provider") || !payload.has("tokenHash")) {
            throw new IllegalArgumentException("invalid_native_push_token_proof");
        }
        String walletId = payload.getString("walletId");
        String deviceId = payload.getString("deviceId");
        String challengeId = payload.getString("challengeId");
        String challenge = payload.getString("challenge");
        String provider = payload.getString("provider");
        String tokenHash = payload.getString("tokenHash");
        Object expiryValue = payload.get("expiresAt");
        if (!(expiryValue instanceof Number)) throw new IllegalArgumentException("invalid_native_push_token_expiry");
        long expiresAt = ((Number) expiryValue).longValue();
        long now = System.currentTimeMillis() / 1000L;
        if (!WALLET_ID.matcher(walletId).matches() || !DEVICE_ID.matcher(deviceId).matches() ||
            !CHALLENGE_ID.matcher(challengeId).matches() || !BASE64URL.matcher(challenge).matches() ||
            decodeBase64Url(challenge).length != 32 || !"fcm".equals(provider) ||
            !tokenHash.matches("^[0-9a-f]{64}$") || expiresAt < now || expiresAt > now + 120 ||
            ((Number) expiryValue).doubleValue() != (double) expiresAt) {
            throw new IllegalArgumentException("invalid_native_push_token_proof");
        }
        JSONObject current = getExistingIdentity(context);
        if (!current.optBoolean("success", false) || !deviceId.equals(current.optString("device_id"))) {
            throw new SecurityException("native_device_identity_mismatch");
        }
        String message = "NESS-VOICE-NATIVE-PUSH-TOKEN-v1\n" + walletId + "\n" + deviceId + "\n" +
            challengeId + "\n" + challenge + "\n" + expiresAt + "\n" + provider + "\n" + tokenHash;
        JSONObject result = new JSONObject();
        result.put("success", true);
        result.put("device_id", deviceId);
        result.put("device_signature", signMessageWithExistingKey(message.getBytes(StandardCharsets.US_ASCII)));
        return result;
    }

    private static KeyPair loadExistingKeyPair() throws Exception {
        KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
        keyStore.load(null);
        PrivateKey privateKey = (PrivateKey) keyStore.getKey(KEY_ALIAS, null);
        java.security.cert.Certificate certificate = keyStore.getCertificate(KEY_ALIAS);
        if (privateKey != null && certificate != null) {
            return new KeyPair(certificate.getPublicKey(), privateKey);
        }
        // Do not silently replace a partial/corrupt alias. That could orphan a
        // server pairing while the UI incorrectly reports this as the same device.
        if (privateKey != null || certificate != null) {
            throw new IllegalStateException("native_keystore_entry_inconsistent");
        }
        return null;
    }

    /** Domain-separated proof for opt-in NESS SUITE product-alert registration. */
    static JSONObject signSuitePushChallengeRequest(Context context, JSONObject payload) throws Exception {
        if (payload == null || payload.length() != 7) throw new IllegalArgumentException("invalid_suite_push_challenge");
        String deviceId = payload.getString("deviceId");
        String provider = payload.getString("provider");
        String tokenHash = payload.getString("tokenHash");
        String servicesHash = payload.getString("servicesHash");
        String consentVersion = payload.getString("consentVersion");
        String nonce = payload.getString("nonce");
        Object timestampValue = payload.get("timestamp");
        long timestamp = timestampValue instanceof Number ? ((Number) timestampValue).longValue() : 0L;
        long now = System.currentTimeMillis() / 1000L;
        if (!DEVICE_ID.matcher(deviceId).matches() || !"fcm".equals(provider) ||
            !tokenHash.matches("^[0-9a-f]{64}$") || !servicesHash.matches("^[0-9a-f]{64}$") ||
            !"suite-alerts-v1".equals(consentVersion) || !BASE64URL.matcher(nonce).matches() ||
            decodeBase64Url(nonce).length != 24 || !(timestampValue instanceof Number) ||
            ((Number) timestampValue).doubleValue() != (double) timestamp || Math.abs(now - timestamp) > 120) {
            throw new IllegalArgumentException("invalid_suite_push_challenge");
        }
        JSONObject current = getExistingIdentity(context);
        if (!current.optBoolean("success", false) || !deviceId.equals(current.optString("device_id"))) {
            throw new SecurityException("native_device_identity_mismatch");
        }
        String message = "NESS-SUITE-NATIVE-PUSH-CHALLENGE-v1\n" + deviceId + "\n" + provider + "\n" +
            tokenHash + "\n" + servicesHash + "\n" + consentVersion + "\n" + nonce + "\n" + timestamp;
        return new JSONObject().put("success", true).put("device_signature",
            signMessageWithExistingKey(message.getBytes(StandardCharsets.US_ASCII)));
    }

    /** Domain-separated proof binds token, service preferences and explicit consent. */
    static JSONObject signSuitePushRegistration(Context context, JSONObject payload) throws Exception {
        if (payload == null || payload.length() != 9) throw new IllegalArgumentException("invalid_suite_push_registration");
        String walletId = payload.getString("walletId");
        String deviceId = payload.getString("deviceId");
        String challengeId = payload.getString("challengeId");
        String challenge = payload.getString("challenge");
        long expiresAt = payload.getLong("expiresAt");
        String provider = payload.getString("provider");
        String tokenHash = payload.getString("tokenHash");
        String servicesHash = payload.getString("servicesHash");
        String consentVersion = payload.getString("consentVersion");
        long now = System.currentTimeMillis() / 1000L;
        if (!WALLET_ID.matcher(walletId).matches() || !DEVICE_ID.matcher(deviceId).matches() ||
            !CHALLENGE_ID.matcher(challengeId).matches() || !BASE64URL.matcher(challenge).matches() ||
            decodeBase64Url(challenge).length != 32 || !"fcm".equals(provider) ||
            !tokenHash.matches("^[0-9a-f]{64}$") || !servicesHash.matches("^[0-9a-f]{64}$") ||
            !"suite-alerts-v1".equals(consentVersion) || expiresAt < now || expiresAt > now + 120) {
            throw new IllegalArgumentException("invalid_suite_push_registration");
        }
        JSONObject current = getExistingIdentity(context);
        if (!current.optBoolean("success", false) || !deviceId.equals(current.optString("device_id"))) {
            throw new SecurityException("native_device_identity_mismatch");
        }
        String message = "NESS-SUITE-NATIVE-PUSH-REGISTER-v1\n" + walletId + "\n" + deviceId + "\n" +
            challengeId + "\n" + challenge + "\n" + expiresAt + "\n" + provider + "\n" +
            tokenHash + "\n" + servicesHash + "\n" + consentVersion;
        return new JSONObject().put("success", true).put("device_signature",
            signMessageWithExistingKey(message.getBytes(StandardCharsets.US_ASCII)));
    }

    /** Paired-device proof for disabling only the Suite service-alert channel. */
    static JSONObject signSuitePushRevocation(Context context, String deviceId, String nonce, long timestamp) throws Exception {
        long now = System.currentTimeMillis() / 1000L;
        if (!DEVICE_ID.matcher(deviceId).matches() || !BASE64URL.matcher(nonce).matches() ||
            decodeBase64Url(nonce).length != 24 || Math.abs(now - timestamp) > 120) {
            throw new IllegalArgumentException("invalid_suite_push_revocation");
        }
        JSONObject current = getExistingIdentity(context);
        if (!current.optBoolean("success", false) || !deviceId.equals(current.optString("device_id"))) {
            throw new SecurityException("native_device_identity_mismatch");
        }
        String message = "NESS-SUITE-NATIVE-PUSH-REVOKE-v1\n" + deviceId + "\n" + nonce + "\n" + timestamp;
        return new JSONObject().put("success", true).put("device_signature",
            signMessageWithExistingKey(message.getBytes(StandardCharsets.US_ASCII)));
    }

    /** Signs an app-level Suite push callback; it does not attest OS presentation. */
    static JSONObject signSuitePushAcknowledgement(Context context, String walletId, String deviceId,
            String eventId, String provider, String ackType, String nonce, long timestamp) throws Exception {
        long now = System.currentTimeMillis() / 1000L;
        if (!WALLET_ID.matcher(walletId == null ? "" : walletId).matches() ||
            !DEVICE_ID.matcher(deviceId == null ? "" : deviceId).matches() ||
            eventId == null || !eventId.matches("^[A-Za-z0-9_-]{16,96}$") ||
            !"fcm".equals(provider) ||
            !("received".equals(ackType) || "opened".equals(ackType)) ||
            !BASE64URL.matcher(nonce == null ? "" : nonce).matches() ||
            decodeBase64Url(nonce).length != 24 || Math.abs(now - timestamp) > 120) {
            throw new IllegalArgumentException("invalid_suite_push_acknowledgement");
        }
        SharedPreferences pair = context.getSharedPreferences("ness_native_pairing_v1", Context.MODE_PRIVATE);
        if (!walletId.equals(pair.getString("wallet_id", "")) ||
            !deviceId.equals(pair.getString("device_id", ""))) {
            throw new SecurityException("native_device_pairing_mismatch");
        }
        JSONObject current = getExistingIdentity(context);
        if (!current.optBoolean("success", false) || !deviceId.equals(current.optString("device_id"))) {
            throw new SecurityException("native_device_identity_mismatch");
        }
        String message = "NESS-SUITE-NATIVE-PUSH-ACK-v1\n" + walletId + "\n" + deviceId + "\n" +
            eventId + "\n" + provider + "\n" + ackType + "\n" + nonce + "\n" + timestamp;
        return new JSONObject().put("success", true).put("device_id", deviceId).put("device_signature",
            signMessageWithExistingKey(message.getBytes(StandardCharsets.US_ASCII)));
    }

    private static KeyPair loadOrCreateKeyPair() throws Exception {
        KeyPair existing = loadExistingKeyPair();
        if (existing != null) return existing;
        KeyPairGenerator generator = KeyPairGenerator.getInstance("EC", "AndroidKeyStore");
        KeyGenParameterSpec spec = new KeyGenParameterSpec.Builder(
            KEY_ALIAS, KeyProperties.PURPOSE_SIGN
        ).setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
         .setDigests(KeyProperties.DIGEST_SHA256)
         .setUserAuthenticationRequired(false)
         .build();
        generator.initialize(spec);
        return generator.generateKeyPair();
    }

    private static String getKeyStorageClaim(PrivateKey privateKey) {
        try {
            KeyFactory factory = KeyFactory.getInstance(privateKey.getAlgorithm(), "AndroidKeyStore");
            KeyInfo info = factory.getKeySpec(privateKey, KeyInfo.class);
            return info.isInsideSecureHardware() ? "android_keystore_hardware" : "android_keystore_software";
        } catch (Exception ignored) {
            // Unknown is not an allowed server pairing claim. Fail closed rather
            // than upgrading unknown storage into a hardware-backed assertion.
            throw new IllegalStateException("native_keystore_security_level_unavailable");
        }
    }

    private static String signMessageWithExistingKey(byte[] message) throws Exception {
        KeyPair pair = loadExistingKeyPair();
        if (pair == null) throw new IllegalStateException("native_device_identity_not_initialized");
        Signature signer = Signature.getInstance("SHA256withECDSA");
        signer.initSign(pair.getPrivate());
        signer.update(message);
        byte[] der = signer.sign();
        return base64Url(derToP1363(der));
    }

    /** Convert strict ASN.1 DER ECDSA sequence to the 64-byte r||s wire format. */
    private static byte[] derToP1363(byte[] der) {
        if (der == null || der.length < 8 || der[0] != 0x30) throw new IllegalArgumentException("ecdsa_der_invalid");
        int[] cursor = {1};
        int sequenceLength = readDerLength(der, cursor);
        if (sequenceLength != der.length - cursor[0]) throw new IllegalArgumentException("ecdsa_der_length_invalid");
        byte[] r = readDerInteger(der, cursor);
        byte[] s = readDerInteger(der, cursor);
        if (cursor[0] != der.length) throw new IllegalArgumentException("ecdsa_der_trailing_data");
        byte[] out = new byte[64];
        copyInteger32(r, out, 0);
        copyInteger32(s, out, 32);
        return out;
    }

    private static int readDerLength(byte[] data, int[] cursor) {
        if (cursor[0] >= data.length) throw new IllegalArgumentException("ecdsa_der_truncated");
        int value = data[cursor[0]++] & 0xff;
        if (value < 0x80) return value;
        int count = value & 0x7f;
        if (count == 0 || count > 2 || cursor[0] + count > data.length) throw new IllegalArgumentException("ecdsa_der_length_invalid");
        int result = 0;
        for (int i = 0; i < count; i++) result = (result << 8) | (data[cursor[0]++] & 0xff);
        if (result < 0x80) throw new IllegalArgumentException("ecdsa_der_nonminimal_length");
        return result;
    }

    private static byte[] readDerInteger(byte[] data, int[] cursor) {
        if (cursor[0] >= data.length || data[cursor[0]++] != 0x02) throw new IllegalArgumentException("ecdsa_der_integer_missing");
        int length = readDerLength(data, cursor);
        if (length < 1 || length > 33 || cursor[0] + length > data.length) throw new IllegalArgumentException("ecdsa_der_integer_invalid");
        byte[] value = new byte[length];
        System.arraycopy(data, cursor[0], value, 0, length);
        cursor[0] += length;
        if ((value[0] & 0x80) != 0) throw new IllegalArgumentException("ecdsa_der_negative_integer");
        if (length > 1 && value[0] == 0 && (value[1] & 0x80) == 0) throw new IllegalArgumentException("ecdsa_der_nonminimal_integer");
        return value;
    }

    private static void copyInteger32(byte[] value, byte[] out, int offset) {
        int start = value.length > 32 && value[0] == 0 ? 1 : 0;
        int length = value.length - start;
        if (length > 32) throw new IllegalArgumentException("ecdsa_scalar_out_of_range");
        System.arraycopy(value, start, out, offset + 32 - length, length);
    }

    private static byte[] unsigned32(BigInteger value) {
        byte[] raw = value.toByteArray();
        int start = raw.length > 32 && raw[0] == 0 ? 1 : 0;
        int length = raw.length - start;
        if (length > 32) throw new IllegalArgumentException("p256_coordinate_invalid");
        byte[] out = new byte[32];
        System.arraycopy(raw, start, out, 32 - length, length);
        return out;
    }

    private static String deriveDeviceId(String platform, String appId, String canonicalJwk) throws Exception {
        String material = "NESS-NATIVE-DEVICE-ID-v1\n" + platform + "\n" + appId + "\n" + canonicalJwk;
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(material.getBytes(StandardCharsets.US_ASCII));
        byte[] shortDigest = new byte[20];
        System.arraycopy(digest, 0, shortDigest, 0, 20);
        return "nd_" + base64Url(shortDigest);
    }

    private static String fingerprint(String canonicalJwk) throws Exception {
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(canonicalJwk.getBytes(StandardCharsets.US_ASCII));
        StringBuilder hex = new StringBuilder(79);
        for (int i = 0; i < digest.length; i++) {
            if (i > 0 && i % 2 == 0) hex.append(' ');
            hex.append(String.format(Locale.US, "%02X", digest[i] & 0xff));
        }
        return hex.toString();
    }

    private static String base64Url(byte[] value) {
        return Base64.encodeToString(value, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING);
    }

    private static byte[] decodeBase64Url(String value) {
        if (value == null || !BASE64URL.matcher(value).matches()) throw new IllegalArgumentException("base64url_invalid");
        return Base64.decode(value, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING);
    }
}
