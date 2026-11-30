package network.privateness.nesssuite;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Notification actions only hand control to authenticated NESS Voice UI. */
public final class CallActionReceiver extends BroadcastReceiver {
    static final String ACTION_ANSWER = "network.privateness.nesssuite.CALL_ANSWER";
    static final String ACTION_DECLINE = "network.privateness.nesssuite.CALL_DECLINE";
    static final String ACTION_OPEN = "network.privateness.nesssuite.CALL_OPEN";

    @Override public void onReceive(Context context, Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        String callId = intent.getStringExtra("call_id");
        String eventId = intent.getStringExtra("event_id");
        long expiresAt = intent.getLongExtra("expires_at", 0L);
        if (callId == null || !callId.matches("^[A-Za-z0-9_-]{20,80}$")) return;
        if (ACTION_ANSWER.equals(action) || ACTION_DECLINE.equals(action)) {
            NativeCallAlertService.stopCall(context, callId);
        }
        String nativeAction = ACTION_ANSWER.equals(action) ? "answer" :
            ACTION_DECLINE.equals(action) ? "decline" : "open";
        Intent launch = new Intent(context, MainActivity.class);
        launch.setAction("network.privateness.nesssuite.OPEN_VOICE_CALL");
        launch.putExtra("native_action", nativeAction);
        launch.putExtra("call_id", callId);
        launch.putExtra("event_id", eventId == null ? "" : eventId);
        launch.putExtra("expires_at", expiresAt);
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        try { context.startActivity(launch); } catch (RuntimeException ignored) { }
    }
}
