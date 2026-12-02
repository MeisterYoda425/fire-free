package de.firefree.launcher;

import android.content.Context;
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

    Aurora(Context c) {
        super(c);
        for (int i = 0; i < F.length; i++) {
            int col = COL[i];
            int a = Math.round(F[i][1] * 255);
            Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
            p.setDither(true); // dark blue on black bands badly without it
            p.setShader(new RadialGradient(0, 0, R,
                    new int[] {a << 24 | col, Math.round(a * .55f) << 24 | col, Math.round(a * .18f) << 24 | col, col},
                    new float[] {0f, .35f, .7f, 1f}, Shader.TileMode.CLAMP));
            paints[i] = p;
        }
        setWillNotDraw(false);
    }

    void setTime(long ms) { t = ms; }

    @Override protected void onDraw(Canvas c) {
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
