package de.firefree.launcher;

import android.animation.ValueAnimator;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.view.animation.PathInterpolator;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * One calm accent colour pair taken from the picture behind the home screen. The nav focus sheen, the underline mark and
 * the Aurora read the current (gliding) values; grey pictures fall back to the brand pair. Main thread only, except pick().
 */
final class Accent {
    static final int BRAND_A = 0xFF7FB4F5, BRAND_B = 0xFF6FE0CF;
    private static final PathInterpolator EASE = new PathInterpolator(.2f, 0f, 0f, 1f);
    private static final Map<String, int[]> CACHE = new HashMap<>(); // picture key -> {a, b, k}; k 0 = brand (grey picture), 1 = from the picture
    private static final List<Runnable> LISTENERS = new ArrayList<>();
    private static final int[] BRAND = {BRAND_A, BRAND_B, 0};

    /** Current values (change every frame during a glide). k: 0 = brand pair, 1 = fully from the picture. */
    static int a = BRAND_A, b = BRAND_B;
    static float k;
    static int gen; // bumped on every change, so a view knows when to rebuild its shaders
    private static ValueAnimator anim;

    static void listen(Runnable r) { if (!LISTENERS.contains(r)) LISTENERS.add(r); }
    static void unlisten(Runnable r) { LISTENERS.remove(r); }

    static int[] cached(String key) { synchronized (CACHE) { return CACHE.get(key); } }

    /** Off the UI thread. Muted, readable pair from a (scrimmed) backdrop bitmap; BRAND for grey pictures. Cached under `key` when given. */
    static int[] pick(String key, Bitmap src) {
        int[] hit = key == null ? null : cached(key);
        if (hit != null) return hit;
        int[] out = BRAND;
        try {
            Bitmap s = Bitmap.createScaledBitmap(src, 24, 14, true);
            int[] px = new int[24 * 14];
            s.getPixels(px, 0, 24, 0, 0, 24, 14);
            if (s != src) s.recycle();
            out = fromPixels(px);
        } catch (Exception ignored) {}
        if (key != null) synchronized (CACHE) { CACHE.put(key, out); }
        return out;
    }

    /** Hue = saturation-weighted mean of the colourful pixels; too little colour = grey = brand. Pure arithmetic, no Android needed for the maths. */
    static int[] fromPixels(int[] px) {
        float[] hsv = new float[3];
        double x = 0, y = 0, wsum = 0, ssum = 0;
        int n = 0;
        for (int p : px) {
            Color.colorToHSV(p, hsv);
            n++;
            if (hsv[2] < .10f || hsv[1] < .12f) continue; // black, grey and white carry no colour
            double w = hsv[1] * Math.sqrt(hsv[2]);
            double rad = Math.toRadians(hsv[0]);
            x += Math.cos(rad) * w;
            y += Math.sin(rad) * w;
            wsum += w;
            ssum += hsv[1] * w;
        }
        if (n == 0 || wsum < n * .05) return BRAND; // under ~5 % colourful: grey picture
        float h = (float) ((Math.toDegrees(Math.atan2(y, x)) + 360) % 360);
        float s = (float) Math.max(.32, Math.min(.55, ssum / wsum)); // muted, never neon
        return new int[] {Color.HSVToColor(new float[] {h, s, .88f}), Color.HSVToColor(new float[] {(h + 325) % 360, Math.max(.28f, s - .06f), .86f}), 1};
    }

    /** Glide to the picked pair (600 ms, same calm curve as the nav); `animate` false jumps. */
    static void glideTo(int[] to, boolean animate) {
        if (anim != null) anim.cancel();
        int fa = a, fb = b;
        float fk = k;
        if (!animate) { set(to[0], to[1], to[2]); return; }
        anim = ValueAnimator.ofFloat(0f, 1f);
        anim.setDuration(600);
        anim.setInterpolator(EASE);
        anim.addUpdateListener(v -> {
            float f = (float) v.getAnimatedValue();
            set(BarItem.mix(fa, to[0], f), BarItem.mix(fb, to[1], f), fk + (to[2] - fk) * f);
        });
        anim.start();
    }

    static void brand(boolean animate) { glideTo(BRAND, animate); }

    private static void set(int na, int nb, float nk) {
        a = na; b = nb; k = nk;
        gen++;
        for (Runnable r : new ArrayList<>(LISTENERS)) r.run();
    }

    /** A saturated, deep cousin of an accent colour for light fields on black (pastel turns grey at low alpha). */
    static int deep(int c) {
        float[] hsv = new float[3];
        Color.colorToHSV(c, hsv);
        hsv[1] = .75f;
        hsv[2] = .90f;
        return Color.HSVToColor(hsv);
    }
}
