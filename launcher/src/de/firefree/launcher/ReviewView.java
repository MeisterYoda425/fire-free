package de.firefree.launcher;

import android.content.Context;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.List;

/**
 * Jahresrückblick as an overlay of the home activity: 5 to 7 calm cards over the Aurora, a new one every 8 seconds,
 * left/right to move, Back to leave. The numbers come from YearReview; this class only shows them.
 */
final class ReviewView extends FrameLayout {
    static final DecelerateInterpolator EASE = new DecelerateInterpolator(1.6f);
    static final long ADVANCE_MS = 8000;
    final Handler ui = new Handler(Looper.getMainLooper());
    final Aurora aurora;
    final LinearLayout stage, dots;
    final boolean motion;
    List<YearReview.Card> cards = new ArrayList<>();
    int at = -1, gen;
    boolean ended;
    final long t0 = SystemClock.uptimeMillis() - new java.util.Random().nextInt(600_000);

    ReviewView(Context c, boolean motion) {
        super(c);
        this.motion = motion;
        setBackgroundColor(0xFF000000);
        setClickable(true);
        setTranslationZ(40);
        aurora = new Aurora(c);
        addView(aurora, new LayoutParams(-1, -1));
        stage = new LinearLayout(c);
        stage.setOrientation(LinearLayout.VERTICAL);
        LayoutParams ls = new LayoutParams(-2, -2, Gravity.CENTER_VERTICAL | Gravity.START);
        ls.setMarginStart(dp(96));
        addView(stage, ls);
        dots = new LinearLayout(c);
        LayoutParams ld = new LayoutParams(-2, -2, Gravity.BOTTOM | Gravity.START);
        ld.setMargins(dp(96), 0, 0, dp(56));
        addView(dots, ld);
        text("…", 20, 0xFFB0B0B8, false, stage);
        frame.run();
    }

    final Runnable frame = new Runnable() {
        @Override public void run() {
            if (ended) return;
            aurora.setTime(SystemClock.uptimeMillis() - t0);
            aurora.invalidate();
            ui.postDelayed(this, 100); // one 10 fps clock, like the quiet screen
        }
    };

    final Runnable advance = () -> { if (at < cards.size() - 1) show(at + 1); };

    void setCards(List<YearReview.Card> c) {
        cards = c;
        dots.removeAllViews();
        for (int i = 0; i < c.size(); i++) {
            View d = new View(getContext());
            GradientDrawable g = new GradientDrawable();
            g.setShape(GradientDrawable.OVAL);
            g.setColor(0xFFFFFFFF);
            d.setBackground(g);
            d.setAlpha(.18f);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(6), dp(6));
            lp.setMarginEnd(dp(10));
            dots.addView(d, lp);
        }
        show(0);
    }

    void failed(String msg) {
        stage.removeAllViews();
        text(msg, 20, 0xFFB0B0B8, false, stage);
    }

    void show(int i) {
        if (i < 0 || i >= cards.size() || ended) return;
        at = i;
        final int g = ++gen;
        ui.removeCallbacks(advance);
        Runnable fill = () -> {
            if (g != gen || ended) return;
            YearReview.Card c = cards.get(at);
            stage.removeAllViews();
            TextView k = text(c.kicker, 15, 0xFFB0B0B8, false, stage);
            k.setLetterSpacing(.12f);
            TextView h = text(c.head, i == 0 ? 96 : 44, 0xFFF2F2F4, false, stage);
            h.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
            h.setMaxWidth(dp(640));
            ((LinearLayout.LayoutParams) h.getLayoutParams()).topMargin = dp(14);
            for (String l : c.lines) {
                TextView t = text(l, 20, 0xFFB8B8C0, false, stage);
                t.setMaxWidth(dp(620));
                ((LinearLayout.LayoutParams) t.getLayoutParams()).topMargin = dp(12);
            }
            for (int d = 0; d < dots.getChildCount(); d++) dots.getChildAt(d).animate().alpha(d == at ? .9f : .18f).setDuration(motion ? 400 : 0).start();
            if (motion) {
                stage.setTranslationY(dp(12));
                stage.animate().alpha(1f).translationY(0).setDuration(900).setInterpolator(EASE).start();
            } else stage.setAlpha(1f);
            if (at < cards.size() - 1) ui.postDelayed(advance, ADVANCE_MS);
        };
        if (motion && stage.getChildCount() > 0 && stage.getAlpha() > 0f) stage.animate().alpha(0f).setDuration(380).withEndAction(fill).start();
        else { stage.setAlpha(0f); fill.run(); }
    }

    /** Left/right move; true = key used. Back is handled by the activity. */
    boolean key(int code) {
        if (code == KeyEvent.KEYCODE_DPAD_RIGHT) { show(Math.min(at + 1, cards.size() - 1)); return true; }
        if (code == KeyEvent.KEYCODE_DPAD_LEFT) { show(Math.max(at - 1, 0)); return true; }
        return false;
    }

    void release() {
        ended = true;
        gen++;
        ui.removeCallbacksAndMessages(null);
        stage.animate().cancel();
    }

    TextView text(String s, int sp, int color, boolean bold, LinearLayout into) {
        TextView t = new TextView(getContext());
        t.setTextSize(sp);
        t.setTextColor(color);
        t.setText(s);
        t.setLineSpacing(0, 1.2f);
        into.addView(t, new LinearLayout.LayoutParams(-2, -2));
        return t;
    }

    int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }
}
