package de.firefree.launcher;

import android.content.Context;
import android.graphics.Typeface;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

/** One card, like the player's Cards: a picture that gets ring and zoom, captions below it. The card itself takes the focus. */
final class Tile extends LinearLayout {
    final FrameLayout frame;
    final RoundImage image;

    /** w, h in px: the picture; captions make the card taller. */
    Tile(Context c, int w, int h, float radius) {
        super(c);
        setOrientation(VERTICAL);
        setClipChildren(false);
        frame = new FrameLayout(c);
        image = new RoundImage(c, Look.u(radius));
        frame.addView(image, new FrameLayout.LayoutParams(-1, -1));
        frame.setForeground(new Look.Ring(radius));
        addView(frame, new LayoutParams(w, h));
        setFocusable(true);
        if (android.os.Build.VERSION.SDK_INT >= 26) setDefaultFocusHighlightEnabled(false);
        setOnFocusChangeListener((v, has) -> Look.lift(frame, has, Look.ZOOM));
        LayoutParams lp = new LayoutParams(w, -2);
        lp.setMarginEnd(Look.u(Look.GAP));
        setLayoutParams(lp);
    }

    /** Title and grey second line, as under every landscape card of the player; null or empty = no such line. */
    Tile caption(String top, String sub) {
        line(top, Look.T_META, Look.INK, Look.MEDIUM, 11);
        line(sub, Look.T_CAPTION, Look.INK3, Look.REGULAR, 2);
        return this;
    }

    /** An episode: series, season and episode, its title. One line each, a poster is too narrow for more. */
    Tile caption(String top, String sub, String title) {
        caption(top, sub);
        line(title, Look.T_CAPTION, Look.INK3, Look.REGULAR, 2);
        return this;
    }

    /** A further line below the caption. */
    void third(String s) { line(s, Look.T_CAPTION, Look.INK3, Look.REGULAR, 2); }

    private void line(String s, int size, int color, Typeface face, int gap) {
        if (s == null || s.isEmpty()) return;
        TextView t = Look.line(getContext(), s, size, color, face);
        LayoutParams lp = new LayoutParams(-1, -2);
        lp.topMargin = Look.u(gap);
        addView(t, lp);
    }

    /** Watched part, inside the picture. */
    void progress(float part) {
        int w = frame.getLayoutParams().width - 2 * Look.u(10), h = Look.u(3);
        for (int i = 0; i < 2; i++) {
            View v = new View(getContext());
            v.setBackground(Look.box(i == 0 ? Look.TRACK : Look.INK, 1.5f));
            FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(i == 0 ? w : Math.max(h, Math.min(w, Math.round(w * part))), h, Gravity.BOTTOM | Gravity.START);
            lp.leftMargin = Look.u(Look.S1H);
            lp.bottomMargin = Look.u(Look.S1);
            frame.addView(v, lp);
        }
    }

    /** Episodes still to see, white in the corner. */
    void count(int n) {
        TextView t = Look.text(getContext(), String.valueOf(n), Look.T_CAPTION, 0xFF000000, Look.BOLD);
        t.setGravity(Gravity.CENTER);
        t.setMinWidth(Look.u(20));
        t.setPadding(Look.u(Look.S1), 0, Look.u(Look.S1), 0);
        t.setBackground(Look.box(Look.INK, 10));
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(-2, Look.u(20), Gravity.TOP | Gravity.END);
        lp.setMargins(0, Look.u(Look.S1), Look.u(Look.S1), 0);
        frame.addView(t, lp);
    }

    /** What moves when `v` is focused or pressed: a card's picture, anything else as a whole. */
    static View shown(View v) { return v instanceof Tile ? ((Tile) v).frame : v; }
}
