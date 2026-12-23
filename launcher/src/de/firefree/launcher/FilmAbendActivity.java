package de.firefree.launcher;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Matrix;
import android.graphics.SurfaceTexture;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.Surface;
import android.view.TextureView;
import android.view.View;
import android.view.ViewGroup;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;

/**
 * Filmabend: how much time, what mood, then three unwatched films as large poster cards. The focused one shows its backdrop and plays its local
 * trailer softly, like the home hero. OK hands the film back to the home screen (which opens it like any other card, PIN lock included).
 */
public class FilmAbendActivity extends Activity {
    static final DecelerateInterpolator EASE = new DecelerateInterpolator(1.6f);
    static final int INK = 0xFFFFFFFF, INK2 = 0xFFB0B0B0;

    final Handler ui = new Handler();
    Jf jf;
    SharedPreferences prefs;
    FrameLayout root, stageSetup, stageCards;
    RoundImage back;
    TextureView trailerView;
    View scrim;
    MediaPlayer player;
    TextView note;
    LinearLayout cardRow;
    final List<View> timeChips = new ArrayList<>(), moodChips = new ArrayList<>();
    View again, go;
    int time, mood;
    List<Mood.Film> pool;
    final Map<String, Jf.Item> byId = new HashMap<>();
    List<Jf.Item> shown = new ArrayList<>();
    Jf.Item focusedItem;
    boolean left, inCards, failed;
    int videoW, videoH;

    @Override
    protected void attachBaseContext(android.content.Context base) { super.attachBaseContext(MainActivity.designScaled(base)); }

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        jf = new Jf(this);
        prefs = getSharedPreferences("ui", MODE_PRIVATE);
        time = Math.min(prefs.getInt("faTime", Mood.ANY_TIME), Mood.ANY_TIME);
        mood = Math.min(prefs.getInt("faMood", Mood.ANY_MOOD), Mood.ANY_MOOD);
        root = new FrameLayout(this);
        root.setBackgroundColor(0xFF000000);
        root.setClipChildren(false);
        root.addView(Aurora.live(this, android.provider.Settings.Global.getFloat(getContentResolver(), android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f) != 0f), Aurora.liveSize(this)); // under the film backdrop
        back = new RoundImage(this, 0);
        back.setAlpha(0f);
        root.addView(back, new FrameLayout.LayoutParams(-1, -1));
        trailerView = new TextureView(this);
        trailerView.setAlpha(0f);
        trailerView.addOnLayoutChangeListener((v, l, t, r, bt, ol, ot, or, ob) -> crop());
        root.addView(trailerView, new FrameLayout.LayoutParams(-1, -1));
        scrim = new View(this);
        scrim.setBackground(new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM, new int[] {0xCC000000, 0xB0000000, 0xE6000000}));
        scrim.setAlpha(0f);
        root.addView(scrim, new FrameLayout.LayoutParams(-1, -1));
        buildSetup();
        buildCards();
        setContentView(root);
        refreshChips();
        enter(stageSetup);
        (time == Mood.ANY_TIME && mood == Mood.ANY_MOOD ? moodChips.get(Mood.ANY_MOOD) : moodChips.get(mood)).requestFocus();
        new Thread(() -> {
            try {
                List<Jf.Item> all = jf.unwatchedMovies();
                List<Mood.Film> films = new ArrayList<>();
                for (Jf.Item it : all) { byId.put(it.id, it); films.add(new Mood.Film(it.id, it.genres, it.runTicks / 600_000_000L)); }
                ui.post(() -> pool = films);
            } catch (Exception e) {
                ui.post(() -> { failed = true; pool = new ArrayList<>(); });
            }
        }).start();
    }

    // ------------------------------------------------------------------ setup: time and mood

    void buildSetup() {
        stageSetup = new FrameLayout(this);
        stageSetup.setClipChildren(false);
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setClipChildren(false);
        TextView t = text(34, INK, false);
        t.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
        t.setText("Filmabend");
        col.addView(t, new LinearLayout.LayoutParams(-2, -2));
        col.addView(label("Wie viel Zeit?", 44));
        col.addView(chipRow(Mood.TIMES, timeChips, true), new LinearLayout.LayoutParams(-1, -2));
        col.addView(label("Wonach ist dir?", 36));
        col.addView(chipRow(Mood.MOODS, moodChips, false), new LinearLayout.LayoutParams(-1, -2));
        go = chip("Los", this::go);
        LinearLayout.LayoutParams lg = new LinearLayout.LayoutParams(-2, dp(46));
        lg.topMargin = dp(32);
        col.addView(go, lg);
        // the column spans the screen between the 96 dp margins (a wrap_content column took its width from the title and squeezed the chips)
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(-1, -2, Gravity.CENTER_VERTICAL);
        lp.setMarginStart(dp(96));
        lp.setMarginEnd(dp(96));
        stageSetup.addView(col, lp);
        root.addView(stageSetup, new FrameLayout.LayoutParams(-1, -1));
    }

    TextView label(String s, int topDp) {
        TextView l = text(15, INK2, false);
        l.setLetterSpacing(.04f);
        l.setText(s);
        l.setLayoutParams(margins(new LinearLayout.LayoutParams(-2, -2), topDp, 0));
        return l;
    }

    LinearLayout.LayoutParams margins(LinearLayout.LayoutParams p, int top, int end) {
        p.topMargin = dp(top);
        p.setMarginEnd(dp(end));
        return p;
    }

    /** Chips side by side, wrapping onto a second line when the row is full. */
    Flow chipRow(String[] names, List<View> into, boolean isTime) {
        Flow row = new Flow(this, dp(12), dp(12));
        row.setPadding(0, dp(14), 0, 0);
        for (int i = 0; i < names.length; i++) {
            int n = i;
            View c = chip(names[i], () -> {
                if (isTime) { time = n; refreshChips(); moodChips.get(mood).requestFocus(); }
                else { mood = n; refreshChips(); go(); }
            });
            into.add(c);
            row.addView(c, new ViewGroup.LayoutParams(-2, dp(46)));
        }
        return row;
    }

    /** Minimal wrapping row (lines of views, fixed gaps); children draw outside their box when zoomed. */
    static final class Flow extends ViewGroup {
        final int hgap, vgap;

        Flow(Context c, int hgap, int vgap) {
            super(c);
            this.hgap = hgap;
            this.vgap = vgap;
            setClipChildren(false);
            setClipToPadding(false);
        }

        /** Places the children (when `put`) and returns {used width, height}. */
        int[] flow(int maxW, boolean put) {
            int x = 0, y = 0, line = 0, used = 0;
            for (int i = 0; i < getChildCount(); i++) {
                View v = getChildAt(i);
                if (v.getVisibility() == GONE) continue;
                int w = v.getMeasuredWidth(), h = v.getMeasuredHeight();
                if (x > 0 && x + w > maxW) { x = 0; y += line + vgap; line = 0; }
                if (put) v.layout(getPaddingLeft() + x, getPaddingTop() + y, getPaddingLeft() + x + w, getPaddingTop() + y + h);
                x += w + hgap;
                used = Math.max(used, x - hgap);
                line = Math.max(line, h);
            }
            return new int[] {used, y + line};
        }

        @Override protected void onMeasure(int ws, int hs) {
            int maxW = Math.max(0, MeasureSpec.getSize(ws) - getPaddingLeft() - getPaddingRight());
            for (int i = 0; i < getChildCount(); i++) {
                View v = getChildAt(i);
                if (v.getVisibility() == GONE) continue;
                v.measure(MeasureSpec.makeMeasureSpec(maxW, MeasureSpec.AT_MOST), MeasureSpec.makeMeasureSpec(v.getLayoutParams().height, MeasureSpec.EXACTLY));
            }
            int[] r = flow(maxW, false);
            setMeasuredDimension(MeasureSpec.getMode(ws) == MeasureSpec.EXACTLY ? MeasureSpec.getSize(ws) : r[0] + getPaddingLeft() + getPaddingRight(), r[1] + getPaddingTop() + getPaddingBottom());
        }

        @Override protected void onLayout(boolean changed, int l, int t, int r, int b) {
            flow(Math.max(0, r - l - getPaddingLeft() - getPaddingRight()), true);
        }
    }

    /** Pill: grey text; chosen = white text on a faint disc; focused = white disc, dark text (like the top bar). */
    View chip(String label, Runnable click) {
        TextView c = text(17, INK2, false);
        c.setId(View.generateViewId());
        c.setText(label);
        c.setGravity(Gravity.CENTER);
        c.setPadding(dp(22), 0, dp(22), 0);
        c.setFocusable(true);
        Press.click(c, 1.06f, .95f, click);
        c.setOnFocusChangeListener((v, has) -> {
            paintChip((TextView) v, has);
            v.animate().scaleX(has ? 1.06f : 1f).scaleY(has ? 1.06f : 1f).setDuration(200).setInterpolator(EASE).start();
        });
        paintChip(c, false);
        return c;
    }

    void paintChip(TextView c, boolean focus) {
        boolean chosen = c.getTag() != null;
        GradientDrawable g = new GradientDrawable();
        g.setCornerRadius(dp(23));
        g.setColor(focus ? 0xFFFFFFFF : chosen ? 0x2EFFFFFF : 0x12FFFFFF);
        c.setBackground(g);
        c.setTextColor(focus ? 0xFF000000 : chosen ? INK : INK2);
    }

    void refreshChips() {
        for (int i = 0; i < timeChips.size(); i++) { timeChips.get(i).setTag(i == time ? "x" : null); paintChip((TextView) timeChips.get(i), timeChips.get(i).hasFocus()); }
        for (int i = 0; i < moodChips.size(); i++) { moodChips.get(i).setTag(i == mood ? "x" : null); paintChip((TextView) moodChips.get(i), moodChips.get(i).hasFocus()); }
        // up/down land on the chosen chip of the next row (not on whichever is nearest), the way down ends at "Los"
        for (View v : timeChips) v.setNextFocusDownId(moodChips.get(mood).getId());
        for (View v : moodChips) { v.setNextFocusUpId(timeChips.get(time).getId()); v.setNextFocusDownId(go.getId()); }
        go.setNextFocusUpId(moodChips.get(mood).getId());
    }

    // ------------------------------------------------------------------ the three suggestions

    void buildCards() {
        stageCards = new FrameLayout(this);
        stageCards.setVisibility(View.GONE);
        TextView t = text(30, INK, false);
        t.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
        t.setText("Heute Abend");
        FrameLayout.LayoutParams lt = new FrameLayout.LayoutParams(-2, -2, Gravity.TOP | Gravity.START);
        lt.setMargins(dp(96), dp(44), 0, 0);
        stageCards.addView(t, lt);
        note = text(15, INK2, false);
        FrameLayout.LayoutParams ln = new FrameLayout.LayoutParams(-2, -2, Gravity.TOP | Gravity.START);
        ln.setMargins(dp(96), dp(88), 0, 0);
        stageCards.addView(note, ln);
        again = chip("Neu mischen", this::reshuffle);
        FrameLayout.LayoutParams la = new FrameLayout.LayoutParams(-2, dp(46), Gravity.TOP | Gravity.END);
        la.setMargins(0, dp(44), dp(96), 0);
        stageCards.addView(again, la);
        stageCards.setClipChildren(false);
        cardRow = new LinearLayout(this);
        cardRow.setClipChildren(false); // the focused poster grows 7 %
        cardRow.setGravity(Gravity.CENTER);
        FrameLayout.LayoutParams lr = new FrameLayout.LayoutParams(-1, -2, Gravity.CENTER);
        lr.topMargin = dp(80);
        stageCards.addView(cardRow, lr);
        root.addView(stageCards, new FrameLayout.LayoutParams(-1, -1));
    }

    void go() {
        prefs.edit().putInt("faTime", time).putInt("faMood", mood).apply();
        if (pool == null) { ui.postDelayed(this::go, 300); return; } // the list is still loading
        showPicks(false);
    }

    void reshuffle() {
        addRecent(shown); // what you have just seen comes last the next time
        showPicks(true);
    }

    List<String> recent() {
        String s = prefs.getString("faRecent", "");
        List<String> l = new ArrayList<>();
        if (!s.isEmpty()) for (String x : s.split("[|]")) l.add(x);
        return l;
    }

    void addRecent(List<Jf.Item> items) {
        List<String> r = recent();
        for (Jf.Item it : items) { r.remove(it.id); r.add(it.id); }
        while (r.size() > 30) r.remove(0);
        prefs.edit().putString("faRecent", android.text.TextUtils.join("|", r)).apply();
    }

    void showPicks(boolean again) {
        Mood.Result res = Mood.pick(pool, mood, time, recent(), 3, new Random());
        shown = new ArrayList<>();
        for (Mood.Film f : res.films) shown.add(byId.get(f.id));
        addRecent(shown);
        stopTrailer();
        cardRow.removeAllViews();
        for (Jf.Item it : shown) cardRow.addView(card(it));
        note.setText(failed ? "Server nicht erreichbar." : shown.isEmpty() ? "Nichts Ungesehenes gefunden." : res.note);
        note.setVisibility(note.getText().length() == 0 ? View.GONE : View.VISIBLE);
        inCards = true;
        if (!again) swap(stageSetup, stageCards);
        else { stageCards.setAlpha(0f); stageCards.animate().alpha(1f).setDuration(500).setInterpolator(EASE).start(); }
        View first = cardRow.getChildCount() > 0 ? ((LinearLayout) cardRow.getChildAt(Math.min(1, cardRow.getChildCount() - 1))).getChildAt(0) : this.again;
        first.requestFocus();
    }

    View card(Jf.Item it) {
        int w = dp(200), h = dp(300); // leaves room for title and meta line on 540 dp
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setClipChildren(false);
        FrameLayout box = new FrameLayout(this);
        box.setClipChildren(false);
        RoundImage poster = new RoundImage(this, dp(10));
        Img.into(poster, Jf.poster(it, 720));
        box.addView(poster, new FrameLayout.LayoutParams(-1, -1));
        GradientDrawable ring = new GradientDrawable();
        ring.setCornerRadius(dp(10));
        ring.setColor(0);
        box.setForeground(ring);
        box.setFocusable(true);
        box.setTag(it);
        box.setContentDescription(it.name);
        box.setOnFocusChangeListener((v, has) -> {
            ring.setStroke(has ? dp(2) : 0, 0xFFFFFFFF);
            v.animate().scaleX(has ? 1.07f : 1f).scaleY(has ? 1.07f : 1f).setDuration(220).setInterpolator(EASE).start();
            if (has) focused(it);
        });
        Press.click(box, 1.07f, .95f, () -> open(it));
        col.addView(box, new LinearLayout.LayoutParams(w, h));
        TextView name = text(18, INK, true), meta = text(14, INK2, false);
        name.setSingleLine(true);
        name.setEllipsize(android.text.TextUtils.TruncateAt.END);
        name.setText(it.name);
        List<String> parts = new ArrayList<>();
        if (it.year > 0) parts.add(String.valueOf(it.year));
        if (it.runTicks > 0) parts.add(MainActivity.duration(it.runTicks).replace(". ", " ").replace(".", ""));
        if (it.stars > 0) parts.add("★ " + String.format(java.util.Locale.GERMANY, "%.1f", it.stars));
        meta.setText(android.text.TextUtils.join("  ·  ", parts));
        col.addView(name, margins(new LinearLayout.LayoutParams(w, -2), 18, 0));
        col.addView(meta, margins(new LinearLayout.LayoutParams(w, -2), 3, 0));
        col.setLayoutParams(margins(new LinearLayout.LayoutParams(-2, -2), 0, 0));
        ((LinearLayout.LayoutParams) col.getLayoutParams()).setMarginStart(dp(18));
        ((LinearLayout.LayoutParams) col.getLayoutParams()).setMarginEnd(dp(18));
        return col;
    }

    /** The focused film: its backdrop settles in, a moment later its trailer follows, soft. */
    void focused(Jf.Item it) {
        if (it == focusedItem) return;
        focusedItem = it;
        stopTrailer();
        Img.into(back, Jf.backdrop(it, 1280));
        back.animate().cancel();
        back.animate().alpha(1f).setDuration(700).setInterpolator(EASE).start();
        scrim.animate().alpha(1f).setDuration(700).start();
        ui.removeCallbacks(startTrailer);
        if (prefs.getBoolean("autoTrailer", true)) ui.postDelayed(startTrailer, 1400);
    }

    final Runnable startTrailer = () -> {
        Jf.Item it = focusedItem;
        if (it == null || left) return;
        new Thread(() -> {
            String url = jf.localTrailerUrl(it.id);
            ui.post(() -> { if (url != null && it == focusedItem && !left) playTrailer(url); });
        }).start();
    };

    void playTrailer(String url) {
        SurfaceTexture st = trailerView.getSurfaceTexture();
        if (st == null) return;
        try {
            MediaPlayer p = new MediaPlayer();
            player = p;
            p.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_MOVIE).build());
            p.setSurface(new Surface(st));
            Map<String, String> h = new HashMap<>();
            h.put("Authorization", jf.auth());
            p.setDataSource(this, Uri.parse(url), h);
            p.setVolume(0f, 0f);
            p.setLooping(true);
            p.setOnPreparedListener(x -> { if (x == player && !left) x.start(); else x.release(); });
            p.setOnVideoSizeChangedListener((x, w, hh) -> { videoW = w; videoH = hh; crop(); });
            p.setOnInfoListener((x, what, extra) -> {
                if (what != MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START || x != player) return false;
                trailerView.animate().alpha(1f).setDuration(1100).setInterpolator(EASE).start();
                float tv = MainActivity.TRAILER_VOL[prefs.getInt("trailerVol", 2)];
                android.animation.ValueAnimator vol = android.animation.ValueAnimator.ofFloat(0f, tv).setDuration(1800);
                vol.addUpdateListener(a -> { if (x == player) try { x.setVolume((float) a.getAnimatedValue(), (float) a.getAnimatedValue()); } catch (IllegalStateException ignored) {} });
                if (tv > 0) vol.start();
                return true;
            });
            p.setOnErrorListener((x, w, e) -> { if (x == player) stopTrailer(); return true; });
            p.prepareAsync();
        } catch (Exception e) {
            stopTrailer();
        }
    }

    void stopTrailer() {
        ui.removeCallbacks(startTrailer);
        MediaPlayer p = player;
        player = null;
        trailerView.animate().cancel();
        trailerView.setAlpha(0f);
        if (p != null) try { p.release(); } catch (Exception ignored) {}
    }

    void crop() {
        float w = trailerView.getWidth(), h = trailerView.getHeight();
        if (videoW <= 0 || videoH <= 0 || w == 0 || h == 0) return;
        float s = Math.max(w / videoW, h / videoH);
        Matrix m = new Matrix();
        m.setScale(videoW * s / w, videoH * s / h, w / 2, h / 2);
        trailerView.setTransform(m);
    }

    void open(Jf.Item it) {
        setResult(RESULT_OK, new Intent().putExtra("id", it.id));
        finish();
    }

    // ------------------------------------------------------------------ stages, keys, lifecycle

    void enter(View stage) {
        stage.setVisibility(View.VISIBLE);
        stage.setAlpha(0f);
        stage.setTranslationY(dp(10));
        stage.animate().alpha(1f).translationY(0).setDuration(700).setInterpolator(EASE).start();
    }

    void swap(View from, View to) {
        from.animate().alpha(0f).setDuration(260).withEndAction(() -> from.setVisibility(View.GONE)).start();
        enter(to);
    }

    /** Back from the suggestions to the questions. */
    void backToSetup() {
        inCards = false;
        stopTrailer();
        focusedItem = null;
        back.animate().alpha(0f).setDuration(500).start();
        scrim.animate().alpha(0f).setDuration(500).start();
        stageCards.animate().alpha(0f).setDuration(260).withEndAction(() -> stageCards.setVisibility(View.GONE)).start();
        stageSetup.setVisibility(View.VISIBLE);
        enter(stageSetup);
        moodChips.get(mood).requestFocus();
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        if (e.getKeyCode() == KeyEvent.KEYCODE_BACK) {
            if (e.getAction() == KeyEvent.ACTION_UP) { if (inCards) backToSetup(); else finish(); }
            return true;
        }
        return super.dispatchKeyEvent(e);
    }

    TextView text(int sp, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setTextSize(sp);
        t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        return t;
    }

    int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }

    @Override
    protected void onPause() {
        Press.reset(); // no dip or late action left over
        left = true;
        stopTrailer();
        super.onPause();
        if (!isFinishing()) finish();
    }
}
