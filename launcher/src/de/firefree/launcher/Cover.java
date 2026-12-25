package de.firefree.launcher;

import android.animation.ValueAnimator;
import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.BitmapShader;
import android.graphics.Canvas;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Shader;
import android.view.View;

/**
 * The way into the player: the pressed card grows to the whole screen while the player starts behind it. The app tile becomes black
 * with the wordmark, a title its own picture. Lies over everything, closes to black while the player is open, fades on return.
 */
final class Cover extends View {
    static final int MS = 320, LOGO = 40;
    static final float IN_TILE = .77f; // width of the wordmark in the player's banner
    private final float[] from, r = new float[5]; // left, top, right, bottom, radius; from null = no card: fades in as a whole
    private final Logo logo;
    private Bitmap card, back;
    private BitmapShader cardShader, backShader;
    private final Matrix m = new Matrix();
    private final Paint black = new Paint(Paint.ANTI_ALIAS_FLAG), pic = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private ValueAnimator anim;
    private float t;

    /** tile: the pressed card or null. title: false = the app itself (wordmark), true = `back` (its backdrop) or black when it is not loaded. */
    Cover(Activity a, Tile tile, boolean title, Bitmap back) {
        super(a);
        setTranslationZ(50); // over the detail page (30) and the year review (40)
        setOutlineProvider(null);
        if (tile != null) {
            int[] at = new int[2];
            tile.frame.getLocationOnScreen(at); // the scaled place: zoom and dip included
            float s = tile.frame.getScaleX();
            from = new float[] {at[0], at[1], at[0] + tile.frame.getWidth() * s, at[1] + tile.frame.getHeight() * s, tile.image.radius * s};
        } else from = null;
        if (title) {
            logo = null;
            card = tile == null ? null : tile.image.cur;
            this.back = back;
            if (card != null) cardShader = new BitmapShader(card, Shader.TileMode.CLAMP, Shader.TileMode.CLAMP);
            if (back != null) backShader = new BitmapShader(back, Shader.TileMode.CLAMP, Shader.TileMode.CLAMP);
        } else {
            logo = new Logo(a, LOGO);
            logo.measure(0, 0);
            logo.layout(0, 0, logo.getMeasuredWidth(), logo.getMeasuredHeight());
        }
        if (from == null) setAlpha(0f);
    }

    void open() {
        anim = ValueAnimator.ofFloat(0f, 1f).setDuration(MS);
        anim.setInterpolator(Look.EASE);
        anim.addUpdateListener(v -> step((float) v.getAnimatedValue()));
        anim.start();
    }

    private void step(float v) {
        t = v;
        if (from == null) setAlpha(v);
        invalidate();
    }

    /** Out of sight: only black stays, nothing is kept in memory while a film runs. */
    void blank() {
        if (anim != null) anim.cancel();
        card = back = null;
        cardShader = backShader = null;
        pic.setShader(null);
        setAlpha(1f);
        setBackgroundColor(0xFF000000);
    }

    @Override protected void onDraw(Canvas c) {
        if (getBackground() != null) return;
        float w = getWidth(), h = getHeight(), k = from == null ? 1f : t;
        if (from == null) { r[0] = r[1] = r[4] = 0; r[2] = w; r[3] = h; }
        else {
            c.drawColor(Math.round(255 * k) << 24); // the page around the card goes dark
            Geom.grow(from, w, h, k, r);
        }
        c.drawRoundRect(r[0], r[1], r[2], r[3], r[4], r[4], black);
        float mix = from == null ? 1f : Math.min(1f, k * 1.6f); // the card's picture turns into the backdrop on the way
        if (cardShader != null && mix < 1f) picture(c, card, cardShader, back == null ? 1f - mix : 1f);
        if (backShader != null) picture(c, back, backShader, mix);
        if (logo == null) return;
        float s = from == null ? 1f : (1 - k) * (from[2] - from[0]) * IN_TILE / logo.getWidth() + k;
        int on = Math.round(255 * Math.min(1f, (1 - t) * 10)); // gone before the player shows its own wordmark
        if (on == 0) return;
        c.save();
        c.translate((r[0] + r[2] - logo.getWidth() * s) / 2, (r[1] + r[3] - logo.getHeight() * s) / 2);
        c.scale(s, s);
        c.saveLayerAlpha(0, 0, logo.getWidth(), logo.getHeight(), on);
        logo.draw(c);
        c.restore();
        c.restore();
    }

    private void picture(Canvas c, Bitmap b, BitmapShader sh, float alpha) {
        float s = Math.max((r[2] - r[0]) / b.getWidth(), (r[3] - r[1]) / b.getHeight());
        m.setScale(s, s);
        m.postTranslate((r[0] + r[2] - b.getWidth() * s) / 2, (r[1] + r[3] - b.getHeight() * s) / 2);
        sh.setLocalMatrix(m);
        pic.setShader(sh);
        pic.setAlpha(Math.round(255 * alpha));
        c.drawRoundRect(r[0], r[1], r[2], r[3], r[4], r[4], pic);
    }
}
