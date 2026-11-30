package network.privateness.nesssuite;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Clears pre-Android-O fallback call notifications at their server expiry. */
public final class CallAlertExpiryReceiver extends BroadcastReceiver {
    static final String ACTION_EXPIRE = "network.privateness.nesssuite.CALL_ALERT_EXPIRE";

    @Override public void onReceive(Context context, Intent intent) {
        if (intent == null || !ACTION_EXPIRE.equals(intent.getAction())) return;
        String callId = intent.getStringExtra("call_id");
        if (callId == null || !callId.matches("^[A-Za-z0-9_-]{20,80}$")) return;
        NativeCallAlertService.stopCall(context, callId);
    }
}
