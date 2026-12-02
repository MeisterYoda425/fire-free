package de.firefree.launcher;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.graphics.Region;
import android.os.SystemClock;
import android.view.View;

/**
 * Weather symbol of the top bar in the same line language as the nav glyphs (BarItem): 24-unit box drawn at 24 dp,
 * BarItem.STROKE_DP strokes with round caps and joins, one light grey, no fills, no colour, no glow.
 * One calm 8 s loop per condition, driven by a Handler at 10 fps (every step is below a pixel), invalidating only
 * this view; it runs only while setActive(true) and the view is shown, otherwise a still frame.
 */
final class WeatherIcon extends View {
    static final int CLEAR = 0, PARTLY = 1, CLOUDY = 2, FOG = 3, DRIZZLE = 4, RAIN = 5, SNOW = 6, STORM = 7;
    private static final long FRAME_MS = 100, LOOP_MS = 8000;
    private float glyphDp = 24f, boxDp = 30f;
    private static final int INK = 0xFFC8C8CF; // between an unfocused nav glyph and the selected one

    private int kind = CLOUDY, centreShift = -1;
    private boolean night, active, driven; // driven: someone else's frame clock calls invalidate() (quiet screen)
    private final float d;
    private final Paint line = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path cloud = new Path(), gap = new Path(), moon = new Path(), bolt = new Path();
    private final Runnable frame = () -> { invalidate(); schedule(); };

    WeatherIcon(Context c) {
        super(c);
        d = c.getResources().getDisplayMetrics().density;
        line.setStyle(Paint.Style.STROKE);
        line.setStrokeCap(Paint.Cap.ROUND);
        line.setStrokeJoin(Paint.Join.ROUND);
        line.setColor(INK);
        // cloud, one continuous outline: x 3..21, y 4.5..17.5
        cloud.moveTo(7, 17.5f);
        cloud.lineTo(17, 17.5f);
        cloud.arcTo(new RectF(13, 9.5f, 21, 17.5f), 90, -180);
        cloud.arcTo(new RectF(7, 4.5f, 17, 14.5f), 0, -180);
        cloud.arcTo(new RectF(3, 9.5f, 11, 17.5f), 270, -180);
        cloud.close();
        // the cloud's area plus a margin: what sits behind it stops short of its outline (a small gap, no overlap)
        Paint s = new Paint();
        s.setStyle(Paint.Style.STROKE);
        s.setStrokeWidth(5.2f);
        s.getFillPath(cloud, gap);
        gap.op(cloud, Path.Op.UNION);
        // crescent outline: disc minus a shifted disc
        Path a = new Path(), b = new Path();
        a.addCircle(12, 12, 7f, Path.Direction.CW);
        b.addCircle(16.5f, 8.5f, 6f, Path.Direction.CW);
        moon.op(a, b, Path.Op.DIFFERENCE);
        // zig-zag bolt, a single stroke
        bolt.moveTo(13.4f, 14.6f);
        bolt.lineTo(10.6f, 18.4f);
        bolt.lineTo(13.6f, 18.4f);
        bolt.lineTo(11f, 22.4f);
    }

    /** WMO code (Open-Meteo) to icon kind. */
    static int kindOf(int c) {
        if (c <= 1) return CLEAR;
        if (c == 2) return PARTLY;
        if (c == 45 || c == 48) return FOG;
        if (c >= 51 && c <= 57) return DRIZZLE;
        if ((c >= 61 && c <= 67) || (c >= 80 && c <= 82)) return RAIN;
        if ((c >= 71 && c <= 77) || c == 85 || c == 86) return SNOW;
        return c >= 95 ? STORM : CLOUDY;
    }

    void set(int wmo, boolean isDay) {
        int k = kindOf(wmo);
        if (k == kind && night == !isDay) return;
        kind = k; night = !isDay;
        invalidate();
    }

    /** Baseline-aligned row: the icon's centre sits `px` above the shared baseline (half the clock's digit height). */
    void setCentreAboveBaseline(int px) { centreShift = px; requestLayout(); }

    @Override public int getBaseline() { return centreShift >= 0 ? getMeasuredHeight() / 2 + centreShift : super.getBaseline(); }

    /** Bigger glyph (same stroke width) whose loop is advanced by the caller's own frame clock. */
    WeatherIcon sized(float glyph, float box) { glyphDp = glyph; boxDp = box; driven = true; requestLayout(); return this; }

    void setActive(boolean on) {
        if (on == active) return;
        active = on;
        removeCallbacks(frame);
        if (on) schedule();
        invalidate(); // a still frame, or the start of the loop
    }

    private void schedule() {
        removeCallbacks(frame);
        if (active && !driven && isAttachedToWindow() && isShown()) postDelayed(frame, FRAME_MS);
    }

    @Override protected void onAttachedToWindow() { super.onAttachedToWindow(); schedule(); }

    @Override protected void onDetachedFromWindow() { removeCallbacks(frame); super.onDetachedFromWindow(); }

    @Override protected void onVisibilityChanged(View v, int vis) { super.onVisibilityChanged(v, vis); if (vis == VISIBLE) schedule(); else removeCallbacks(frame); }

    @Override protected void onMeasure(int w, int h) {
        int s = Math.round(boxDp * d);
        setMeasuredDimension(s, s);
    }

    private float unitStroke; // BarItem.STROKE_DP in box units

    @Override protected void onDraw(Canvas cv) {
        float t = active ? (SystemClock.uptimeMillis() % LOOP_MS) / (float) LOOP_MS : 0.3f;
        float s = glyphDp * d / 24f;
        unitStroke = BarItem.STROKE_DP * d / s;
        cv.save();
        cv.translate((getWidth() - 24 * s) / 2f, (getHeight() - 24 * s) / 2f);
        cv.scale(s, s);
        line.setStrokeWidth(unitStroke);
        line.setAlpha(255);
        switch (kind) {
            case CLEAR: body(cv, 12, 12, 1f, t); break;
            case PARTLY: {
                float ox = 5.4f + .7f * sin(t, 1, 0);
                cv.save();
                clipCloud(cv, ox, 6.6f, .78f);
                body(cv, 9.2f, 9f, .74f, t);
                cv.restore();
                drawCloud(cv, ox, 6.6f, .78f);
                break;
            }
            case CLOUDY: drawCloud(cv, 1.2f + 1f * sin(t, 1, 0), 2.6f, .9f); break; // optical centre on the bar line
            case FOG: fog(cv, t); break;
            default:
                cv.translate(0, 1f); // cloud + precipitation: optical centre on the bar line
                if (kind == STORM) storm(cv, t); else precip(cv, t);
        }
        cv.restore();
    }

    /** sin of (turns * t + phase) turns. */
    private static float sin(float t, float turns, float phase) { return (float) Math.sin((t * turns + phase) * 2 * Math.PI); }

    @SuppressWarnings("deprecation")
    private void clipCloud(Canvas cv, float ox, float oy, float sc) {
        cv.translate(ox, oy);
        cv.scale(sc, sc);
        cv.clipPath(gap, Region.Op.DIFFERENCE);
        cv.scale(1 / sc, 1 / sc);
        cv.translate(-ox, -oy);
    }

    private void drawCloud(Canvas cv, float ox, float oy, float sc) {
        cv.save();
        cv.translate(ox, oy);
        cv.scale(sc, sc);
        line.setStrokeWidth(unitStroke / sc); // same stroke on screen at every size
        cv.drawPath(cloud, line);
        cv.restore();
        line.setStrokeWidth(unitStroke);
    }

    /** Sun by day (circle + 8 short rays, turning slowly), crescent by night (breathing a little). */
    private void body(Canvas cv, float cx, float cy, float sc, float t) {
        cv.save();
        cv.translate(cx - 12 * sc, cy - 12 * sc);
        cv.scale(sc, sc);
        line.setStrokeWidth(unitStroke / sc);
        if (night) {
            float b = 1f + .035f * sin(t, 1, 0);
            cv.scale(b, b, 12, 12);
            cv.drawPath(moon, line);
        } else {
            cv.drawCircle(12, 12, 4f, line);
            cv.rotate(45 * t, 12, 12); // 8 rays: 45 degrees per loop is seamless
            for (int i = 0; i < 8; i++) {
                cv.drawLine(12, 2.6f, 12, 4.6f, line);
                cv.rotate(45, 12, 12);
            }
        }
        cv.restore();
        line.setStrokeWidth(unitStroke);
    }

    private void fog(Canvas cv, float t) {
        float[][] l = {{4.5f, 19.5f}, {3.5f, 17f}, {6.5f, 20.5f}};
        for (int i = 0; i < 3; i++) {
            float dx = 1.1f * sin(t, 1, i / 3f);
            float y = 7.5f + i * 4.5f;
            cv.drawLine(l[i][0] + dx, y, l[i][1] + dx, y, line);
        }
    }

    private void precip(Canvas cv, float t) {
        drawCloud(cv, 1.8f, -1.6f, .85f); // cloud y 2.2..13.3
        int n = kind == RAIN ? 3 : 2; // falls per loop
        for (int i = 0; i < 3; i++) {
            float p = (t * (kind == SNOW ? 1 : n) + i / 3f) % 1f;
            float a = p < .25f ? p / .25f : p > .7f ? (1 - p) / .3f : 1f; // in under the cloud, out at the bottom
            float x = 8.2f + i * 4f, y = 15.6f + 6.4f * p;
            if (kind == SNOW) {
                line.setAlpha(Math.round(255 * a));
                line.setStrokeWidth(unitStroke * 1.35f); // a dot, a touch heavier than the line
                cv.drawPoint(x + .9f * sin(t, 1, i * .33f), y, line);
                line.setStrokeWidth(unitStroke);
            } else {
                float len = kind == RAIN ? 2.4f : 1.2f;
                line.setAlpha(Math.round(255 * a));
                cv.drawLine(x + .45f * len, y - len, x, y, line); // the drop
                line.setAlpha(Math.round(90 * a));
                cv.drawLine(x + .45f * len * 2, y - len * 2, x + .45f * len, y - len, line); // its fading tail
            }
        }
        line.setAlpha(255);
    }

    private void storm(Canvas cv, float t) {
        drawCloud(cv, 1.8f, -1.6f, .85f);
        // two soft flashes: smooth bumps in brightness, never a hard blink
        float f = (float) (Math.exp(-sq((t - .62f) / .035f)) + .7 * Math.exp(-sq((t - .71f) / .03f)));
        line.setAlpha(Math.round(255 * (.8f + .2f * Math.min(1f, f))));
        cv.drawPath(bolt, line);
        line.setAlpha(255);
    }

    private static double sq(double x) { return x * x; }
}
