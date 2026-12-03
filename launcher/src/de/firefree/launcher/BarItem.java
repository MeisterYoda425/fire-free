package de.firefree.launcher;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.LinearGradient;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Shader;
import android.view.View;
import android.view.animation.PathInterpolator;

/**
 * One top-bar button, drawn in a single view: thin line glyph, focus disc, selected mark.
 * Focus = the disc grows in and the glyph turns dark; selected (not focused) = a short line under the glyph.
 * Only this view is invalidated while it animates. Glyph strokes share STROKE_DP with the weather icon.
 */
final class BarItem extends View {
    static final int HOME = 0, SEARCH = 1, APPS = 2, SETTINGS = 3;
    static final float STROKE_DP = 1.6f, GLYPH_DP = 22f, DISC_DP = 42f;
    static final PathInterpolator EASE = new PathInterpolator(.2f, 0f, 0f, 1f); // calm, no overshoot
    static final int INK = 0xFFF2F2F4, INK2 = 0xFFA4A4AE, DARK = 0xFF0B0B0E;

    private final int glyph;
    private final float d;
    private final Path unit = new Path(), path = new Path();
    private final Paint line = new Paint(Paint.ANTI_ALIAS_FLAG), disc = new Paint(Paint.ANTI_ALIAS_FLAG), mark = new Paint(Paint.ANTI_ALIAS_FLAG);
    private float focus, sel; // 0..1, animated
    private boolean selected;
    private ValueAnimator fa, sa;

    BarItem(Context c, int glyph) {
        super(c);
        this.glyph = glyph;
        d = c.getResources().getDisplayMetrics().density;
        setFocusable(true);
        line.setStyle(Paint.Style.STROKE);
        line.setStrokeCap(Paint.Cap.ROUND);
        line.setStrokeJoin(Paint.Join.ROUND);
        mark.setStrokeCap(Paint.Cap.ROUND);
        mark.setStyle(Paint.Style.STROKE);
        build();
    }

    /** Glyph in a 24-unit box. */
    private void build() {
        Path p = unit;
        switch (glyph) {
            case HOME:
                p.moveTo(3.5f, 11f); p.lineTo(12f, 4f); p.lineTo(20.5f, 11f);
                p.moveTo(6f, 9.5f); p.lineTo(6f, 19.5f); p.lineTo(18f, 19.5f); p.lineTo(18f, 9.5f);
                p.moveTo(10f, 19.5f); p.lineTo(10f, 14.5f); p.lineTo(14f, 14.5f); p.lineTo(14f, 19.5f);
                break;
            case SEARCH:
                p.addCircle(10.5f, 10.5f, 6.5f, Path.Direction.CW);
                p.moveTo(15.4f, 15.4f); p.lineTo(20f, 20f);
                break;
            case APPS:
                for (float[] o : new float[][] {{4.5f, 4.5f}, {14f, 4.5f}, {4.5f, 14f}, {14f, 14f}})
                    p.addRoundRect(new RectF(o[0], o[1], o[0] + 5.5f, o[1] + 5.5f), 1.4f, 1.4f, Path.Direction.CW);
                break;
            default: // two sliders, knobs as open rings
                p.moveTo(4f, 7f); p.lineTo(6.5f, 7f); p.moveTo(11.5f, 7f); p.lineTo(20f, 7f);
                p.addCircle(9f, 7f, 2.5f, Path.Direction.CW);
                p.moveTo(4f, 17f); p.lineTo(12.5f, 17f); p.moveTo(17.5f, 17f); p.lineTo(20f, 17f);
                p.addCircle(15f, 17f, 2.5f, Path.Direction.CW);
        }
    }

    @Override protected void onSizeChanged(int w, int h, int ow, int oh) {
        float s = GLYPH_DP * d / 24f, r = DISC_DP * d / 2;
        Matrix m = new Matrix();
        m.setScale(s, s);
        m.postTranslate(w / 2f - 12 * s, r - 12 * s);
        unit.transform(m, path);
        line.setStrokeWidth(STROKE_DP * d);
        mark.setStrokeWidth(2.5f * d);
        tint();
    }

    private int tintGen = -1;
    private final Runnable onAccent = this::invalidate;
    /** Disc sheen, glow and underline follow the accent from the backdrop (brand pair for grey pictures). */
    private void tint() {
        tintGen = Accent.gen;
        int w = getWidth();
        float r = DISC_DP * d / 2, k = Accent.k;
        disc.setShadowLayer(12 * d, 0, 2 * d, (Accent.a & 0xFFFFFF) | 0x70000000);
        disc.setShader(new LinearGradient(w / 2f - r, 0, w / 2f + r, 2 * r, mix(0xFFF7F9FC, Accent.a, .14f * k), mix(0xFFD3E2F6, Accent.a, .30f * k), Shader.TileMode.CLAMP));
        mark.setShader(new LinearGradient(w / 2f - 8 * d, 0, w / 2f + 8 * d, 0, Accent.a, Accent.b, Shader.TileMode.CLAMP));
    }
    @Override protected void onAttachedToWindow() { super.onAttachedToWindow(); Accent.listen(onAccent); }
    @Override protected void onDetachedFromWindow() { super.onDetachedFromWindow(); Accent.unlisten(onAccent); }
    @Override protected void onMeasure(int ws, int hs) {
        setMeasuredDimension(Math.round(DISC_DP * d), Math.round((DISC_DP + 10) * d));
    }

    /** `animate` false: jump (focus arriving from the other bar must not replay the entrance). */
    void setFocusState(boolean on, boolean animate) {
        if (fa != null) fa.cancel();
        float to = on ? 1f : 0f;
        if (!animate) { focus = to; invalidate(); return; }
        fa = ValueAnimator.ofFloat(focus, to);
        fa.setDuration(on ? 260 : 180);
        fa.setInterpolator(EASE);
        fa.addUpdateListener(a -> { focus = (float) a.getAnimatedValue(); invalidate(); });
        fa.start();
    }

    void setSelectedState(boolean on, boolean animate) {
        if (on == selected && (sa != null || sel == (on ? 1f : 0f))) return;
        selected = on;
        if (sa != null) sa.cancel();
        if (!animate) { sel = on ? 1f : 0f; invalidate(); return; }
        sa = ValueAnimator.ofFloat(sel, on ? 1f : 0f);
        sa.setDuration(on ? 320 : 160);
        sa.setInterpolator(EASE);
        sa.addUpdateListener(a -> { sel = (float) a.getAnimatedValue(); invalidate(); });
        sa.start();
    }

    @Override protected void onFocusChanged(boolean gain, int dir, Rect prev) {
        super.onFocusChanged(gain, dir, prev);
        // a key move inside this bar (or from the wheel below) glides; a programmatic jump from the other bar is instant
        setFocusState(gain, !gain || prev != null);
    }

    static int mix(int a, int b, float f) {
        int o = 0;
        for (int s = 24; s >= 0; s -= 8) o |= Math.round(((a >> s) & 255) * (1 - f) + ((b >> s) & 255) * f) << s;
        return o;
    }

    @Override protected void onDraw(Canvas c) {
        if (tintGen != Accent.gen && (focus > 0f || sel > 0f)) tint();
        float cx = getWidth() / 2f, r = DISC_DP * d / 2;
        if (focus > 0f) {
            disc.setAlpha(Math.round(255 * Math.min(1f, focus * 1.4f)));
            c.drawCircle(cx, r, r * (.72f + .28f * focus), disc);
        }
        int base = selected ? INK : INK2;
        line.setColor(mix(base, DARK, focus));
        // soft dark halo so the white strokes hold on bright art; gone on the white disc
        float h = 1f - focus;
        if (h > 0f) line.setShadowLayer(2.5f * d, 0, .5f * d, ((int) (0x99 * h) << 24));
        else line.clearShadowLayer();
        c.drawPath(path, line);
        float m = sel * (1f - focus);
        if (m > 0.01f) {
            // just under the glyph (centre r, 22 dp glyph): at the view's bottom edge it floated far below, odd over trailers
            float half = 7f * d * (.4f + .6f * sel), y = Math.min(getHeight() - 2f * d, r + 11f * d + 6f * d);
            mark.setAlpha(Math.round(255 * m));
            c.drawLine(cx - half, y, cx + half, y, mark);
        }
    }
}
