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
 * Android foreground lifetime for a LiveKit JS media session running in the
 * trusted NESS Voice WebView. It owns no network media and grants no authority;
 * the browser SDK and NESS server remain the only media/authentication path.
 * A 60-second lease prevents an orphan foreground service from surviving a
 * frozen/killed WebView. Renewal is accepted only for the active conference ID.
 */
public final class NativeConferenceMediaSessionService extends Service {
    private static final String ACTION_START = "network.privateness.nesssuite.CONFERENCE_MEDIA_START";
    private static final String ACTION_RENEW = "network.privateness.nesssuite.CONFERENCE_MEDIA_RENEW";
    private static final String ACTION_STOP = "network.privateness.nesssuite.CONFERENCE_MEDIA_STOP";
    private static final String CHANNEL_ID = "ness_voice_conference_media_v1";
    private static final int NOTIFICATION_ID = 7312;
    private static final long LEASE_MS = 60_000L;
    private static final Pattern CONFERENCE_ID = Pattern.compile("^[A-Za-z0-9_-]{20,64}$");

    private static volatile String activeConferenceId;
    private static volatile long lastLeaseElapsed;
    private static volatile String state = "inactive";
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable leaseExpiry = this::expireLease;

    public static boolean start(Context context, String conferenceId) {
        if (context == null || !validId(conferenceId)) return false;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
            context.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            state = "permission_denied";
            return false;
        }
        if (activeConferenceId != null && !activeConferenceId.equals(conferenceId)) return false;
        activeConferenceId = conferenceId;
        state = "start_requested";
        Intent intent = new Intent(context, NativeConferenceMediaSessionService.class)
            .setAction(ACTION_START).putExtra("conference_id", conferenceId);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) context.startForegroundService(intent);
            else context.startService(intent);
            return true;
        } catch (RuntimeException error) {
            state = "start_rejected";
            activeConferenceId = null;
            return false;
        }
    }

    public static boolean renew(Context context, String conferenceId) {
        if (context == null || !validId(conferenceId) || !conferenceId.equals(activeConferenceId) ||
            !"active".equals(state)) return false;
        Intent intent = new Intent(context, NativeConferenceMediaSessionService.class)
            .setAction(ACTION_RENEW).putExtra("conference_id", conferenceId);
        try {
            context.startService(intent);
            return true;
        } catch (RuntimeException error) {
            state = "renew_rejected";
            return false;
        }
    }

    public static void stop(Context context, String conferenceId) {
        if (context == null || !validId(conferenceId)) return;
        Intent intent = new Intent(context, NativeConferenceMediaSessionService.class)
            .setAction(ACTION_STOP).putExtra("conference_id", conferenceId);
        try { context.startService(intent); } catch (RuntimeException ignored) {
            // The operating system may already have terminated the service.
        }
    }

    public static String diagnosticsState() { return state; }
    public static boolean hasActiveSession() {
        return activeConferenceId != null && "active".equals(state);
    }
    public static void stopActive(Context context) {
        if (context == null || activeConferenceId == null) return;
        try { context.stopService(new Intent(context, NativeConferenceMediaSessionService.class)); }
        catch (RuntimeException ignored) { /* Process/service teardown is already underway. */ }
    }
    private static boolean validId(String value) { return value != null && CONFERENCE_ID.matcher(value).matches(); }

    @Override public void onCreate() {
        super.onCreate();
        createChannel();
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null || intent.getAction() == null) {
            if (activeConferenceId == null) stopSelfResult(startId);
            return START_NOT_STICKY;
        }
        String action = intent.getAction();
        String conferenceId = intent.getStringExtra("conference_id");
        if (!validId(conferenceId)) {
            if (activeConferenceId == null) stopSelfResult(startId);
            return START_NOT_STICKY;
        }
        if (ACTION_STOP.equals(action)) {
            if (conferenceId.equals(activeConferenceId)) stopSession();
            return START_NOT_STICKY;
        }
        if (ACTION_RENEW.equals(action)) {
            if (conferenceId.equals(activeConferenceId) && "active".equals(state)) renewLease();
            return START_NOT_STICKY;
        }
        if (!ACTION_START.equals(action) ||
            (activeConferenceId != null && !activeConferenceId.equals(conferenceId))) {
            return START_NOT_STICKY;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
            checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            state = "permission_denied";
            stopSession();
            return START_NOT_STICKY;
        }
        activeConferenceId = conferenceId;
        try {
            Notification notification = buildNotification();
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                startForeground(NOTIFICATION_ID, notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE | ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                // API 29 predates FOREGROUND_SERVICE_TYPE_MICROPHONE (API 30).
                // Use the manifest declaration rather than incorrectly labelling
                // a microphone session as media playback only. API 30+ explicitly
                // requests microphone capture and remote audio playback.
                startForeground(NOTIFICATION_ID, notification);
            } else {
                startForeground(NOTIFICATION_ID, notification);
            }
            state = "active";
            renewLease();
        } catch (RuntimeException error) {
            state = "start_failed";
            stopSession();
        }
        return START_NOT_STICKY;
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) return;
        NotificationChannel channel = new NotificationChannel(CHANNEL_ID,
            "NESS Voice conference audio", NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("Ongoing group audio session. Stop audio from the NESS Voice room.");
        channel.setSound(null, null);
        channel.enableVibration(false);
        channel.setShowBadge(false);
        manager.createNotificationChannel(channel);
    }

    private Notification buildNotification() {
        Intent open = new Intent(this, MainActivity.class)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pending = PendingIntent.getActivity(this, NOTIFICATION_ID, open,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
            ? new Notification.Builder(this, CHANNEL_ID) : new Notification.Builder(this);
        return builder.setSmallIcon(android.R.drawable.sym_call_incoming)
            .setContentTitle("NESS Voice conference active")
            .setContentText("Encrypted group audio is active. Manage your microphone in NESS Voice.")
            .setCategory(Notification.CATEGORY_CALL)
            .setContentIntent(pending)
            .setOngoing(true).setOnlyAlertOnce(true).setShowWhen(false).build();
    }

    private void renewLease() {
        lastLeaseElapsed = SystemClock.elapsedRealtime();
        handler.removeCallbacks(leaseExpiry);
        handler.postDelayed(leaseExpiry, LEASE_MS);
    }

    private void expireLease() {
        if (activeConferenceId == null) return;
        long elapsed = SystemClock.elapsedRealtime() - lastLeaseElapsed;
        if (elapsed < LEASE_MS) {
            handler.postDelayed(leaseExpiry, LEASE_MS - elapsed);
            return;
        }
        String expiredConference = activeConferenceId;
        state = "lease_expired";
        // Ask the trusted WebView to stop its LocalAudioTrack before tearing down
        // the Android foreground lifetime. The server-side member lease and room
        // epoch fence remain the independent remote-side safety boundary.
        MainActivity.onConferenceMediaLeaseExpired(expiredConference);
        stopSession();
    }

    private void stopSession() {
        handler.removeCallbacks(leaseExpiry);
        activeConferenceId = null;
        lastLeaseElapsed = 0L;
        if (!"permission_denied".equals(state) && !"start_failed".equals(state) &&
            !"lease_expired".equals(state)) state = "inactive";
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    @Override public void onDestroy() {
        handler.removeCallbacks(leaseExpiry);
        if (activeConferenceId != null) {
            activeConferenceId = null;
            lastLeaseElapsed = 0L;
            if (!"lease_expired".equals(state) && !"start_failed".equals(state)) state = "process_stopped";
        }
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
