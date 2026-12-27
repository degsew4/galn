package app.galn.teacher;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

/** Runs only while the teacher is writing, so Android does not stop a lesson when the person switches apps. */
public class WorkService extends Service {
    private PowerManager.WakeLock awake;

    @Override
    public int onStartCommand(Intent intent, int flags, int id) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel("work", "כתיבת שיעורים", NotificationManager.IMPORTANCE_LOW));
        Notification n = new Notification.Builder(this, "work").setSmallIcon(R.drawable.working).setContentTitle("המורה עובד")
                .setContentText("אפשר לעבור לאפליקציה אחרת ולחזור אחר כך")
                .setContentIntent(PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE)).build();
        try {
            if (Build.VERSION.SDK_INT >= 29) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            else startForeground(1, n);
        } catch (IllegalStateException e) {
            stopSelf(); // not allowed right now; the lesson goes on without it
            return START_NOT_STICKY;
        }
        if (awake == null) {
            awake = getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "galn:work");
            awake.setReferenceCounted(false);
        }
        awake.acquire(15 * 60 * 1000L);
        return START_NOT_STICKY;
    }

    @Override
    public void onTimeout(int startId, int type) {
        stopSelf();
    }

    @Override
    public void onDestroy() {
        if (awake != null && awake.isHeld()) awake.release();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
