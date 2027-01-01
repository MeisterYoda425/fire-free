package de.firefree.launcher;

import android.animation.AnimatorListenerAdapter;
import android.animation.ValueAnimator;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.ArrayList;

/**
 * The one bar over the home screen and every page, built like the player's Header: wordmark left, glass pill with the pages
 * exactly in the middle, round search button right. Left of the button a small status line (data rate, sleep timer, weather, clock).
 */
final class Header extends FrameLayout {
    interface Cb {
        void tab(int i);      // OK on a tab
        void tabFocus(int i); // the focus rests on a tab: show its page, the focus stays here
        void search();
        void house();
    }

    static final String[] TABS = {"Start", "Apps", "Einstellungen"};
    private static final int REST_MS = 350; // passing over a tab loads nothing

    final TextView rate, rain, sleep, wx, clock;
    final WeatherIcon wxIcon;
    private final MainActivity a;
    private final Logo logo;
    private final LinearLayout pill;
    private final ImageView search, house;
    private final View white;
    private int active, pendingWas = -1; // pendingWas: the active tab before a focus change whose page has not followed yet
    private int pillFill = -1, searchFill = -1; // what they are painted with now
    private boolean hidden, houseLit;
    private ValueAnimator slide;
    private float x = -1, w;
    private Runnable rest;

    Header(MainActivity act, Cb cb) {
        super(act);
        a = act;
        setClipChildren(false);
        forceHasOverlappingRendering(false); // fades with the first press: no layer of its own for that
        FrameLayout bar = new FrameLayout(act);
        bar.setClipChildren(false);
        LayoutParams bl = new LayoutParams(-1, Look.u(Look.BAR), Gravity.TOP);
        bl.setMargins(Look.u(Look.EDGE), Look.u(Look.BAR_TOP), Look.u(Look.EDGE), Look.u(Look.S1H));
        addView(bar, bl);
        logo = new Logo(act, 20);
        LinearLayout left = new LinearLayout(act); // the rate stands here: on the right it ran into the tabs beside weather and clock
        left.setGravity(Gravity.CENTER_VERTICAL);
        left.setClipChildren(false);
        left.addView(logo);
        bar.addView(left, new LayoutParams(-2, -2, Gravity.START | Gravity.CENTER_VERTICAL));

        int in = Look.u(3), th = Look.u(Look.CTRL - 6);
        FrameLayout box = new FrameLayout(act);
        box.setBackground(Look.glass(Look.CTRL / 2f, Look.BAR_FILL));
        white = new View(act);
        LayoutParams wl = new LayoutParams(Look.u(10), th);
        wl.topMargin = in;
        box.addView(white, wl);
        pill = new LinearLayout(act);
        pill.setPadding(in, in, in, in);
        box.addView(pill, new LayoutParams(-2, Look.u(Look.CTRL)));
        bar.addView(box, new LayoutParams(-2, Look.u(Look.CTRL), Gravity.CENTER));
        for (int i = 0; i < TABS.length; i++) {
            int n = i;
            TextView t = Look.text(act, TABS[i], Look.T_BODY, Look.INK_TAB, Look.MEDIUM);
            t.setGravity(Gravity.CENTER);
            t.setPadding(Look.u(Look.GAP), 0, Look.u(Look.GAP), 0);
            t.setFocusable(true);
            if (android.os.Build.VERSION.SDK_INT >= 26) t.setDefaultFocusHighlightEnabled(false);
            t.setOnFocusChangeListener((v, has) -> {
                removeCallbacks(rest);
                if (!has && pendingWas >= 0) { setActive(pendingWas); pendingWas = -1; } // left before the page followed: the pill goes back
                if (has && n != active) {
                    pendingWas = active < 0 ? 0 : active;
                    setActive(n); // the pill moves at once, the page follows when the focus rests
                    postDelayed(rest = () -> { pendingWas = -1; if (v.isFocused()) cb.tabFocus(n); }, REST_MS);
                }
                paint();
            });
            Press.click(t, 1f, 1f, () -> { removeCallbacks(rest); pendingWas = -1; cb.tab(n); });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, th);
            if (i > 0) lp.leftMargin = Look.u(Look.NUDGE);
            pill.addView(t, lp);
        }

        LinearLayout right = new LinearLayout(act);
        right.setGravity(Gravity.CENTER_VERTICAL);
        right.setClipChildren(false);
        rate = status(Look.T_CAPTION, Look.INK, Look.REGULAR);
        rate.setText("↓ –");
        rate.setWidth((int) Math.ceil(rate.getPaint().measureText("↓ 888 Mbit/s"))); // fixed: a new reading only redraws its text
        left.addView(rate, gap(20));
        rain = status(Look.T_CAPTION, Look.INK, Look.REGULAR);
        left.addView(rain, gap(20));
        sleep = status(Look.T_CAPTION, Look.INK, Look.MEDIUM);
        right.addView(sleep);
        wxIcon = new WeatherIcon(act).size(20, 20);
        right.addView(wxIcon, gap(16));
        wx = status(Look.T_META, Look.INK, Look.MEDIUM);
        right.addView(wx, gap(4));
        clock = status(Look.T_BODY, Look.INK, Look.MEDIUM);
        clock.setGravity(Gravity.END);
        right.addView(clock, gap(16));
        house = round(right, Look.Icon.HOUSE, "Zuhause", cb::house);
        house.setVisibility(GONE);
        search = round(right, Look.Icon.SEARCH, "Suchen", cb::search);
        bar.addView(right, new LayoutParams(-2, -2, Gravity.END | Gravity.CENTER_VERTICAL));
        for (View v : new View[] {rain, sleep, wxIcon, wx}) v.setVisibility(GONE);
        paint();
    }

    private ImageView round(LinearLayout into, int icon, String name, Runnable act) {
        ImageView v = Look.icon(a, icon, Look.ICON, Look.INK);
        v.setContentDescription(name);
        v.setFocusable(true);
        if (android.os.Build.VERSION.SDK_INT >= 26) v.setDefaultFocusHighlightEnabled(false);
        v.setOnFocusChangeListener((x, has) -> paint());
        Press.click(v, 1f, .94f, act);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Look.u(Look.CTRL), Look.u(Look.CTRL));
        lp.leftMargin = Look.u(Look.GAP);
        into.addView(v, lp);
        return v;
    }

    /** The house button is there while the service has devices for this user. */
    void house(boolean on) {
        if (!on && house.isFocused()) search.requestFocus();
        house.setVisibility(on ? VISIBLE : GONE);
    }

    private TextView status(int size, int color, android.graphics.Typeface face) {
        TextView t = Look.text(a, "", size, color, face);
        t.setFontFeatureSettings("tnum"); // equal digits: clock and rate never wobble
        t.setShadowLayer(Look.u(4), 0, Look.u(1), 0xD0000000); // bright pictures
        return t;
    }

    private static LinearLayout.LayoutParams gap(int left) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
        lp.leftMargin = Look.u(left);
        return lp;
    }

    /** As wide as the widest time of the format, so a new minute never moves its neighbours. */
    void clockFormat(boolean half) {
        int want = (int) Math.ceil(clock.getPaint().measureText(half ? "12:88 PM" : "88:88"));
        if (clock.getMinWidth() != want) clock.setWidth(want);
    }

    // ---- focus

    boolean has(View v) { return v != null && (v == search || v == house || v.getParent() == pill); }

    void focusActive() { (active < 0 ? search : pill.getChildAt(active)).requestFocus(); }

    void focusTab(int i) { pendingWas = -1; setActive(i); pill.getChildAt(i).requestFocus(); }

    /** Left/right inside the bar; the ends hold. */
    void step(View from, int by) {
        ArrayList<View> all = new ArrayList<>();
        for (int i = 0; i < pill.getChildCount(); i++) all.add(pill.getChildAt(i));
        if (house.getVisibility() == VISIBLE) all.add(house);
        all.add(search);
        all.get(Math.max(0, Math.min(all.size() - 1, all.indexOf(from) + by))).requestFocus();
    }

    /** From below only the page you are on can be reached: another tab would switch the page. */
    @Override public void addFocusables(ArrayList<View> out, int direction, int mode) {
        if (hidden) return;
        if (hasFocus()) super.addFocusables(out, direction, mode);
        else (active < 0 ? search : pill.getChildAt(active)).addFocusables(out, direction, mode);
    }

    // ---- the white pill

    /** -1 = none (the search page). */
    void setActive(int i) {
        if (i == active && x >= 0) return;
        active = i;
        paint();
        move(true);
    }

    @Override protected void onLayout(boolean changed, int l, int t, int r, int b) {
        super.onLayout(changed, l, t, r, b);
        if (changed || x < 0) post(() -> move(false));
    }

    private void move(boolean animate) {
        if (slide != null) { slide.removeAllListeners(); slide.cancel(); } // fast presses: go on from where the pill is now
        if (active < 0) { white.setVisibility(INVISIBLE); return; }
        View t = pill.getChildAt(active);
        if (t.getWidth() == 0) return;
        boolean was = white.getVisibility() == VISIBLE;
        white.setVisibility(VISIBLE);
        float to = t.getLeft(), tw = t.getWidth(), x0 = x, w0 = w;
        if (!animate || x < 0 || !was) { place(to, tw, true); return; }
        slide = ValueAnimator.ofFloat(0f, 1f).setDuration(180);
        slide.setInterpolator(new DecelerateInterpolator());
        slide.addUpdateListener(v -> { float f = (float) v.getAnimatedValue(); place(x0 + (to - x0) * f, w0 + (tw - w0) * f, false); });
        slide.addListener(new AnimatorListenerAdapter() {
            @Override public void onAnimationEnd(android.animation.Animator an) { place(to, tw, true); }
        });
        slide.start();
    }

    /** While sliding the width changes without a layout pass; the end state is laid out once. */
    private void place(float left, float width, boolean settle) {
        x = left;
        w = width;
        white.setTranslationX(left - white.getLeft());
        white.setRight(white.getLeft() + Math.round(width));
        ViewGroup.LayoutParams lp = white.getLayoutParams();
        if (settle && lp.width != Math.round(width)) { lp.width = Math.round(width); white.setLayoutParams(lp); }
    }

    private static final int GLASS = 0;

    /** The focused one is white with dark writing. Focus on the page: the current one has a quiet light fill. Focus on another part of the bar: none. */
    private void paint() {
        boolean bar = false;
        for (int i = 0; i < pill.getChildCount(); i++) bar |= pill.getChildAt(i).isFocused();
        boolean on = search.isFocused();
        boolean home = house.isFocused();
        if (home != houseLit || house.getBackground() == null) {
            houseLit = home;
            house.setBackground(home ? Look.box(0xFFFFFFFF, Look.CTRL / 2f) : Look.glass(Look.CTRL / 2f, Look.BAR_FILL));
            house.setColorFilter(home ? 0xFF000000 : Look.INK);
        }
        int fill = bar ? 0xFFFFFFFF : on || home ? 0 : 0x33FFFFFF, sf = on ? 0xFFFFFFFF : active < 0 && !bar ? 0x33FFFFFF : GLASS;
        if (fill != pillFill || white.getBackground() == null) white.setBackground(Look.box(pillFill = fill, (Look.CTRL - 6) / 2f));
        if (sf != searchFill || search.getBackground() == null) {
            searchFill = sf;
            search.setBackground(sf == GLASS ? Look.glass(Look.CTRL / 2f, Look.BAR_FILL) : Look.box(sf, Look.CTRL / 2f));
            search.setColorFilter(on ? 0xFF000000 : Look.INK);
        }
        for (int i = 0; i < pill.getChildCount(); i++)
            ((TextView) pill.getChildAt(i)).setTextColor(i != active ? Look.INK_TAB : bar ? 0xFF000000 : Look.INK);
    }

    // ---- scrolling

    void setScroll(int y) { ((View) logo.getParent()).setAlpha(1f - Math.max(0f, Math.min(1f, y / (float) Look.u(72)))); }

    boolean hidden() { return hidden; }

    /** Out of the way while the focus is deep in the rows. */
    void setHidden(boolean h) {
        if (h == hidden) return;
        hidden = h;
        animate().cancel();
        animate().translationY(h ? -Look.u(Look.BAR_TOP + Look.BAR) : 0f).alpha(h ? 0f : 1f).setDuration(Look.PAGE_MS).setInterpolator(new DecelerateInterpolator()).start();
    }
}
