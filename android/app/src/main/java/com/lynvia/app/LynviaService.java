package com.lynvia.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

/**
 * Foreground service (microphone + media playback) so mic, speaker and
 * touchpad keep working with the screen off. Persistent notification shows
 * the real link status and a Stop action.
 */
public class LynviaService extends Service implements Engine.Listener {
    static final String CHANNEL_ID = "lynvia_link";
    static final String ACTION_STOP = "com.lynvia.app.STOP";
    private static final int NOTIF_ID = 4781;

    private Engine engine;
    private String lastText = "";

    @Override
    public void onCreate() {
        super.onCreate();
        engine = Engine.get(this);
        createChannel();
        startForegroundWithType(buildNotification(engine.statusText()));
        engine.addListener(this);
        engine.start();
        updateNotification();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            engine.stopAll();
            stopForeground(true);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!engine.isRunning()) engine.start();
        updateNotification();
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        if (engine != null) engine.removeListener(this);
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }

    private void startForegroundWithType(Notification n) {
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                int type = ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
                if (Build.VERSION.SDK_INT >= 30) {
                    type |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK;
                }
                startForeground(NOTIF_ID, n, type);
            } else {
                startForeground(NOTIF_ID, n);
            }
        } catch (Exception e) {
            // OS refused microphone FGS (e.g. started from boot before the
            // app was opened): run anyway and tell the user honestly.
            try { startForeground(NOTIF_ID, n); }
            catch (Exception ignored) {
                NotificationManager nm = getSystemService(NotificationManager.class);
                if (nm != null) {
                    try { nm.notify(4782, buildNotification(
                            "Tap to resume the link to your PC")); }
                    catch (Exception ignored2) {}
                }
            }
        }
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null && nm.getNotificationChannel(CHANNEL_ID) == null) {
                NotificationChannel ch = new NotificationChannel(
                        CHANNEL_ID, "Lynvia link", NotificationManager.IMPORTANCE_LOW);
                ch.setDescription("Shows whether your phone is linked to your PC");
                ch.setShowBadge(false);
                nm.createNotificationChannel(ch);
            }
        }
    }

    private Notification buildNotification(String text) {
        Intent open = new Intent(this, MainActivity.class);
        PendingIntent openPi = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Intent stop = new Intent(this, LynviaService.class).setAction(ACTION_STOP);
        PendingIntent stopPi = PendingIntent.getService(this, 1, stop,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);
        return b.setSmallIcon(R.drawable.ic_stat_lynvia)
                .setContentTitle("Lynvia")
                .setContentText(text)
                .setContentIntent(openPi)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .addAction(new Notification.Action.Builder(
                        android.R.drawable.ic_media_pause, "Stop", stopPi).build())
                .build();
    }

    private void updateNotification() {
        String text = engine.statusText();
        if (text.equals(lastText)) return;
        lastText = text;
        NotificationManager nm = getSystemService(NotificationManager.class);
        if (nm != null) {
            try { nm.notify(NOTIF_ID, buildNotification(text)); }
            catch (Exception ignored) {}
        }
    }

    // Engine.Listener
    @Override public void onState(String json) { updateNotification(); }
    @Override public void onDevices(String json) {}
    @Override public void onLevel(double mic, double speaker) {}
    @Override public void onEvent(String message, boolean isError) {}
}
