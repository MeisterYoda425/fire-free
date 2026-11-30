package de.firefree.launcher;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

/**
 * Fire OS switches the Home service off when Fire Free is updated (and it may stay off after a reboot).
 * Without this, Home led to the Amazon screen until Fire Free was opened once by hand.
 */
public class Revive extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent i) {
        Log.i("FireFree", "revive: " + i.getAction());
        PendingResult done = goAsync();
        Context app = c.getApplicationContext();
        new Thread(() -> { // the toggle waits a moment between off and on: not on the main thread
            try {
                Thread.sleep(4000); // let the install settle first (Fire OS rebinds late)
                HomeService.ensureEnabled(app, true); // after an update it may still be listed but no longer bound
                Log.i("FireFree", "revive: home service re-enabled");
            } catch (InterruptedException ignored) {
            } finally {
                done.finish();
            }
        }).start();
    }
}
