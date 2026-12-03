package de.firefree.launcher;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.util.Log;

/**
 * Answer of the PackageInstaller session. PENDING_USER_ACTION: show the system's confirm dialog (the user always decides).
 * SUCCESS: the old process is usually gone, so this may run in the NEW one; reopening Fire Free there is best effort, because
 * Fire OS drops the Home service after an update until the app has run once (the installer's "Öffnen" button does the same).
 */
public class UpdateResult extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        int st = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        String msg = i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
        Log.i("FireFree", "update result: " + st + " " + msg);
        Updater.Listener l = Updater.hook;
        if (st == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent ask = i.getParcelableExtra(Intent.EXTRA_INTENT);
            if (ask != null) try { c.startActivity(ask.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); } catch (Exception e) { Log.w("FireFree", "update: confirm dialog: " + e); }
        } else if (st == PackageInstaller.STATUS_SUCCESS) {
            try { c.startActivity(new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); } catch (Exception e) { Log.i("FireFree", "update: reopen: " + e); }
        } else if (l != null) {
            l.state("Nicht installiert", Updater.failText(st, msg), false);
        }
    }
}
