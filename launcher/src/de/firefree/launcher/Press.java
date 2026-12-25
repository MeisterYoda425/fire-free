package de.firefree.launcher;

import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.Settings;
import android.view.KeyEvent;
import android.view.View;
import android.view.animation.PathInterpolator;

/**
 * Press feedback for OK: the focused view dips on key DOWN (110 ms), and the action runs on key UP once that dip has
 * finished (never later than 140 ms after the key went down). Nothing stays pending: reset() on start/stop puts the
 * view back. With "Animationen entfernen" (animator scale 0) there is no dip and no delay at all.
 */
final class Press {
    static final int MS = 110, MAX = 140;
    static final PathInterpolator EASE = new PathInterpolator(.2f, 0f, 0f, 1f);
    private static final Handler H = new Handler(Looper.getMainLooper());
    private static View held;
    private static float heldRest = 1f;
    private static long downAt;
    private static boolean isDown;
    private static Runnable pending, releasing;

    private Press() {}

    static boolean isOk(int k) { return k == KeyEvent.KEYCODE_DPAD_CENTER || k == KeyEvent.KEYCODE_ENTER || k == KeyEvent.KEYCODE_NUMPAD_ENTER; }

    static boolean motion(View v) {
        return Settings.Global.getFloat(v.getContext().getContentResolver(), Settings.Global.ANIMATOR_DURATION_SCALE, 1f) > 0f;
    }

    static long remaining(long downAt, long now) { return Geom.pressLeft(downAt, now, MS, MAX); }

    /** Wires OK on `v`: dip on key down, `action` after the dip. `rest` = scale while focused. Long click stays the view's own. */
    static void click(View v, float rest, float depth, Runnable action) {
        v.setOnKeyListener((x, k, e) -> {
            if (!isOk(k)) return false;
            if (e.getAction() == KeyEvent.ACTION_DOWN) down(x, rest, depth);
            else if (e.getAction() == KeyEvent.ACTION_UP) up(x);
            return false; // the view still does its own click / long click
        });
        v.setOnClickListener(x -> later(held == x ? remaining(downAt, SystemClock.uptimeMillis()) : 0, action));
    }

    /** Key down on `v` (repeats ignored). rest = the scale it has while focused, depth = fraction of it while pressed. */
    static void down(View v, float rest, float depth) {
        if (!motion(v)) return;
        if (isDown && held == v) return;
        reset();
        held = v;
        heldRest = rest;
        downAt = SystemClock.uptimeMillis();
        isDown = true;
        float s = rest * depth;
        Tile.shown(v).animate().scaleX(s).scaleY(s).setDuration(MS).setInterpolator(EASE).start();
    }

    /** Key up (or long press taken): the view eases back once the dip is done. */
    static void up(View v) {
        if (held != v || !isDown) return;
        isDown = false;
        long wait = remaining(downAt, SystemClock.uptimeMillis());
        releasing = () -> { releasing = null; settle(v); };
        if (wait <= 0) releasing.run(); else H.postDelayed(releasing, wait);
    }

    /** Key up on a view that is not clicked by Android itself (the wheel): the dip ends, then `a` runs. */
    static void finish(View v, Runnable a) {
        long w = held == v ? remaining(downAt, SystemClock.uptimeMillis()) : 0;
        up(v);
        later(w, a);
    }

    /** Release whatever is held (safety net for an UP that reached another view). */
    static void release() { if (held != null) up(held); }

    /** Scale `v` goes back to; the hero's buttons are chosen by `selected`, not by the focus. */
    private static float rest(View v) { return v.isFocused() || v.isSelected() ? heldRest : 1f; }

    private static void settle(View v) {
        float s = rest(v);
        Tile.shown(v).animate().scaleX(s).scaleY(s).setDuration(MS).setInterpolator(EASE).start();
    }

    /** Runs `a` after `wait` ms (now when 0). A second OK while one is waiting is dropped. */
    static void later(long wait, Runnable a) {
        if (wait <= 0) { a.run(); return; }
        if (pending != null) return;
        pending = () -> { pending = null; a.run(); };
        H.postDelayed(pending, wait);
    }

    /** One whole press at once (quiet-screen cards, whose OK arrives as a single event): dip, back, then `a`. */
    static void tap(View v, float depth, Runnable a) {
        if (v == null || !motion(v)) { a.run(); return; }
        down(v, 1f, depth);
        long t = downAt;
        up(v);
        later(remaining(t, SystemClock.uptimeMillis()), a);
    }

    /** Nothing may stay pending when the screen is left or comes back: no late action, no half-dipped view. */
    static void reset() {
        if (pending != null) { H.removeCallbacks(pending); pending = null; }
        if (releasing != null) { H.removeCallbacks(releasing); releasing = null; }
        if (held != null) {
            View h = Tile.shown(held);
            float s = rest(held);
            h.animate().cancel();
            h.setScaleX(s);
            h.setScaleY(s);
        }
        held = null;
        isDown = false;
        downAt = 0;
    }
}
