package de.firefree.launcher;

import android.animation.ValueAnimator;
import android.app.Activity;
import android.graphics.Matrix;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.util.Log;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;

/**
 * Musikvideo-Kanal: an endless shuffle of the library's music videos, full screen, direct play. A file that does not play is
 * skipped and logged; five failures in a row end the channel. Right/left: next/previous, OK: pause, up: caption, Back or Home: leave.
 * The whole screen stays black except the picture: title, artist and year show for 6 s at the start of every video.
 */
public class MusicVideoActivity extends Activity {
    static final int CAPTION_MS = 6000, FAIL_LIMIT = 5, STALL_MS = 15_000;

    final Handler ui = new Handler();
    Jf jf;
    FrameLayout root;
    SurfaceView view; // straight to the display hardware: a TextureView goes through the GPU and stutters at 4K
    View black, shade;
    LinearLayout caption;
    TextView title, sub, note;
    MediaPlayer player;
    Deck deck;
    final Map<String, Jf.Item> items = new HashMap<>();
    boolean surfaceReady, loaded, paused, playing, left;
    int failures, videoW, videoH;
    String currentId;

    @Override
    protected void attachBaseContext(android.content.Context base) { super.attachBaseContext(MainActivity.designScaled(base)); }

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        jf = new Jf(this);
        root = new FrameLayout(this);
        root.setBackgroundColor(0xFF000000);
        view = new SurfaceView(this);
        view.getHolder().addCallback(new SurfaceHolder.Callback() {
            @Override public void surfaceCreated(SurfaceHolder h) { surfaceReady = true; begin(); }
            @Override public void surfaceChanged(SurfaceHolder h, int f, int w, int hh) {}
            @Override public void surfaceDestroyed(SurfaceHolder h) {
                surfaceReady = false;
                MediaPlayer p = player;
                if (p != null) try { p.setDisplay(null); } catch (Exception ignored) {}
            }
        });
        root.addOnLayoutChangeListener((v, l, t, r, b2, ol, ot, or, ob) -> { if (r - l != or - ol || b2 - t != ob - ot) fit(); });
        root.addView(view, new FrameLayout.LayoutParams(-1, -1, Gravity.CENTER));
        shade = new View(this);
        shade.setBackground(new GradientDrawable(GradientDrawable.Orientation.BOTTOM_TOP, new int[] {0xC0000000, 0x70000000, 0x00000000}));
        shade.setAlpha(0f);
        root.addView(shade, new FrameLayout.LayoutParams(-1, dp(240), Gravity.BOTTOM));
        caption = new LinearLayout(this);
        caption.setOrientation(LinearLayout.VERTICAL);
        caption.setAlpha(0f);
        title = text(30, 0xFFFFFFFF, true);
        sub = text(18, 0xFFB0B0B0, false);
        sub.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
        title.setSingleLine(true);
        sub.setSingleLine(true);
        title.setEllipsize(android.text.TextUtils.TruncateAt.END);
        sub.setEllipsize(android.text.TextUtils.TruncateAt.END);
        caption.addView(title, new LinearLayout.LayoutParams(-1, -2));
        LinearLayout.LayoutParams ls = new LinearLayout.LayoutParams(-1, -2);
        ls.topMargin = dp(4);
        caption.addView(sub, ls);
        FrameLayout.LayoutParams lc = new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM | Gravity.START);
        lc.setMargins(dp(56), 0, dp(56), dp(48));
        root.addView(caption, lc);
        black = new View(this);
        black.setBackgroundColor(0xFF000000);
        root.addView(black, new FrameLayout.LayoutParams(-1, -1));
        note = text(18, 0xFFB0B0B0, false);
        note.setAlpha(0f);
        root.addView(note, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));
        setContentView(root);
        new Thread(() -> {
            try {
                String g = getSharedPreferences("ui", MODE_PRIVATE).getString("mvGenre", "");
                List<Jf.Item> all = jf.musicVideos(g);
                if (all.isEmpty() && !g.isEmpty()) all = jf.musicVideos("");
                List<String> ids = new java.util.ArrayList<>();
                for (Jf.Item it : all) { items.put(it.id, it); ids.add(it.id); }
                Deck d = new Deck(ids, new Random());
                ui.post(() -> { deck = d; loaded = true; begin(); });
            } catch (Exception e) {
                Log.w("FireFree", "musikvideo list: " + e);
                ui.post(() -> end("Keine Verbindung zum Server"));
            }
        }).start();
    }

    TextView text(int sp, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setTextSize(sp);
        t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        return t;
    }

    int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }

    boolean motion() {
        return android.provider.Settings.Global.getFloat(getContentResolver(), android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f) > 0f;
    }

    /** Both the list and the surface are there: the first video. */
    void begin() {
        if (!loaded || !surfaceReady || player != null || currentId != null || left) return;
        if (deck.size() == 0) { end("Keine Musikvideos"); return; }
        play(deck.next());
    }

    void play(String id) {
        release();
        if (left || id == null) return;
        currentId = id;
        paused = false;
        Jf.Item it = items.get(id);
        net(() -> {
            String why = jf.musicVideoProblem(id);
            ui.post(() -> {
                if (left || !id.equals(currentId)) return;
                if (why != null) { fail(id, why); return; }
                start(id, it);
            });
        });
    }

    void net(Runnable r) { new Thread(r).start(); }

    void start(String id, Jf.Item it) {
        if (!surfaceReady) { fail(id, "keine Fläche"); return; }
        try {
            MediaPlayer p = new MediaPlayer();
            player = p;
            p.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_MOVIE).build());
            p.setDisplay(view.getHolder());
            Map<String, String> h = new HashMap<>();
            h.put("Authorization", jf.auth()); // header: the token never lands in a URL or a log
            p.setDataSource(this, Uri.parse(jf.directUrl(id)), h);
            p.setVolume(0f, 0f);
            p.setOnPreparedListener(x -> {
                if (x != player || left) return;
                if (!hasVideo(x)) { fail(id, "kein Bild (VP9 in mp4)"); return; }
                x.start();
                playing = true;
                root.setKeepScreenOn(true);
            });
            p.setOnVideoSizeChangedListener((x, w, hh) -> { videoW = w; videoH = hh; fit(); });
            p.setOnInfoListener((x, what, extra) -> {
                if (what != MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START || x != player) return false;
                ui.removeCallbacks(stall);
                failures = 0;
                fade(black, 0f, 800);
                volume(x, 0f, 1f, 900);
                showCaption(it, CAPTION_MS);
                return true;
            });
            p.setOnCompletionListener(x -> { if (x == player) next(true); });
            p.setOnErrorListener((x, w, e) -> {
                if (x == player) fail(id, "Fehler " + w + "/" + e);
                return true;
            });
            ui.postDelayed(stall, STALL_MS); // a picture that never comes (codec without decoder) counts as a failure
            p.prepareAsync();
        } catch (Exception e) {
            fail(id, e.toString());
        }
    }

    static boolean hasVideo(MediaPlayer p) {
        for (MediaPlayer.TrackInfo t : p.getTrackInfo()) if (t.getTrackType() == MediaPlayer.TrackInfo.MEDIA_TRACK_TYPE_VIDEO) return true;
        return false;
    }

    final Runnable stall = () -> { if (currentId != null) fail(currentId, "kein Bild nach " + STALL_MS / 1000 + " s"); };

    void fail(String id, String why) {
        Jf.Item it = items.get(id);
        Log.w("FireFree", "musikvideo uebersprungen: " + (it == null ? id : it.name + " [" + id + "]") + " (" + why + ")");
        ui.removeCallbacks(stall);
        release();
        if (++failures >= FAIL_LIMIT) { end("Musikvideos lassen sich gerade nicht abspielen"); return; }
        black.setAlpha(1f);
        play(deck.next());
    }

    /** Soft black fade out, then the next (or previous) video. */
    void next(boolean forward) {
        if (left || deck == null) return;
        String id = forward ? deck.next() : deck.previous();
        MediaPlayer p = player;
        if (p != null && playing && motion()) volume(p, 1f, 0f, 350);
        ui.removeCallbacks(stall);
        hideCaption();
        Runnable go = () -> { if (!left) play(id); };
        if (motion()) { fade(black, 1f, 400); ui.postDelayed(go, 420); } else { black.setAlpha(1f); go.run(); }
    }

    void release() {
        ui.removeCallbacks(stall);
        MediaPlayer p = player;
        player = null;
        playing = false;
        root.setKeepScreenOn(false);
        if (p != null) try { p.release(); } catch (Exception ignored) {}
    }

    void end(String message) {
        if (left) return;
        release();
        black.setAlpha(1f);
        note.setText(message);
        fade(note, 1f, 600);
        ui.postDelayed(this::finish, 3200);
    }

    void togglePause() {
        MediaPlayer p = player;
        if (p == null || !playing) return;
        try {
            if (paused) { p.start(); paused = false; root.setKeepScreenOn(true); showCaption(items.get(currentId), CAPTION_MS); }
            else { p.pause(); paused = true; root.setKeepScreenOn(false); showCaption(items.get(currentId), -1); } // caption stays while paused
        } catch (IllegalStateException ignored) {}
    }

    void showCaption(Jf.Item it, int ms) {
        if (it == null) return;
        ui.removeCallbacks(captionOff);
        String pre = it.artist + " - "; // the server names videos "artist - song"; the artist stands in the line below
        title.setText(it.artist != null && it.name.startsWith(pre) ? it.name.substring(pre.length()) : it.name);
        sub.setText(it.artist == null ? (it.year > 0 ? String.valueOf(it.year) : "") : it.year > 0 ? it.artist + "  ·  " + it.year : it.artist);
        fade(caption, 1f, 600);
        fade(shade, 1f, 600);
        if (ms > 0) ui.postDelayed(captionOff, ms);
    }

    final Runnable captionOff = this::hideCaption;

    void hideCaption() {
        ui.removeCallbacks(captionOff);
        fade(caption, 0f, 900);
        fade(shade, 0f, 900);
    }

    void fade(View v, float to, int ms) {
        v.animate().cancel();
        if (motion()) v.animate().alpha(to).setDuration(ms).setInterpolator(new android.view.animation.DecelerateInterpolator(1.6f)).start(); else v.setAlpha(to);
    }

    void volume(MediaPlayer p, float from, float to, int ms) {
        ValueAnimator a = ValueAnimator.ofFloat(from, to).setDuration(motion() ? ms : 0);
        a.addUpdateListener(x -> { if (p == player) try { p.setVolume((float) x.getAnimatedValue(), (float) x.getAnimatedValue()); } catch (IllegalStateException ignored) {} });
        a.start();
    }

    /** Whole picture, no cropping: black bars rather than a cut-off video. */
    /** The view itself gets the picture's size; around it stays black. */
    void fit() {
        int w = root.getWidth(), h = root.getHeight();
        if (videoW <= 0 || videoH <= 0 || w == 0 || h == 0) return;
        float k = Math.min(w / (float) videoW, h / (float) videoH);
        FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) view.getLayoutParams();
        int vw = Math.round(videoW * k), vh = Math.round(videoH * k);
        if (lp.width == vw && lp.height == vh) return;
        lp.width = vw;
        lp.height = vh;
        view.post(() -> view.setLayoutParams(lp));
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        int k = e.getKeyCode();
        if (e.getAction() != KeyEvent.ACTION_DOWN) return k == KeyEvent.KEYCODE_BACK ? onBack(e) : super.dispatchKeyEvent(e);
        if (e.getRepeatCount() > 0) return true;
        switch (k) {
            case KeyEvent.KEYCODE_DPAD_RIGHT: case KeyEvent.KEYCODE_MEDIA_NEXT: case KeyEvent.KEYCODE_MEDIA_FAST_FORWARD: next(true); return true;
            case KeyEvent.KEYCODE_DPAD_LEFT: case KeyEvent.KEYCODE_MEDIA_PREVIOUS: case KeyEvent.KEYCODE_MEDIA_REWIND: next(false); return true;
            case KeyEvent.KEYCODE_DPAD_CENTER: case KeyEvent.KEYCODE_ENTER: case KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE: case KeyEvent.KEYCODE_MEDIA_PLAY: case KeyEvent.KEYCODE_MEDIA_PAUSE:
                togglePause(); return true;
            case KeyEvent.KEYCODE_DPAD_UP: if (!paused) showCaption(items.get(currentId), CAPTION_MS); return true;
            case KeyEvent.KEYCODE_DPAD_DOWN: return true;
            default: return super.dispatchKeyEvent(e);
        }
    }

    boolean onBack(KeyEvent e) { finish(); return true; }

    /** Home, screen off, another app: nothing keeps playing or holding the screen awake. */
    @Override
    protected void onPause() {
        left = true;
        release();
        super.onPause();
        if (!isFinishing()) finish();
    }
}
