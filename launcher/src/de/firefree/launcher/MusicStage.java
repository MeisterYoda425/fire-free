package de.firefree.launcher;

import android.graphics.Typeface;
import android.os.SystemClock;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.List;
import org.json.JSONObject;

/**
 * Quiet mode while this user plays music (anywhere): large cover, title, artist and the synced lyrics. The session is polled
 * (every 3 s while shown, every 6 s while waiting for music); between polls the position is counted locally (PlayClock).
 * Lives inside the quiet screen's drifting box, so the burn-in drift applies; the clock of the quiet screen drives frame().
 */
final class MusicStage extends FrameLayout {
    private final MainActivity a;
    private final RoundImage cover;
    private final TextView title, artist;
    private final LyricsView lyr;
    private final LinearLayout left;
    private final PlayClock clock = new PlayClock();
    private String track = "";
    private Lyrics lyrics;
    private boolean on, shown, self, hasLyrics;
    /** Word timing comes from our own server on its own thread (the shared net thread must not wait up to 4 s); negative answers are kept for the session. */
    private static final java.util.concurrent.ExecutorService wordNet = java.util.concurrent.Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "ff-words");
        t.setDaemon(true);
        return t;
    });
    private static final java.util.Set<String> noWords = java.util.Collections.synchronizedSet(new java.util.HashSet<String>());
    private boolean sweepOn;
    private final Runnable sweep = new Runnable() {
        @Override public void run() { // up to 30 fps, only while a word runs, the stage is shown and the song plays
            sweepOn = false;
            if (!on || !shown || lyrics == null || !clock.has || clock.paused) return;
            lyr.update(clock.ticks(SystemClock.elapsedRealtime()));
            if (lyr.sweeping()) { sweepOn = true; a.ui.postDelayed(this, 33); }
        }
    };
    private final Runnable poll = new Runnable() {
        @Override public void run() { pollNow(); }
    };
    private final Runnable selfFrame = new Runnable() {
        @Override public void run() {
            if (!on) return;
            frame();
            a.ui.postDelayed(this, MainActivity.AMB_FRAME);
        }
    };

    MusicStage(MainActivity act) {
        super(act);
        a = act;
        setVisibility(GONE);
        setOutlineProvider(null);
        left = new LinearLayout(act);
        left.setOrientation(LinearLayout.VERTICAL);
        cover = new RoundImage(act, act.dp(10));
        title = act.text(26, MainActivity.INK, true);
        title.setSingleLine(true);
        title.setEllipsize(TextUtils.TruncateAt.END);
        artist = act.text(17, MainActivity.INK2, false);
        artist.setSingleLine(true);
        artist.setEllipsize(TextUtils.TruncateAt.END);
        artist.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
        left.addView(cover, new LinearLayout.LayoutParams(act.dp(300), act.dp(300)));
        LinearLayout.LayoutParams lt = new LinearLayout.LayoutParams(-1, -2);
        lt.topMargin = act.dp(22);
        left.addView(title, lt);
        LinearLayout.LayoutParams la = new LinearLayout.LayoutParams(-1, -2);
        la.topMargin = act.dp(4);
        left.addView(artist, la);
        lyr = new LyricsView(act);
        addView(left);
        addView(lyr);
        layout(false);
    }

    /** Cover and text left, lyrics right; without lyrics the cover moves to the middle and grows. */
    private void layout(boolean lyricsOn) {
        hasLyrics = lyricsOn;
        int side = a.dp(lyricsOn ? 260 : 400);
        LinearLayout.LayoutParams cp = (LinearLayout.LayoutParams) cover.getLayoutParams();
        cp.width = cp.height = side;
        cover.setLayoutParams(cp);
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(side, -2, lyricsOn ? Gravity.START | Gravity.CENTER_VERTICAL : Gravity.CENTER);
        lp.setMarginStart(lyricsOn ? a.dp(80) : 0);
        left.setLayoutParams(lp);
        left.setGravity(Gravity.START);
        FrameLayout.LayoutParams ly = new FrameLayout.LayoutParams(a.dp(480), -1, Gravity.END);
        ly.setMarginEnd(a.dp(64)); // 960 - 64 - 480 = 416: 76 dp clear of the cover (80 + 260)
        ly.topMargin = ly.bottomMargin = a.dp(60);
        lyr.setLayoutParams(ly);
        lyr.setVisibility(lyricsOn ? VISIBLE : GONE);
    }

    boolean visible() { return shown; }

    private String session = ""; // what plays the shown song

    void skip(boolean next) {
        String s = session;
        a.net.execute(() -> {
            try { a.jf.skip(s, next); a.ui.postDelayed(poll, 700); }
            catch (Exception e) { a.ui.post(() -> a.toast("Nicht möglich auf diesem Gerät")); }
        });
    }

    /** Quiet screen appeared. selfDrive: no shared clock (motion off), so the stage counts its own frames while shown. */
    void start(boolean selfDrive) {
        on = true;
        self = selfDrive;
        lyr.smooth = a.motionAllowed();
        a.ui.removeCallbacks(poll);
        a.ui.post(poll);
    }

    /** Quiet screen left: nothing keeps running, no bitmap or lyrics stays in memory. */
    void stop() {
        on = false;
        a.ui.removeCallbacks(poll);
        a.ui.removeCallbacks(selfFrame);
        a.ui.removeCallbacks(sweep);
        sweepOn = false;
        clock.clear();
        track = "";
        lyrics = null;
        lyr.set(null);
        cover.set(null, false);
        cover.setTag(null);
        animate().cancel();
        setVisibility(GONE);
        shown = false;
    }

    private void pollNow() {
        a.ui.removeCallbacks(poll);
        if (!on) return;
        a.net.execute(() -> {
            JSONObject found = null;
            boolean ok = false;
            try {
                List<JSONObject> l = a.jf.playing();
                ok = true;
                for (JSONObject s : l) if ("Audio".equals(s.optJSONObject("NowPlayingItem").optString("Type"))) { found = s; break; }
            } catch (Exception ignored) {}
            JSONObject f = found;
            boolean fok = ok;
            a.ui.post(() -> { if (on && fok) apply(f); });
        });
        a.ui.postDelayed(poll, shown ? 3000 : 6000);
    }

    private void apply(JSONObject s) {
        if (s == null) { show(false); clock.clear(); track = ""; return; }
        JSONObject np = s.optJSONObject("NowPlayingItem"), ps = s.optJSONObject("PlayState");
        session = s.optString("Id");
        Jf.Item it = Jf.item(np);
        boolean paused = ps != null && ps.optBoolean("IsPaused");
        long age = paused ? 0 : Jf.ageMs(s.optString("LastPlaybackCheckIn"), System.currentTimeMillis() + Jf.serverSkew);
        clock.sync(it.id, ps == null ? 0 : ps.optLong("PositionTicks"), paused, SystemClock.elapsedRealtime(), age);
        if (!it.id.equals(track)) { // new track: cover, text, lyrics
            track = it.id;
            lyrics = null;
            lyr.set(null);
            layout(false);
            MainActivity.setT(title, it.name);
            MainActivity.setT(artist, it.artist == null ? "" : it.year > 0 ? it.artist + "  ·  " + it.year : it.artist);
            Img.into(cover, Jf.poster(it, 640));
            String id = it.id;
            a.net.execute(() -> {
                String json = a.jf.lyrics(id);
                Lyrics l = json == null ? null : Lyrics.fromJson(json);
                a.ui.post(() -> {
                    if (!on || !id.equals(track)) return;
                    lyrics = l;
                    lyr.set(l);
                    layout(l != null);
                    frame();
                    if (l != null) words(id, l);
                });
            });
        }
        show(true);
        frame();
    }

    /** After the normal lyrics: word timing for them from <origin of STATUS_URL>/words/<id> (404 = none). Never delays the lines. */
    private void words(String id, Lyrics base) {
        if (Svc.url.isEmpty() || noWords.contains(id)) return;
        wordNet.execute(() -> {
            Lyrics w = null;
            boolean none = false;
            try {
                String j = Lyrics.fetchWords(Svc.url, id);
                w = j == null ? null : base.withWordsJson(j);
                none = w == null;
            } catch (Exception ignored) {} // network trouble: try again next time
            if (none) noWords.add(id);
            Lyrics f = w;
            if (f != null) a.ui.post(() -> {
                if (!on || !id.equals(track) || lyrics != base) return;
                lyrics = f;
                lyr.swap(f);
                frame();
            });
        });
    }

    private void show(boolean vis) {
        if (shown == vis) return;
        shown = vis;
        a.musicShown(vis);
        animate().cancel();
        if (vis) {
            setAlpha(0f);
            setVisibility(VISIBLE);
            if (a.motionAllowed()) animate().alpha(1f).setDuration(900).setInterpolator(MainActivity.EASE).start(); else setAlpha(1f);
            if (self) { a.ui.removeCallbacks(selfFrame); a.ui.post(selfFrame); }
            a.ui.removeCallbacks(poll);
            a.ui.postDelayed(poll, 3000);
        } else {
            a.ui.removeCallbacks(selfFrame);
            setVisibility(GONE);
            setAlpha(1f);
            a.ui.removeCallbacks(poll);
            a.ui.postDelayed(poll, 6000);
        }
    }

    /** One step of the 10 fps clock. */
    void frame() {
        if (!shown || lyrics == null || !clock.has) return;
        lyr.update(clock.ticks(SystemClock.elapsedRealtime()));
        if (lyr.sweeping() && !clock.paused && !sweepOn) { sweepOn = true; a.ui.postDelayed(sweep, 33); }
    }
}
