package de.firefree.launcher;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.drawable.Drawable;

/**
 * Quiet-screen card: a dark translucent surface (no blur), light from the top edge and a faint hairline.
 * Depth comes from light, not from a frame: the hairline is barely there (the owner finds visible rims clunky).
 */
final class Card extends Drawable {
    private final float radius, hair;
    private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG), sheen = new Paint(Paint.ANTI_ALIAS_FLAG), line = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final RectF r = new RectF();

    Card(float radiusPx, float hairPx) {
        radius = radiusPx;
        hair = hairPx;
        fill.setColor(0x9E0B0D12); // near-black, a touch cool, ~62 %
        line.setStyle(Paint.Style.STROKE);
        line.setStrokeWidth(hairPx);
        sheen.setDither(true);
        line.setDither(true);
    }

    @Override protected void onBoundsChange(Rect b) {
        sheen.setShader(new LinearGradient(0, b.top, 0, b.top + b.height() * .6f, 0x12FFFFFF, 0x00FFFFFF, Shader.TileMode.CLAMP));
        line.setShader(new LinearGradient(0, b.top, 0, b.bottom, 0x24FFFFFF, 0x0AFFFFFF, Shader.TileMode.CLAMP)); // lit from above
    }

    @Override public void draw(Canvas c) {
        r.set(getBounds());
        c.drawRoundRect(r, radius, radius, fill);
        c.drawRoundRect(r, radius, radius, sheen);
        r.inset(hair / 2, hair / 2);
        c.drawRoundRect(r, radius, radius, line);
    }

    /** Thin progress line: a faint track and the accent gradient (#7FB4F5 -> #6FE0CF) up to `frac`; frac < 0 = track only. */
    static final class Bar extends android.view.View {
        private final Paint track = new Paint(Paint.ANTI_ALIAS_FLAG), fillP = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF b = new RectF();
        private float frac = -1;

        Bar(android.content.Context c) { super(c); track.setColor(0x1AFFFFFF); }

        void set(float f) { if (f != frac) { frac = f; invalidate(); } }

        @Override protected void onSizeChanged(int w, int h, int ow, int oh) {
            fillP.setShader(new LinearGradient(0, 0, w, 0, 0xFF7FB4F5, 0xFF6FE0CF, Shader.TileMode.CLAMP));
        }

        @Override protected void onDraw(Canvas c) {
            float h = getHeight(), w = getWidth();
            b.set(0, 0, w, h);
            c.drawRoundRect(b, h / 2, h / 2, track);
            if (frac > 0) { b.right = Math.max(h, w * Math.min(frac, 1f)); c.drawRoundRect(b, h / 2, h / 2, fillP); }
        }
    }

    @Override public void setAlpha(int a) {}
    @Override public void setColorFilter(ColorFilter cf) {}
    @Override public int getOpacity() { return PixelFormat.TRANSLUCENT; }
}
