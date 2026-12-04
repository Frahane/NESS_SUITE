package network.privateness.nesssuite;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import androidx.core.app.NotificationCompat;

/** Presents allowlisted, content-minimal service alerts; payload text is never displayed. */
final class SuiteNotificationPresenter {
    static void ensureChannel(Context c, SuiteNotificationContract.Entry entry) {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager manager = c.getSystemService(NotificationManager.class);
            if (manager == null || manager.getNotificationChannel(entry.channelId) != null) return;
            NotificationChannel channel = new NotificationChannel(entry.channelId, entry.channelName, NotificationManager.IMPORTANCE_DEFAULT);
            channel.setDescription("Service alerts for " + entry.channelName + ". Manage this product independently in Android notification settings.");
            channel.setShowBadge(true);
            manager.createNotificationChannel(channel);
        }
    }
    static boolean show(Context c, String eventId, String service, long expiresAt, SuiteNotificationContract.Entry entry) {
        ensureChannel(c, entry);
        NotificationManager manager = (NotificationManager)c.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null || !manager.areNotificationsEnabled()) return false;
        Intent open = new Intent(c, MainActivity.class).setAction("ness_suite_service_alert")
            .setData(android.net.Uri.parse("nesssuite://service-alert/" + eventId))
            .putExtra("suite_notification_route", entry.route)
            .putExtra("suite_notification_service", service)
            .putExtra("suite_notification_event_id", eventId)
            .putExtra("suite_notification_expires_at", expiresAt)
            .setFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        int notificationId = stableNotificationId(eventId);
        PendingIntent pi = PendingIntent.getActivity(c, notificationId, open,
            PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_IMMUTABLE : 0));
        Notification n = new NotificationCompat.Builder(c, entry.channelId)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle(entry.title).setContentText(entry.body)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(entry.body))
            .setContentIntent(pi).setAutoCancel(true).setOnlyAlertOnce(true)
            .setCategory(NotificationCompat.CATEGORY_STATUS).setPriority(NotificationCompat.PRIORITY_DEFAULT).build();
        try {
            manager.notify(notificationId, n);
            return true;
        } catch (RuntimeException error) {
            return false;
        }
    }

    private static int stableNotificationId(String eventId) {
        try {
            byte[] digest = java.security.MessageDigest.getInstance("SHA-256").digest(eventId.getBytes(java.nio.charset.StandardCharsets.US_ASCII));
            int value = ((digest[0] & 0x7f) << 24) | ((digest[1] & 0xff) << 16) | ((digest[2] & 0xff) << 8) | (digest[3] & 0xff);
            return value == 0 ? 1 : value;
        } catch (java.security.GeneralSecurityException error) {
            return (eventId.hashCode() & 0x7fffffff) == 0 ? 1 : (eventId.hashCode() & 0x7fffffff);
        }
    }
    private SuiteNotificationPresenter() {}
}
