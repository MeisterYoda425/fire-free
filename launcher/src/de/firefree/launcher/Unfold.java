package de.firefree.launcher;

import android.animation.ValueAnimator;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * The info panel beside the focused card. One view, drawn in the row's overlay (no relayout): it spans the enlarged card and the
 * panel, so one ring goes round both; the neighbours only slide (translationX).
 */
final class Unfold extends LinearLayout {
    private final MainActivity a;
    private final LinearLayout body;
    private final TextView title;
    private final TextView[] rows = new TextView[7];
    private final Card.Bar bar;
    private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG), ring = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path shape = new Path(), hole = new Path();
    private final RectF r = new RectF();
    private Tile card;
    private LinearLayout items;
    private ValueAnimator anim;
    private boolean left;
    private float f, cw, radius; // f: 0 closed .. 1 open, cw: width of the enlarged card
    private int info;

    Unfold(MainActivity act) {
        super(act);
        a = act;
        setWillNotDraw(false);
        fill.setColor(Look.SHEET_FILL);
        ring.setStyle(Paint.Style.STROKE);
        ring.setColor(0xFFFFFFFF);
        ring.setStrokeWidth(Look.u(Look.RING));
        body = new LinearLayout(act);
        body.setOrientation(VERTICAL);
        body.setGravity(Gravity.CENTER_VERTICAL);
        body.setPadding(a.dp(14), a.dp(8), a.dp(12), a.dp(8));
        title = line(Look.T_BODY, MainActivity.INK, true);
        body.addView(title);
        for (int i = 0; i < rows.length; i++) body.addView(rows[i] = line(Look.T_CAPTION, i == 0 ? MainActivity.INK : MainActivity.INK2, false));
        bar = new Card.Bar(act);
        LayoutParams lb = new LayoutParams(-1, a.dp(3));
        lb.topMargin = a.dp(6);
        body.addView(bar, lb);
        addView(body, new LayoutParams(-1, -1));
    }

    private TextView line(int sp, int color, boolean bold) {
        TextView t = Look.text(a, "", sp, color, bold ? Look.BOLD : Look.REGULAR);
        t.setEllipsize(TextUtils.TruncateAt.END);
        LayoutParams lp = new LayoutParams(-1, -2);
        lp.topMargin = a.dp(3);
        t.setLayoutParams(lp);
        return t;
    }

    void open(Tile card, LinearLayout items, int scrollX, int viewport, CardInfo c, boolean motion) {
        close(false);
        int w = card.frame.getWidth(), h = card.frame.getHeight(); // the picture; its captions stay below
        float cwNow = w * Geom.ZOOM;
        int[] at = new int[2];
        items.getLocationOnScreen(at); // screen position of the row's content: scroll included
        float x = card.getLeft() - w * (Geom.ZOOM - 1) / 2;
        // 48 dp from either screen edge, whatever the row's scroll is; no room for the full panel: it gets narrower, never cut off
        int[] side = Geom.unfoldSide(at[0] + x, cwNow, Math.round(w * (w > h ? 1.2f : w == h ? 1.9f : 1.7f)), a.getResources().getDisplayMetrics().widthPixels, Look.u(Look.EDGE));
        if (side[1] < a.dp(80)) return; // too little room to read anything: the card stays a card
        this.card = card;
        this.items = items;
        cw = cwNow;
        radius = Look.u(Look.R_CARD) * Geom.ZOOM;
        info = side[1];
        left = side[0] == 1;
        int pw = Math.round(cw) + info, ph = Math.round(h * Geom.ZOOM);
        setPadding(left ? 0 : Math.round(cw), 0, left ? Math.round(cw) : 0, 0);
        fill(c, ph);
        measure(MeasureSpec.makeMeasureSpec(pw, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(ph, MeasureSpec.EXACTLY));
        int px = Math.round(left ? x - info : x), py = Math.round(card.getTop() - h * (Geom.ZOOM - 1) / 2);
        items.getOverlay().add(this);
        int wide = Math.round(w * (1 + (Geom.ZOOM - 1) / 2)) + info; // picture and panel
        captions(card, left ? w - wide : 0, wide);
        if (getParent() instanceof ViewGroup) ((ViewGroup) getParent()).setClipChildren(false); // the enlarged height sticks out of the row
        layout(px, py, px + pw, py + ph);
        ((Look.Ring) card.frame.getForeground()).on(false);
        if (!motion) { step(1); return; }
        step(0);
        anim = ValueAnimator.ofFloat(0f, 1f).setDuration(320);
        anim.setInterpolator(MainActivity.EASE);
        anim.addUpdateListener(v -> step((float) v.getAnimatedValue()));
        anim.start();
    }

    /** Texts for the given height: rows that do not fit are dropped from the end, the rest wrap to two lines where there is room. */
    private void fill(CardInfo c, int ph) {
        title.setText(c.title);
        title.setVisibility(c.title.isEmpty() ? GONE : VISIBLE);
        bar.setVisibility(c.progress >= 0 ? VISIBLE : GONE);
        bar.set(c.progress);
        for (int i = 0; i < rows.length; i++) {
            rows[i].setVisibility(i < c.lines.size() ? VISIBLE : GONE);
            if (i < c.lines.size()) rows[i].setText(c.lines.get(i));
            rows[i].setMaxLines(2);
        }
        title.setMaxLines(2);
        int spec = MeasureSpec.makeMeasureSpec(info, MeasureSpec.EXACTLY), any = MeasureSpec.makeMeasureSpec(0, MeasureSpec.UNSPECIFIED);
        for (int i = rows.length - 1; i >= 0; i--) { body.measure(spec, any); if (body.getMeasuredHeight() <= ph) return; rows[i].setMaxLines(1); }
        body.measure(spec, any);
        if (body.getMeasuredHeight() > ph) title.setMaxLines(1);
        for (int i = rows.length - 1; i > 0; i--) { body.measure(spec, any); if (body.getMeasuredHeight() <= ph) return; rows[i].setVisibility(GONE); }
    }

    /** The lines under the picture take the unfolded width: set once per open and close, without a layout pass of the row. */
    private static void captions(Tile card, int x, int width) {
        for (int i = 1; i < card.getChildCount(); i++) {
            View t = card.getChildAt(i);
            t.measure(MeasureSpec.makeMeasureSpec(width, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(t.getHeight(), MeasureSpec.EXACTLY));
            t.layout(x, t.getTop(), x + width, t.getBottom());
        }
    }

    private void step(float v) {
        f = v;
        body.setAlpha(Math.max(0f, (v - .45f) / .55f));
        shift((info + card.getWidth() * (Geom.ZOOM - 1) / 2) * v); // the gap to the neighbour stays the same
        invalidate();
    }

    private void shift(float d) {
        int at = items.indexOfChild(card);
        if (left) for (int i = at - 1; i >= 0; i--) items.getChildAt(i).setTranslationX(-d);
        else for (int i = at + 1; at >= 0 && i < items.getChildCount(); i++) items.getChildAt(i).setTranslationX(d);
    }

    /** At once: the panel is gone, the neighbours glide back. */
    void close(boolean motion) {
        if (card == null) return;
        if (anim != null) anim.cancel();
        anim = null;
        items.getOverlay().remove(this);
        captions(card, 0, card.getWidth());
        if (card.isFocused()) ((Look.Ring) card.frame.getForeground()).on(true);
        for (int i = 0; i < items.getChildCount(); i++) {
            View n = items.getChildAt(i);
            if (n.getTranslationX() == 0) continue;
            if (motion) n.animate().translationX(0).setDuration(140).setInterpolator(MainActivity.EASE).start();
            else { n.animate().cancel(); n.setTranslationX(0); }
        }
        card = null;
        items = null;
        f = 0;
    }

    @Override protected void onDraw(Canvas c) {
        float w = getWidth(), h = getHeight(), in = Look.u(Look.RING) / 2f;
        float vis = cw + info * f, l = left ? w - vis : 0, rr = left ? w : vis; // what is unfolded so far
        hole.reset();
        r.set(left ? w - cw : 0, 0, left ? w : cw, h);
        hole.addRoundRect(r, radius, radius, Path.Direction.CW);
        shape.reset();
        r.set(l, 0, rr, h);
        shape.addRoundRect(r, radius, radius, Path.Direction.CW);
        shape.op(hole, Path.Op.DIFFERENCE); // the card itself stays uncovered, also its rounded corners
        c.drawPath(shape, fill);
        r.inset(in, in);
        c.drawRoundRect(r, radius - in, radius - in, ring);
    }

    @Override protected void dispatchDraw(Canvas c) {
        c.save();
        float w = getWidth(), vis = cw + info * f;
        c.clipRect(left ? w - vis : 0, 0, left ? w : vis, getHeight());
        super.dispatchDraw(c);
        c.restore();
    }
}
