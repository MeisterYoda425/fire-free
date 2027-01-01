package de.firefree.launcher;

import android.animation.ValueAnimator;
import android.view.View;
import java.util.WeakHashMap;

/**
 * Scrolls a row or page like a soft spring. A new target keeps the present speed, so quick key presses run into one motion.
 * Android's own smoothScrollTo jumps when it is called again within 250 ms.
 */
final class Glide implements Runnable {
    private static final WeakHashMap<View, Glide> all = new WeakHashMap<>(); // main thread
    private static final float K = 15f; // 1/s: at rest after about 0.4 s
    private final java.lang.ref.WeakReference<View> view;
    private final boolean across;
    private float pos, speed;
    private int to, set;
    private long last;
    private boolean on;

    private Glide(View v, boolean across) { view = new java.lang.ref.WeakReference<>(v); this.across = across; }

    static void x(View v, int to) { go(v, true, to); }
    static void y(View v, int to) { go(v, false, to); }
    static int endY(View v) { Glide g = all.get(v); return g != null && g.on ? g.to : v.getScrollY(); }

    /** `to` has to be a place the view can reach, or the motion ends abruptly there. */
    private static void go(View v, boolean across, int to) {
        Glide g = all.get(v);
        if (g == null) all.put(v, g = new Glide(v, across));
        g.to = to;
        if (android.os.Build.VERSION.SDK_INT >= 26 && !ValueAnimator.areAnimatorsEnabled() || !v.isShown()) { g.on = false; v.removeCallbacks(g); g.put(v, to); return; }
        if (g.on) return;
        g.on = true; g.speed = 0; g.last = 0;
        g.pos = g.set = g.at(v);
        v.postOnAnimation(g);
    }

    private int at(View v) { return across ? v.getScrollX() : v.getScrollY(); }
    private void put(View v, int p) { if (across) v.scrollTo(p, v.getScrollY()); else v.scrollTo(v.getScrollX(), p); }

    @Override public void run() {
        View v = view.get();
        if (v == null || !on) return;
        long now = v.getDrawingTime();
        float dt = last == 0 ? .016f : Math.max(.001f, Math.min(.04f, (now - last) / 1000f)); // a late frame must not leap
        last = now;
        if (at(v) != set) { on = false; return; } // somebody else moved it
        float[] n = step(pos - to, speed, dt);
        pos = to + n[0]; speed = n[1];
        if (Math.abs(n[0]) < .5f && Math.abs(speed) < 20) { on = false; put(v, to); return; }
        put(v, Math.round(pos));
        set = at(v);
        v.postOnAnimation(this);
    }

    /** Critically damped: {distance, speed} after `dt` seconds; from rest it never runs past the target. */
    static float[] step(float d, float v, float dt) {
        float e = (float) Math.exp(-K * dt), t = (v + K * d) * dt;
        return new float[] {(d + t) * e, (v - K * t) * e};
    }
}
