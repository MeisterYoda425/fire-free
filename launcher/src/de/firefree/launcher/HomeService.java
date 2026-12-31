package de.firefree.launcher;

import android.accessibilityservice.AccessibilityService;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.media.AudioManager;
import android.os.Handler;
import android.provider.Settings;
import android.view.KeyEvent;
import android.view.accessibility.AccessibilityEvent;

/**
 * Fire OS always sends Home to its own (protected, non-disableable) launcher. This service takes the
 * Home key first: short press opens Fire Free, long press still opens Fire TV quick settings.
 * Fallback: if the Amazon home screen shows up anyway, bounce to Fire Free.
 */
public class HomeService extends AccessibilityService {
    static final String AMAZON_HOME = "com.amazon.tv.launcher";
    static final String STORE = "com.amazon.venezia";
    static final int STORE_MS = 5000; // a cold start of the store
    static final int LONG_PRESS_MS = 600;
    static volatile long allowAmazonUntil; // set by MainActivity before it opens Amazon's settings menu
    static volatile long storeUntil; // set by MainActivity when it opens the App Store
    static volatile boolean store; // the user is in it

    static volatile long sleepAt; // wall-clock end of the sleep timer, 0 = off; also in prefs "ui" so it survives a restart
    static HomeService inst;

    static void startSleep(Context c, int min) {
        sleepAt = System.currentTimeMillis() + min * 60_000L;
        c.getSharedPreferences("ui", MODE_PRIVATE).edit().putLong("sleepAt", sleepAt).apply();
        if (inst != null) inst.arm();
    }

    static void cancelSleep(Context c) {
        sleepAt = 0;
        c.getSharedPreferences("ui", MODE_PRIVATE).edit().remove("sleepAt").apply();
        if (inst != null) inst.h.removeCallbacks(inst.sleepFire);
    }

    void arm() {
        h.removeCallbacks(sleepFire);
        h.postDelayed(sleepFire, Math.max(0, sleepAt - System.currentTimeMillis()));
    }

    /** Timer over: pause/stop whatever plays (Moonfin, SmartTube), go home, Fire Free shows the black clock. */
    final Runnable sleepFire = () -> {
        cancelSleep(this);
        HomeNet.night(new Jf(this)); // before the pause
        AudioManager am = (AudioManager) getSystemService(AUDIO_SERVICE);
        for (int k : new int[] {KeyEvent.KEYCODE_MEDIA_PAUSE, KeyEvent.KEYCODE_MEDIA_STOP})
            for (int a : new int[] {KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP}) am.dispatchMediaKeyEvent(new KeyEvent(a, k));
        performGlobalAction(GLOBAL_ACTION_HOME);
        HomeService.this.h.postDelayed(() -> startActivity(new Intent(this, MainActivity.class).putExtra("homeKey", false).putExtra("sleepAmbient", true)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP)), 800);
    };

    final Handler h = new Handler();
    KitchenTimer kitchen;
    VoiceKey voice;
    HouseNotice house;
    boolean homeDown, longFired, backDown, amazonHome;

    final Runnable longPress = () -> {
        longFired = true;
        try {
            startActivity(new Intent("com.amazon.tv.quicksettings.ui.action.SETTING_ID_QS").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        } catch (Exception ignored) {}
    };

    @Override
    public boolean onKeyEvent(KeyEvent e) {
        if (kitchen != null && kitchen.key(e)) return true;
        if (voice != null && e.getAction() == KeyEvent.ACTION_DOWN && (e.getKeyCode() == KeyEvent.KEYCODE_BACK || e.getKeyCode() == KeyEvent.KEYCODE_HOME)) voice.cancel(e.getKeyCode() == KeyEvent.KEYCODE_BACK);
        if (e.getKeyCode() == KeyEvent.KEYCODE_BACK) { // Amazon's page has nothing behind it: back from the store means back to Fire Free
            if (e.getAction() == KeyEvent.ACTION_DOWN && e.getRepeatCount() == 0) backDown = store && amazonHome;
            if (!backDown) return false;
            if (e.getAction() == KeyEvent.ACTION_UP) { backDown = false; goHome(this, false); }
            return true;
        }
        if (e.getKeyCode() != KeyEvent.KEYCODE_HOME) return false;
        if (e.getAction() == KeyEvent.ACTION_DOWN && e.getRepeatCount() == 0) {
            homeDown = true;
            longFired = false;
            h.postDelayed(longPress, LONG_PRESS_MS);
        } else if (e.getAction() == KeyEvent.ACTION_UP && homeDown) {
            homeDown = false;
            h.removeCallbacks(longPress);
            if (!longFired) goHome(this, true);
        }
        return true; // consumed: Fire OS never sees Home, so the Amazon screen never flashes
    }

    String lastWindow = ""; // package of the window that was in front before

    @Override
    public void onAccessibilityEvent(AccessibilityEvent e) {
        if (e.getEventType() == AccessibilityEvent.TYPE_WINDOWS_CHANGED && voice != null) voice.windows(); // comes only while VoiceKey watches
        if (e.getEventType() != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) return;
        if (getPackageName().contentEquals(String.valueOf(e.getPackageName())) && "android.widget.TextView".contentEquals(String.valueOf(e.getClassName()))) return; // our own Notice: the app below is still in front
        if (voice != null) voice.event(e);
        String before = lastWindow;
        lastWindow = String.valueOf(e.getPackageName());
        // only the Amazon home screen itself; its settings menu lives in the same package and must stay usable.
        // Amazon opens that menu through its home activity, so Fire Free pauses the bounce briefly when it opens it.
        long now = System.currentTimeMillis();
        amazonHome = HomeFix.amazonHome(lastWindow, String.valueOf(e.getClassName()));
        store = HomeFix.inStore(lastWindow, store, now < storeUntil);
        if (HomeFix.bounce(lastWindow, String.valueOf(e.getClassName()), store, now < allowAmazonUntil || voice != null && android.os.SystemClock.elapsedRealtime() < voice.quiet))
            goHome(this, !before.startsWith("com.amazon.tv.")); // out of Amazon's own menus: keep the page; from anywhere else only a Home press leads here
    }

    @Override
    public void onInterrupt() {}

    /** homeKey: a real Home press (close pages, back to start); false: just bouncing off the Amazon home screen. */
    static void goHome(Context c, boolean homeKey) {
        store = false;
        storeUntil = 0;
        c.startActivity(new Intent(c, MainActivity.class).putExtra("homeKey", homeKey)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP));
    }

    static volatile boolean running; // set while Fire OS has this service bound (per process)

    @Override
    protected void onServiceConnected() {
        running = true;
        if (kitchen == null) kitchen = new KitchenTimer(this); // Fire OS may connect the same instance twice
        if (voice == null) voice = new VoiceKey(this);
        if (house == null) house = new HouseNotice(this);
        inst = this;
        kitchen.tick();
        sleepAt = getSharedPreferences("ui", MODE_PRIVATE).getLong("sleepAt", 0);
        if (sleepAt > System.currentTimeMillis()) arm(); else if (sleepAt != 0) cancelSleep(this); // an expired timer is ignored
    }

    @Override
    public void onDestroy() {
        h.removeCallbacksAndMessages(null); // re-bound after every start: a sleep timer left here would still fire after it was switched off
        if (kitchen != null) kitchen.close();
        if (voice != null) voice.close();
        if (house != null) house.close();
        if (inst == this) { running = false; inst = null; }
        super.onDestroy();
    }

    /** Re-enables this service if Fire OS has not bound it (it drops it on app updates). Needs WRITE_SECURE_SETTINGS (adb, once). */
    static void ensureEnabled(Context c) { ensureEnabled(c, !running); }

    /** force: take it out of the list and put it back, which makes Fire OS bind it again even if it was still listed. */
    static void ensureEnabled(Context c, boolean force) {
        String me = new ComponentName(c, HomeService.class).flattenToString();
        try {
            String cur = Settings.Secure.getString(c.getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
            boolean listed = cur != null && cur.contains(me);
            if (listed && !force) return;
            String others = cur == null ? "" : cur.replace(me, "").replace("::", ":").replaceAll("^:|:$", "");
            if (listed) {
                Settings.Secure.putString(c.getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES, others);
                try { Thread.sleep(1500); } catch (InterruptedException ignored) {} // Fire OS must see it gone, or it keeps a dead binding
            }
            Settings.Secure.putString(c.getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
                    others.isEmpty() ? me : others + ":" + me);
            Settings.Secure.putInt(c.getContentResolver(), Settings.Secure.ACCESSIBILITY_ENABLED, 1);
        } catch (SecurityException ignored) {
            // permission not granted: Home still works, just with the short Amazon flash
        }
    }
}
