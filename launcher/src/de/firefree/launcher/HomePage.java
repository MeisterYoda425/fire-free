package de.firefree.launcher;

import android.animation.ValueAnimator;
import android.app.Activity;
import android.app.Application;
import android.app.Dialog;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.drawable.ColorDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.HapticFeedbackConstants;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.ScrollView;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * "Zuhause": lamps, heating, the house and its cameras on one page, or on the TV the lamps of the own room as a strip over a film.
 * OK or a tap switches, held it opens the large dial (on the phone as a sheet from below). What stands where: HomePlan; how it looks: HomeDraw; what only one app has: HomeUi.
 * The launcher and the player have the same file.
 */
final class HomePage extends Dialog {
    private static final String RECENT = "homeRecent", ROOM = "homeRoom";
    private static final int LOAD_MS = 10_000, STILL_MS = 10_000, IDLE_MS = 300_000, NOTE_MS = 4000, SOON_MS = 1200, UNSURE_MS = 3000;
    private static final String[] NAMES = {"Rot", "Orange", "Warmweiß", "Grün", "Türkis", "Blau", "Violett", "Rosa"}; // of HomePlan.COLORS
    private static HomePage open;
    private static HomeNet.State last; // what was seen before stands there at once, pale
    private static String lastOf = "";
    private static long lastAt;

    private final Activity a;
    private final Jf jf;
    private final HomeNet net;
    private final boolean touch, strip, film; // film: one runs below and stays visible
    private String dialFor; // opens the dial of this lamp as soon as it is there
    private final HomeDraw draw;
    private final Handler ui = new Handler(Looper.getMainLooper()), mail = new Handler(Looper.getMainLooper()); // mail: answers to orders, they count after closing too
    private final ExecutorService io = Executors.newSingleThreadExecutor(), eye = Executors.newSingleThreadExecutor(), hand = Executors.newFixedThreadPool(3);
    private final HomePlan.Orders orders = new HomePlan.Orders();
    private final Map<String, Order> soon = new HashMap<>(), next = new HashMap<>(); // still moving under the thumb; waiting behind one that is on its way
    private final Set<String> busy = new HashSet<>();
    private final Map<String, String> notes = new HashMap<>();
    private final Map<String, Bitmap> pics = new HashMap<>();
    private final Map<String, Long> asked = new HashMap<>();
    private final Map<String, Tile> tiles = new HashMap<>();
    private final List<String> places = new ArrayList<>(); // the order stays while the page is open
    private List<HomeLogic.Dev> devs = new ArrayList<>();
    private HomeNet.State state;
    private boolean fresh, away, stopped, asking;
    private String signature = "", trouble = "";
    private int given; // an answer older than the last order would jump back
    private HomeNet.News bell;
    private long bellAt;
    private FrameLayout root, over;
    private Board board;
    private View backButton, fade;
    private long wanted = -1; // mobile data: the ring whose picture somebody asked for
    private int top, bottom; // px under the clock and the bar below
    private String back;   // the thing the focus returns to
    private String filmId; // camera whose large pictures are on the screen
    private HomeLogic.Dev turned; // on the dial
    private View card;

    private static final class Order {
        final HomeLogic.Dev d;
        final HomeLogic.Act act;
        final int n;
        final boolean yes;
        Order(HomeLogic.Dev d, HomeLogic.Act act, int n, boolean yes) { this.d = d; this.act = act; this.n = n; this.yes = yes; }
    }

    private HomePage(Activity a, Jf jf, boolean touch, boolean strip, boolean film, String dialFor) {
        super(a, android.R.style.Theme_Translucent_NoTitleBar);
        this.a = a;
        this.jf = jf;
        this.touch = touch;
        this.strip = strip;
        this.film = film;
        this.dialFor = dialFor;
        net = HomeNet.of(jf);
        draw = HomeUi.draw();
        if (touch) draw.ground = 0xFF000000;
    }

    static void open(Activity a, Jf jf, boolean touch) { show(new HomePage(a, jf, touch, false, false, null)); }

    /** Over a film, which goes on: the strip, for fingers the whole page. */
    static void film(Activity a, Jf jf, boolean touch) { show(new HomePage(a, jf, touch, !touch, true, null)); }

    private static void show(HomePage p) {
        close();
        open = p;
        HomeUi.cover(true);
        p.show();
    }

    static void close() { if (open != null) try { open.dismiss(); } catch (RuntimeException gone) {} }

    // ------------------------------------------------------------------ window

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        root = new FrameLayout(a);
        root.setBackground(strip ? HomeUi.box(0xF00B0B0C, 14) : new ColorDrawable(film ? 0xC8000000 : 0xFF000000));
        board = new Board(a);
        Window w = getWindow();
        int flags = a.getWindow().getDecorView().getSystemUiVisibility();
        if (touch) {
            flags |= View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION;
            w.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
            w.setStatusBarColor(0);
            w.setNavigationBarColor(0);
            finger();
        } else root.addView(board, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);
        w.getDecorView().setSystemUiVisibility(flags);
        w.setWindowAnimations(android.R.style.Animation_Dialog);
        size(300, 126);
        a.getApplication().registerActivityLifecycleCallbacks(life);
        setOnDismissListener(x -> {
            ui.removeCallbacksAndMessages(null);
            rest(); // the last value counts, also when it closes
            io.shutdownNow();
            eye.shutdownNow();
            if (busy.isEmpty()) hand.shutdown(); // else came() does it
            pics.clear();
            a.getApplication().unregisterActivityLifecycleCallbacks(life);
            if (open == this) { open = null; HomeUi.cover(false); }
        });
        if (last != null && lastOf.equals(who())) { state = last; devs = new ArrayList<>(last.devs); }
        lay();
        load();
        alive();
    }

    /** The page scrolls under the clock, over it only a soft fade and the way back: no bar. */
    private void finger() {
        ScrollView s = new ScrollView(a);
        s.setVerticalScrollBarEnabled(false);
        s.setOverScrollMode(View.OVER_SCROLL_NEVER);
        s.setFillViewport(true);
        s.addView(board, new FrameLayout.LayoutParams(-1, -2));
        root.addView(s, new FrameLayout.LayoutParams(-1, -1));
        fade = new View(a);
        fade.setBackground(HomeUi.fade());
        fade.setAlpha(0f);
        root.addView(fade, new FrameLayout.LayoutParams(-1, 0));
        s.setOnScrollChangeListener((v, x, y, ox, oy) -> {
            fade.setAlpha(Math.min(1f, y / (float) HomeUi.u(40)));
            ui.removeCallbacks(stills);
            ui.postDelayed(stills, 300); // when the page rests
        });
        backButton = HomeUi.back(a, this::onBackPressed);
        root.addView(backButton, new FrameLayout.LayoutParams(HomeUi.u(36), HomeUi.u(36)));
        root.setOnApplyWindowInsetsListener((v, in) -> {
            top = in.getSystemWindowInsetTop();
            bottom = in.getSystemWindowInsetBottom();
            FrameLayout.LayoutParams p = (FrameLayout.LayoutParams) backButton.getLayoutParams();
            p.leftMargin = HomeUi.u(HomePlan.SIDE) + in.getSystemWindowInsetLeft();
            p.topMargin = top + HomeUi.u(10);
            backButton.setLayoutParams(p);
            fade.getLayoutParams().height = top + HomeUi.u(74);
            fade.requestLayout();
            s.setPadding(in.getSystemWindowInsetLeft(), 0, in.getSystemWindowInsetRight(), 0);
            lay();
            return in.consumeSystemWindowInsets();
        });
        root.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> { if (r - l != or - ol && or != 0) ui.post(this::lay); }); // turned
    }

    private String who() { return net.at + "|" + jf.user(); }

    private void size(float w, float h) {
        WindowManager.LayoutParams p = getWindow().getAttributes();
        if (strip) {
            p.gravity = Gravity.END | Gravity.TOP;
            p.x = p.y = HomeUi.u(24);
            p.width = HomeUi.u(w);
            p.height = HomeUi.u(h);
        } else p.width = p.height = -1;
        getWindow().setAttributes(p);
    }

    /** Nobody there: the page goes, so that nothing stands on the screen for hours. */
    private void alive() { ui.removeCallbacks(idle); if (!touch) ui.postDelayed(idle, IDLE_MS); } // a phone goes dark by itself
    private final Runnable idle = this::dismiss;

    @Override public boolean dispatchKeyEvent(KeyEvent e) { alive(); return super.dispatchKeyEvent(e); }

    @Override public void onBackPressed() {
        if (over != null) shut();
        else if (asking) { asking = false; lay(); }
        else super.onBackPressed();
    }

    /** Gone with the page it belongs to; only while our own live picture is in front it waits below. */
    private final Application.ActivityLifecycleCallbacks life = new Application.ActivityLifecycleCallbacks() {
        @Override public void onActivityStopped(Activity x) {
            if (x != a) return;
            if (!away) { dismiss(); return; }
            stopped = true;
            ui.removeCallbacks(load);
            ui.removeCallbacks(stills);
            ui.removeCallbacks(idle);
        }
        @Override public void onActivityStarted(Activity x) { if (x == a && stopped) { stopped = false; load(); alive(); } }
        @Override public void onActivityResumed(Activity x) { if (x == a) away = false; }
        @Override public void onActivityDestroyed(Activity x) { if (x == a) dismiss(); }
        @Override public void onActivityCreated(Activity x, Bundle b) {}
        @Override public void onActivityPaused(Activity x) {}
        @Override public void onActivitySaveInstanceState(Activity x, Bundle b) {}
    };

    // ------------------------------------------------------------------ what is there

    private final Runnable load = this::load;

    private void load() {
        ui.removeCallbacks(load);
        if (stopped || io.isShutdown()) return;
        int n = given;
        long since = bellAt;
        io.execute(() -> {
            HomeNet.State s = null;
            String bad = null;
            HomeNet.Newer news = null;
            try { s = net.load(); if (!s.bereit) bad = s.an ? s.fehler : "Home Assistant ist in Fire Free ausgeschaltet."; } catch (Exception e) { bad = HomeNet.text(e); }
            if (bad == null && !strip) try { news = net.news(since); } catch (Exception none) {} // no door bell then
            HomeNet.State got = s;
            HomeNet.Newer heard = news;
            String no = bad;
            ui.post(() -> {
                if (!isShowing() || stopped) return;
                if (heard != null) {
                    bellAt = heard.stand;
                    for (HomeNet.News m : heard.list) if (m.ring && (bell == null || m.nr > bell.nr)) { bell = m; pics.remove("klingel"); asked.remove("klingel"); }
                }
                fresh = no == null;
                trouble = fresh ? "" : no.isEmpty() ? "Home Assistant antwortet nicht." : no;
                if (fresh && n == given) {
                    state = last = got;
                    lastOf = who();
                    lastAt = System.currentTimeMillis();
                    devs = orders.merge(got.devs);
                }
                lay();
                again(fresh && n != given ? SOON_MS : LOAD_MS);
            });
        });
    }

    private void again(int ms) { ui.removeCallbacks(load); if (!stopped) ui.postDelayed(load, ms); }

    /** Puts everything in its place. While nothing came or went, only the values change. */
    private void lay() {
        if (state == null) { board.requestLayout(); board.invalidate(); return; }
        List<String> recent = Arrays.asList(jf.prefs.getString(RECENT, "").split("\n")), rooms = HomePlan.rooms(devs);
        String chosen = jf.prefs.getString(ROOM, ""), room = HomePlan.room(chosen, devs, recent);
        List<HomeLogic.Dev> l = HomePlan.sorted(devs, room, places);
        if (fresh) for (HomeLogic.Dev d : l) if (!places.contains(d.id)) places.add(d.id);
        HomePlan.Page p = strip ? HomePlan.strip(l, state.szenen, room, asking || rooms.size() > 1 && !rooms.contains(chosen), draw::width)
                : touch ? HomePlan.phone(l, state.szenen, state.kameras, bell != null, (root.getWidth() > 0 ? root.getWidth() - ((View) board.getParent()).getPaddingLeft() - ((View) board.getParent()).getPaddingRight() : a.getResources().getDisplayMetrics().widthPixels) / HomeUi.unit(), top / HomeUi.unit() + 60, bottom / HomeUi.unit(), draw::width)
                : HomePlan.tv(l, state.szenen, state.kameras, bell != null, a.getResources().getDisplayMetrics().widthPixels / HomeUi.unit(), 48, draw::width);
        StringBuilder now = new StringBuilder();
        now.append(p.h).append('\n');
        for (HomePlan.Spot s : p.spots) now.append(s.kind).append(s.key).append(' ').append(s.x).append(' ').append(s.y).append(' ').append(s.w).append(s.text).append('\n');
        if (!now.toString().equals(signature)) {
            signature = now.toString();
            build(p);
        } else for (HomePlan.Spot s : p.spots) tiles.get(s.kind + s.key).set(s);
        board.setAlpha(fresh ? 1f : .5f);
        board.invalidate();
        if (turned != null) for (HomeLogic.Dev d : devs) if (d.id.equals(turned.id)) { turned = d; paint(card); }
        stills.run();
        if (dialFor != null && fresh) {
            String id = dialFor;
            dialFor = null;
            for (HomeLogic.Dev d : devs) if (d.id.equals(id) && turns(d)) { dial(d); break; }
        }
    }

    private void build(HomePlan.Page p) {
        String had = focused();
        board.removeAllViews();
        tiles.clear();
        board.page = p;
        Tile first = null;
        for (HomePlan.Spot s : p.spots) {
            Tile t = new Tile(a, s);
            tiles.put(s.kind + s.key, t);
            board.addView(t);
            if (s.focus() && (first == null || first.s.kind == HomePlan.PILL && s.kind != HomePlan.PILL)) first = t; // the first OK never starts a scene when there is something else
        }
        if (strip) size(p.w, p.h);
        Tile t = tiles.get(had);
        if (t == null) t = first;
        if (over == null && t != null && !touch) t.requestFocus();
    }

    private String focused() { View f = board.getFocusedChild(); return f instanceof Tile ? ((Tile) f).s.kind + ((Tile) f).s.key : back; }

    /** All tiles, placed by the plan; scrolls by itself. */
    private final class Board extends ViewGroup {
        HomePlan.Page page;

        Board(Context c) { super(c); setWillNotDraw(false); setClipChildren(false); setClipToPadding(false); }

        @Override protected void onMeasure(int w, int h) {
            int high = ((View) root).getHeight() > 0 ? root.getHeight() : a.getResources().getDisplayMetrics().heightPixels;
            setMeasuredDimension(MeasureSpec.getSize(w), !touch ? MeasureSpec.getSize(h) : page == null ? high : Math.max(high, HomeUi.u(page.h)));
            for (int i = 0; i < getChildCount(); i++) {
                HomePlan.Spot s = ((Tile) getChildAt(i)).s;
                getChildAt(i).measure(MeasureSpec.makeMeasureSpec(HomeUi.u(s.w), MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(HomeUi.u(s.h), MeasureSpec.EXACTLY));
            }
        }

        @Override protected void onLayout(boolean x, int l, int t, int r, int b) {
            for (int i = 0; i < getChildCount(); i++) {
                View v = getChildAt(i);
                HomePlan.Spot s = ((Tile) v).s;
                v.layout(HomeUi.u(s.x), HomeUi.u(s.y), HomeUi.u(s.x) + v.getMeasuredWidth(), HomeUi.u(s.y) + v.getMeasuredHeight());
            }
        }

        @Override public boolean requestChildRectangleOnScreen(View v, android.graphics.Rect r, boolean now) { return false; } // only follow() moves the page

        void follow(Tile t) {
            if (strip || touch || page == null || getHeight() == 0) return;
            float high = getHeight() / HomeUi.unit(), at = HomeUi.endY(this) / HomeUi.unit(), top = t.s.y - 64, end = t.s.y + t.s.h + 32;
            float to = end - 8 < high ? 0 : end > at + high ? end - high : Math.min(top, at);
            HomeUi.glideY(this, HomeUi.u(Math.max(0, Math.min(to, page.h - high))));
        }

        @Override protected void onDraw(Canvas c) {
            float w = getWidth() / HomeUi.unit(), h = getHeight() / HomeUi.unit(), side = touch ? HomePlan.SIDE : 48, y = touch ? top / HomeUi.unit() + 77 : 54;
            if (page == null) {
                if (strip) { draw.small(c, trouble, w / 2, h / 2, w - 32); return; }
                draw.head(c, "Zuhause", side, y, w - 2 * side, touch ? 28 : 30);
                if (trouble.isEmpty()) return;
                draw.title(c, "Zuhause ist gerade nicht erreichbar", w / 2, h / 2, w - 2 * side, touch ? 18 : 20);
                draw.small(c, trouble, w / 2, h / 2 + 30, w - 2 * side);
            } else if (!strip) {
                if (tiles.size() <= 1) {
                    draw.icon(c, "haus", w / 2, h / 2 - 60, 44, HomeDraw.INK);
                    draw.title(c, "Noch keine Geräte", w / 2, h / 2, w - 96, 20);
                    draw.small(c, "Wähle auf der Dienstseite aus,", w / 2, h / 2 + 30, w - 2 * side);
                    draw.small(c, "was hier erscheint.", w / 2, h / 2 + 50, w - 2 * side);
                }
                String say = trouble.isEmpty() ? notes.get("") : (touch ? "" : trouble + " ") + "Stand von " + new SimpleDateFormat("HH:mm", Locale.GERMAN).format(new Date(lastAt));
                draw.right(c, say, w - side, y, touch ? w - 2 * side - 130 : 560);
            }
        }
    }

    /** One thing on the page. */
    private final class Tile extends View {
        HomePlan.Spot s;
        private float part;
        private ValueAnimator run;

        Tile(Context c, HomePlan.Spot s) {
            super(c);
            this.s = s;
            part = full();
            words();
            if (!s.focus()) return;
            plain(this);
            if (touch) {
                setFocusable(false);
                setFocusableInTouchMode(false);
                setOnTouchListener((v, e) -> {
                    int m = e.getActionMasked();
                    boolean down = m == MotionEvent.ACTION_DOWN;
                    if (down || m == MotionEvent.ACTION_UP || m == MotionEvent.ACTION_CANCEL) animate().scaleX(down ? .97f : 1f).scaleY(down ? .97f : 1f).setDuration(down ? 110 : 160).start();
                    return false;
                });
            }
            setOnClickListener(v -> press(this.s));
            setOnLongClickListener(v -> { hold(this.s); return true; });
            setOnFocusChangeListener((v, on) -> {
                invalidate();
                float z = on && this.s.kind != HomePlan.ROW && this.s.kind != HomePlan.HEAT ? 1.05f : 1f; // lines only get the ring
                animate().scaleX(z).scaleY(z).setDuration(160).start();
                if (!on) return;
                board.follow(this);
                ui.removeCallbacks(stills);
                ui.postDelayed(stills, 500); // when the page rests
            });
            if (strip && s.kind == HomePlan.LAMP) setOnKeyListener((v, k, e) -> { // over the film up and down dim, left and right choose
                if (k != KeyEvent.KEYCODE_DPAD_UP && k != KeyEvent.KEYCODE_DPAD_DOWN) return false;
                if (e.getAction() == KeyEvent.ACTION_DOWN) step(this.s.d, k == KeyEvent.KEYCODE_DPAD_UP ? 1 : -1);
                return true;
            });
        }

        private float full() { return s.kind != HomePlan.LAMP || !s.d.erreichbar || !s.d.an ? 0 : Double.isNaN(s.d.hell) ? 1 : (float) s.d.hell / 100; }

        void set(HomePlan.Spot now) {
            s = now;
            words();
            float to = full();
            if (run != null) run.cancel();
            if (to != part && isShown()) {
                run = ValueAnimator.ofFloat(part, to).setDuration(200);
                run.addUpdateListener(x -> { part = (float) x.getAnimatedValue(); invalidate(); });
                run.start();
            } else part = to;
            invalidate();
        }

        private void words() {
            setContentDescription(s.kind == HomePlan.CAM ? s.c.name + ", Kamera" + (s.c.erreichbar ? "" : ", nicht erreichbar")
                    : s.kind == HomePlan.BELL ? bell.name + ", " + rang(bell)
                    : s.d == null || s.kind == HomePlan.PILL ? s.text : s.d.name + (s.d.raum.isEmpty() ? "" : ", " + s.d.raum) + ", " + HomeLogic.value(s.d));
        }

        @Override protected void onDraw(Canvas c) {
            boolean ring = s.kind == HomePlan.BELL;
            draw.spot(c, s, isFocused(), part, notes.get(s.key), pics.get(s.key), ring ? bell.name : s.c != null ? s.c.name : "", ring ? rang(bell) : null);
        }
    }

    private static String rang(HomeNet.News n) {
        Date d = new Date(n.zeit * 1000);
        SimpleDateFormat day = new SimpleDateFormat("yyyyMMdd", Locale.US);
        return "Geklingelt " + new SimpleDateFormat(day.format(d).equals(day.format(new Date())) ? "'um' HH:mm" : "'am' d.M. 'um' HH:mm", Locale.GERMAN).format(d);
    }

    /** Stands for some seconds at the thing itself, or at the top ("" = no thing). */
    private void note(String key, String s) {
        notes.put(key, s);
        paint(board);
        ui.postDelayed(() -> { if (s.equals(notes.get(key))) { notes.remove(key); paint(board); } }, NOTE_MS);
    }

    private static void paint(View v) {
        if (v == null) return;
        v.invalidate();
        if (v instanceof ViewGroup) for (int i = 0; i < ((ViewGroup) v).getChildCount(); i++) ((ViewGroup) v).getChildAt(i).invalidate();
    }

    /** Takes the focus without Android's own look: we draw the ring. */
    private static void plain(View v) {
        v.setFocusable(true);
        if (android.os.Build.VERSION.SDK_INT >= 26) v.setDefaultFocusHighlightEnabled(false);
        v.setOnFocusChangeListener((x, on) -> x.invalidate());
    }

    // ------------------------------------------------------------------ cameras

    /** A new picture for the cameras that can be seen right now, one after the other. They stay in memory only. */
    private final Runnable stills = new Runnable() {
        @Override public void run() {
            ui.removeCallbacks(this);
            if (!isShowing() || stopped || !fresh || over != null || eye.isShutdown()) return;
            long now = SystemClock.elapsedRealtime();
            android.graphics.Rect r = new android.graphics.Rect();
            boolean any = false;
            for (Tile t : tiles.values()) {
                boolean cam = t.s.kind == HomePlan.CAM && t.s.c.erreichbar;
                if (!cam && (t.s.kind != HomePlan.BELL || !bell.bild || asked.containsKey("klingel"))) continue; // the picture of a ring never changes
                if (!t.isLaidOut() || !t.getGlobalVisibleRect(r)) { any = true; continue; }
                any = true;
                String key = t.s.key;
                Long at = asked.get(key);
                if (at != null && now - at < STILL_MS - 500) continue;
                asked.put(key, now);
                long nr = cam ? 0 : bell.nr;
                int px = HomeUi.u(t.s.w);
                if (touch && (cam || wanted != nr) && HomeUi.metered(a)) { asked.remove(key); pics.remove(cam ? key : ""); continue; } // mobile data: a picture only when somebody asks for it
                eye.execute(() -> {
                    Bitmap b = null;
                    try { b = cam ? HomeNews.decode(net.still(key, false), px) : HomeNews.picture(jf, nr, px); } catch (Exception | OutOfMemoryError none) {}
                    Bitmap got = b;
                    ui.post(() -> {
                        if (!isShowing()) return;
                        if (!cam && (bell.nr != nr || got == null)) { asked.remove(key); wanted = -1; return; } // it rang again meanwhile, or the picture did not come
                        if (got != null) pics.put(key, got);
                        else if (cam) { pics.remove(key); asked.put(key, SystemClock.elapsedRealtime() + 20_000); } // does not answer: a longer pause, and no old picture as if it were now
                        paint(board);
                    });
                });
            }
            if (any) ui.postDelayed(this, pics.isEmpty() ? 1000 : STILL_MS);
        }
    };

    private void live(String id, String name) {
        if (HomeUi.live(a, id)) { away = true; return; }
        loaded = false;
        View v = new View(a) {
            @Override protected void onDraw(Canvas c) {
                Bitmap b = pics.get("live");
                float w = getWidth() / HomeUi.unit(), h = getHeight() / HomeUi.unit();
                if (b != null) draw.image(c, b, getWidth(), getHeight(), false);
                else draw.small(c, notes.containsKey("live") ? "Die Kamera antwortet gerade nicht." : "Wird geladen …", w / 2, h / 2, w);
            }
        };
        v.setBackgroundColor(0xFF000000);
        v.setContentDescription(name + ", Livebild");
        plain(v);
        if (touch) v.setOnClickListener(x -> { if (loaded && HomeUi.metered(a)) second.run(); else shut(); });
        over(v, -1, -1);
        filmId = id;
        second.run();
    }

    /** Without the player, or over a film: every second a picture. */
    private boolean loaded; // mobile data: one picture, the next with a tap
    private final Runnable second = new Runnable() {
        @Override public void run() {
            String id = filmId;
            if (id == null || !isShowing() || eye.isShutdown()) return;
            eye.execute(() -> {
                Bitmap b = null;
                try { b = HomeNews.decode(net.still(id, true), 1280); } catch (Exception | OutOfMemoryError none) {}
                Bitmap got = b;
                ui.post(() -> {
                    if (!id.equals(filmId) || !isShowing()) return;
                    if (got != null) { pics.put("live", got); notes.remove("live"); } else { pics.remove("live"); notes.put("live", ""); }
                    paint(over);
                    ui.removeCallbacks(this);
                    loaded = true;
                    if (!touch || !HomeUi.metered(a)) ui.postDelayed(this, got != null ? 1000 : 5000);
                });
            });
        }
    };

    // ------------------------------------------------------------------ switching

    private void press(HomePlan.Spot s) {
        if (!fresh) return;
        if (s.kind == HomePlan.CAM) { if (s.c.erreichbar) live(s.c.id, s.c.name); return; }
        if (s.kind == HomePlan.BELL && touch && bell.bild && wanted != bell.nr && !pics.containsKey(s.key) && HomeUi.metered(a)) { wanted = bell.nr; stills.run(); return; }
        if (s.kind == HomePlan.BELL) { if (!bell.kamera.isEmpty()) live(bell.kamera, bell.name); return; }
        HomeLogic.Dev d = s.d;
        if (d.id.equals(HomePlan.ALL)) { show(new HomePage(a, jf, false, false, film, null)); return; }
        if (d.id.equals(HomePlan.ROOM)) { asking = true; lay(); return; }
        if (d.id.startsWith(HomePlan.ROOM)) {
            jf.prefs.edit().putString(ROOM, d.name).apply();
            asking = false;
            places.clear();
            lay();
            return;
        }
        if (!d.erreichbar) { note(d.id, "Keine Antwort"); return; }
        HomeLogic.Act act = d.can("starten") ? new HomeLogic.Act("starten", Double.NaN) : HomeLogic.press(d);
        if (touch && (act != null || turns(d))) board.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
        if (act != null) go(d, act, false); else if (turns(d)) dial(d);
    }

    private void hold(HomePlan.Spot s) {
        if (!fresh) return;
        if (s.d == null || !s.d.erreichbar || !turns(s.d)) { if (s.d == null) press(s); return; }
        if (strip) show(new HomePage(a, jf, false, false, film, s.d.id)); else dial(s.d);
    }

    /** Has something to turn. What needs a question can only be opened and closed. */
    private static boolean turns(HomeLogic.Dev d) {
        return HomeLogic.may(d, false) && (d.can("helligkeit") || d.can("farbe") || d.can("soll") && !Double.isNaN(d.soll) || d.can("position") && !Double.isNaN(d.pos));
    }

    private void go(HomeLogic.Dev d, HomeLogic.Act act, boolean yes) {
        if (!HomeLogic.may(d, yes)) { confirm(d, act); return; }
        soon.remove(d.id);
        send(new Order(d, act, give(d, act), yes));
        if (act.aktion.equals("starten")) note(d.id, "Gestartet");
    }

    private int give(HomeLogic.Dev d, HomeLogic.Act act) {
        given++;
        int n = orders.give(d, act);
        lay();
        return n;
    }

    /** One step under the thumb: shown at once, sent when it rests. */
    private void step(HomeLogic.Dev d, int dir) {
        if (d.erreichbar && fresh) turn(d, HomeLogic.step(d, dir));
    }

    private void turn(HomeLogic.Dev d, HomeLogic.Act act) {
        if (act == null || !fresh || !HomeLogic.may(d, false)) return;
        soon.put(d.id, new Order(d, act, give(d, act), false));
        ui.removeCallbacks(rest);
        ui.postDelayed(rest, 350);
    }

    private final Runnable rest = this::rest;

    private void rest() {
        List<Order> l = new ArrayList<>(soon.values());
        soon.clear();
        for (Order o : l) send(o);
    }

    /** One after the other for each device, and of those that wait only the newest. */
    private void send(Order o) {
        if (!busy.add(o.d.id)) { next.put(o.d.id, o); return; }
        if (!o.act.aktion.matches("gutenacht|starten")) jf.prefs.edit().putString(RECENT, TextUtils.join("\n", HomeLogic.used(Arrays.asList(jf.prefs.getString(RECENT, "").split("\n")), o.d.id))).apply();
        hand.execute(() -> {
            HomeNet.Said s = null;
            String bad = null;
            boolean not = false;
            try { s = net.order(o.d, o.act, o.yes, true); } catch (Exception e) { bad = HomeNet.text(e); not = e instanceof HomeNet.Refused; }
            boolean refused = not;
            HomeNet.Said said = s;
            String no = bad;
            mail.post(() -> came(o, said, no, refused));
        });
    }

    /** `refused`: the service said no. Without an answer it may have happened all the same: then the next list decides. */
    private void came(Order o, HomeNet.Said s, String bad, boolean refused) {
        String id = o.d.id;
        busy.remove(id);
        Order n = next.remove(id);
        if (n != null) send(n);
        if (!isShowing()) {
            if (busy.isEmpty()) hand.shutdown();
            if (bad != null && !a.isFinishing()) android.widget.Toast.makeText(a, bad, android.widget.Toast.LENGTH_LONG).show();
            return;
        }
        given++; // a list asked for before this answer is too old
        boolean newest = orders.newest(id, o.n);
        if (bad != null) {
            HomeLogic.Dev was = refused ? orders.failed(id, o.n) : null;
            if (was != null) swap(was);
            orders.done(id, o.n);
            if (newest) { note(id, "Keine Antwort"); note("", bad); }
            again(refused ? SOON_MS : 0);
        } else if (s.sure != null && s.sure) {
            orders.done(id, o.n);
            if (newest && s.now != null) swap(s.now);
            again(SOON_MS);
        } else ui.postDelayed(() -> { orders.done(id, o.n); given++; load(); }, s.sure == null ? SOON_MS : UNSURE_MS); // still on its way, or an older service: the value stays until the house had time
        if (bad == null && o.act.aktion.equals("gutenacht")) note("", s.text);
    }

    private void swap(HomeLogic.Dev d) {
        for (int i = 0; i < devs.size(); i++) if (devs.get(i).id.equals(d.id)) devs.set(i, d);
        lay();
    }

    // ------------------------------------------------------------------ over the page

    /** `v` in the middle over the dimmed page; the focus stays in it until Back. */
    private void over(View v, int w, int h) {
        if (over == null) back = focused(); else root.removeView(over);
        over = new FrameLayout(a);
        over.setBackgroundColor(0xB8000000);
        boolean sheet = touch && turned != null;
        over.addView(v, new FrameLayout.LayoutParams(w, h, sheet ? Gravity.BOTTOM : Gravity.CENTER));
        if (touch) over.setOnClickListener(x -> shut());
        if (sheet) { v.setTranslationY(h); v.animate().translationY(0).setDuration(220).setInterpolator(new android.view.animation.DecelerateInterpolator(1.6f)).start(); }
        root.addView(over, new FrameLayout.LayoutParams(-1, -1));
        if (!touch) v.requestFocus();
        board.setDescendantFocusability(ViewGroup.FOCUS_BLOCK_DESCENDANTS);
        over.setAlpha(0f);
        over.animate().alpha(1f).setDuration(160).start();
    }

    private void shut() {
        if (over == null) return;
        FrameLayout gone = over;
        over = null;
        turned = null;
        card = null;
        filmId = null;
        ui.removeCallbacks(second);
        pics.remove("live");
        notes.remove("live");
        board.setDescendantFocusability(ViewGroup.FOCUS_AFTER_DESCENDANTS);
        Tile t = tiles.get(back);
        if (!touch) { if (t != null) t.requestFocus(); else board.requestFocus(); }
        back = null;
        if (touch) { gone.setOnClickListener(null); gone.setClickable(false); gone.animate().alpha(0f).setDuration(140).withEndAction(() -> root.removeView(gone)).start(); } else root.removeView(gone);
        stills.run();
    }

    private static FrameLayout.LayoutParams at(float x, float y, float w, float h) {
        FrameLayout.LayoutParams p = new FrameLayout.LayoutParams(HomeUi.u(w), HomeUi.u(h));
        p.leftMargin = HomeUi.u(x);
        p.topMargin = HomeUi.u(y);
        return p;
    }

    /** The large dial: left and right change the value, OK switches a lamp, below it the colours. */
    private void dial(HomeLogic.Dev of) {
        if (touch) { sheet(of); return; }
        boolean colors = of.can("farbe");
        float w = 330, h = colors ? 344 : 300, d = 224;
        FrameLayout box = new FrameLayout(a) {
            @Override protected void onDraw(Canvas c) { if (turned != null) draw.title(c, HomePlan.heat(turned) && !turned.raum.isEmpty() ? turned.raum : turned.name, w / 2, 30, w - 40, 18); }
        };
        box.setBackground(HomeUi.box(HomeDraw.CARD, 14));
        box.setWillNotDraw(false);
        View v = new View(a) {
            @Override protected void onDraw(Canvas c) { if (turned != null) draw.dial(c, turned, d, isFocused()); }
        };
        plain(v);
        v.setContentDescription(of.name + ", " + HomeLogic.value(of));
        v.setOnClickListener(x -> { HomeLogic.Act act = HomePlan.lamp(turned) ? HomeLogic.press(turned) : null; if (act == null) shut(); else go(turned, act, false); });
        v.setOnKeyListener((x, k, e) -> {
            if (k != KeyEvent.KEYCODE_DPAD_LEFT && k != KeyEvent.KEYCODE_DPAD_RIGHT) return false;
            if (e.getAction() == KeyEvent.ACTION_DOWN && turned != null) {
                step(turned, k == KeyEvent.KEYCODE_DPAD_LEFT ? -1 : 1);
                v.setContentDescription(turned.name + ", " + HomeLogic.value(turned));
            }
            return true;
        });
        box.addView(v, at((w - d) / 2, 56, d, d));
        for (int i = 0; colors && i < HomePlan.COLORS.length; i++) {
            int rgb = HomePlan.COLORS[i];
            View s = new View(a) {
                @Override protected void onDraw(Canvas c) { draw.color(c, 34, rgb, isFocused(), turned != null && turned.an && HomePlan.same(turned.farbe, rgb)); }
            };
            plain(s);
            s.setContentDescription(NAMES[i]);
            s.setOnClickListener(x -> go(turned, new HomeLogic.Act(rgb), false));
            box.addView(s, at(w / 2 - 148 + i * 37 + 1.5f, 292, 34, 34));
        }
        over(box, HomeUi.u(w), HomeUi.u(h));
        turned = of;
        card = box;
        paint(box);
    }

    /** The dial for fingers: pulled along the ring, with - and + below; a tap in the middle switches a lamp. Pulled down by its head it goes. */
    private void sheet(HomeLogic.Dev of) {
        boolean colors = of.can("farbe"), number = of.can("helligkeit") || !HomePlan.lamp(of);
        float w = Math.min(480, root.getWidth() / HomeUi.unit()), in = w - 2 * HomePlan.SIDE, edge = bottom / HomeUi.unit();
        int per = in >= 8 * HomePlan.FINGER ? 8 : 4;
        float cell = in / per, rest = 64 + 8 + (colors ? 8 / per * 48 + 8 : 0) + 16 + edge, d = Math.max(150, Math.min(232, root.getHeight() / HomeUi.unit() - rest - 8)), low = 64 + d + 8, h = rest + d;
        FrameLayout box = new FrameLayout(a) {
            @Override protected void onDraw(Canvas c) {
                draw.grip(c, w);
                if (turned != null) draw.title(c, HomePlan.heat(turned) && !turned.raum.isEmpty() ? turned.raum : turned.name, w / 2, 40, w - 40, 18);
            }
        };
        android.graphics.drawable.GradientDrawable back = new android.graphics.drawable.GradientDrawable();
        float r = HomeUi.u(22);
        back.setColor(HomeDraw.CARD);
        back.setCornerRadii(new float[] {r, r, r, r, 0, 0, 0, 0});
        box.setBackground(back);
        box.setWillNotDraw(false);
        box.setOnTouchListener(new View.OnTouchListener() { // what the dial does not take
            private float from;
            @Override public boolean onTouch(View v, MotionEvent e) {
                int m = e.getActionMasked();
                if (m == MotionEvent.ACTION_DOWN) from = e.getRawY();
                float by = Math.max(0, e.getRawY() - from);
                if (m == MotionEvent.ACTION_MOVE) v.setTranslationY(by);
                else if (m == MotionEvent.ACTION_UP && by > HomeUi.u(80)) { v.animate().translationY(v.getHeight()).setDuration(140).start(); shut(); }
                else if (m != MotionEvent.ACTION_DOWN) v.animate().translationY(0).setDuration(160).start();
                return true;
            }
        });
        View v = new View(a) {
            private boolean held;
            @Override protected void onDraw(Canvas c) { if (turned != null) draw.dial(c, turned, d, false); }
            @Override public boolean onTouchEvent(MotionEvent e) {
                if (turned == null) return false;
                float k = HomeUi.unit(), x = e.getX() / k - d / 2, y = e.getY() / k - d / 2, rad = d / 2 - 12;
                int m = e.getActionMasked();
                if (m == MotionEvent.ACTION_DOWN) {
                    held = number && !Double.isNaN(HomePlan.part(x, y, rad, false));
                    if (!held && Math.hypot(x, y) > rad - 34) return false; // beside the ring: pulls the sheet
                }
                if (!held) return super.onTouchEvent(e);
                if (m == MotionEvent.ACTION_DOWN || m == MotionEvent.ACTION_MOVE) {
                    HomeLogic.Act act = HomePlan.turn(turned, HomePlan.part(x, y, rad, true));
                    if (act != null && HomePlan.heat(turned)) performHapticFeedback(HapticFeedbackConstants.CLOCK_TICK);
                    turn(turned, act);
                } else if (m == MotionEvent.ACTION_UP) setContentDescription(turned.name + ", " + HomeLogic.value(turned));
                return true;
            }
        };
        v.setContentDescription(of.name + ", " + HomeLogic.value(of));
        v.setOnClickListener(x -> { HomeLogic.Act act = turned != null && HomePlan.lamp(turned) ? HomeLogic.press(turned) : null; if (act != null) { v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP); go(turned, act, false); } });
        box.addView(v, at((w - d) / 2, 64, d, d));
        for (int i = 0; number && i < 2; i++) {
            boolean plus = i == 1;
            View b = new View(a) { @Override protected void onDraw(Canvas c) { draw.sign(c, plus, 48); } };
            b.setContentDescription(plus ? "Mehr" : "Weniger");
            b.setOnClickListener(x -> { if (turned == null) return; b.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP); step(turned, plus ? 1 : -1); });
            box.addView(b, at(w / 2 + (plus ? 8 : -56), 64 + d - 46, 48, 48));
        }
        for (int i = 0; colors && i < HomePlan.COLORS.length; i++) {
            int rgb = HomePlan.COLORS[i];
            View s = new View(a) {
                @Override protected void onDraw(Canvas c) { draw.color(c, HomePlan.FINGER, rgb, false, turned != null && turned.an && HomePlan.same(turned.farbe, rgb)); }
            };
            s.setContentDescription(NAMES[i]);
            s.setOnClickListener(x -> { if (turned == null) return; s.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP); go(turned, new HomeLogic.Act(rgb), false); });
            box.addView(s, at(HomePlan.SIDE + i % per * cell + (cell - HomePlan.FINGER) / 2, low + 8 + i / per * 48, HomePlan.FINGER, HomePlan.FINGER));
        }
        turned = of;
        card = box;
        over(box, HomeUi.u(w), HomeUi.u(h));
        ((FrameLayout.LayoutParams) box.getLayoutParams()).gravity = Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL;
    }

    /** Delicate things ask first, the focus is on "Abbrechen": two quick presses of OK change nothing. */
    private void confirm(HomeLogic.Dev d, HomeLogic.Act act) {
        float w = touch ? Math.min(350, root.getWidth() / HomeUi.unit() - 32) : 350, high = touch ? HomePlan.FINGER : 36, wide = w / 2 - 29, h = 144 + high;
        String does = HomePlan.verb(act), is = HomeLogic.value(d);
        FrameLayout box = new FrameLayout(a) {
            @Override protected void onDraw(Canvas c) { draw.question(c, d, does, is, w); }
        };
        box.setBackground(HomeUi.box(HomeDraw.CARD, 14));
        box.setWillNotDraw(false);
        for (int i = 0; i < 2; i++) {
            boolean yes = i == 1;
            HomePlan.Spot s = new HomePlan.Spot();
            s.kind = HomePlan.PILL;
            s.text = yes ? "Ja, " + does : "Abbrechen";
            s.d = new HomeLogic.Dev();
            s.w = wide;
            s.h = high;
            View v = new View(a) {
                @Override protected void onDraw(Canvas c) { draw.spot(c, s, isFocused(), 0, null, null, null, null); }
            };
            plain(v);
            v.setContentDescription(s.text);
            v.setOnClickListener(x -> { shut(); if (yes) go(d, act, true); });
            box.addView(v, at(yes ? w / 2 + 5 : 24, 128, wide, high));
        }
        if (touch) box.setOnClickListener(x -> {}); // a tap beside the buttons is no answer
        over(box, HomeUi.u(w), HomeUi.u(h));
    }
}
