package network.privateness.nesssuite;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Person;
import android.app.Service;
import android.app.ServiceInfo;
import android.content.Context;
import android.graphics.BitmapFactory;
import android.content.Intent;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.Manifest;
import android.content.pm.PackageManager;
import java.util.UUID;

/** Repeating native incoming-call alert. It never accepts/rejects or bills a call. */
public final class NativeCallAlertService extends Service {
    static final String CHANNEL_ID = "ness_voice_calls_v1";
    private static final int NOTIFICATION_ID = 8401;
    private static final String ACTION_START = "network.privateness.nesssuite.ALERT_START";
    private static final String ACTION_STOP = "network.privateness.nesssuite.ALERT_STOP";
    private static final Handler HANDLER = new Handler(Looper.getMainLooper());
    private static volatile String activeCallId;
    private static volatile boolean playerActive;
    static boolean isPlayerActive() { return playerActive; }
    private MediaPlayer player;
    private AudioManager audioManager;
    private AudioFocusRequest audioFocusRequest;
    private boolean audioFocusGranted;
    private boolean mediaPrepared;
    private Runnable expiryRunnable;
    private long activeExpiryMs;
    private PowerManager.WakeLock callWakeLock;
    private final AudioManager.OnAudioFocusChangeListener focusChangeListener = this::onAudioFocusChanged;

    static void ensureChannel(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null || manager.getNotificationChannel(CHANNEL_ID) != null) return;
        Uri ringtone = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE);
        AudioAttributes attributes = new AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build();
        NotificationChannel channel = new NotificationChannel(CHANNEL_ID, "NESS Voice calls", NotificationManager.IMPORTANCE_HIGH);
        channel.setDescription("Incoming private NESS Voice calls. You control sound, vibration and interruption preferences here.");
        channel.setSound(ringtone, attributes);
        channel.enableVibration(true);
        channel.setVibrationPattern(new long[]{0, 450, 160, 450, 900});
        channel.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        manager.createNotificationChannel(channel);
    }

    static boolean notificationsEnabled(Context context) {
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null || !manager.areNotificationsEnabled()) return false;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = manager.getNotificationChannel(CHANNEL_ID);
            return channel == null || channel.getImportance() != NotificationManager.IMPORTANCE_NONE;
        }
        return true;
    }

    static boolean canUseFullScreenIntent(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.UPSIDE_DOWN_CAKE) return true;
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        return manager != null && manager.canUseFullScreenIntent();
    }

    static boolean channelSoundEnabled(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return true;
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        NotificationChannel channel = manager == null ? null : manager.getNotificationChannel(CHANNEL_ID);
        return channel != null && channel.getImportance() != NotificationManager.IMPORTANCE_NONE && channel.getSound() != null;
    }

    static boolean channelVibrationEnabled(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return true;
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        NotificationChannel channel = manager == null ? null : manager.getNotificationChannel(CHANNEL_ID);
        return channel != null && channel.getImportance() != NotificationManager.IMPORTANCE_NONE && channel.shouldVibrate();
    }

    static String channelImportance(Context context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return "high";
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        NotificationChannel channel = manager == null ? null : manager.getNotificationChannel(CHANNEL_ID);
        if (channel == null) return "unknown";
        if (channel.getImportance() == NotificationManager.IMPORTANCE_NONE) return "none";
        if (channel.getImportance() <= NotificationManager.IMPORTANCE_MIN) return "min";
        if (channel.getImportance() <= NotificationManager.IMPORTANCE_LOW) return "low";
        if (channel.getImportance() == NotificationManager.IMPORTANCE_DEFAULT) return "default";
        return "high";
    }

    static void startCall(Context context, String callId, String eventId, long expiresAtSeconds, boolean highPriority) {
        ensureChannel(context);
        if (!notificationsEnabled(context)) return;
        long expiresMs = expiresAtSeconds * 1000L;
        long now = System.currentTimeMillis();
        if (expiresMs <= now || expiresMs > now + 90_000L) return;
        Intent intent = new Intent(context, NativeCallAlertService.class).setAction(ACTION_START)
            .putExtra("call_id", callId).putExtra("event_id", eventId).putExtra("expires_at", expiresMs)
            .putExtra("high_priority", highPriority);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && highPriority) context.startForegroundService(intent);
            else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                // The non-high path must not launch a background FGS. Show the
                // call notification only; its channel controls one-shot sound.
                context.startService(intent);
            } else context.startService(intent);
        } catch (RuntimeException denied) {
            postNotificationFallback(context, callId, eventId, expiresMs);
        }
    }

    static void stopCall(Context context, String callId) {
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager != null) manager.cancel("ness-voice-call-" + callId, 0);
        if (callId != null && callId.equals(activeCallId)) {
            Intent stop = new Intent(context, NativeCallAlertService.class).setAction(ACTION_STOP).putExtra("call_id", callId);
            try { context.startService(stop); }
            catch (RuntimeException denied) { context.stopService(new Intent(context, NativeCallAlertService.class)); }
        }
    }

    static boolean startPayloadFromBridge(Context context, String callId, String eventId, long expiresAtMs) {
        // Push-only start is intentional: page JavaScript cannot fabricate a
        // push invitation or bypass the server's call-inbox authorization.
        return false;
    }

    static boolean stopPayloadFromBridge(Context context, String callId) {
        stopCall(context, callId);
        return true;
    }

    private static void postNotificationFallback(Context context, String callId, String eventId, long expiresMs) {
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null || !notificationsEnabled(context)) return;
        Notification notification = buildCallNotification(context, callId, eventId, expiresMs, false);
        manager.notify("ness-voice-call-" + callId, 0, notification);
    }

    private static Notification buildCallNotification(Context context, String callId, String eventId, long expiresMs, boolean silentServiceNotification) {
        Intent answerIntent = new Intent(context, CallActionReceiver.class).setAction(CallActionReceiver.ACTION_ANSWER)
            .putExtra("call_id", callId).putExtra("event_id", eventId).putExtra("expires_at", expiresMs / 1000L);
        Intent declineIntent = new Intent(context, CallActionReceiver.class).setAction(CallActionReceiver.ACTION_DECLINE)
            .putExtra("call_id", callId).putExtra("event_id", eventId).putExtra("expires_at", expiresMs / 1000L);
        Intent openIntent = new Intent(context, CallActionReceiver.class).setAction(CallActionReceiver.ACTION_OPEN)
            .putExtra("call_id", callId).putExtra("event_id", eventId).putExtra("expires_at", expiresMs / 1000L);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;
        PendingIntent answer = PendingIntent.getBroadcast(context, requestCode(callId, 1), answerIntent, flags);
        PendingIntent decline = PendingIntent.getBroadcast(context, requestCode(callId, 2), declineIntent, flags);
        PendingIntent open = PendingIntent.getBroadcast(context, requestCode(callId, 3), openIntent, flags);
        Notification.Builder builder = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
            ? new Notification.Builder(context, CHANNEL_ID) : new Notification.Builder(context);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && silentServiceNotification) builder.setSilent(true);
        builder.setSmallIcon(R.drawable.ness_voice_notification_small)
            .setLargeIcon(BitmapFactory.decodeResource(context.getResources(), R.drawable.ness_voice_notification_large))
            .setContentTitle("Incoming NESS Voice call")
            .setContentText("Open NESS Voice to verify and answer this private invitation.")
            .setCategory(Notification.CATEGORY_CALL)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setAutoCancel(false)
            .setContentIntent(open);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder.setTimeoutAfter(Math.max(1L, expiresMs - System.currentTimeMillis()));
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            Person caller = new Person.Builder().setName("NESS Voice caller").setImportant(true).build();
            builder.setStyle(Notification.CallStyle.forIncomingCall(caller, decline, answer));
        } else {
            builder.addAction(new Notification.Action.Builder(android.R.drawable.ic_menu_close_clear_cancel, "Decline", decline).build());
            builder.addAction(new Notification.Action.Builder(android.R.drawable.ic_menu_call, "Answer", answer).build());
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) builder.setColor(0xff176b52);
            builder.setPriority(Notification.PRIORITY_MAX);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && canUseFullScreenIntent(context)) {
            builder.setFullScreenIntent(fullScreenIntent(context, callId, eventId, expiresMs), true);
        } else if (!silentServiceNotification) {
            // On pre-O Android the fallback notification owns the one-shot
            // channel sound. The foreground-service notification remains
            // silent because the looping MediaPlayer is the sole ringtone.
            Uri legacySound = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE);
            if (legacySound != null) builder.setSound(legacySound);
            builder.setVibrate(new long[]{0, 450, 160, 450, 900});
        }
        return builder.build();
    }

    private static void scheduleLegacyNotificationExpiry(Context context, String callId, long expiresMs) {
        AlarmManager alarms = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (alarms == null) return;
        Intent intent = new Intent(context, CallAlertExpiryReceiver.class)
            .setAction(CallAlertExpiryReceiver.ACTION_EXPIRE)
            .putExtra("call_id", callId);
        PendingIntent pending = PendingIntent.getBroadcast(context, requestCode(callId, 5), intent,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        try { alarms.set(AlarmManager.RTC_WAKEUP, expiresMs, pending); }
        catch (RuntimeException ignored) { /* Notification remains user-dismissable if system alarms are unavailable. */ }
    }

    private static PendingIntent fullScreenIntent(Context context, String callId, String eventId, long expiresMs) {
        String nonce = UUID.randomUUID().toString().replace("-", "");
        String record = eventId + "|" + expiresMs + "|" + nonce;
        context.getSharedPreferences("ness_native_fullscreen_wake_v1", Context.MODE_PRIVATE)
            .edit().putString("call_" + callId, record).commit();
        Intent intent = new Intent(context, MainActivity.class)
            .putExtra("native_action", "open").putExtra("call_id", callId)
            .putExtra("event_id", eventId).putExtra("expires_at", expiresMs / 1000L)
            .putExtra("native_wake_nonce", nonce)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        return PendingIntent.getActivity(context, requestCode(callId, 4), intent,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_ONE_SHOT);
    }

    static boolean consumeFullScreenWakeIntent(Context context, Intent intent) {
        if (intent == null) return false;
        String callId = intent.getStringExtra("call_id");
        String eventId = intent.getStringExtra("event_id");
        String nonce = intent.getStringExtra("native_wake_nonce");
        long expiresMs = intent.getLongExtra("expires_at", 0L) * 1000L;
        if (callId == null || eventId == null || nonce == null || !nonce.matches("^[a-f0-9]{32}$") ||
            expiresMs <= System.currentTimeMillis() || expiresMs > System.currentTimeMillis() + 90_000L) return false;
        android.content.SharedPreferences prefs = context.getSharedPreferences("ness_native_fullscreen_wake_v1", Context.MODE_PRIVATE);
        String expected = eventId + "|" + expiresMs + "|" + nonce;
        String stored = prefs.getString("call_" + callId, null);
        if (!expected.equals(stored)) return false;
        return prefs.edit().remove("call_" + callId).commit();
    }

    private static int requestCode(String callId, int action) { return 31 * callId.hashCode() + action; }

    @Override public void onCreate() { super.onCreate(); ensureChannel(this); }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null) { stopSelf(startId); return START_NOT_STICKY; }
        if (ACTION_STOP.equals(intent.getAction())) {
            String requested = intent.getStringExtra("call_id");
            if (requested == null || requested.equals(activeCallId)) stopNow();
            return START_NOT_STICKY;
        }
        if (!ACTION_START.equals(intent.getAction())) { stopSelf(startId); return START_NOT_STICKY; }
        String callId = intent.getStringExtra("call_id");
        String eventId = intent.getStringExtra("event_id");
        long expiresMs = intent.getLongExtra("expires_at", 0L);
        boolean highPriority = intent.getBooleanExtra("high_priority", false);
        if (callId == null || !callId.matches("^[A-Za-z0-9_-]{20,80}$") || eventId == null ||
            !eventId.matches("^[A-Za-z0-9_-]{16,96}$") || expiresMs <= System.currentTimeMillis() ||
            expiresMs > System.currentTimeMillis() + 90_000L || !notificationsEnabled(this)) {
            stopSelf(startId); return START_NOT_STICKY;
        }
        if (!highPriority && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && !isAppForeground()) {
            // Avoid prohibited background foreground-service starts after a
            // FCM priority downgrade. Fall back to a normal user-visible call notification.
            postNotificationFallback(this, callId, eventId, expiresMs);
            stopSelf(startId); return START_NOT_STICKY;
        }
        if (callId.equals(activeCallId)) return START_STICKY;
        stopPlayer();
        activeCallId = callId;
        activeExpiryMs = expiresMs;
        Notification notification = buildCallNotification(this, callId, eventId, expiresMs, true);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
            } else startForeground(NOTIFICATION_ID, notification);
            // FCM's high-priority delivery wakes the process briefly. Hold a
            // bounded partial wake lock only for this short incoming-call alert
            // window so audio preparation and notification actions can finish.
            acquireCallWakeLock(expiresMs);
        } catch (RuntimeException denied) {
            activeCallId = null;
            stopSelf(startId);
            postNotificationFallback(this, callId, eventId, expiresMs);
            return START_NOT_STICKY;
        }
        startRingtoneFromUserChannel();
        expiryRunnable = this::stopNow;
        HANDLER.postDelayed(expiryRunnable, Math.max(1L, expiresMs - System.currentTimeMillis()));
        return START_NOT_STICKY;
    }

    private void startRingtoneFromUserChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            AudioManager legacyAudio = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
            if (legacyAudio == null || legacyAudio.getRingerMode() != AudioManager.RINGER_MODE_NORMAL) return;
            Uri defaultRingtone = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE);
            if (defaultRingtone == null) return;
            try {
                player = new MediaPlayer();
                AudioAttributes attributes = new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build();
                player.setAudioAttributes(attributes);
                if (!requestRingtoneAudioFocus(attributes)) { stopPlayer(); return; }
                player.setDataSource(this, defaultRingtone);
                player.setLooping(true);
                player.setOnErrorListener((mp, what, extra) -> { stopNow(); return true; });
                MediaPlayer preparedPlayer = player;
                preparedPlayer.setOnPreparedListener(mp -> {
                    if (player != mp || activeCallId == null || activeExpiryMs <= System.currentTimeMillis()) {
                        try { mp.release(); } catch (RuntimeException ignored) { }
                        return;
                    }
                    mediaPrepared = true;
                    startPreparedPlayerIfAllowed(mp);
                });
                preparedPlayer.prepareAsync();
            } catch (Exception ignored) { stopPlayer(); }
            return;
        }
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        NotificationChannel channel = manager == null ? null : manager.getNotificationChannel(CHANNEL_ID);
        if (channel == null || channel.getImportance() == NotificationManager.IMPORTANCE_NONE || channel.getSound() == null) return;
        AudioManager audio = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (audio == null || audio.getRingerMode() != AudioManager.RINGER_MODE_NORMAL) return;
        if (Build.VERSION.SDK_INT >= 26 && !manager.areNotificationsEnabled()) return;
        try {
            player = new MediaPlayer();
            AudioAttributes attributes = new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build();
            player.setAudioAttributes(attributes);
            if (!requestRingtoneAudioFocus(attributes)) { stopPlayer(); return; }
            player.setDataSource(this, channel.getSound());
            player.setLooping(true);
            player.setOnErrorListener((mp, what, extra) -> { stopNow(); return true; });
            MediaPlayer preparedPlayer = player;
            preparedPlayer.setOnPreparedListener(mp -> {
                if (player != mp || activeCallId == null || activeExpiryMs <= System.currentTimeMillis()) {
                    try { mp.release(); } catch (RuntimeException ignored) { }
                    return;
                }
                mediaPrepared = true;
                startPreparedPlayerIfAllowed(mp);
            });
            preparedPlayer.prepareAsync();
        } catch (Exception ignored) { stopPlayer(); }
    }


    private boolean requestRingtoneAudioFocus(AudioAttributes attributes) {
        audioManager = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
        if (audioManager == null) return false;
        try {
            final int result;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                audioFocusRequest = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                    .setAudioAttributes(attributes)
                    .setAcceptsDelayedFocusGain(false)
                    .setWillPauseWhenDucked(true)
                    .setOnAudioFocusChangeListener(focusChangeListener, HANDLER)
                    .build();
                result = audioManager.requestAudioFocus(audioFocusRequest);
            } else {
                result = audioManager.requestAudioFocus(focusChangeListener, AudioManager.STREAM_RING,
                    AudioManager.AUDIOFOCUS_GAIN_TRANSIENT);
            }
            audioFocusGranted = result == AudioManager.AUDIOFOCUS_REQUEST_GRANTED;
            return audioFocusGranted;
        } catch (RuntimeException denied) {
            audioFocusGranted = false;
            return false;
        }
    }

    private void startPreparedPlayerIfAllowed(MediaPlayer candidate) {
        if (!audioFocusGranted || !mediaPrepared || candidate != player || activeCallId == null ||
            activeExpiryMs <= System.currentTimeMillis()) return;
        try {
            if (!candidate.isPlaying()) candidate.start();
            candidate.setVolume(1.0f, 1.0f);
            playerActive = true;
        } catch (RuntimeException failure) {
            stopNow();
        }
    }

    private void onAudioFocusChanged(int change) {
        if (change == AudioManager.AUDIOFOCUS_LOSS) {
            stopNow();
            return;
        }
        if (change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) {
            audioFocusGranted = false;
            if (player != null) {
                try { if (player.isPlaying()) player.pause(); } catch (RuntimeException ignored) { }
            }
            playerActive = false;
            return;
        }
        if (change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK) {
            if (player != null) {
                try { player.setVolume(0.20f, 0.20f); } catch (RuntimeException ignored) { }
            }
            return;
        }
        if (change == AudioManager.AUDIOFOCUS_GAIN) {
            audioFocusGranted = true;
            if (player != null) startPreparedPlayerIfAllowed(player);
        }
    }

    private boolean isAppForeground() {
        android.app.ActivityManager manager = (android.app.ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
        if (manager == null) return false;
        for (android.app.ActivityManager.RunningAppProcessInfo process : manager.getRunningAppProcesses()) {
            if (getPackageName().equals(process.processName)) {
                return process.importance == android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_FOREGROUND ||
                    process.importance == android.app.ActivityManager.RunningAppProcessInfo.IMPORTANCE_VISIBLE;
            }
        }
        return false;
    }

    private void acquireCallWakeLock(long expiresMs) {
        releaseCallWakeLock();
        PowerManager power = (PowerManager) getSystemService(Context.POWER_SERVICE);
        if (power == null) return;
        long timeout = Math.max(1000L, Math.min(90_000L, expiresMs - System.currentTimeMillis()));
        try {
            callWakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,
                getPackageName() + ":IncomingCallAlert");
            callWakeLock.setReferenceCounted(false);
            callWakeLock.acquire(timeout);
        } catch (RuntimeException denied) {
            releaseCallWakeLock();
        }
    }

    private void releaseCallWakeLock() {
        if (callWakeLock == null) return;
        try { if (callWakeLock.isHeld()) callWakeLock.release(); }
        catch (RuntimeException ignored) { }
        callWakeLock = null;
    }

    private void stopPlayer() {
        playerActive = false;
        mediaPrepared = false;
        audioFocusGranted = false;
        if (audioManager != null) {
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && audioFocusRequest != null) {
                    audioManager.abandonAudioFocusRequest(audioFocusRequest);
                } else {
                    audioManager.abandonAudioFocus(focusChangeListener);
                }
            } catch (RuntimeException ignored) { }
        }
        audioFocusRequest = null;
        audioManager = null;
        if (player != null) {
            try { if (player.isPlaying()) player.stop(); } catch (RuntimeException ignored) { }
            try { player.release(); } catch (RuntimeException ignored) { }
            player = null;
        }
    }

    private void stopNow() {
        if (expiryRunnable != null) HANDLER.removeCallbacks(expiryRunnable);
        expiryRunnable = null;
        stopPlayer();
        releaseCallWakeLock();
        activeCallId = null;
        activeExpiryMs = 0L;
        NotificationManager manager = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager != null) manager.cancel(NOTIFICATION_ID);
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    @Override public void onDestroy() {
        if (expiryRunnable != null) HANDLER.removeCallbacks(expiryRunnable);
        stopPlayer();
        releaseCallWakeLock();
        activeCallId = null;
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
