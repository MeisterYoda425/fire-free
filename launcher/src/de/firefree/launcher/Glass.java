package de.firefree.launcher;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.LinearGradient;
import android.graphics.Outline;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.drawable.Drawable;

/**
 * Quiet glass surface without any bitmap (no extra RAM, no live blur: Android 11 has no RenderEffect):
 * a translucent tint plus a faint light from the top edge. No rim: the owner found rims clunky.
 */
final class Glass extends Drawable {
    final float radius;
    final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG), sheen = new Paint(Paint.ANTI_ALIAS_FLAG);
    final RectF r = new RectF();
    int tint;
    boolean lit; // focused: a touch brighter

    Glass(float radiusPx, int tint) {
        radius = radiusPx;
        this.tint = tint;
    }

    void setColor(int t) { tint = t; invalidateSelf(); }

    void setLit(boolean on) { if (lit != on) { lit = on; onBoundsChange(getBounds()); invalidateSelf(); } }

    @Override
    protected void onBoundsChange(Rect b) {
        sheen.setShader(new LinearGradient(0, b.top, 0, b.top + b.height() * .5f,
                lit ? 0x1AFFFFFF : 0x0DFFFFFF, 0x00FFFFFF, Shader.TileMode.CLAMP));
    }

    @Override
    public void draw(Canvas c) {
        r.set(getBounds());
        fill.setColor(tint);
        c.drawRoundRect(r, radius, radius, fill);
        c.drawRoundRect(r, radius, radius, sheen);
    }

    @Override
    public void getOutline(Outline o) { o.setRoundRect(getBounds(), radius); }

    @Override public void setAlpha(int a) {}
    @Override public void setColorFilter(ColorFilter cf) {}
    @Override public int getOpacity() { return PixelFormat.TRANSLUCENT; }
}
