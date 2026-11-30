package network.privateness.nesssuite;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;

import java.util.regex.Pattern;

/**
 * Keeps the NESS SUITE process eligible to continue an already-authorized WebView
 * WebRTC media session while the Activity is backgrounded. It does NOT own RTP,
 * capture audio, accept calls, or assert that media is healthy.
 *
 * The JS WebRTC engine renews a short lease. If its control loop disappears, the
 * service removes its foreground notification instead of remaining indefinitely.
 */
public final class NativeCallMediaSessionService extends Service {
    private static final String ACTION_START = "network.privateness.nesssuite.MEDIA_START";
    private static final String ACTION_RENEW = "network.privateness.nesssuite.MEDIA_RENEW";
    private static final String ACTION_STOP = "network.privateness.nesssuite.MEDIA_STOP";
    private static final String CHANNEL_ID = "ness_voice_active_media_v1";
    private static final int NOTIFICATION_ID = 7304;
    private static final long LEASE_MS = 60_000L;
    private static final Pattern CALL_ID = Pattern.compile("^[A-Za-z0-9_-]{20,80}$");

    private static volatile String activeCallId;
    private static volatile long lastLeaseElapsed;
    private static volatile String state = "inactive";
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable leaseExpiry = this::expireLease;

    public static boolean start(Context context, String callId) {
        if (!validCallId(callId) || context == null) return false;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
            context.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            state = "permission_denied";
            return false;
        }
        Intent intent = new Intent(context, NativeCallMediaSessionService.class)
            .setAction(ACTION_START).putExtra("call_id", callId);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) context.startForegroundService(intent);
            else context.startService(intent);
            return true; // Request accepted; diagnostics report the service's actual state.
        } catch (RuntimeException error) {
            state = "start_rejected";
            return false;
        }
    }

    public static boolean renew(Context context, String callId) {
        if (!validCallId(callId) || context == null || !callId.equals(activeCallId)) return false;
        Intent intent = new Intent(context, NativeCallMediaSessionService.class)
            .setAction(ACTION_RENEW).putExtra("call_id", callId);
        try {
            context.startService(intent);
            return true;
        } catch (RuntimeException error) {
            state = "renew_rejected";
            return false;
        }
    }

    public static void stop(Context context, String callId) {
        if (!validCallId(callId) || context == null) return;
        Intent intent = new Intent(context, NativeCallMediaSessionService.class)
            .setAction(ACTION_STOP).putExtra("call_id", callId);
        try { context.startService(intent); } catch (RuntimeException ignored) {
            // Service may already have been destroyed by the OS.
        }
    }

    public static boolean hasActiveSession() {
        return "active".equals(state) && activeCallId != null;
    }

    public static String diagnosticsState() {
        return state;
    }

    private static boolean validCallId(String value) {
        return value != null && CALL_ID.matcher(value).matches();
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null || intent.getAction() == null) {
            if (activeCallId == null) stopSelfResult(startId);
            return START_NOT_STICKY;
        }
        String action = intent.getAction();
        String callId = intent.getStringExtra("call_id");
        if (!validCallId(callId)) {
            if (activeCallId == null) stopSelfResult(startId);
            return START_NOT_STICKY;
        }
        if (ACTION_STOP.equals(action)) {
            if (callId.equals(activeCallId)) stopSession();
            return START_NOT_STICKY;
        }
        if (ACTION_RENEW.equals(action)) {
            if (callId.equals(activeCallId) && hasActiveSession()) renewLease();
            return START_NOT_STICKY;
        }
        if (!ACTION_START.equals(action)) {
            if (activeCallId == null) stopSelfResult(startId);
            return START_NOT_STICKY;
        }
        if (activeCallId != null && !activeCallId.equals(callId)) {
            // Never let a conflicting/replayed START stop or downgrade the
            // already-running foreground service for a different valid call.
            return START_NOT_STICKY;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
            checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            state = "permission_denied";
            stopSelfResult(startId);
            return START_NOT_STICKY;
        }

        activeCallId = callId;
        try {
            Notification notification = buildNotification();
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                int types = ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK |
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
                startForeground(NOTIFICATION_ID, notification, types);
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
            } else {
                startForeground(NOTIFICATION_ID, notification);
            }
            state = "active";
            renewLease();
        } catch (RuntimeException error) {
            state = "start_failed";
            activeCallId = null;
            handler.removeCallbacks(leaseExpiry);
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelfResult(startId);
        }
        return START_NOT_STICKY;
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) return;
        NotificationChannel channel = new NotificationChannel(
            CHANNEL_ID, "NESS Voice active call", NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("Ongoing media session indicator. Sound and call alerts use a separate channel.");
        channel.setSound(null, null);
        channel.enableVibration(false);
        channel.setShowBadge(false);
        manager.createNotificationChannel(channel);
    }

    private Notification buildNotification() {
        Intent open = new Intent(this, MainActivity.class)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pending = PendingIntent.getActivity(this, 7304, open,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
            ? new Notification.Builder(this, CHANNEL_ID)
            : new Notification.Builder(this);
        return builder.setSmallIcon(android.R.drawable.sym_call_outgoing)
            .setContentTitle("NESS Voice call in progress")
            .setContentText("Keep this notification visible while the encrypted call is active.")
            .setCategory(Notification.CATEGORY_CALL)
            .setContentIntent(pending)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .build();
    }

    private void renewLease() {
        lastLeaseElapsed = SystemClock.elapsedRealtime();
        handler.removeCallbacks(leaseExpiry);
        handler.postDelayed(leaseExpiry, LEASE_MS);
    }

    private void expireLease() {
        if (activeCallId == null) return;
        long elapsed = SystemClock.elapsedRealtime() - lastLeaseElapsed;
        if (elapsed < LEASE_MS) {
            handler.postDelayed(leaseExpiry, LEASE_MS - elapsed);
            return;
        }
        state = "lease_expired";
        stopSession();
    }

    private void stopSession() {
        handler.removeCallbacks(leaseExpiry);
        activeCallId = null;
        lastLeaseElapsed = 0L;
        state = "inactive";
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    @Override
    public void onDestroy() {
        handler.removeCallbacks(leaseExpiry);
        if (activeCallId != null) {
            activeCallId = null;
            lastLeaseElapsed = 0L;
            if (!"lease_expired".equals(state) && !"start_failed".equals(state)) state = "process_stopped";
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }
}
