package com.lynvia.app;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;

/**
 * 24/7 behaviour: after reboot, restart the Lynvia service so the phone
 * rejoins the paired PC by itself. If the microphone permission is missing
 * the OS will not let us start a microphone foreground service, so we post
 * an honest "tap to resume" notification instead of pretending.
 */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent intent) {
        boolean micGranted = ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED;
        if (micGranted) {
            try {
                Intent svc = new Intent(ctx, LynviaService.class);
                if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(svc);
                else ctx.startService(svc);
                return;
            } catch (Exception ignored) {
                // fall through to notification
            }
        }
        NotificationManager nm = (NotificationManager)
                ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        if (Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(new NotificationChannel(
                    LynviaService.CHANNEL_ID, "Lynvia link",
                    NotificationManager.IMPORTANCE_LOW));
        }
        Intent open = new Intent(ctx, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(ctx, 0, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification n = new Notification.Builder(ctx, LynviaService.CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_stat_lynvia)
                .setContentTitle("Lynvia")
                .setContentText("Tap to resume the link to your PC")
                .setContentIntent(pi)
                .setAutoCancel(true)
                .build();
        try { nm.notify(4782, n); } catch (Exception ignored) {}
    }
}
