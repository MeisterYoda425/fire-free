package de.firefree.launcher;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.text.Layout;
import android.text.StaticLayout;
import android.text.TextPaint;
import android.view.View;

/** Synced lyrics: the current line sits in the middle and glides up when the next one starts; far lines fade out. Drawn by hand, redrawn only when something moved. */
final class LyricsView extends View {
    private final TextPaint paint = new TextPaint(TextPaint.ANTI_ALIAS_FLAG);
    private final float gap;
    private Lyrics lyrics;
    private StaticLayout[] lay = new StaticLayout[0];
    private float[] top = new float[0];
    private float total, scroll, target;
    private int cur = -2, laidW;
    private float lit = -1;
    private long lastMs;
    private boolean snap = true;
    /** Running word fills smoothly; false (motion off): a word lights whole as it starts. */
    boolean smooth = true;
    private boolean running;

    LyricsView(Context c) {
        super(c);
        float d = c.getResources().getDisplayMetrics().density;
        paint.setTextSize(30 * c.getResources().getDisplayMetrics().scaledDensity);
        paint.setTypeface(android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL));
        gap = 26 * d;
    }

    void set(Lyrics l) {
        lyrics = l;
        lay = new StaticLayout[0];
        laidW = 0;
        cur = -2;
        lit = -1;
        snap = true;
        requestLayout();
        invalidate();
    }

    @Override
    protected void onSizeChanged(int w, int h, int ow, int oh) { build(); }

    private void build() {
        int w = getWidth();
        if (lyrics == null || w <= 0) return;
        laidW = w;
        lay = new StaticLayout[lyrics.size()];
        top = new float[lay.length];
        float y = 0;
        for (int i = 0; i < lay.length; i++) {
            String t = lyrics.text[i].isEmpty() ? " " : lyrics.text[i];
            lay[i] = StaticLayout.Builder.obtain(t, 0, t.length(), paint, w).setAlignment(Layout.Alignment.ALIGN_NORMAL).build();
            top[i] = y;
            y += lay[i].getHeight() + gap;
        }
        total = y;
        snap = true;
    }

    /** A word of the current line is running: the stage then calls update() at up to 30 fps. */
    boolean sweeping() { return running && smooth; }

    /** Same lines, new word timing (arrived later): keeps layout and position. */
    void swap(Lyrics l) {
        if (lyrics == null || l == null || l.size() != lyrics.size()) return;
        lyrics = l;
        lit = -1;
        invalidate();
    }

    /** One step of the 10 fps clock: returns after redrawing only if the picture changed. */
    void update(long ticks) {
        if (lyrics == null || getHeight() == 0) return;
        if (laidW != getWidth()) build();
        int c = lyrics.lineAt(ticks);
        float l = lyrics.litPos(c, ticks, smooth);
        running = lyrics.running(c, ticks);
        long now = android.os.SystemClock.uptimeMillis();
        float dt = Math.max(0, Math.min(200, now - lastMs));
        lastMs = now;
        boolean moved = c != cur || l != lit;
        if (c != cur) {
            cur = c;
            int k = Math.max(0, Math.min(cur, lay.length - 1));
            target = top[k] + lay[k].getHeight() / 2f - getHeight() / 2f;
        }
        lit = l;
        float d = target - scroll;
        if (snap) { scroll = target; snap = false; moved = true; }
        else if (Math.abs(d) > .4f) { scroll += d * (1f - (float) Math.pow(.78, dt / 100f)); moved = true; } // eases out: about 90 % after 1 s, whatever the frame rate
        else if (d != 0) { scroll = target; moved = true; }
        if (moved) invalidate();
    }

    @Override
    protected void onDraw(Canvas c) {
        int h = getHeight();
        for (int i = 0; i < lay.length; i++) {
            float y = top[i] - scroll, lh = lay[i].getHeight();
            if (y + lh < 0 || y > h) continue;
            float mid = Math.abs(y + lh / 2f - h / 2f) / (h * .52f);
            float a = Math.max(0f, 1f - mid * mid) * (i == cur ? 1f : .5f); // the current line is full white, the rest at most half
            if (a <= .02f || lyrics.text[i].isEmpty()) continue;
            c.save();
            c.translate(0, y);
            paint.setColor(Color.argb((int) (255 * a), 255, 255, 255));
            if (i == cur && lyrics.hasWords(i)) {
                paint.setColor(Color.argb((int) (255 * a * .5f), 255, 255, 255));
                lay[i].draw(c); // upcoming words dim
                paint.setColor(Color.argb((int) (255 * a), 255, 255, 255));
                litDraw(c, lay[i], lit); // sung part bright
            } else lay[i].draw(c);
            c.restore();
        }
    }

    /** Draws the sung part of the layout bright: the whole layout lines before the one `pos` falls in (one clip) and the left part of that line. */
    private static void litDraw(Canvas c, StaticLayout l, float pos) {
        int n = l.getLineCount(), cut = (int) pos, li = 0;
        if (pos <= 0) return;
        while (li < n - 1 && l.getLineEnd(li) <= cut) li++; // layout line holding the edge
        if (li > 0) {
            c.save();
            c.clipRect(0, 0, l.getWidth(), l.getLineTop(li));
            l.draw(c);
            c.restore();
        }
        int s = l.getLineStart(li), e = l.getLineEnd(li);
        float right;
        if (pos >= e) right = l.getWidth();
        else {
            float x0 = l.getPrimaryHorizontal(Math.max(s, cut)), x1 = l.getPrimaryHorizontal(Math.min(e, cut + 1));
            right = x0 + (x1 - x0) * (pos - cut);
        }
        c.save();
        c.clipRect(0, l.getLineTop(li), right, l.getLineBottom(li));
        l.draw(c);
        c.restore();
    }
}
