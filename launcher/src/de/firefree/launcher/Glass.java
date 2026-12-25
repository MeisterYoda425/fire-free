package de.firefree.launcher;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.Outline;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.RectF;
import android.graphics.drawable.Drawable;

/**
 * Quiet glass surface without any bitmap (no extra RAM, no live blur: Android 11 has no RenderEffect):
 * an even translucent tint (a sheen fading downwards showed as steps on the TV). No rim: the owner found rims clunky.
 */
final class Glass extends Drawable {
    float radius;
    final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG);
    final RectF r = new RectF();
    int tint;
    boolean rim; // the player's faint hairline: only the menu bar, menus, keyboard and buttons (cards stay rimless)

    Glass(float radiusPx, int tint) {
        radius = radiusPx;
        this.tint = tint;
    }

    void setColor(int t) { tint = t; invalidateSelf(); }

    @Override
    public void draw(Canvas c) {
        r.set(getBounds());
        fill.setColor(tint);
        c.drawRoundRect(r, radius, radius, fill);
        if (rim) {
            fill.setStyle(Paint.Style.STROKE);
            fill.setStrokeWidth(2);
            fill.setColor(0x14FFFFFF);
            r.inset(1, 1);
            c.drawRoundRect(r, radius, radius, fill);
            fill.setStyle(Paint.Style.FILL);
        }
    }

    @Override
    public void getOutline(Outline o) { o.setRoundRect(getBounds(), radius); }

    @Override public void setAlpha(int a) {}
    @Override public void setColorFilter(ColorFilter cf) {}
    @Override public int getOpacity() { return PixelFormat.TRANSLUCENT; }
}
