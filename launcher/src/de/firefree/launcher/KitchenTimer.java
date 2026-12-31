package de.firefree.launcher;

import android.content.Context;
import android.content.SharedPreferences;
import android.media.AudioManager;
import android.media.ToneGenerator;
import android.os.Handler;
import android.view.KeyEvent;

/** The running kitchen timer, inside the HomeService: end, length and name are in the prefs and survive a restart. */
final class KitchenTimer {
    private final HomeService service;
    private final Notice notice;
    private final Handler h = new Handler();
    private final Kitchen keys = new Kitchen();
    private final Runnable tick = this::tick;
    private ToneGenerator tone;
    private boolean ringing;

    KitchenTimer(HomeService s) { service = s; notice = new Notice(s, 0); }

    private static SharedPreferences prefs(Context c) { return c.getSharedPreferences("ui", Context.MODE_PRIVATE); }

    /** False: noted, but nothing can show it, because Fire OS has the service switched off. */
    static boolean start(Context c, int min, String name) {
        prefs(c).edit().putLong("ktEnd", System.currentTimeMillis() + min * 60_000L).putLong("ktDur", min * 60_000L).putString("ktName", name).apply();
        return poke();
    }

    static void cancel(Context c) { prefs(c).edit().remove("ktEnd").remove("ktDur").remove("ktName").apply(); poke(); }

    private static boolean poke() {
        if (HomeService.inst == null) return false;
        HomeService.inst.kitchen.tick();
        return true;
    }

    /** Milliseconds left, 0 = none. */
    static long left(Context c) { return Math.max(0, prefs(c).getLong("ktEnd", 0) - System.currentTimeMillis()); }

    void tick() {
        h.removeCallbacks(tick);
        SharedPreferences p = prefs(service);
        long now = System.currentTimeMillis(), end = p.getLong("ktEnd", 0), dur = p.getLong("ktDur", 0);
        int ph = Kitchen.phase(now, end, dur);
        ringing = ph == Kitchen.RING;
        if (ph == Kitchen.SHOW || ringing) notice.show(Kitchen.text(now, end, p.getString("ktName", "")), ringing); else notice.hide();
        if (ringing) beep(); else silence();
        if (ph != Kitchen.OFF) h.postDelayed(tick, Kitchen.step(now, end, dur));
        else if (end != 0) p.edit().remove("ktEnd").remove("ktDur").remove("ktName").apply(); // nobody came, or the TV was off meanwhile
    }

    private void beep() {
        try {
            if (tone == null) tone = new ToneGenerator(AudioManager.STREAM_MUSIC, ToneGenerator.MAX_VOLUME);
            tone.startTone(ToneGenerator.TONE_PROP_BEEP2, 400);
        } catch (RuntimeException e) { android.util.Log.w("FireFree", "tone: " + e); } // no audio track free: the notice still shows
    }

    private void silence() { if (tone != null) { tone.release(); tone = null; } }

    boolean key(KeyEvent e) {
        return keys.key(e.getKeyCode(), e.getAction() == KeyEvent.ACTION_DOWN, e.getRepeatCount(), ringing, () -> cancel(service));
    }

    void close() {
        h.removeCallbacks(tick);
        ringing = false;
        silence();
        notice.hide();
    }
}
