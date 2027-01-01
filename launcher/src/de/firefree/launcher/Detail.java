package de.firefree.launcher;

import android.content.Context;
import android.graphics.Matrix;
import android.graphics.SurfaceTexture;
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
 * laid out like the player's DetailView: full-screen picture, logo, meta, overview, actions at its foot, then rows: next episode / seasons, collection, cast, similar titles.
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

    static final DecelerateInterpolator EASE = Look.EASE;
    static final ExecutorService POOL = Executors.newFixedThreadPool(3);
    static final Handler MAIN = new Handler(Looper.getMainLooper());

    /** Raw answers for a few minutes: going back and forth between titles costs no requests. */
    static final Map<String, Object[]> CACHE = new LinkedHashMap<String, Object[]>(32, .75f, true) {
        @Override protected boolean removeEldestEntry(Map.Entry<String, Object[]> e) { return size() > 40; }
    };
    static final long TTL = 5 * 60_000L;

    final Jf jf;
    final Host host;
    final ImageView back;
    final FrameLayout tvBox;
    final TextureView tv;
    final ScrollView scroll;
    final LinearLayout col;
    final ArrayDeque<Jf.Item> trail = new ArrayDeque<>();
    private final ArrayDeque<String> picked = new ArrayDeque<>(); // the card each step of the trail left from, "row:id"
    private String want; // the card to focus again after Back
    final List<View> rowBoxes = new ArrayList<>();
    Jf.Item cur, nextEp;
    int gen, videoW, videoH;
    boolean fav, seen, left;
    MediaPlayer player;
    TextView meta, overview, playText;
    View playBtn;
    ImageView trailerBtn, favBtn, seenBtn;
    LinearLayout[] boxes; // next episode, seasons, collection, cast, similar

    Detail(Context c, Jf jf, Host host) {
        super(c);
        this.jf = jf;
        this.host = host;
        setBackgroundColor(0xFF000000);
        setClickable(true);
        setTranslationZ(30);
        back = new ImageView(c); // gradients baked in, leaves with the page
        back.setScaleType(ImageView.ScaleType.FIT_XY);
        back.setAlpha(0f);
        addView(back, new LayoutParams(-1, -1));
        tvBox = new FrameLayout(c);
        tvBox.setAlpha(0f);
        tv = new TextureView(c);
        tv.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> crop());
        tvBox.addView(tv, new LayoutParams(-1, -1));
        View shade = new View(c); // carries the text over a running trailer
        shade.setBackground(Look.fade(GradientDrawable.Orientation.TOP_BOTTOM, 0x00000000, 0x59000000, 0xE6000000));
        tvBox.addView(shade, new LayoutParams(-1, -1));
        addView(tvBox, new LayoutParams(-1, -1));
        scroll = new ScrollView(c) {
            @Override protected int computeScrollDeltaToGetChildRectOnScreen(android.graphics.Rect rect) { return 0; } // scrolling is ours: follow
            @Override public void requestChildFocus(View child, View focused) { super.requestChildFocus(child, focused); follow(focused); }
        };
        scroll.setVerticalScrollBarEnabled(false);
        scroll.setFocusable(false);
        scroll.setClipChildren(false);
        scroll.setOnScrollChangeListener((v, x, y, ox, oy) -> { back.setTranslationY(-y); tvBox.setTranslationY(-y); });
        col = new LinearLayout(c);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setClipChildren(false);
        col.setPadding(0, 0, 0, Look.u(60));
        scroll.addView(col, new ViewGroup.LayoutParams(-1, -2));
        addView(scroll, new LayoutParams(-1, -1));
    }

    // ------------------------------------------------------------------ open / navigate

    void open(Jf.Item seed) {
        trail.clear();
        picked.clear();
        want = null;
        left = false;
        load(seed, false);
        if (host.motion()) {
            setAlpha(0f);
            animate().alpha(1f).setDuration(Look.PAGE_MS).setInterpolator(EASE).start();
        }
    }

    /** True when the page is now gone (the caller restores the focus). */
    boolean back() {
        if (player != null) { stopTrailer(); return false; }
        if (!trail.isEmpty()) { want = picked.pop(); load(trail.pop(), true); return false; }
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
        back.animate().cancel();
        back.setAlpha(0f);
        Img.baked(getContext(), Jf.backdrop(it, 1280), b -> {
            if (g != gen) return;
            back.setImageBitmap(b);
            back.animate().alpha(1f).setDuration(host.motion() ? Look.PAGE_MS : 0).setInterpolator(EASE).start();
        });
        buildHeader(it);
        boxes = new LinearLayout[5];
        String[] heads = {null, null, null, "Besetzung", "Ähnlich"};
        for (int i = 0; i < 5; i++) boxes[i] = rowBox(heads[i]);
        if (host.motion() && fade) { col.setAlpha(0f); col.animate().alpha(1f).setDuration(Look.PAGE_MS).setInterpolator(EASE).start(); } else col.setAlpha(1f);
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
        Context c = getContext();
        LinearLayout head = new LinearLayout(c);
        head.setOrientation(LinearLayout.VERTICAL);
        head.setGravity(Gravity.BOTTOM);
        head.setMinimumHeight(getResources().getDisplayMetrics().heightPixels);
        head.setClipChildren(false); // zoom and ring of the buttons
        head.setClipToPadding(false);
        head.setPadding(Look.u(Look.EDGE), Look.u(72), 0, Look.u(64));
        int w = Look.u(Look.HERO_TEXT_W);
        Jf.Pic logo = Jf.logo(it);
        TextView title = Look.text(c, it.isEpisode() && it.series != null ? it.series : it.name, Look.T_HERO, Look.INK, Look.BOLD);
        title.setMaxLines(2);
        title.setEllipsize(TextUtils.TruncateAt.END);
        head.addView(title, new LinearLayout.LayoutParams(w, -2));
        if (logo != null) {
            ImageView lg = new ImageView(c);
            lg.setScaleType(ImageView.ScaleType.FIT_XY);
            lg.setVisibility(View.GONE);
            head.addView(lg, 0, new LinearLayout.LayoutParams(-2, -2));
            int g = gen;
            Img.get(c, logo.url, b -> {
                if (b == null || g != gen) return;
                float s = Math.min(Look.u(Look.LOGO_W) / (float) b.getWidth(), Look.u(Look.LOGO_H) / (float) b.getHeight());
                lg.setLayoutParams(new LinearLayout.LayoutParams(Math.round(b.getWidth() * s), Math.round(b.getHeight() * s)));
                lg.setImageBitmap(b);
                lg.setVisibility(View.VISIBLE);
                title.setVisibility(View.GONE);
            });
        }
        if (it.isEpisode()) {
            TextView ep = Look.text(c, it.episodeLabel(" · ") + " · " + it.name, Look.T_LEAD, Look.INK, Look.MEDIUM);
            ep.setMaxLines(2);
            head.addView(ep, MainActivity.below(w, 10));
        }
        meta = Look.line(c, metaOf(it), Look.T_META, Look.META, Look.REGULAR);
        meta.setEllipsize(null); // see Look.meta
        head.addView(meta, MainActivity.below(w, 10));
        overview = Look.text(c, it.overview == null ? "" : it.overview, Look.T_BODY, Look.BODY, Look.REGULAR);
        overview.setLineSpacing(0, 1.45f);
        overview.setMaxLines(4);
        overview.setEllipsize(TextUtils.TruncateAt.END);
        head.addView(overview, MainActivity.below(w, 8));
        LinearLayout actions = new LinearLayout(c);
        actions.setClipChildren(false);
        playText = Look.text(c, "", Look.T_BODY, 0xFF000000, Look.BOLD);
        playText.setGravity(Gravity.CENTER);
        playText.setPadding(Look.u(28), 0, Look.u(28), 0);
        playText.setCompoundDrawablesWithIntrinsicBounds(new Look.Icon(Look.Icon.PLAY, Look.u(16), 0xFF000000), null, null, null);
        playText.setCompoundDrawablePadding(Look.u(8));
        playText.setBackground(Look.box(Look.INK, Look.CTA / 2f));
        playBtn = playText;
        Look.focus(playBtn, Look.CTA / 2f, Look.ZOOM);
        Press.click(playBtn, Look.ZOOM, .94f, () -> host.play(playTarget()));
        playLabel(it.posTicks > 0 && !it.isPlayed);
        actions.addView(playBtn, new LinearLayout.LayoutParams(-2, Look.u(Look.CTA)));
        favBtn = roundButton(actions, Look.Icon.HEART, this::toggleFav);
        seenBtn = roundButton(actions, Look.Icon.CHECK, this::toggleSeen);
        trailerBtn = roundButton(actions, Look.Icon.TRAILER, this::trailer);
        trailerBtn.setContentDescription("Trailer");
        trailerBtn.setVisibility(it.localTrailers > 0 || it.remoteTrailer != null ? View.VISIBLE : View.GONE);
        favState(fav);
        seenState(seen);
        head.addView(actions, MainActivity.below(-2, 18));
        col.addView(head, new LinearLayout.LayoutParams(-1, -2));
    }

    void playLabel(boolean begun) { playText.setText(begun ? "Fortsetzen" : "Abspielen"); }

    Jf.Item playTarget() { return "Series".equals(cur.type) && nextEp != null ? nextEp : cur; }

    CharSequence metaOf(Jf.Item it) {
        List<String> p = new ArrayList<>();
        String fsk = CardInfo.fsk(it.rating == null ? "" : it.rating);
        if (it.year > 0) p.add(String.valueOf(it.year));
        if (!fsk.isEmpty()) p.add("\u0001" + fsk);
        if (it.runTicks > 0) p.add(MainActivity.duration(it.runTicks));
        if (it.stars > 0) p.add(String.format(java.util.Locale.GERMANY, "★ %.1f", it.stars));
        List<String> g = Genres.show(it.genres);
        p.addAll(g.subList(0, Math.min(3, g.size())));
        return Look.meta(p, Look.u(Look.HERO_TEXT_W));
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
            c.rating = f.rating;
            meta.setText(metaOf(c));
            c.localTrailers = f.localTrailers;
            c.remoteTrailer = f.remoteTrailer;
            c.posTicks = f.posTicks;
            c.isPlayed = f.isPlayed;
            c.isFav = f.isFav;
            fav = f.isFav;
            seen = f.isPlayed;
            favState(fav);
            seenState(seen);
            playLabel(c.posTicks > 0 && !c.isPlayed);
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
        if ("Series".equals(cur.type)) playLabel(nextEp.season > 1 || nextEp.episode > 1 || nextEp.posTicks > 0);
    }

    void fillSeasons(List<Jf.Item> seasons) {
        if (seasons.size() < 2) return; // one season: nothing to choose
        LinearLayout b = boxes[1];
        TextView h = heading("Staffeln");
        LinearLayout row = new LinearLayout(getContext());
        for (Jf.Item s : seasons) row.addView(poster(s, () -> host.play(s)));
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
        for (Jf.Item f : films) {
            View v = poster(f, () -> goTo(f, 2));
            v.setTag("2:" + f.id);
            row.addView(v);
        }
        b.addView(scrollRow(row));
        reveal(b);
        refocus(row);
    }

    void fillCast(JSONArray people) {
        LinearLayout b = boxes[3];
        LinearLayout row = new LinearLayout(getContext());
        int n = 0;
        for (int i = 0; i < people.length() && n < 14; i++) {
            JSONObject p = people.optJSONObject(i);
            if (p == null || !"Actor".equals(p.optString("Type", "Actor")) && !"GuestStar".equals(p.optString("Type"))) continue;
            View pv = person(p);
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
        for (Jf.Item s : items) {
            View v = poster(s, () -> goTo(s, 4));
            v.setTag("4:" + s.id);
            row.addView(v);
        }
        b.addView(scrollRow(row));
        reveal(b);
        refocus(row);
    }

    /** After Back: the card that was chosen, unless the viewer has moved on meanwhile. */
    private void refocus(View row) {
        View v = want == null ? null : row.findViewWithTag(want);
        if (v == null) return;
        want = null;
        if (playBtn.isFocused()) row.post(v::requestFocus); // after layout, so the page scrolls to the right place
    }

    void goTo(Jf.Item it, int row) {
        trail.push(cur);
        picked.push(row + ":" + it.id);
        want = null;
        load(it, true);
    }

    // ------------------------------------------------------------------ actions

    void toggleFav() {
        String id = cur.isEpisode() && cur.seriesId != null ? cur.seriesId : cur.id;
        flag("/UserFavoriteItems/", id, fav, now -> { fav = now; cur.isFav = now; favState(now); });
    }

    void toggleSeen() { flag("/UserPlayedItems/", cur.id, seen, now -> { seen = now; cur.isPlayed = now; seenState(now); }); }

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
                tvBox.animate().alpha(1f).setDuration(900).setInterpolator(EASE).start();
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
        tvBox.animate().cancel();
        tvBox.setAlpha(0f);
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
        col.addView(b, new LinearLayout.LayoutParams(-1, -2));
        rowBoxes.add(b);
        return b;
    }

    void reveal(LinearLayout b) {
        if (b.getVisibility() == View.VISIBLE) return;
        b.setVisibility(View.VISIBLE);
        if (host.motion()) { b.setAlpha(0f); b.animate().alpha(1f).setDuration(Look.PAGE_MS).setInterpolator(EASE).start(); }
    }

    TextView heading(String s) {
        TextView h = Look.text(getContext(), s, Look.T_ROW, Look.INK, Look.BOLD);
        h.setPadding(Look.u(Look.EDGE), 0, 0, 0);
        return h;
    }

    HorizontalScrollView scrollRow(LinearLayout row) {
        HorizontalScrollView hs = new MainActivity.FocusRow(getContext());
        hs.setHorizontalScrollBarEnabled(false);
        hs.setFocusable(false);
        hs.setClipChildren(false);
        hs.setClipToPadding(false);
        hs.setPadding(Look.u(Look.EDGE), Look.u(Look.ROW_TOP), Look.u(Look.EDGE), Look.u(Look.ROW_BOTTOM));
        row.setClipChildren(false);
        hs.addView(row);
        return hs;
    }

    View poster(Jf.Item it, Runnable click) {
        Tile c = new Tile(getContext(), Look.u(Look.POSTER_W), Look.u(Look.POSTER_H), Look.R_CARD).caption(it.name, it.year > 0 ? String.valueOf(it.year) : null);
        Img.into(c.image, Jf.poster(it, 360));
        c.setContentDescription(it.name);
        Press.click(c, Look.ZOOM, .94f, click);
        return c;
    }

    /** The next episode: wide still with its name and "S1 · E3". */
    View still(Jf.Item ep) {
        Tile c = new Tile(getContext(), Look.u(Look.WIDE_W), Look.u(Look.WIDE_H), Look.R_CARD)
                .caption(ep.name, ep.episodeLabel(" ") + (ep.posTicks > 0 && ep.runTicks > ep.posTicks ? " · " + MainActivity.remaining(ep) : ""));
        Img.into(c.image, Jf.img(ep, ep.id, "Primary", ep.primaryTag, "maxWidth=400"));
        if (ep.played > 0) c.progress((float) ep.played / 100);
        c.setContentDescription(ep.name);
        Press.click(c, Look.ZOOM, .94f, () -> host.play(ep));
        return c;
    }

    View person(JSONObject p) {
        int d = Look.u(90);
        Tile c = new Tile(getContext(), d, d, 45).caption(p.optString("Name"), p.optString("Role"));
        for (int i = 1; i < c.getChildCount(); i++) ((TextView) c.getChildAt(i)).setGravity(Gravity.CENTER);
        String tag = p.optString("PrimaryImageTag", "");
        if (!tag.isEmpty()) Img.into(c.image, new Jf.Pic(Jf.base + "/Items/" + p.optString("Id") + "/Images/Primary?maxHeight=240&quality=80&tag=" + tag, null));
        c.setContentDescription(p.optString("Name"));
        return c;
    }

    /** The head shows whole; a row rests at the same height as on the home screen. */
    void follow(View v) {
        View x = v;
        while (x.getParent() != null && x.getParent() != col) { if (!(x.getParent() instanceof View)) return; x = (View) x.getParent(); }
        if (x.getParent() != col) return;
        int y = x == col.getChildAt(0) ? 0 : Math.max(0, x.getTop() - Look.u(Look.ANCHOR));
        if (y > 0 && player != null) stopTrailer(); // out of sight: no sound either
        if (host.motion()) Glide.y(scroll, Math.min(y, Math.max(0, col.getHeight() + scroll.getPaddingTop() + scroll.getPaddingBottom() - scroll.getHeight()))); else scroll.scrollTo(0, y);
    }

    /** Round glass button with an icon, like the player's secondary actions. */
    ImageView roundButton(LinearLayout into, int kind, Runnable click) {
        ImageView v = Look.icon(getContext(), kind, 20, Look.INK);
        v.setBackground(Look.glass(Look.CTA / 2f, Look.BAR_FILL));
        Look.focus(v, Look.CTA / 2f, Look.ZOOM);
        Press.click(v, Look.ZOOM, .94f, click);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Look.u(Look.CTA), Look.u(Look.CTA));
        lp.leftMargin = Look.u(Look.S1H);
        into.addView(v, lp);
        return v;
    }

    void favState(boolean on) { state(favBtn, on, on ? "Gemerkt" : "Merken"); }

    void seenState(boolean on) { state(seenBtn, on, on ? "Gesehen" : "Als gesehen"); }

    /** On = filled icon on a brighter disc; the name is for screen readers. */
    void state(ImageView v, boolean on, String label) {
        v.setContentDescription(label);
        ((Look.Icon) v.getDrawable()).on(on);
        ((Glass) v.getBackground()).setColor(on ? 0x66FFFFFF : Look.BAR_FILL);
    }
}
