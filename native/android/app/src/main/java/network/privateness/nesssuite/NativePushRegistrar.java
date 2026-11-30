package network.privateness.nesssuite;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Base64;

import com.google.android.gms.tasks.Tasks;
import com.google.firebase.FirebaseApp;
import com.google.firebase.messaging.FirebaseMessaging;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.concurrent.TimeUnit;

/** Native-only FCM registration using M3's paired-device challenge protocol.
 * Raw FCM tokens never enter WebView JavaScript, logs, JobScheduler input or
 * application preferences. Only the server stores an encrypted token.
 */
final class NativePushRegistrar {
    private static final String PREFS = "ness_native_push_v1";
    private static final String PAIR_PREFS = "ness_native_pairing_v1";
    private static final int CONNECT_TIMEOUT_MS = 3500;
    private static final int READ_TIMEOUT_MS = 3500;

    private NativePushRegistrar() {}

    static boolean isFirebaseConfigured(Context context) {
        try { return !FirebaseApp.getApps(context).isEmpty(); }
        catch (RuntimeException ignored) { return false; }
    }

    static String registrationState(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getString("state", "unregistered");
    }

    static void markPending(Context context) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("state", "pending").apply();
    }

    static void schedule(Context context) {
        if (!isFirebaseConfigured(context)) {
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                .putString("state", "unregistered").apply();
            return;
        }
        NativePushRegistrationJob.schedule(context);
    }

    static boolean fetchAndRegister(Context context) {
        SharedPreferences pairing = context.getSharedPreferences(PAIR_PREFS, Context.MODE_PRIVATE);
        String walletId = pairing.getString("wallet_id", "");
        String deviceId = pairing.getString("device_id", "");
        if (!walletId.matches("^nv_[A-Za-z0-9_-]{27}$") || !deviceId.matches("^nd_[A-Za-z0-9_-]{27}$")) {
            setState(context, "unregistered");
            return true; // No retry until explicit pairing.
        }
        if (!isFirebaseConfigured(context)) {
            setState(context, "error");
            return false;
        }
        try {
            String token = Tasks.await(FirebaseMessaging.getInstance().getToken(), 5, TimeUnit.SECONDS);
            if (token == null || token.length() < 8 || token.length() > 4096) throw new IllegalStateException("fcm_token_invalid");
            String hash = hex(MessageDigest.getInstance("SHA-256").digest(token.getBytes(StandardCharsets.US_ASCII)));
            long timestamp = System.currentTimeMillis() / 1000L;
            byte[] random = new byte[24];
            new SecureRandom().nextBytes(random);
            String nonce = Base64.encodeToString(random, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING);

            JSONObject signRequest = new JSONObject();
            signRequest.put("deviceId", deviceId);
            signRequest.put("purpose", "push_token");
            signRequest.put("provider", "fcm");
            signRequest.put("tokenHash", hash);
            signRequest.put("nonce", nonce);
            signRequest.put("timestamp", timestamp);
            JSONObject signed = NativeDeviceIdentity.signProofChallengeRequest(context, signRequest);

            JSONObject challengeRequest = new JSONObject();
            challengeRequest.put("device_id", deviceId);
            challengeRequest.put("purpose", "push_token");
            challengeRequest.put("provider", "fcm");
            challengeRequest.put("token_hash", hash);
            challengeRequest.put("nonce", nonce);
            challengeRequest.put("device_timestamp", timestamp);
            challengeRequest.put("device_signature", signed.getString("device_signature"));
            JSONObject challenge = post(context, "/api/voip/native/device/proof-challenge", challengeRequest);

            JSONObject tokenProof = new JSONObject();
            tokenProof.put("walletId", walletId);
            tokenProof.put("deviceId", deviceId);
            tokenProof.put("challengeId", challenge.getString("challenge_id"));
            tokenProof.put("challenge", challenge.getString("challenge"));
            tokenProof.put("expiresAt", challenge.getLong("expires_at"));
            tokenProof.put("provider", "fcm");
            tokenProof.put("tokenHash", hash);
            JSONObject tokenSignature = NativeDeviceIdentity.signPushTokenProof(context, tokenProof);

            JSONObject registration = new JSONObject();
            registration.put("device_id", deviceId);
            registration.put("challenge_id", challenge.getString("challenge_id"));
            registration.put("challenge", challenge.getString("challenge"));
            registration.put("expires_at", challenge.getLong("expires_at"));
            registration.put("provider", "fcm");
            registration.put("token", token);
            registration.put("device_signature", tokenSignature.getString("device_signature"));
            JSONObject result = post(context, "/api/voip/native/device/push-token", registration);
            if (!result.optBoolean("registered", false) || !hash.equals(result.optString("token_hash"))) {
                throw new IllegalStateException("fcm_registration_not_confirmed");
            }
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                .putString("state", "registered")
                .putString("token_hash", hash)
                .putLong("registered_at", System.currentTimeMillis())
                .apply();
            return true;
        } catch (Exception ignored) {
            // Never log token, request body, server body, wallet ID or signature.
            setState(context, "error");
            return false;
        }
    }

    private static JSONObject post(Context context, String path, JSONObject body) throws Exception {
        URL origin = new URL(BuildConfig.NESS_SERVER_ORIGIN);
        URL url = new URL(origin, path);
        if (!"https".equalsIgnoreCase(origin.getProtocol()) || origin.getHost() == null ||
            origin.getUserInfo() != null || origin.getQuery() != null || origin.getRef() != null ||
            !"https".equalsIgnoreCase(url.getProtocol()) ||
            !origin.getHost().equalsIgnoreCase(url.getHost()) ||
            effectivePort(origin) != effectivePort(url) || url.getUserInfo() != null ||
            !url.getPath().startsWith("/api/voip/native/device/")) {
            throw new SecurityException("native_server_origin_invalid");
        }
        HttpURLConnection connection = (HttpURLConnection) url.openConnection();
        // A token-registration POST contains a raw provider token. Never let
        // an HTTP redirect carry that body to another host or scheme.
        connection.setInstanceFollowRedirects(false);
        connection.setRequestMethod("POST");
        connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
        connection.setReadTimeout(READ_TIMEOUT_MS);
        connection.setDoOutput(true);
        connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        connection.setRequestProperty("Accept", "application/json");
        connection.setFixedLengthStreamingMode(body.toString().getBytes(StandardCharsets.UTF_8).length);
        try {
            byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
            try (OutputStream output = connection.getOutputStream()) { output.write(bytes); }
            int status = connection.getResponseCode();
            InputStream stream = status >= 200 && status < 300 ? connection.getInputStream() : connection.getErrorStream();
            if (stream == null) throw new IllegalStateException("native_server_empty_response");
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            try (InputStream input = stream) {
                byte[] chunk = new byte[2048]; int count;
                while ((count = input.read(chunk)) != -1) {
                    if (buffer.size() + count > 16384) throw new IllegalStateException("native_server_response_too_large");
                    buffer.write(chunk, 0, count);
                }
            }
            JSONObject response = new JSONObject(buffer.toString("UTF-8"));
            if (status < 200 || status >= 300 || !response.optBoolean("success", false)) {
                throw new IllegalStateException("native_server_registration_rejected_" + status);
            }
            return response;
        } finally {
            connection.disconnect();
        }
    }

    private static int effectivePort(URL url) {
        return url.getPort() == -1 ? url.getDefaultPort() : url.getPort();
    }

    private static void setState(Context context, String state) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString("state", state).apply();
    }

    private static String hex(byte[] value) {
        StringBuilder output = new StringBuilder(value.length * 2);
        for (byte item : value) output.append(String.format(java.util.Locale.ROOT, "%02x", item & 0xff));
        return output.toString();
    }
}
