package de.firefree.launcher;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RadialGradient;
import android.graphics.Shader;
import android.view.View;

/**
 * Quiet-screen background: a few large, very soft light fields in the brand colours drifting over black.
 * Each field is one radial gradient (made once) drawn as a stretched, rotated ellipse, so there is no blur and no bitmap.
 * It does not animate by itself: the caller sets the time (setTime) from its own capped frame clock and invalidates.
 * All motion is slow (periods of 1 to 2 minutes): a step between two frames is about one pixel.
 */
final class Aurora extends View {
    private static final int[] COL = {0x3F86E8, 0x1FC2AA, 0x3A30B0, 0x7A52DA}; // deeper, more saturated cousins of the accent pair (#7FB4F5, #6FE0CF), indigo, violet: pastel tones turn grey at low alpha
    // (unused), peak alpha, radius x/y (share of width/height), rotation, centre x/y, drift x/y, periods x/y (s), phase
    private static final float[][] F = {
        // wide blue ribbon across the top
        {0, .52f, .70f, .26f, -14, .52f, .20f, .07f, .05f, 97, 71, 0},
        // teal ribbon low in the middle, between clock and cards
        {0, .40f, .55f, .20f, -8, .58f, .84f, .06f, .06f, 83, 113, 1.3f},
        // deep indigo field, bottom left: colour without brightness behind the clock
        {0, .55f, .55f, .55f, 0, .12f, 1.04f, .06f, .04f, 131, 89, 2.1f},
        // violet haze, top right
        {0, .28f, .40f, .32f, 8, .90f, .10f, .08f, .04f, 109, 127, .7f},
    };
    private static final float R = 100f; // shader radius; scaled to the field size when drawn

    private final Paint[] paints = new Paint[F.length];
    private long t;
    private int gen = -1;

    Aurora(Context c) {
        super(c);
        for (int i = 0; i < F.length; i++) { paints[i] = new Paint(Paint.ANTI_ALIAS_FLAG); paints[i].setDither(true); } // dark blue on black bands badly without it
        shaders();
        setWillNotDraw(false);
    }

    /** The four field colours (no alpha): the fixed set, blended towards deep cousins of the backdrop accent (Accent.k = 0: exactly the old look). */
    static int[] colors() {
        int[] col = {Accent.deep(Accent.a), Accent.deep(Accent.b), BarItem.mix(COL[2] | 0xFF000000, Accent.deep(Accent.a), .35f), BarItem.mix(COL[3] | 0xFF000000, Accent.deep(Accent.b), .3f)};
        int[] out = new int[F.length];
        for (int i = 0; i < F.length; i++) out[i] = BarItem.mix(COL[i] | 0xFF000000, col[i], Accent.k) & 0xFFFFFF;
        return out;
    }

    private static RadialGradient field(int c, float peak) {
        int a = Math.round(peak * 255);
        return new RadialGradient(0, 0, R,
                new int[] {a << 24 | c, Math.round(a * .55f) << 24 | c, Math.round(a * .18f) << 24 | c, c},
                new float[] {0f, .35f, .7f, 1f}, Shader.TileMode.CLAMP);
    }

    private void shaders() {
        gen = Accent.gen;
        int[] col = colors();
        for (int i = 0; i < F.length; i++) paints[i].setShader(field(col[i], F[i][1]));
    }

    void setTime(long ms) { t = ms; }

    /** Drawn into a small texture (1/16 of the pixels, soft fields look the same scaled up); add it with liveSize(). The caller keeps the time. */
    static Aurora layer(Context c) {
        Aurora a = new Aurora(c);
        a.setBackgroundColor(0xFF000000);
        a.setLayerType(LAYER_TYPE_HARDWARE, null);
        a.setPivotX(0);
        a.setPivotY(0);
        a.setScaleX(DIV);
        a.setScaleY(DIV);
        return a;
    }

    /** Page background with its own 10 fps clock, running only while visible. Drawn into a texture, so a list scrolling above it at 60 fps does not redraw the fields. */
    static Aurora live(Context c, boolean motion) {
        Aurora a = layer(c);
        a.setTime(android.os.SystemClock.uptimeMillis()); // pages show where the drift is now, not always the same start
        a.motion = motion;
        a.live = true;
        return a;
    }

    private static final int DIV = 4;

    static android.widget.FrameLayout.LayoutParams liveSize(Context c) {
        android.util.DisplayMetrics m = c.getResources().getDisplayMetrics();
        return new android.widget.FrameLayout.LayoutParams((m.widthPixels + DIV - 1) / DIV, (m.heightPixels + DIV - 1) / DIV);
    }

    private boolean live, motion;
    private final Runnable frame = new Runnable() {
        @Override public void run() {
            t = android.os.SystemClock.uptimeMillis();
            invalidate();
            postDelayed(this, 100);
        }
    };

    @Override public void onVisibilityAggregated(boolean visible) {
        super.onVisibilityAggregated(visible);
        if (frame == null) return; // called from the View constructor
        removeCallbacks(frame);
        if (visible && live) { if (motion) frame.run(); else invalidate(); }
    }

    @Override protected void onDetachedFromWindow() {
        removeCallbacks(frame);
        super.onDetachedFromWindow();
    }

    @Override protected void onDraw(Canvas c) {
        if (gen != Accent.gen) shaders();
        int w = getWidth(), h = getHeight();
        double s = t / 1000.0;
        for (int i = 0; i < F.length; i++) {
            float[] f = F[i];
            float x = (float) (f[5] + f[7] * Math.sin(2 * Math.PI * s / f[9] + f[11])) * w;
            float y = (float) (f[6] + f[8] * Math.sin(2 * Math.PI * s / f[10] + f[11] * 1.7)) * h;
            float breathe = .82f + .18f * (float) Math.sin(2 * Math.PI * s / (f[9] * 1.3) + f[11]);
            paints[i].setAlpha(Math.round(255 * breathe));
            c.save();
            c.translate(x, y);
            c.rotate(f[4] + 4 * (float) Math.sin(2 * Math.PI * s / (f[10] * 1.5)));
            c.scale(f[2] * w / R, f[3] * h / R);
            c.drawCircle(0, 0, R, paints[i]);
            c.restore();
        }
    }
}
