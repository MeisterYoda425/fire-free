package de.firefree.launcher;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Matrix;
import android.graphics.SurfaceTexture;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.Surface;
import android.view.TextureView;
import android.view.View;
import android.view.ViewGroup;
import android.view.animation.DecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Consumer;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Detail page of a title, an overlay inside the home activity (so the home screen below keeps its state and the focus returns exactly):
 * backdrop, logo, meta, overview, actions, then rows: next episode / seasons, collection, cast, similar titles.
 * Everything below the header loads lazily and is cached for a few minutes; the header draws at once from the card's own data.
 * The home activity decides what Play and the flags do (PIN lock, refresh): see Host.
 */
final class Detail extends FrameLayout {
    interface Host {
        void play(Jf.Item it);               // the media app, through the PIN gate
        void remoteTrailer(String url);      // YouTube trailer in SmartTube, through the PIN gate
        void flagged(String path, String id, boolean on); // remember a changed flag; the rows refresh when the page closes
        boolean motion();
        float trailerVolume();
    }

    static final DecelerateInterpolator EASE = new DecelerateInterpolator(1.6f);
    static final int INK = 0xFFFFFFFF, INK2 = 0xFFB0B0B0;
    static final ExecutorService POOL = Executors.newFixedThreadPool(3);
    static final Handler MAIN = new Handler(Looper.getMainLooper());

    /** Raw answers for a few minutes: going back and forth between titles costs no requests. */
    static final Map<String, Object[]> CACHE = new LinkedHashMap<String, Object[]>(32, .75f, true) {
        @Override protected boolean removeEldestEntry(Map.Entry<String, Object[]> e) { return size() > 40; }
    };
    static final long TTL = 5 * 60_000L;

    final Jf jf;
    final Host host;
    final RoundImage back;
    final TextureView tv;
    final ScrollView scroll;
    final LinearLayout col;
    final ArrayDeque<Jf.Item> trail = new ArrayDeque<>();
    final List<View> rowBoxes = new ArrayList<>();
    Jf.Item cur, nextEp;
    int gen, videoW, videoH;
    boolean fav, seen, left;
    MediaPlayer player;
    TextView meta, overview, playBtn, trailerBtn, favBtn, seenBtn;
    LinearLayout actions;
    LinearLayout[] boxes; // next episode, seasons, collection, cast, similar

    Detail(Context c, Jf jf, Host host) {
        super(c);
        this.jf = jf;
        this.host = host;
        setBackgroundColor(0xFF000000);
        setClickable(true);
        setTranslationZ(30);
        back = new RoundImage(c, 0);
        back.setAlpha(0f);
        addView(back, new LayoutParams(-1, -1));
        tv = new TextureView(c);
        tv.setAlpha(0f);
        tv.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> crop());
        addView(tv, new LayoutParams(-1, -1));
        View scrim = new View(c);
        scrim.setBackground(new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM, new int[] {0x73000000, 0xA6000000, 0xF5000000}));
        addView(scrim, new LayoutParams(-1, -1));
        View side = new View(c);
        side.setBackground(new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, new int[] {0xE0000000, 0x66000000, 0x00000000}));
        addView(side, new LayoutParams(-1, -1));
        scroll = new ScrollView(c) {
            @Override public boolean requestChildRectangleOnScreen(View child, android.graphics.Rect rect, boolean immediate) { return false; } // scrolling is ours (calm, smooth)
        };
        scroll.setVerticalScrollBarEnabled(false);
        scroll.setFocusable(false);
        scroll.setClipChildren(false);
        col = new LinearLayout(c);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setClipChildren(false);
        col.setClipToPadding(false);
        col.setPadding(dp(64), dp(56), dp(64), dp(120));
        scroll.addView(col, new ViewGroup.LayoutParams(-1, -2));
        addView(scroll, new LayoutParams(-1, -1));
    }

    // ------------------------------------------------------------------ open / navigate

    void open(Jf.Item seed) {
        trail.clear();
        left = false;
        load(seed, false);
        if (host.motion()) {
            setAlpha(0f);
            animate().alpha(1f).setDuration(380).setInterpolator(EASE).start();
        }
    }

    /** True when the page is now gone (the caller restores the focus). */
    boolean back() {
        if (player != null) { stopTrailer(); return false; }
        if (!trail.isEmpty()) { load(trail.pop(), true); return false; }
        return true;
    }

    void pause() { left = true; stopTrailer(); }

    void resume() { left = false; }

    void release() { left = true; stopTrailer(); gen++; }

    void load(Jf.Item it, boolean fade) {
        stopTrailer();
        final int g = ++gen;
        cur = it;
        nextEp = null;
        rowBoxes.clear();
        col.removeAllViews();
        fav = it.isFav;
        seen = it.isPlayed;
        Img.into(back, Jf.backdrop(it, 1280));
        back.animate().cancel();
        back.animate().alpha(1f).setDuration(host.motion() ? 700 : 0).setInterpolator(EASE).start();
        buildHeader(it);
        boxes = new LinearLayout[5];
        String[] heads = {null, null, null, "Besetzung", "Ähnlich"};
        for (int i = 0; i < 5; i++) boxes[i] = rowBox(heads[i]);
        if (host.motion()) { col.setAlpha(0f); col.setTranslationY(dp(10)); col.animate().alpha(1f).translationY(0).setDuration(fade ? 360 : 640).setInterpolator(EASE).start(); }
        else { col.setAlpha(1f); col.setTranslationY(0); }
        scroll.scrollTo(0, 0);
        playBtn.requestFocus();
        // the full record (people, genres, overview): one request, drawn over the card data
        fetch(it.id + ":d", () -> jf.detail(it.id), json -> { if (g == gen) applyFull(json); }, g);
        String sid = it.isEpisode() && it.seriesId != null ? it.seriesId : it.id;
        boolean series = "Series".equals(it.type) || it.isEpisode();
        if (series) {
            fetch(sid + ":n", () -> jf.nextUp(sid), json -> { if (g != gen) return; List<Jf.Item> l = Jf.parse(json); if (!l.isEmpty()) { nextEp = l.get(0); applyNext(); } }, g);
            fetch(sid + ":s", () -> jf.seasons(sid), json -> { if (g == gen) fillSeasons(Jf.parse(json)); }, g);
        } else if ("Movie".equals(it.type)) {
            fetch(it.id + ":c", () -> {
                String[] c = jf.collectionOf(it.id);
                return c == null ? "" : c[1] + "\n" + jf.collection(c[0]);
            }, json -> { if (g == gen && !json.isEmpty()) fillCollection(json.substring(0, json.indexOf('\n')), Jf.parse(json.substring(json.indexOf('\n') + 1))); }, g);
        }
        fetch(sid + ":sim", () -> jf.similar(sid), json -> { if (g == gen) fillSimilar(Jf.parse(json)); }, g);
    }

    /** Cached lazy request, answered on the main thread. Errors leave the row away. */
    void fetch(String key, Callable<String> call, Consumer<String> done, int g) {
        Object[] hit;
        synchronized (CACHE) { hit = CACHE.get(key); }
        if (hit != null && System.currentTimeMillis() - (Long) hit[0] < TTL) { done.accept((String) hit[1]); return; }
        POOL.execute(() -> {
            try {
                String r = call.call();
                if (g != gen) return;
                synchronized (CACHE) { CACHE.put(key, new Object[] {System.currentTimeMillis(), r}); }
                MAIN.post(() -> { if (g == gen && !left) try { done.accept(r); } catch (Exception ignored) {} });
            } catch (Exception ignored) {}
        });
    }

    // ------------------------------------------------------------------ header

    void buildHeader(Jf.Item it) {
        LinearLayout head = new LinearLayout(getContext());
        head.setOrientation(LinearLayout.VERTICAL);
        head.setMinimumHeight(dp(330));
        head.setClipChildren(false); // the focused pill grows 6 %: its left corner must not be cut at the head's edge
        head.setClipToPadding(false);
        Jf.Pic logo = Jf.logo(it);
        TextView title = text(34, INK, false);
        title.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
        title.setText(it.isEpisode() && it.series != null ? it.series : it.name);
        title.setMaxLines(2);
        title.setEllipsize(TextUtils.TruncateAt.END);
        head.addView(title, new LinearLayout.LayoutParams(dp(520), -2));
        if (logo != null) {
            ImageView lg = new ImageView(getContext());
            lg.setAdjustViewBounds(true);
            lg.setMaxHeight(dp(110));
            lg.setMaxWidth(dp(420));
            lg.setScaleType(ImageView.ScaleType.FIT_START);
            lg.setVisibility(View.GONE);
            lg.setTag(logo.url);
            head.addView(lg, 0, new LinearLayout.LayoutParams(-2, -2));
            Img.get(getContext(), logo.url, b -> {
                if (b == null || !logo.url.equals(lg.getTag())) return;
                lg.setImageBitmap(b);
                lg.setVisibility(View.VISIBLE);
                title.setVisibility(View.GONE);
            });
        }
        if (it.isEpisode()) {
            TextView ep = text(18, INK, false);
            ep.setText(it.episodeLabel(" · ") + "  ·  " + it.name);
            head.addView(ep, margins(new LinearLayout.LayoutParams(dp(520), -2), 8));
        }
        meta = text(15, INK2, false);
        meta.setLetterSpacing(.03f);
        meta.setText(metaOf(it, null));
        head.addView(meta, margins(new LinearLayout.LayoutParams(-2, -2), 12));
        overview = text(16, 0xFFD0D0D6, false);
        overview.setLineSpacing(0, 1.3f);
        overview.setMaxLines(5);
        overview.setEllipsize(TextUtils.TruncateAt.END);
        overview.setText(it.overview == null ? "" : it.overview);
        head.addView(overview, margins(new LinearLayout.LayoutParams(dp(540), -2), 16));
        actions = new LinearLayout(getContext());
        actions.setClipChildren(false);
        playBtn = pill(it.posTicks > 0 && !it.isPlayed ? "Weiterschauen" : "Abspielen", true, () -> host.play(playTarget()));
        trailerBtn = pill("Trailer", false, this::trailer);
        trailerBtn.setVisibility(it.localTrailers > 0 || it.remoteTrailer != null ? View.VISIBLE : View.GONE);
        favBtn = pill(fav ? "Gemerkt" : "Merken", false, this::toggleFav);
        seenBtn = pill(seen ? "Gesehen" : "Als gesehen", false, this::toggleSeen);
        for (View b : new View[] {playBtn, trailerBtn, favBtn, seenBtn}) actions.addView(b, margins(new LinearLayout.LayoutParams(-2, dp(46)), 0, 12));
        head.addView(actions, margins(new LinearLayout.LayoutParams(-2, -2), 24));
        col.addView(head, new LinearLayout.LayoutParams(-1, -2));
    }

    Jf.Item playTarget() { return "Series".equals(cur.type) && nextEp != null ? nextEp : cur; }

    String metaOf(Jf.Item it, String rating) {
        List<String> p = new ArrayList<>();
        if (it.year > 0) p.add(String.valueOf(it.year));
        if (it.runTicks > 0) p.add(MainActivity.duration(it.runTicks));
        if (it.stars > 0) p.add("★ " + String.format(java.util.Locale.GERMANY, "%.1f", it.stars));
        if (rating != null && !rating.isEmpty()) p.add(rating);
        for (int i = 0; i < it.genres.size() && i < 3; i++) p.add(it.genres.get(i));
        return TextUtils.join("  ·  ", p);
    }

    void applyFull(String json) {
        try {
            JSONArray a = new JSONObject(json).optJSONArray("Items");
            if (a == null || a.length() == 0) return;
            JSONObject o = a.getJSONObject(0);
            Jf.Item f = Jf.item(o);
            Jf.Item c = cur;
            if (!f.overview.isEmpty()) overview.setText(f.overview);
            c.overview = f.overview;
            c.genres.clear();
            c.genres.addAll(f.genres);
            if (f.runTicks > 0) c.runTicks = f.runTicks;
            if (f.stars > 0) c.stars = f.stars;
            meta.setText(metaOf(c, o.optString("OfficialRating")));
            c.localTrailers = f.localTrailers;
            c.remoteTrailer = f.remoteTrailer;
            c.posTicks = f.posTicks;
            c.isPlayed = f.isPlayed;
            c.isFav = f.isFav;
            fav = f.isFav;
            seen = f.isPlayed;
            favBtn.setText(fav ? "Gemerkt" : "Merken");
            seenBtn.setText(seen ? "Gesehen" : "Als gesehen");
            playBtn.setText(c.posTicks > 0 && !c.isPlayed ? "Weiterschauen" : "Abspielen");
            trailerBtn.setVisibility(c.localTrailers > 0 || c.remoteTrailer != null ? View.VISIBLE : View.GONE);
            JSONArray pe = o.optJSONArray("People");
            if (pe != null && pe.length() > 0) fillCast(pe);
        } catch (Exception ignored) {}
    }

    void applyNext() {
        if (!"Series".equals(cur.type) && !cur.isEpisode()) return;
        LinearLayout b = boxes[0];
        b.removeAllViews();
        TextView h = heading(nextEp.isEpisode() ? "Als Nächstes" : "Weiter");
        b.addView(h);
        LinearLayout row = new LinearLayout(getContext());
        row.addView(still(nextEp));
        b.addView(scrollRow(row));
        reveal(b);
        if ("Series".equals(cur.type)) playBtn.setText(nextEp.season > 1 || nextEp.episode > 1 ? "Weiterschauen" : "Abspielen");
    }

    void fillSeasons(List<Jf.Item> seasons) {
        if (seasons.size() < 2) return; // one season: nothing to choose
        LinearLayout b = boxes[1];
        TextView h = heading("Staffeln");
        LinearLayout row = new LinearLayout(getContext());
        for (Jf.Item s : seasons) row.addView(poster(s, 104, 156, s.name, () -> host.play(s)));
        b.addView(h);
        b.addView(scrollRow(row));
        reveal(b);
    }

    void fillCollection(String name, List<Jf.Item> films) {
        if (films.size() < 2) return;
        LinearLayout b = boxes[2];
        b.removeAllViews();
        b.addView(heading(name));
        LinearLayout row = new LinearLayout(getContext());
        for (Jf.Item f : films) row.addView(poster(f, 104, 156, f.name, () -> goTo(f)));
        b.addView(scrollRow(row));
        reveal(b);
    }

    void fillCast(JSONArray people) {
        LinearLayout b = boxes[3];
        LinearLayout row = new LinearLayout(getContext());
        int n = 0;
        for (int i = 0; i < people.length() && n < 14; i++) {
            JSONObject p = people.optJSONObject(i);
            if (p == null || !"Actor".equals(p.optString("Type", "Actor")) && !"GuestStar".equals(p.optString("Type"))) continue;
            View pv = person(p);
            if (row.getChildCount() == 0) ((LinearLayout.LayoutParams) pv.getLayoutParams()).setMarginStart(-dp(12)); // 104 dp column, 80 dp circle: first circle's edge on the label's edge
            row.addView(pv);
            n++;
        }
        if (n == 0) return;
        b.addView(scrollRow(row));
        reveal(b);
    }

    void fillSimilar(List<Jf.Item> items) {
        if (items.isEmpty()) return;
        LinearLayout b = boxes[4];
        LinearLayout row = new LinearLayout(getContext());
        for (Jf.Item s : items) row.addView(poster(s, 104, 156, s.name, () -> goTo(s)));
        b.addView(scrollRow(row));
        reveal(b);
    }

    void goTo(Jf.Item it) {
        trail.push(cur);
        load(it, true);
    }

    // ------------------------------------------------------------------ actions

    void toggleFav() {
        String id = cur.isEpisode() && cur.seriesId != null ? cur.seriesId : cur.id;
        flag("/UserFavoriteItems/", id, fav, now -> { fav = now; cur.isFav = now; favBtn.setText(now ? "Gemerkt" : "Merken"); });
    }

    void toggleSeen() { flag("/UserPlayedItems/", cur.id, seen, now -> { seen = now; cur.isPlayed = now; seenBtn.setText(now ? "Gesehen" : "Als gesehen"); }); }

    void flag(String path, String id, boolean was, Consumer<Boolean> apply) {
        boolean now = !was;
        apply.accept(now); // at once; undone if the server says no
        int g = gen;
        POOL.execute(() -> {
            try {
                jf.http(was ? "DELETE" : "POST", path + id + "?userId=" + jf.user(), null);
                MAIN.post(() -> host.flagged(path, id, now));
            } catch (Exception e) {
                MAIN.post(() -> {
                    if (g == gen) apply.accept(was);
                    Toast.makeText(getContext(), "Nicht gespeichert", Toast.LENGTH_SHORT).show();
                });
            }
        });
    }

    /** Local trailer plays here over the backdrop; without one, the YouTube trailer opens in SmartTube. */
    void trailer() {
        if (player != null) { stopTrailer(); return; }
        Jf.Item it = cur;
        String id = it.isEpisode() && it.seriesId != null ? it.seriesId : it.id;
        int g = gen;
        POOL.execute(() -> {
            String url = jf.localTrailerUrl(id);
            MAIN.post(() -> {
                if (g != gen || left) return;
                if (url != null) playTrailer(url);
                else if (it.remoteTrailer != null) host.remoteTrailer(it.remoteTrailer);
                else Toast.makeText(getContext(), "Kein Trailer", Toast.LENGTH_SHORT).show();
            });
        });
    }

    void playTrailer(String url) {
        SurfaceTexture st = tv.getSurfaceTexture();
        if (st == null) return;
        try {
            MediaPlayer p = new MediaPlayer();
            player = p;
            p.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_MOVIE).build());
            p.setSurface(new Surface(st));
            Map<String, String> h = new HashMap<>();
            h.put("Authorization", jf.auth()); // header only: no token in a URL or a log
            p.setDataSource(getContext(), Uri.parse(url), h);
            p.setVolume(0f, 0f);
            p.setOnPreparedListener(x -> { if (x == player && !left) x.start(); else x.release(); });
            p.setOnVideoSizeChangedListener((x, w, hh) -> { videoW = w; videoH = hh; crop(); });
            p.setOnCompletionListener(x -> { if (x == player) stopTrailer(); });
            p.setOnInfoListener((x, what, extra) -> {
                if (what != MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START || x != player) return false;
                tv.animate().alpha(1f).setDuration(900).setInterpolator(EASE).start();
                float vol = Math.max(host.trailerVolume(), .3f);
                try { x.setVolume(vol, vol); } catch (IllegalStateException ignored) {}
                return true;
            });
            p.setOnErrorListener((x, w, e) -> { if (x == player) stopTrailer(); return true; });
            p.prepareAsync();
        } catch (Exception e) {
            stopTrailer();
        }
    }

    void stopTrailer() {
        MediaPlayer p = player;
        player = null;
        tv.animate().cancel();
        tv.setAlpha(0f);
        if (p != null) try { p.release(); } catch (Exception ignored) {}
    }

    void crop() {
        float w = tv.getWidth(), h = tv.getHeight();
        if (videoW <= 0 || videoH <= 0 || w == 0 || h == 0) return;
        float s = Math.max(w / videoW, h / videoH);
        Matrix m = new Matrix();
        m.setScale(videoW * s / w, videoH * s / h, w / 2, h / 2);
        tv.setTransform(m);
    }

    // ------------------------------------------------------------------ pieces

    LinearLayout rowBox(String head) {
        LinearLayout b = new LinearLayout(getContext());
        b.setOrientation(LinearLayout.VERTICAL);
        b.setClipChildren(false);
        if (head != null) b.addView(heading(head));
        b.setVisibility(View.GONE);
        col.addView(b, margins(new LinearLayout.LayoutParams(-1, -2), 20));
        rowBoxes.add(b);
        return b;
    }

    void reveal(LinearLayout b) {
        if (b.getVisibility() == View.VISIBLE) return;
        b.setVisibility(View.VISIBLE);
        if (host.motion()) { b.setAlpha(0f); b.animate().alpha(1f).setDuration(500).setInterpolator(EASE).start(); }
    }

    TextView heading(String s) {
        TextView h = text(15, INK2, false);
        h.setLetterSpacing(.04f);
        h.setText(s);
        h.setPadding(0, 0, 0, dp(10));
        return h;
    }

    HorizontalScrollView scrollRow(LinearLayout row) {
        HorizontalScrollView hs = new HorizontalScrollView(getContext());
        hs.setHorizontalScrollBarEnabled(false);
        hs.setFocusable(false);
        hs.setClipChildren(false);
        hs.setClipToPadding(false);
        hs.setPadding(0, dp(10), dp(8), dp(14)); // first card's visible edge = the label's edge (a zoomed card grows into the page margin, nothing clips it)
        row.setClipChildren(false);
        hs.addView(row);
        return hs;
    }

    /** Poster card with name below: ring and a slight lift on focus. */
    View poster(Jf.Item it, int wDp, int hDp, String name, Runnable click) {
        LinearLayout c = new LinearLayout(getContext());
        c.setOrientation(LinearLayout.VERTICAL);
        FrameLayout box = new FrameLayout(getContext());
        RoundImage img = new RoundImage(getContext(), dp(10));
        Img.into(img, Jf.poster(it, 360));
        box.addView(img, new LayoutParams(-1, -1));
        ring(box, 10);
        Press.click(box, 1.06f, .95f, click);
        box.setContentDescription(name);
        c.addView(box, new LinearLayout.LayoutParams(dp(wDp), dp(hDp)));
        TextView t = text(12, INK2, false);
        t.setSingleLine(true);
        t.setEllipsize(TextUtils.TruncateAt.END);
        t.setText(name);
        c.addView(t, margins(new LinearLayout.LayoutParams(dp(wDp), -2), 8));
        c.setLayoutParams(margins(new LinearLayout.LayoutParams(-2, -2), 0, 14));
        return c;
    }

    /** The next episode: wide still with "S1 · E3" and the title. */
    View still(Jf.Item ep) {
        LinearLayout c = new LinearLayout(getContext());
        c.setOrientation(LinearLayout.VERTICAL);
        FrameLayout box = new FrameLayout(getContext());
        RoundImage img = new RoundImage(getContext(), dp(10));
        Img.into(img, Jf.img(ep, ep.id, "Primary", ep.primaryTag, "maxWidth=640"));
        box.addView(img, new LayoutParams(-1, -1));
        ring(box, 10);
        Press.click(box, 1.06f, .95f, () -> host.play(ep));
        box.setContentDescription(ep.name);
        c.addView(box, new LinearLayout.LayoutParams(dp(220), dp(124)));
        TextView t = text(13, INK, false);
        t.setSingleLine(true);
        t.setEllipsize(TextUtils.TruncateAt.END);
        t.setText(ep.episodeLabel(" · ") + "  " + ep.name);
        c.addView(t, margins(new LinearLayout.LayoutParams(dp(220), -2), 8));
        c.setLayoutParams(margins(new LinearLayout.LayoutParams(-2, -2), 0, 14));
        return c;
    }

    View person(JSONObject p) {
        LinearLayout c = new LinearLayout(getContext());
        c.setOrientation(LinearLayout.VERTICAL);
        c.setGravity(Gravity.CENTER_HORIZONTAL);
        FrameLayout box = new FrameLayout(getContext());
        RoundImage img = new RoundImage(getContext(), dp(40));
        String tag = p.optString("PrimaryImageTag", "");
        if (!tag.isEmpty()) Img.into(img, new Jf.Pic(Jf.base + "/Items/" + p.optString("Id") + "/Images/Primary?maxHeight=240&quality=80&tag=" + tag, null));
        box.addView(img, new LayoutParams(-1, -1));
        ring(box, 40);
        box.setContentDescription(p.optString("Name"));
        c.addView(box, new LinearLayout.LayoutParams(dp(80), dp(80)));
        TextView n = text(13, INK, false), r = text(12, INK2, false);
        for (TextView t : new TextView[] {n, r}) { t.setSingleLine(true); t.setEllipsize(TextUtils.TruncateAt.END); t.setGravity(Gravity.CENTER); }
        n.setText(p.optString("Name"));
        r.setText(p.optString("Role"));
        c.addView(n, margins(new LinearLayout.LayoutParams(dp(104), -2), 8));
        c.addView(r, new LinearLayout.LayoutParams(dp(104), -2));
        c.setLayoutParams(margins(new LinearLayout.LayoutParams(-2, -2), 0, 10));
        return c;
    }

    /** Focus ring + lift; also scrolls the page so the focused row sits calmly near the top. */
    void ring(FrameLayout box, int radiusDp) {
        GradientDrawable ring = new GradientDrawable();
        ring.setCornerRadius(dp(radiusDp));
        ring.setColor(0);
        box.setForeground(ring);
        box.setFocusable(true);
        box.setOnFocusChangeListener((v, has) -> {
            ring.setStroke(has ? dp(2) : 0, 0xFFFFFFFF);
            v.animate().scaleX(has ? 1.06f : 1f).scaleY(has ? 1.06f : 1f).setDuration(host.motion() ? 200 : 0).setInterpolator(EASE).start();
            if (has) follow(v);
        });
    }

    void follow(View v) {
        View x = v;
        while (x.getParent() != null && x.getParent() != col) { if (!(x.getParent() instanceof View)) return; x = (View) x.getParent(); }
        if (x.getParent() != col) return;
        int y = x == col.getChildAt(0) ? 0 : Math.max(0, x.getTop() - dp(96));
        if (host.motion()) scroll.smoothScrollTo(0, y); else scroll.scrollTo(0, y);
    }

    /** Pill: grey text; primary = faint disc; focused = white disc, dark text (like the top bar). */
    TextView pill(String label, boolean primary, Runnable click) {
        TextView c = text(17, INK2, false);
        c.setText(label);
        c.setGravity(Gravity.CENTER);
        c.setPadding(dp(22), 0, dp(22), 0);
        c.setFocusable(true);
        c.setTag(primary ? "x" : null);
        Press.click(c, 1.06f, .95f, click);
        c.setOnFocusChangeListener((v, has) -> {
            paint((TextView) v, has);
            v.animate().scaleX(has ? 1.06f : 1f).scaleY(has ? 1.06f : 1f).setDuration(host.motion() ? 200 : 0).setInterpolator(EASE).start();
            if (has) follow(v);
        });
        paint(c, false);
        return c;
    }

    void paint(TextView c, boolean focus) {
        boolean primary = c.getTag() != null;
        GradientDrawable g = new GradientDrawable();
        g.setCornerRadius(dp(23));
        g.setColor(focus ? 0xFFFFFFFF : primary ? 0x2EFFFFFF : 0x12FFFFFF);
        c.setBackground(g);
        c.setTextColor(focus ? 0xFF000000 : primary ? INK : INK2);
    }

    TextView text(int sp, int color, boolean bold) {
        TextView t = new TextView(getContext());
        t.setTextSize(sp);
        t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        return t;
    }

    LinearLayout.LayoutParams margins(LinearLayout.LayoutParams p, int top) { p.topMargin = dp(top); return p; }

    LinearLayout.LayoutParams margins(LinearLayout.LayoutParams p, int top, int end) { p.topMargin = dp(top); p.setMarginEnd(dp(end)); return p; }

    int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }
}
