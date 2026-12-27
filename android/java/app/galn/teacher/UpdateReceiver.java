package app.galn.teacher;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.util.Log;
import android.widget.Toast;

/** Hears from Android how installing an update went. */
public class UpdateReceiver extends BroadcastReceiver {
    @Override
    @SuppressWarnings("deprecation")
    public void onReceive(Context c, Intent i) {
        int status = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        boolean quiet = i.getBooleanExtra("quiet", false);
        Log.i("GALN", "update status " + status + " " + i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE));
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Updater.needsTap = true;
            Intent ask = i.getParcelableExtra(Intent.EXTRA_INTENT);
            if (!quiet && ask != null) c.startActivity(ask.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        } else if (status != PackageInstaller.STATUS_SUCCESS && status != PackageInstaller.STATUS_FAILURE_ABORTED) {
            Updater.needsTap = true;
            if (!quiet) Toast.makeText(c, "העדכון לא הותקן. נסו שוב מאוחר יותר.", Toast.LENGTH_LONG).show();
        }
    }
}
