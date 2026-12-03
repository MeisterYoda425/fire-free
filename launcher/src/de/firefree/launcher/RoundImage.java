package de.firefree.launcher;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapShader;
import android.graphics.Canvas;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Shader;
import android.view.View;

/**
 * Center-cropped image with rounded corners drawn as ONE shaded round-rect. Replaces
 * ImageView + setClipToOutline, whose per-card clip mask cost the Fire TV GPU ~8 ms per frame
 * when two rows of posters were on screen. Crossfades from the previous image (e.g. BlurHash preview).
 */
final class RoundImage extends View {
    final float radius;
    final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    final Matrix m = new Matrix();
    Bitmap cur, prev;
    BitmapShader curShader, prevShader;
    float t = 1f;
    ValueAnimator fade;

    RoundImage(Context c, float radiusPx) {
        super(c);
        radius = radiusPx;
    }

    void set(Bitmap b, boolean crossfade) {
        released = false;
        if (b == cur) return;
        if (fade != null) fade.cancel();
        prev = crossfade ? cur : null;
        prevShader = crossfade ? curShader : null;
        cur = b;
        paint.setShader(null); // the paint kept the last shader, and with it the released bitmap (18 MB over all cards)
        curShader = b == null ? null : new BitmapShader(b, Shader.TileMode.CLAMP, Shader.TileMode.CLAMP);
        t = 1f;
        if (prev != null && cur != null) {
            fade = ValueAnimator.ofFloat(0f, 1f).setDuration(260);
            fade.addUpdateListener(a -> { t = (float) a.getAnimatedValue(); invalidate(); });
            fade.start();
        }
        invalidate();
    }

    boolean loading;
    boolean released; // no full picture: not loaded yet or dropped; the tag names the url, Img.reload brings it
    String hash;      // BlurHash of the tagged picture: what a released tile shows (2.5 KB instead of ~140)

    /** Drops the picture (keeps the tag, shows the BlurHash preview). Only url pictures: anything else could not be reloaded. */
    boolean release() {
        if (released || !(getTag() instanceof String) || cur == null && prev == null) return false;
        Bitmap blur = hash == null ? null : Img.BLURS.get(hash);
        set(blur, false);
        released = true;
        return true;
    }

    final Paint empty = new Paint(Paint.ANTI_ALIAS_FLAG);
    { empty.setColor(MainActivity.TILE); }

    @Override
    protected void onDraw(Canvas c) {
        // no picture (yet, or none at all): a dark tile, so the card stays visible; with a picture nothing extra is drawn
        if (cur == null && prev == null) c.drawRoundRect(0, 0, getWidth(), getHeight(), radius, radius, empty);
        if (prev != null && t < 1f) draw(c, prev, prevShader, 255);
        if (cur != null) draw(c, cur, curShader, (int) (255 * t));
    }

    void draw(Canvas c, Bitmap b, BitmapShader s, int alpha) {
        float w = getWidth(), h = getHeight();
        float scale = Math.max(w / b.getWidth(), h / b.getHeight());
        m.setScale(scale, scale);
        m.postTranslate((w - b.getWidth() * scale) / 2f, (h - b.getHeight() * scale) / 2f);
        s.setLocalMatrix(m);
        paint.setShader(s);
        paint.setAlpha(alpha);
        c.drawRoundRect(0, 0, w, h, radius, radius, paint);
    }
}
