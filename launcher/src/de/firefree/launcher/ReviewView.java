package de.firefree.launcher;

import android.content.Context;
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
    private Runnable retry; // set while the error page shows "Erneut versuchen"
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
        ls.setMarginStart(Look.u(Look.EDGE));
        addView(stage, ls);
        dots = new LinearLayout(c);
        LayoutParams ld = new LayoutParams(-2, -2, Gravity.BOTTOM | Gravity.START);
        ld.setMargins(Look.u(Look.EDGE), 0, 0, Look.u(36));
        addView(dots, ld);
        text("…", 16, Look.INK2, Look.REGULAR);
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
            d.setBackground(Look.box(Look.INK, 2.5f));
            d.setAlpha(.3f);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Look.u(5), Look.u(5));
            lp.setMarginEnd(Look.u(6));
            dots.addView(d, lp);
        }
        show(0);
    }

    void failed(String msg) {
        stage.removeAllViews();
        text(msg, 16, Look.INK2, Look.REGULAR);
    }

    /** The server did not answer: the message and one focused pill. OK asks again. */
    void failed(String msg, Runnable again) {
        failed(msg);
        TextView b = text("Erneut versuchen", Look.T_BODY, 0xFF000000, Look.BOLD);
        b.setGravity(Gravity.CENTER);
        b.setPadding(Look.u(Look.S3), 0, Look.u(Look.S3), 0);
        b.setBackground(Look.box(Look.INK, Look.CTA / 2f));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, Look.u(Look.CTA));
        lp.topMargin = Look.u(Look.S3);
        b.setLayoutParams(lp);
        retry = () -> {
            retry = null;
            stage.removeAllViews();
            text("…", 16, Look.INK2, Look.REGULAR);
            again.run();
        };
        b.setOnClickListener(v -> { if (retry != null) retry.run(); });
        b.setFocusable(true);
        b.requestFocus(); // for VoiceView; the activity sends the keys to key()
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
            text(c.kicker, 16, Look.META, Look.MEDIUM);
            TextView h = text(c.head, i == 0 ? 88 : 40, Look.INK, Look.BOLD);
            h.setMaxWidth(Look.u(640));
            ((LinearLayout.LayoutParams) h.getLayoutParams()).topMargin = Look.u(Look.S1);
            for (String l : c.lines) {
                TextView t = text(l, 18, Look.META, Look.REGULAR);
                t.setMaxWidth(Look.u(620));
                ((LinearLayout.LayoutParams) t.getLayoutParams()).topMargin = Look.u(Look.S1);
            }
            for (int d = 0; d < dots.getChildCount(); d++) dots.getChildAt(d).animate().alpha(d == at ? 1f : .3f).setDuration(motion ? Look.PAGE_MS : 0).start();
            if (motion) {
                stage.animate().alpha(1f).setDuration(Look.PAGE_MS).setInterpolator(EASE).start();
            } else stage.setAlpha(1f);
            if (at < cards.size() - 1) ui.postDelayed(advance, ADVANCE_MS);
        };
        if (motion && stage.getChildCount() > 0 && stage.getAlpha() > 0f) stage.animate().alpha(0f).setDuration(Look.FOCUS_MS).withEndAction(fill).start();
        else { stage.setAlpha(0f); fill.run(); }
    }

    /** Left/right move; true = key used. Back is handled by the activity. */
    boolean key(int code) {
        if (retry != null && (code == KeyEvent.KEYCODE_DPAD_CENTER || code == KeyEvent.KEYCODE_ENTER)) { retry.run(); return true; }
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

    TextView text(String s, float size, int color, android.graphics.Typeface face) {
        TextView t = Look.text(getContext(), s, size, color, face);
        t.setLineSpacing(0, 1.2f);
        stage.addView(t, new LinearLayout.LayoutParams(-2, -2));
        return t;
    }
}
