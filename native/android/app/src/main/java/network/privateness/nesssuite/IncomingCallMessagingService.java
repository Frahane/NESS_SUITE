package network.privateness.nesssuite;

import com.google.firebase.messaging.FirebaseMessagingService;
import com.google.firebase.messaging.RemoteMessage;

import java.util.Map;

/** Receives only data-only NESS Voice call lifecycle hints. */
public final class IncomingCallMessagingService extends FirebaseMessagingService {
    @Override public void onNewToken(String token) {
        super.onNewToken(token);
        // The FCM token is shared by the Voice and ordinary Suite transports,
        // but their server registrations are independent. Refresh both grants
        // whenever Firebase rotates the token; the Suite scheduler is a no-op
        // unless the user has explicitly opted into at least one Suite service.
        NativePushRegistrar.schedule(getApplicationContext());
        NativeSuiteNotificationRegistrar.schedule(getApplicationContext());
    }

    @Override public void onMessageReceived(RemoteMessage message) {
        super.onMessageReceived(message);
        Map<String, String> data = message.getData();
        if (data == null || data.isEmpty()) return;
        if (SuiteNotificationContract.TYPE.equals(data.get("type"))) {
            handleSuiteServiceNotification(data);
            return;
        }
        String type = data.get("type");
        String callId = data.get("call_id");
        String eventId = data.get("event_id");
        long expiresAt;
        try { expiresAt = Long.parseLong(data.getOrDefault("expires_at", "0")); }
        catch (NumberFormatException ignored) { return; }
        if (callId == null || !callId.matches("^[A-Za-z0-9_-]{20,80}$") ||
            eventId == null || !eventId.matches("^[A-Za-z0-9_-]{16,96}$")) return;
        long now = System.currentTimeMillis() / 1000L;
        if (expiresAt <= now || expiresAt > now + 90L) return;

        if ("call_stopped".equals(type)) {
            NativeCallAlertService.stopCall(getApplicationContext(), callId);
            // "answered" only ends the ringing phase. Any later authoritative
            // server stop reason also releases an active native media lease.
            String reason = data.getOrDefault("reason", "ended");
            if (!"answered".equals(reason)) {
                NativeCallMediaSessionService.stop(getApplicationContext(), callId);
            }
            return;
        }
        if (!"incoming_call".equals(type)) return;
        // FCM may downgrade HIGH to NORMAL. Only the documented high-priority
        // exemption permits starting a foreground service from a background
        // process; the notification remains the fallback if that is unavailable.
        boolean highPriority = message.getPriority() == RemoteMessage.PRIORITY_HIGH;
        NativeCallAlertService.startCall(getApplicationContext(), callId, eventId, expiresAt, highPriority);
    }

    private synchronized void handleSuiteServiceNotification(Map<String, String> data) {
        String service = data.get("service");
        String event = data.get("event_type");
        String eventId = data.get("event_id");
        long expiresAt;
        try { expiresAt = Long.parseLong(data.getOrDefault("expires_at", "0")); }
        catch (NumberFormatException ignored) { return; }
        SuiteNotificationContract.Entry entry = SuiteNotificationContract.lookup(service, event);
        long now = System.currentTimeMillis() / 1000L;
        if (data.size() != 5 || !data.keySet().containsAll(java.util.Arrays.asList("type", "service", "event_type", "event_id", "expires_at")) ||
            entry == null || eventId == null || !SuiteNotificationContract.EVENT_ID.matcher(eventId).matches() ||
            expiresAt <= now || expiresAt > now + SuiteNotificationContract.MAX_TTL_SECONDS) return;
        NativeSuiteNotificationRegistrar.acknowledge(this, service, eventId, expiresAt, "received");
        if (android.os.Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED) return;
        if (!NativeCallAlertService.notificationsEnabled(this)) return;

        android.content.SharedPreferences prefs = getSharedPreferences("ness_suite_native_alert_dedupe_v2", MODE_PRIVATE);
        String key = "event_" + eventId;
        long deliveredAt = prefs.getLong(key, 0L);
        if (deliveredAt > now - SuiteNotificationContract.MAX_TTL_SECONDS) return;
        if (SuiteNotificationPresenter.show(this, eventId, service, expiresAt, entry)) {
            prefs.edit().putLong(key, now).apply();
            // SharedPreferences iteration order is unspecified. Prune by timestamp,
            // not iteration order, so a burst cannot evict recent replay guards.
            java.util.List<java.util.Map.Entry<String, ?>> entries = new java.util.ArrayList<>(prefs.getAll().entrySet());
            entries.removeIf(item -> !item.getKey().startsWith("event_") || !(item.getValue() instanceof Long));
            entries.sort(java.util.Comparator.comparingLong(item -> (Long) item.getValue()));
            if (entries.size() > 128) {
                android.content.SharedPreferences.Editor editor = prefs.edit();
                for (int i = 0; i < entries.size() - 128; i++) editor.remove(entries.get(i).getKey());
                editor.apply();
            }
        }
    }
}
