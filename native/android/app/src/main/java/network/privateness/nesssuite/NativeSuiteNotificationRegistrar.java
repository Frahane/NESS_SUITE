package network.privateness.nesssuite;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.NotificationManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.Manifest;
import android.os.Build;
import android.provider.Settings;
import android.content.Intent;
import android.net.Uri;
import android.util.Base64;

import com.google.android.gms.tasks.Tasks;
import com.google.firebase.messaging.FirebaseMessaging;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Separately consented native delivery channel for ordinary NESS SUITE service alerts. */
final class NativeSuiteNotificationRegistrar {
    private static final String PREFS = "ness_suite_native_alerts_v1";
    private static final String PAIR_PREFS = "ness_native_pairing_v1";
    private static final String CONSENT_VERSION = "suite-alerts-v1";
    private static final String[] SERVICES = {"tempmail", "burn", "pay", "ssh", "storage", "wormhole"};
    private static final String[] LABELS = {"NESS TempMail", "NESS Burn", "NESS Pay", "SSH Access", "NESS Storage", "NESS Wormhole"};
    private static final int CONNECT_TIMEOUT_MS = 3500;
    private static final int READ_TIMEOUT_MS = 4500;
    private static final long PROMPT_SNOOZE_MS = 7L * 24L * 60L * 60L * 1000L;
    private static final long CONFIG_RECHECK_MS = 10L * 60L * 1000L;
    private static final String ACK_QUEUE_KEY = "ack_queue_v1";
    static final int REQUEST_POST_NOTIFICATIONS = 7205;
    private static final ExecutorService PREFLIGHT = Executors.newSingleThreadExecutor();
    private static final ExecutorService ACK_EXECUTOR = Executors.newSingleThreadExecutor();
    private static final Object ACK_LOCK = new Object();

    private static final class HttpStatusException extends IOException {
        final int statusCode;
        HttpStatusException(int statusCode) {
            super("native_suite_http_" + statusCode);
            this.statusCode = statusCode;
        }
    }

    private NativeSuiteNotificationRegistrar() {}

    /** Read-only status exposed to the first-party Device settings panel. */
    static JSONObject preferenceStatus(Context context) throws Exception {
        SharedPreferences pair = context.getSharedPreferences(PAIR_PREFS, Context.MODE_PRIVATE);
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String deviceId = pair.getString("device_id", "");
        String walletId = pair.getString("wallet_id", "");
        boolean paired = deviceId.matches("^nd_[A-Za-z0-9_-]{27}$") && walletId.matches("^nv_[A-Za-z0-9_-]{27}$");
        JSONArray services = storedServices(prefs);
        boolean consented = prefs.getBoolean("consented", false) && services.length() > 0;
        boolean permissionRequired = consented && !suiteNotificationsEnabled(context);
        String state = prefs.getString("state", consented ? "pending_registration" : "disabled");
        return new JSONObject()
            .put("platform", "android")
            .put("supported", NativePushRegistrar.isFirebaseConfigured(context))
            .put("paired", paired)
            .put("consented", consented)
            .put("registered", prefs.getBoolean("server_registration_active", false) && "registered".equals(state))
            .put("services", services)
            .put("state", state)
            .put("permissionRequired", permissionRequired);
    }

    /** Persist an explicit, product-by-product consent decision from Device settings. */
    static JSONObject savePreferences(Activity activity, JSONArray requested) throws Exception {
        if (activity == null || activity.isFinishing() || activity.isDestroyed())
            throw new IllegalStateException("native_activity_unavailable");
        List<String> services = validateServices(requested);
        SharedPreferences pair = activity.getSharedPreferences(PAIR_PREFS, Context.MODE_PRIVATE);
        SharedPreferences prefs = activity.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String deviceId = pair.getString("device_id", "");
        String walletId = pair.getString("wallet_id", "");
        if (!deviceId.matches("^nd_[A-Za-z0-9_-]{27}$") || !walletId.matches("^nv_[A-Za-z0-9_-]{27}$")) {
            return new JSONObject().put("saved", false).put("reason", "device_not_paired");
        }
        if (!NativePushRegistrar.isFirebaseConfigured(activity)) {
            return new JSONObject().put("saved", false).put("reason", "native_transport_unavailable");
        }

        JSONArray previous = storedServices(prefs);
        boolean unchanged = sameServices(previous, services);
        List<String> removedServices = new ArrayList<>();
        for (int i = 0; i < previous.length(); i++) {
            String previousService = previous.optString(i, "");
            if (!services.contains(previousService)) removedServices.add(previousService);
        }
        discardPendingAcknowledgements(activity, removedServices);
        boolean registrationActive = prefs.getBoolean("server_registration_active", false) ||
            "registered".equals(prefs.getString("state", ""));
        boolean revocationPending = prefs.getBoolean("revocation_pending", false);
        // A stored prior selection may already have reached the server even when the
        // client crashed before persisting the provider acknowledgement. Revoke on any
        // change from a saved selection or a confirmed registration; the server endpoint
        // is idempotent, so this also repairs partially persisted local state safely.
        boolean needsRevoke = revocationPending || (registrationActive && !unchanged) ||
            (!unchanged && previous.length() > 0);
        JSONArray normalized = new JSONArray();
        for (String service : services) {
            normalized.put(service);
            SuiteNotificationContract.Entry entry = SuiteNotificationContract.serviceEntry(service);
            if (entry != null) SuiteNotificationPresenter.ensureChannel(activity, entry);
        }

        SharedPreferences.Editor editor = prefs.edit()
            .putBoolean("prompt_decided", true)
            .putLong("prompt_snoozed_until", 0L)
            .putString("device_id_for_revoke", deviceId)
            .putString("services_json", normalized.toString())
            .putBoolean("consented", !services.isEmpty());

        if (needsRevoke) {
            editor.putBoolean("revocation_pending", true).putString("state", "revocation_pending");
        } else if (services.isEmpty()) {
            editor.putBoolean("revocation_pending", false).putString("state", "disabled");
        } else if (unchanged && registrationActive && "registered".equals(prefs.getString("state", ""))) {
            editor.putString("state", "registered");
        } else {
            editor.putString("state", "pending_registration");
        }
        if (!editor.commit()) throw new IllegalStateException("suite_preferences_persist_failed");

        // A prior server registration must be revoked before any replacement can
        // become active. Revocation is network work and does not require notification
        // permission, so always enqueue it even when Android permission is currently off.
        if (needsRevoke) schedule(activity);
        if (!services.isEmpty() && !suiteNotificationsEnabled(activity)) {
            requestSystemPermission(activity);
        } else if (!needsRevoke && !services.isEmpty()) {
            schedule(activity);
        }
        return new JSONObject()
            .put("saved", true)
            .put("consented", !services.isEmpty())
            .put("services", normalized)
            .put("registered", prefs.getBoolean("server_registration_active", false) && !needsRevoke)
            .put("state", prefs.getString("state", services.isEmpty() ? "disabled" : "pending_registration"))
            .put("permissionRequired", !services.isEmpty() && !suiteNotificationsEnabled(activity));
    }

    /** Preserve the device id needed for a signed revoke even while unpairing clears pair metadata. */
    static boolean prepareRevocation(Context context) {
        SharedPreferences pair = context.getSharedPreferences(PAIR_PREFS, Context.MODE_PRIVATE);
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String deviceId = pair.getString("device_id", prefs.getString("device_id_for_revoke", ""));
        // A consented selection is a potentially active server grant even when the
        // client has not yet persisted FCM's registration acknowledgement. Unpairing
        // during that window must still enqueue an idempotent signed revoke; otherwise
        // an in-flight or response-lost registration could outlive the local identity.
        boolean active = prefs.getBoolean("server_registration_active", false) ||
            prefs.getBoolean("revocation_pending", false) ||
            prefs.getBoolean("consented", false) || storedServices(prefs).length() > 0 ||
            "registered".equals(prefs.getString("state", ""));
        SharedPreferences.Editor editor = prefs.edit()
            .putBoolean("consented", false)
            .putString("services_json", "[]")
            .putString(ACK_QUEUE_KEY, "[]")
            .putString("state", active ? "revocation_pending" : "disabled");
        if (deviceId.matches("^nd_[A-Za-z0-9_-]{27}$")) editor.putString("device_id_for_revoke", deviceId);
        editor.putBoolean("revocation_pending", active);
        if (!editor.commit()) throw new IllegalStateException("suite_revocation_state_persist_failed");
        return active;
    }

    private static List<String> validateServices(JSONArray input) {
        if (input == null || input.length() > SERVICES.length) throw new IllegalArgumentException("invalid_suite_services");
        List<String> result = new ArrayList<>();
        for (int i = 0; i < input.length(); i++) {
            String service = input.optString(i, "");
            if (!Arrays.asList(SERVICES).contains(service) || result.contains(service))
                throw new IllegalArgumentException("invalid_suite_services");
            result.add(service);
        }
        Collections.sort(result);
        return result;
    }

    private static JSONArray storedServices(SharedPreferences prefs) {
        JSONArray input;
        try { input = new JSONArray(prefs.getString("services_json", "[]")); }
        catch (Exception ignored) { input = new JSONArray(); }
        List<String> result = new ArrayList<>();
        for (int i = 0; i < input.length(); i++) {
            String service = input.optString(i, "");
            if (Arrays.asList(SERVICES).contains(service) && !result.contains(service)) result.add(service);
        }
        Collections.sort(result);
        return new JSONArray(result);
    }

    private static boolean sameServices(JSONArray saved, List<String> requested) {
        if (saved.length() != requested.size()) return false;
        for (int i = 0; i < requested.size(); i++) if (!requested.get(i).equals(saved.optString(i))) return false;
        return true;
    }

    /** App-level notification permission only; never couple Suite alerts to the NESS Voice channel. */
    private static boolean suiteNotificationsEnabled(Context context) {
        if (Build.VERSION.SDK_INT >= 33 &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return false;
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        return manager != null && manager.areNotificationsEnabled();
    }

    static void showConsentIfNeeded(Activity activity) {
        if (activity == null || activity.isFinishing() || activity.isDestroyed()) return;
        SharedPreferences pair = activity.getSharedPreferences(PAIR_PREFS, Context.MODE_PRIVATE);
        SharedPreferences prefs = activity.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        long now = System.currentTimeMillis();
        if (!pair.contains("device_id") || !pair.contains("wallet_id") || prefs.getBoolean("prompt_decided", false) ||
            prefs.getLong("prompt_snoozed_until", 0L) > now || !NativePushRegistrar.isFirebaseConfigured(activity) ||
            prefs.getBoolean("preflight_running", false) ||
            now - prefs.getLong("preflight_checked_at", 0L) < CONFIG_RECHECK_MS) return;
        prefs.edit().putBoolean("preflight_running", true).apply();
        PREFLIGHT.execute(() -> {
            boolean available = isServerTransportAvailable(activity);
            activity.runOnUiThread(() -> {
                SharedPreferences current = activity.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
                current.edit().putBoolean("preflight_running", false).putLong("preflight_checked_at", System.currentTimeMillis()).apply();
                if (activity.isFinishing() || activity.isDestroyed() || current.getBoolean("prompt_decided", false) ||
                    current.getLong("prompt_snoozed_until", 0L) > System.currentTimeMillis()) return;
                if (!available) {
                    current.edit().putString("state", "server_transport_unavailable").apply();
                    return;
                }
                showConsentDialog(activity, current);
            });
        });
    }

    private static void showConsentDialog(Activity activity, SharedPreferences prefs) {
        boolean[] checked = new boolean[SERVICES.length]; // Explicit opt-in: no service is preselected.
        new AlertDialog.Builder(activity)
            .setTitle("NESS SUITE service notifications")
            .setMessage("Choose which NESS products may send service alerts to this device. This is separate from incoming Voice call alerts. Product-specific channels will be available in Android notification settings.")
            .setMultiChoiceItems(LABELS, checked, (dialog, which, selected) -> checked[which] = selected)
            .setPositiveButton("Enable selected", (dialog, which) -> {
                List<String> selected = new ArrayList<>();
                for (int i = 0; i < checked.length; i++) if (checked[i]) selected.add(SERVICES[i]);
                if (selected.isEmpty()) {
                    prefs.edit().putBoolean("consented", false).putLong("prompt_snoozed_until", System.currentTimeMillis() + PROMPT_SNOOZE_MS)
                        .putString("state", "no_products_selected").apply();
                    return;
                }
                for (String service : selected) {
                    SuiteNotificationContract.Entry entry = SuiteNotificationContract.serviceEntry(service);
                    if (entry != null) SuiteNotificationPresenter.ensureChannel(activity, entry);
                }
                prefs.edit().putBoolean("prompt_decided", true).putLong("prompt_snoozed_until", 0L)
                    .putBoolean("consented", true).putString("services_json", new JSONArray(selected).toString())
                    .putString("state", "pending_permission").apply();
                requestSystemPermission(activity);
            })
            .setNegativeButton("Not now", (dialog, which) -> prefs.edit().putLong("prompt_snoozed_until",
                System.currentTimeMillis() + PROMPT_SNOOZE_MS).putBoolean("consented", false).putString("state", "deferred").apply())
            .setOnCancelListener(dialog -> prefs.edit().putLong("prompt_snoozed_until",
                System.currentTimeMillis() + PROMPT_SNOOZE_MS).putBoolean("consented", false).putString("state", "deferred").apply())
            .show();
    }

    private static boolean isServerTransportAvailable(Context context) {
        HttpURLConnection connection = null;
        try {
            URL origin = new URL(BuildConfig.NESS_SERVER_ORIGIN);
            URL url = new URL(origin, "/api/notifications/config");
            if (!"https".equalsIgnoreCase(origin.getProtocol()) || !origin.getHost().equalsIgnoreCase(url.getHost()) ||
                effectivePort(origin) != effectivePort(url)) return false;
            connection = (HttpURLConnection) url.openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setRequestMethod("GET");
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            connection.setReadTimeout(READ_TIMEOUT_MS);
            connection.setRequestProperty("Accept", "application/json");
            int status = connection.getResponseCode();
            if (status != 200) return false;
            InputStream source = connection.getInputStream();
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            try (InputStream input = source) {
                byte[] chunk = new byte[2048]; int count;
                while ((count = input.read(chunk)) != -1) {
                    if (buffer.size() + count > 16384) return false;
                    buffer.write(chunk, 0, count);
                }
            }
            JSONObject config = new JSONObject(buffer.toString("UTF-8"));
            return config.optBoolean("success", false) && config.optBoolean("native_android_service_notifications", false);
        } catch (Exception ignored) {
            return false;
        } finally {
            if (connection != null) connection.disconnect();
        }
    }

    private static void requestSystemPermission(Activity activity) {
        if (Build.VERSION.SDK_INT >= 33 && activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            activity.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQUEST_POST_NOTIFICATIONS);
            return;
        }
        if (!suiteNotificationsEnabled(activity)) {
            SharedPreferences prefs = activity.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
            if (!prefs.getBoolean("revocation_pending", false)) prefs.edit().putString("state", "permission_required").apply();
            try { activity.startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, activity.getPackageName())); }
            catch (RuntimeException ignored) { }
            return;
        }
        schedule(activity);
    }

    static void onActivityResume(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        scheduleAcknowledgementFlush(context);
        // Revocation is independent from current consent. A user who disabled alerts
        // must still get retry/recovery for the previous server-side registration.
        if (prefs.getBoolean("revocation_pending", false)) {
            NativePushRegistrationJob.schedule(context);
            return;
        }
        if (prefs.getBoolean("consented", false) && suiteNotificationsEnabled(context) &&
            !"registered".equals(prefs.getString("state", ""))) schedule(context);
    }

    static void onPermissionResult(Context context, boolean granted) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (prefs.getBoolean("revocation_pending", false)) {
            NativePushRegistrationJob.schedule(context);
            return;
        }
        if (granted && prefs.getBoolean("consented", false)) schedule(context);
        else if (prefs.getBoolean("consented", false)) prefs.edit().putString("state", "permission_denied").apply();
    }

    static void schedule(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (prefs.getBoolean("revocation_pending", false)) {
            NativePushRegistrationJob.schedule(context);
            return;
        }
        if (!prefs.getBoolean("consented", false)) return;
        if (!suiteNotificationsEnabled(context)) {
            prefs.edit().putString("state", "permission_required").apply();
            return;
        }
        NativePushRegistrationJob.schedule(context);
    }

    static boolean fetchAndRegister(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (prefs.getBoolean("revocation_pending", false)) {
            if (!revoke(context)) {
                prefs.edit().putString("state", "revocation_pending").apply();
                return false;
            }
        }
        if (!prefs.getBoolean("consented", false)) {
            prefs.edit().putString("state", "disabled").apply();
            return true;
        }
        if (!suiteNotificationsEnabled(context)) {
            prefs.edit().putString("state", "permission_required").apply();
            return true; // Never retry or prompt in background.
        }
        SharedPreferences pair = context.getSharedPreferences(PAIR_PREFS, Context.MODE_PRIVATE);
        String walletId = pair.getString("wallet_id", "");
        String deviceId = pair.getString("device_id", "");
        if (!walletId.matches("^nv_[A-Za-z0-9_-]{27}$") || !deviceId.matches("^nd_[A-Za-z0-9_-]{27}$")) {
            prefs.edit().putString("state", "unpaired").apply();
            return true;
        }
        try {
            JSONArray saved = new JSONArray(prefs.getString("services_json", "[]"));
            List<String> services = new ArrayList<>();
            for (int i = 0; i < saved.length(); i++) {
                String item = saved.optString(i, "");
                if (Arrays.asList(SERVICES).contains(item) && !services.contains(item)) services.add(item);
            }
            Collections.sort(services);
            if (services.isEmpty() || services.size() != saved.length()) throw new IllegalStateException("suite_alert_preferences_invalid");
            String token = Tasks.await(FirebaseMessaging.getInstance().getToken(), 6, TimeUnit.SECONDS);
            if (token == null || !token.matches("[A-Za-z0-9:._-]{8,4096}")) throw new IllegalStateException("suite_fcm_token_invalid");
            String tokenHash = sha256(token);
            String servicesHash = sha256(join(services, ","));
            String nonce = randomBase64Url(24);
            long timestamp = System.currentTimeMillis() / 1000L;
            JSONObject challengeToSign = new JSONObject().put("deviceId", deviceId).put("provider", "fcm")
                .put("tokenHash", tokenHash).put("servicesHash", servicesHash)
                .put("consentVersion", CONSENT_VERSION).put("nonce", nonce).put("timestamp", timestamp);
            JSONObject challengeSignature = NativeDeviceIdentity.signSuitePushChallengeRequest(context, challengeToSign);
            JSONObject challengeRequest = new JSONObject().put("device_id", deviceId).put("provider", "fcm")
                .put("token_hash", tokenHash).put("services", new JSONArray(services)).put("consent_version", CONSENT_VERSION)
                .put("nonce", nonce).put("device_timestamp", timestamp)
                .put("device_signature", challengeSignature.getString("device_signature"));
            JSONObject challenge = post(context, "/api/notifications/native/challenge", challengeRequest);
            JSONObject registrationToSign = new JSONObject().put("walletId", walletId).put("deviceId", deviceId)
                .put("challengeId", challenge.getString("challenge_id")).put("challenge", challenge.getString("challenge"))
                .put("expiresAt", challenge.getLong("expires_at")).put("provider", "fcm")
                .put("tokenHash", tokenHash).put("servicesHash", servicesHash).put("consentVersion", CONSENT_VERSION);
            JSONObject registrationSignature = NativeDeviceIdentity.signSuitePushRegistration(context, registrationToSign);
            JSONObject registration = new JSONObject().put("device_id", deviceId)
                .put("challenge_id", challenge.getString("challenge_id")).put("challenge", challenge.getString("challenge"))
                .put("expires_at", challenge.getLong("expires_at")).put("provider", "fcm").put("token", token)
                .put("services", new JSONArray(services)).put("consent_version", CONSENT_VERSION)
                .put("device_signature", registrationSignature.getString("device_signature"));
            JSONObject result = post(context, "/api/notifications/native/register", registration);
            if (!result.optBoolean("registered", false) || !tokenHash.equals(result.optString("token_hash")))
                throw new IllegalStateException("suite_registration_not_confirmed");
            prefs.edit().putString("state", "registered").putString("token_hash", tokenHash)
                .putString("device_id_for_revoke", deviceId)
                .putBoolean("server_registration_active", true)
                .putBoolean("revocation_pending", false)
                .putString("services_json", new JSONArray(services).toString())
                .putLong("registered_at", System.currentTimeMillis()).apply();
            scheduleAcknowledgementFlush(context);
            return true;
        } catch (Exception ignored) {
            prefs.edit().putString("state", "error").apply();
            return false;
        }
    }

    /** Record an app-level callback only; this is not proof of OS presentation. */
    static void acknowledge(Context context, String service, String eventId, long expiresAt, String ackType) {
        long now = System.currentTimeMillis() / 1000L;
        if (context == null || !Arrays.asList(SERVICES).contains(service) ||
            eventId == null || !eventId.matches("^[A-Za-z0-9_-]{16,96}$") ||
            expiresAt <= now || expiresAt > now + SuiteNotificationContract.MAX_TTL_SECONDS ||
            !("received".equals(ackType) || "opened".equals(ackType))) return;
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (!prefs.getBoolean("consented", false) || !isServiceSelected(prefs, service)) return;
        try {
            synchronized (ACK_LOCK) {
                JSONArray queue = readAcknowledgementQueue(prefs);
                boolean updated = false;
                for (int i = 0; i < queue.length(); i++) {
                    JSONObject item = queue.optJSONObject(i);
                    if (item != null && eventId.equals(item.optString("event_id"))) {
                        if ("opened".equals(ackType)) item.put("ack_type", "opened");
                        item.put("service", service);
                        item.put("expires_at", expiresAt);
                        updated = true;
                        break;
                    }
                }
                if (!updated) queue.put(new JSONObject().put("event_id", eventId).put("service", service)
                    .put("expires_at", expiresAt).put("ack_type", ackType).put("queued_at", System.currentTimeMillis()));
                while (queue.length() > 64) {
                    JSONArray bounded = new JSONArray();
                    for (int i = 1; i < queue.length(); i++) bounded.put(queue.opt(i));
                    queue = bounded;
                }
                if (!prefs.edit().putString(ACK_QUEUE_KEY, queue.toString()).commit()) return;
            }
        } catch (org.json.JSONException ignored) {
            return;
        }
        scheduleAcknowledgementFlush(context);
    }

    private static boolean isServiceSelected(SharedPreferences prefs, String service) {
        JSONArray selected = storedServices(prefs);
        for (int i = 0; i < selected.length(); i++) if (service.equals(selected.optString(i))) return true;
        return false;
    }

    private static JSONArray readAcknowledgementQueue(SharedPreferences prefs) {
        try { return new JSONArray(prefs.getString(ACK_QUEUE_KEY, "[]")); }
        catch (Exception ignored) { return new JSONArray(); }
    }

    private static void discardPendingAcknowledgements(Context context, List<String> removedServices) {
        if (removedServices == null || removedServices.isEmpty()) return;
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        synchronized (ACK_LOCK) {
            JSONArray queue = readAcknowledgementQueue(prefs);
            JSONArray remaining = new JSONArray();
            for (int i = 0; i < queue.length(); i++) {
                JSONObject item = queue.optJSONObject(i);
                if (item == null || !removedServices.contains(item.optString("service"))) remaining.put(item);
            }
            prefs.edit().putString(ACK_QUEUE_KEY, remaining.toString()).commit();
        }
    }

    private static void scheduleAcknowledgementFlush(Context context) {
        if (context == null) return;
        Context appContext = context.getApplicationContext();
        ACK_EXECUTOR.execute(() -> flushAcknowledgements(appContext));
    }

    private static void flushAcknowledgements(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (!prefs.getBoolean("consented", false) || !prefs.getBoolean("server_registration_active", false) ||
            prefs.getBoolean("revocation_pending", false)) return;
        SharedPreferences pair = context.getSharedPreferences(PAIR_PREFS, Context.MODE_PRIVATE);
        String walletId = pair.getString("wallet_id", "");
        String deviceId = pair.getString("device_id", "");
        if (!walletId.matches("^nv_[A-Za-z0-9_-]{27}$") || !deviceId.matches("^nd_[A-Za-z0-9_-]{27}$")) return;
        JSONArray currentServices = storedServices(prefs);
        List<String> selected = new ArrayList<>();
        for (int i = 0; i < currentServices.length(); i++) selected.add(currentServices.optString(i, ""));
        JSONArray snapshot;
        synchronized (ACK_LOCK) { snapshot = readAcknowledgementQueue(prefs); }

        for (int index = 0; index < snapshot.length(); index++) {
            JSONObject item = snapshot.optJSONObject(index);
            if (item == null) { removeAcknowledgement(context, "", ""); continue; }
            String eventId = item.optString("event_id", "");
            String service = item.optString("service", "");
            String ackType = item.optString("ack_type", "");
            long expiresAt = item.optLong("expires_at", 0L);
            if (!eventId.matches("^[A-Za-z0-9_-]{16,96}$") || !selected.contains(service) ||
                expiresAt <= System.currentTimeMillis() / 1000L ||
                !("received".equals(ackType) || "opened".equals(ackType))) {
                removeAcknowledgement(context, eventId, ackType);
                continue;
            }
            try {
                String nonce = randomBase64Url(24);
                long timestamp = System.currentTimeMillis() / 1000L;
                JSONObject proof = NativeDeviceIdentity.signSuitePushAcknowledgement(
                    context, walletId, deviceId, eventId, "fcm", ackType, nonce, timestamp);
                JSONObject response = post(context, "/api/notifications/native/acknowledge",
                    new JSONObject().put("device_id", deviceId).put("event_id", eventId)
                        .put("provider", "fcm").put("ack_type", ackType).put("nonce", nonce)
                        .put("device_timestamp", timestamp).put("device_signature", proof.getString("device_signature")));
                if (!response.optBoolean("acknowledged", false)) break;
                removeAcknowledgement(context, eventId, ackType);
            } catch (HttpStatusException error) {
                if (error.statusCode >= 400 && error.statusCode < 500 && error.statusCode != 429) {
                    removeAcknowledgement(context, eventId, ackType);
                    continue; // A permanent event/identity rejection must not poison the queue.
                }
                break; // Transient status: retain this and later entries for retry.
            } catch (Exception ignored) {
                break; // Network/transport failure: retain this and later entries for retry.
            }
        }
    }

    private static void removeAcknowledgement(Context context, String eventId, String ackType) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        synchronized (ACK_LOCK) {
            JSONArray queue = readAcknowledgementQueue(prefs);
            JSONArray remaining = new JSONArray();
            for (int i = 0; i < queue.length(); i++) {
                JSONObject item = queue.optJSONObject(i);
                if (item == null) continue;
                String queuedEvent = item.optString("event_id", "");
                String queuedType = item.optString("ack_type", "");
                // Compact corrupt/legacy entries as well as the selected request.
                if (!queuedEvent.matches("^[A-Za-z0-9_-]{16,96}$") ||
                    !("received".equals(queuedType) || "opened".equals(queuedType)) ||
                    (eventId != null && eventId.equals(queuedEvent) && ackType.equals(queuedType))) continue;
                remaining.put(item);
            }
            prefs.edit().putString(ACK_QUEUE_KEY, remaining.toString()).commit();
        }
    }

    static boolean revoke(Context context) {
        SharedPreferences pair = context.getSharedPreferences(PAIR_PREFS, Context.MODE_PRIVATE);
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String deviceId = pair.getString("device_id", prefs.getString("device_id_for_revoke", ""));
        if (!deviceId.matches("^nd_[A-Za-z0-9_-]{27}$")) {
            boolean expectedActive = prefs.getBoolean("server_registration_active", false) ||
                prefs.getBoolean("revocation_pending", false) || "registered".equals(prefs.getString("state", ""));
            if (expectedActive) return false; // Fail closed; do not silently forget an unrevoked server identity.
            prefs.edit().putBoolean("server_registration_active", false).putBoolean("revocation_pending", false).apply();
            return true;
        }
        try {
            String nonce = randomBase64Url(24);
            long timestamp = System.currentTimeMillis() / 1000L;
            JSONObject signed = NativeDeviceIdentity.signSuitePushRevocation(context, deviceId, nonce, timestamp);
            JSONObject response = post(context, "/api/notifications/native/revoke", new JSONObject().put("device_id", deviceId)
                .put("nonce", nonce).put("device_timestamp", timestamp).put("device_signature", signed.getString("device_signature")));
            if (!response.optBoolean("revoked", false)) return false;
            prefs.edit().putBoolean("server_registration_active", false).putBoolean("revocation_pending", false).apply();
            return true;
        } catch (Exception ignored) {
            // Keep revocation_pending set. The durable JobScheduler retry owns recovery.
            return false;
        }
    }

    static String state(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("state", "unconfigured");
    }

    private static JSONObject post(Context context, String path, JSONObject body) throws Exception {
        URL origin = new URL(BuildConfig.NESS_SERVER_ORIGIN);
        URL url = new URL(origin, path);
        if (!"https".equalsIgnoreCase(origin.getProtocol()) || !"https".equalsIgnoreCase(url.getProtocol()) ||
            !origin.getHost().equalsIgnoreCase(url.getHost()) || effectivePort(origin) != effectivePort(url) ||
            !path.startsWith("/api/notifications/native/")) throw new SecurityException("native_suite_origin_invalid");
        HttpURLConnection connection = (HttpURLConnection) url.openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setRequestMethod("POST"); connection.setConnectTimeout(CONNECT_TIMEOUT_MS); connection.setReadTimeout(READ_TIMEOUT_MS);
        connection.setDoOutput(true); connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        connection.setRequestProperty("Accept", "application/json");
        byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
        connection.setFixedLengthStreamingMode(bytes.length);
        try {
            try (OutputStream output = connection.getOutputStream()) { output.write(bytes); }
            int status = connection.getResponseCode();
            if (status < 200 || status >= 300) throw new HttpStatusException(status);
            InputStream source = connection.getInputStream();
            if (source == null) throw new IllegalStateException("native_suite_empty_response");
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            try (InputStream input = source) {
                byte[] chunk = new byte[2048]; int count;
                while ((count = input.read(chunk)) != -1) {
                    if (buffer.size() + count > 16384) throw new IllegalStateException("native_suite_response_too_large");
                    buffer.write(chunk, 0, count);
                }
            }
            JSONObject response = new JSONObject(buffer.toString("UTF-8"));
            if (status < 200 || status >= 300 || !response.optBoolean("success", false)) throw new IllegalStateException("native_suite_request_rejected");
            return response;
        } finally { connection.disconnect(); }
    }

    private static int effectivePort(URL url) { return url.getPort() == -1 ? url.getDefaultPort() : url.getPort(); }
    private static String join(List<String> values, String separator) { StringBuilder out = new StringBuilder(); for (String v : values) { if (out.length() > 0) out.append(separator); out.append(v); } return out.toString(); }
    private static String sha256(String value) throws Exception {
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.US_ASCII));
        StringBuilder out = new StringBuilder(64); for (byte b : digest) out.append(String.format(java.util.Locale.ROOT, "%02x", b & 0xff)); return out.toString();
    }
    private static String randomBase64Url(int count) { byte[] bytes = new byte[count]; new SecureRandom().nextBytes(bytes); return Base64.encodeToString(bytes, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING); }
}
