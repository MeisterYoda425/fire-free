package de.firefree.launcher;

import android.view.KeyEvent;

/** Kitchen timer without the device: what is to be seen when, and which keys the ringing takes. Pure (self-test below). */
final class Kitchen {
    static final int OFF = 0, WAIT = 1, SHOW = 2, RING = 3;
    static final long SHOW_MS = 5 * 60_000L, RING_MS = 2 * 60_000L;

    static int phase(long now, long end, long dur) {
        if (end == 0) return OFF;
        long left = end - now;
        if (left > dur) return WAIT; // the clock is not set yet after a restart
        return left > SHOW_MS ? WAIT : left > 0 ? SHOW : left > -RING_MS ? RING : OFF;
    }

    /** Milliseconds until the next look. Short steps: a handler stands still while the TV sleeps, the wall clock does not. */
    static long step(long now, long end, long dur) {
        long left = end - now;
        return phase(now, end, dur) != WAIT ? 1000 - Math.floorMod(-left, 1000L) : left > dur ? 5000 : Math.min(30_000, left - SHOW_MS);
    }

    static String text(long now, long end, String name) {
        long s = (end - now + 999) / 1000;
        return (name.isEmpty() ? "Küchentimer" : name) + (s > 0 ? "  " + s / 60 + ":" + (s % 60 < 10 ? "0" : "") + s % 60 : ": Zeit ist um");
    }

    private int taken; // the key whose press ended the ringing: its repeats and its release are ours too

    /** True = the key goes no further. Only a fresh OK or Zurück while it rings; `stop` ends the ringing. */
    boolean key(int code, boolean down, int repeat, boolean ringing, Runnable stop) {
        if (down && repeat == 0) {
            if (taken == code) taken = 0; // its release never came
            if (ringing && (code == KeyEvent.KEYCODE_BACK || code == KeyEvent.KEYCODE_DPAD_CENTER || code == KeyEvent.KEYCODE_ENTER || code == KeyEvent.KEYCODE_NUMPAD_ENTER)) {
                taken = code;
                stop.run();
            }
        }
        if (taken == 0 || code != taken) return false;
        if (!down) taken = 0;
        return true;
    }
}

final class KitchenCheck {
    public static void main(String[] a) {
        long m = 60_000, end = 100 * m, dur = 10 * m;
        assert Kitchen.phase(end, 0, 0) == Kitchen.OFF;
        assert Kitchen.phase(end - dur, end, dur) == Kitchen.WAIT && Kitchen.phase(end - 5 * m, end, dur) == Kitchen.SHOW;
        assert Kitchen.phase(end - 1, end, dur) == Kitchen.SHOW && Kitchen.phase(end, end, dur) == Kitchen.RING;
        assert Kitchen.phase(end + 2 * m - 1, end, dur) == Kitchen.RING && Kitchen.phase(end + 2 * m, end, dur) == Kitchen.OFF;
        assert Kitchen.phase(0, end, dur) == Kitchen.WAIT && Kitchen.step(0, end, dur) == 5000 : "clock not set";
        assert Kitchen.phase(end - 3 * m, end, 3 * m) == Kitchen.SHOW : "a short timer shows from the start";
        assert Kitchen.step(end - 5 * m - 10_000, end, dur) == 10_000 && Kitchen.step(end - dur, end, dur) == 30_000;
        for (long t = end - 5 * m; t < end + 3000; t += 137) { long s = Kitchen.step(t, end, dur); assert s > 0 && s <= 1000 && (t + s - end) % 1000 == 0 : t; }
        assert Kitchen.text(end - 65_000, end, "").equals("Küchentimer  1:05") && Kitchen.text(end - 1, end, "Nudeln").equals("Nudeln  0:01");
        assert Kitchen.text(end, end, "Nudeln").equals("Nudeln: Zeit ist um");
        int ok = KeyEvent.KEYCODE_DPAD_CENTER, back = KeyEvent.KEYCODE_BACK, left = KeyEvent.KEYCODE_DPAD_LEFT;
        Kitchen k = new Kitchen();
        int[] stops = {0};
        Runnable stop = () -> stops[0]++;
        assert !k.key(ok, true, 0, false, stop) && !k.key(ok, true, 1, true, stop) && !k.key(ok, false, 0, true, stop) : "held since before the ringing: not ours";
        assert !k.key(left, true, 0, true, stop) && !k.key(left, false, 0, true, stop) && stops[0] == 0;
        assert k.key(back, true, 0, true, stop) && stops[0] == 1;
        assert k.key(back, true, 1, false, stop) && !k.key(left, true, 0, false, stop) && k.key(back, false, 0, false, stop) : "its release is ours, other keys are not";
        assert !k.key(back, true, 0, false, stop) && !k.key(back, false, 0, false, stop) && stops[0] == 1 : "free again";
        assert k.key(ok, true, 0, true, stop) && !k.key(ok, true, 0, false, stop) && !k.key(ok, false, 0, false, stop) : "lost release";
        System.out.println("Kitchen: OK");
    }
}
