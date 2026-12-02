package de.firefree.launcher;

import android.animation.LayoutTransition;
import android.animation.ObjectAnimator;
import android.animation.ValueAnimator;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ActivityInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.SystemClock;
import android.text.TextUtils;
import android.text.format.DateFormat;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.ViewParent;
import android.view.animation.DecelerateInterpolator;
import android.view.inputmethod.EditorInfo;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONObject;

/**
 * Fire Free home screen. Ambient backdrop over the whole screen (crossfades with a slow zoom),
 * hero text, apps row in the middle, and below it what you can continue in the focused app.
 */
public class MainActivity extends Activity {
    static final int BG = 0xFF000000, INK = 0xFFF2F2F4, INK2 = 0xFFB0B0B8, TILE = 0xFF1C1C21;
    static final String MAIN_APP = "org.moonfin.androidtv", JELLYFIN = "org.jellyfin.androidtv";
    static final String[] DEFAULT_FAVS = {MAIN_APP, "org.smarttube.stable", "org.smarttube.beta"};
    static final String SET = "com.amazon.tv.settings.v2";
    static final String[][] SETTINGS = {
        {"Netzwerk", "WLAN, Ethernet", ".tv.network.NetworkActivity"},
        {"Fernbedienung", "Remote, Bluetooth", ".tv.controllers_bluetooth_devices.ControllersAndBluetoothActivity"},
        {"Apps", "Verwalten, Speicher", ".tv.applications.ApplicationsActivity"},
        {"Mein Fire TV", "Info, Neustart", ".tv.device.DeviceActivity"},
        // Bild und Ton, Präferenzen, Bedienungshilfen, Konto need com.amazon.tv.permission.LAUNCHER_SETTINGS (Amazon only):
        // reachable through the full settings menu instead (ACTION_SETTINGS tile).
        {"Alle Einstellungen", "Bild, Ton, Konto", null},
    };
    static final String[] JF_ROWS = {"resume", "next", "latest", "suggest", "wheel", "fav", "musicRecent", "musicTop", "music", "upcoming"};
    static final String[] POSTER_ROWS = {"latest", "upcoming", "suggest", "fav", "musicRecent", "musicTop", "music"};
    // choices of the "Startseite" settings; the pref stores the index, the defaults are the old fixed values
    static final int[] WHEEL_N = {4, 8, 12}, ROTATE_S = {5, 8, 12, 20}, TRAILER_S = {3, 5, 6, 8}, SHUFFLE_MIN = {15, 30, 60, 0};
    static final int[] AMBIENT_MIN = {0, 2, 5, 10, 30}, SLEEP_MIN = {0, 15, 30, 45, 60, 90};
    static final String[] GOTO_APPS = {null, MAIN_APP, "org.smarttube.stable", "last"}; // "Nach dem Einschalten": index = pref "bootApp"
    static final float[] TRAILER_VOL = {0f, .3f, .6f}, THEME_VOL = {.2f, .35f, .6f};
    static final DecelerateInterpolator EASE = new DecelerateInterpolator(1.6f);
    static final float APPS_SMALL = .8f; // apps row while a trailer plays
    static final float LOGO_BIG = .78f; // title logo while the trailer is unfolded: present, never dominant
    static final float DOTS_IDLE = .45f; // dim position dashes; full white while the wheel has the focus

    final Handler ui = new Handler();
    final ExecutorService net = Executors.newSingleThreadExecutor();
    final Map<String, String> rowJson = new HashMap<>();
    final Map<String, Section> sections = new LinkedHashMap<>();
    Jf jf;
    SharedPreferences prefs;
    long lastRefresh;
    String appsSignature = "";

    ImageView[] bg = new ImageView[2];
    int bgFront;
    String bgKey;
    int appW, wideW, fifthW, posterW, cardH, videoW, videoH;
    // featured order: reshuffled at start and after 30 min away from the home screen (a launcher rarely restarts)
    long shuffleSeed = System.nanoTime(), lastShuffle = System.currentTimeMillis(), lastSuggest;
    LinearLayout heroText, dots;
    ImageView heroLogo;
    TextView sleepChip, pageSleepChip;
    TextView chip, title, meta, overview, clock, pageClock;
    TextView rate, pageRate; // live download speed of the whole device
    View heroSpace; // the wheel's focus target, reached only by UP from the first row
    LinearLayout homePill; // nav pill of the home screen
    ScrollView scroller;
    LinearLayout page;
    ValueAnimator scrollAnim;

    List<Jf.Item> featured = new ArrayList<>();
    int featuredIndex;
    boolean rotating;

    // ------------------------------------------------------------------ lifecycle

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        // new process (e.g. after an update): Fire OS may keep a dead binding that looks alive, so re-bind once, off the UI thread
        new Thread(() -> HomeService.ensureEnabled(getApplicationContext(), true)).start();
        // Card sizes so whole cards fill the row between the 56 dp side margins: 6 apps, 4 wide cards, 8 posters.
        int avail = getResources().getDisplayMetrics().widthPixels - 2 * dp(56), gap = dp(16);
        appW = (avail + gap) / 6 - gap;
        wideW = (avail + gap) / 4 - gap;
        fifthW = (avail + gap) / 5 - gap; // settings: 5 per row
        posterW = (avail + gap) / 8 - gap;
        jf = new Jf(this);
        prefs = getSharedPreferences("ui", MODE_PRIVATE);
        buildUi();
        bootPending = SystemClock.elapsedRealtime() < 180_000; // the TV was just switched on: "Nach dem Einschalten" may open an app
        if (jf.connected()) for (String k : JF_ROWS) rowJson.put(k, jf.cachedRow(k));
        applyJellyfin();
        // screen off (sleep, TV off): waking up starts at the top of the home screen, like the Fire TV home
        registerReceiver(new android.content.BroadcastReceiver() {
            @Override public void onReceive(Context c, Intent i) { screenWasOff = true; hideAmbient(); }
        }, new android.content.IntentFilter(Intent.ACTION_SCREEN_OFF));
    }

    boolean screenWasOff;

    // reshuffle the wheel and refetch all rows incl. suggestions/music (ignores the 6 h guard)
    void fullRefresh(String why) {
        android.util.Log.i("FireFree", "refresh " + why);
        long now = System.currentTimeMillis();
        lastShuffle = now;
        shuffleSeed = System.nanoTime();
        heroCurrent = null;
        featuredIndex = 0;
        lastSuggest = 0;
        if (jf.connected()) refreshJellyfin();
        applyJellyfin("state");
    }

    final Runnable autoRefresh = new Runnable() {
        @Override public void run() {
            fullRefresh("auto");
            ui.postDelayed(this, shuffleMs());
        }
    };

    int pref(String key, int def) { return prefs.getInt(key, def); }
    long shuffleMs() { return SHUFFLE_MIN[pref("shuffleMin", 1)] * 60_000L; }
    long rotateMs() { return ROTATE_S[pref("rotateSec", 1)] * 1000L; }
    boolean rowOn(String key) { return pref("hide_" + key, 0) == 0; }
    boolean showRate() { return pref("showRate", 0) == 0; }

    void scheduleShuffle() {
        ui.removeCallbacks(autoRefresh);
        if (resumed && shuffleMs() > 0) ui.postDelayed(autoRefresh, shuffleMs());
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        wxAnim();
        new Thread(() -> HomeService.ensureEnabled(getApplicationContext())).start(); // also here; may pause briefly, never on the UI thread
        if (!sleepAmbient && (screenWasOff || bootPending)) openAfterWake();
        bootPending = false;
        refreshUsage();
        nowTick.run();
        wxTick.run();
        if (shuffleMs() > 0 && System.currentTimeMillis() - lastShuffle > shuffleMs()) { // back after a while: show something else on top
            lastShuffle = System.currentTimeMillis();
            shuffleSeed = System.nanoTime();
            heroCurrent = null;
            featuredIndex = 0;
            applyJellyfin("state");
        }
        scheduleShuffle();
        lastInput = SystemClock.elapsedRealtime();
        ui.removeCallbacks(ambientCheck);
        ui.postDelayed(ambientCheck, 10_000);
        if (sleepAmbient) { sleepAmbient = false; showAmbient(true); }
        ui.removeCallbacks(tick);
        tick.run();
        ui.removeCallbacks(netTick);
        lastRx = -1;
        netTick.run();
        loadApps();
        if (jf.connected() && System.currentTimeMillis() - lastRefresh > 60_000) refreshJellyfin();
        if (screenWasOff) { // woken up: start position (first tile, top, no page open)
            screenWasOff = false;
            closePage();
            Section apps = sections.get("apps");
            if (apps != null) apps.lastIndex = 0;
            focusHome();
        }
        if (getCurrentFocus() == null) focusHome();
        ui.post(() -> onFocus(getCurrentFocus())); // initial focus is set before our listener sees it
    }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
        wxAnim();
        ui.removeCallbacks(autoRefresh);
        ui.removeCallbacks(nowTick);
        ui.removeCallbacks(wxTick);
        ui.removeCallbacks(ambientCheck);
        hideAmbient();
        closePanel(panel, false);
        ui.removeCallbacks(tick);
        ui.removeCallbacks(netTick);
        ui.removeCallbacks(rotate);
        ui.removeCallbacks(trailerStart);
        stopTrailer();
        stopTheme();
    }

    @Override
    protected void onNewIntent(Intent i) { // Home pressed while already home
        super.onNewIntent(i);
        if (i.getBooleanExtra("sleepAmbient", false)) { // the sleep timer ran out: black clock
            if (resumed) showAmbient(true); else sleepAmbient = true;
            return;
        }
        hideAmbient();
        // a real Home press resets to the start; a bounce back from Amazon's settings keeps the open page
        if (!i.getBooleanExtra("homeKey", true)) return;
        closePanel(panel, false);
        stopTrailer(); // also ends a held-open big view: it folds back cleanly
        closePage();
        Section apps = sections.get("apps");
        if (apps != null) apps.lastIndex = 0;
        focusHome();
    }

    @Override
    public void onBackPressed() { if (pageOpen()) closePage(); else focusHome(); }

    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        lastInput = SystemClock.elapsedRealtime();
        if (ambientOn || (e.getAction() == KeyEvent.ACTION_UP && lastInput - ambientClosed < 1000)) { // first key only closes the idle screen
            if (ambientOn && e.getAction() == KeyEvent.ACTION_DOWN) hideAmbient();
            return true;
        }
        if (panel != null) return panelKey(e);
        if (trailerOn && e.getAction() == KeyEvent.ACTION_DOWN) { // like Amazon: any key ends the trailer and still does its job
            stopTrailer();
            if (e.getKeyCode() == KeyEvent.KEYCODE_BACK) return true;
        }
        int k = e.getKeyCode();
        // the Fire TV keyboard does not always close on Back by itself: close it here, never leave the user stuck in it
        if (k == KeyEvent.KEYCODE_BACK && (keyboardShown() || getCurrentFocus() instanceof EditText)) {
            if (e.getAction() == KeyEvent.ACTION_UP) {
                hideKeyboard();
                if (pagePill != null && getCurrentFocus() instanceof EditText) pagePill.getChildAt(1).requestFocus();
            }
            return true;
        }
        if ((k == KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE || k == KeyEvent.KEYCODE_MEDIA_PLAY) && heroCurrent != null) {
            if (e.getAction() == KeyEvent.ACTION_UP) loadTrailer(heroCurrent, false);
            return true;
        }
        View f = getCurrentFocus();
        if (f != null && f == heroSpace && !pageOpen() && wheelKey(k, e.getAction())) return true;
        if (k == KeyEvent.KEYCODE_DPAD_DOWN && e.getAction() == KeyEvent.ACTION_DOWN && f != null && f.getParent() == homePill && !pageOpen()) {
            focusRow(sections.get("apps")); // menu -> first row; the wheel is only reached by going up from there
            return true;
        }
        if ((k == KeyEvent.KEYCODE_DPAD_DOWN || k == KeyEvent.KEYCODE_DPAD_UP) && e.getAction() == KeyEvent.ACTION_DOWN) {
            if (moveRow(k == KeyEvent.KEYCODE_DPAD_DOWN)) return true;
        }
        if (e.getKeyCode() == KeyEvent.KEYCODE_MENU && e.getAction() == KeyEvent.ACTION_UP) {
            if (f != null && (f.getParent() == homePill || f.getParent() == pagePill)) { quickMenu(); return true; }
            if (f != null && f.getTag() instanceof ResolveInfo) { appMenu((ResolveInfo) f.getTag()); return true; }
            Jf.Item mi = f != null && f.getTag() instanceof Jf.Item ? (Jf.Item) f.getTag() : f == heroSpace && !pageOpen() ? heroCurrent : null;
            if (mi != null) { itemMenu(mi); return true; }
        }
        return super.dispatchKeyEvent(e);
    }

    // ------------------------------------------------------------------ layout

    void buildUi() {
        int H = getResources().getDisplayMetrics().heightPixels;
        // Fill-rate budget (the Fire TV GPU is weak): one black window background, one full-screen backdrop
        // with the dark gradients already baked into its pixels (see Scrim), then the rows. No other full-screen layers.
        FrameLayout root = new FrameLayout(this);
        root.setClipChildren(false); // the hero text may slide below its own box (trailer unfold)
        getWindow().setBackgroundDrawable(new android.graphics.drawable.ColorDrawable(BG));

        // Ambient backdrop: two layers, the incoming one fades in on top (translationZ), so there is no dark dip.
        for (int i = 0; i < 2; i++) {
            bg[i] = new ImageView(this);
            bg[i].setScaleType(ImageView.ScaleType.FIT_XY);
            bg[i].setAlpha(0f);
            bg[i].setOutlineProvider(null);
            root.addView(bg[i], new FrameLayout.LayoutParams(-1, -1));
        }

        scroller = new ScrollView(this);
        scroller.setVerticalScrollBarEnabled(false);
        scroller.setClipChildren(false);
        scroller.setTranslationZ(4); // above the backdrop layers' Z; no outline, so no shadow
        scroller.setOutlineProvider(null);
        page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setClipChildren(false);
        page.setPadding(0, 0, 0, (int) (H * .55)); // lets the last row scroll up
        scroller.addView(page);
        // Trailer window like Amazon: 16:9 at the top right where the backdrop's art is, faded into black at the
        // left and bottom, so logo, apps and rows stay visible. Box alpha 0 = not drawn at all while idle.
        // Big from the start (full width) and never scaled: scaling a video view softens it. The "unfold" only
        // slides the rows away to reveal more of it.
        int tw = (int) (getResources().getDisplayMetrics().widthPixels), th = tw * 9 / 16; // full width: the video runs edge to edge, the left fade keeps logo and text readable
        trailerBox = new FrameLayout(this);
        trailerBox.setAlpha(0f);
        trailerBox.setTranslationZ(2);
        trailerBox.setOutlineProvider(null);
        trailerView = new android.view.TextureView(this);
        trailerView.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> centerCrop(videoW, videoH));
        trailerBox.addView(trailerView, new FrameLayout.LayoutParams(-1, -1));
        View tl = new View(this);
        // long, four-stop fades: the video melts into the black instead of ending at a visible edge
        tl.setBackground(new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, new int[] {0xF0000000, 0xA0000000, 0x40000000, 0x00000000})); // soft: video stays visible behind the logo, text stays readable
        trailerBox.addView(tl, new FrameLayout.LayoutParams((int) (tw * .42f), -1, Gravity.START));
        View tt = new View(this); // top shade over the video: the same curve as the one baked into every backdrop
        GradientDrawable tg = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM, Img.TOP_SHADE);
        tg.setDither(true);
        tt.setBackground(tg);
        trailerBox.addView(tt, new FrameLayout.LayoutParams(-1, dp(Img.TOP_SHADE_DP), Gravity.TOP));
        View tb = new View(this);
        // short and never fully black: a tall shade ending in solid black read as a black bar under the video
        tb.setBackground(new GradientDrawable(GradientDrawable.Orientation.BOTTOM_TOP, new int[] {0xB0000000, 0x70000000, 0x20000000, 0x00000000}));
        trailerBox.addView(tb, new FrameLayout.LayoutParams(-1, (int) (th * .28f), Gravity.BOTTOM));
        root.addView(trailerBox, new FrameLayout.LayoutParams(tw, th, Gravity.TOP | Gravity.END));
        root.addView(scroller, new FrameLayout.LayoutParams(-1, -1));

        page.addView(navBar(null));
        // Hero text on its own layer above the page, following the scroll: changing its text then
        // re-measures only the hero, not the whole page with all rows (that cost a dropped frame per row jump).
        cardH = (int) (H * .52);
        heroSpace = new View(this);
        heroSpace.setFocusable(true);
        heroSpace.setContentDescription("Vorschläge");
        heroSpace.setOnFocusChangeListener((v, has) -> {
            dots.animate().alpha(has ? 1f : DOTS_IDLE).setDuration(200).start(); // dashes light up: the wheel itself is selected
        });
        page.addView(heroSpace, new LinearLayout.LayoutParams(-1, cardH));
        View heroBox = hero();
        heroBox.setTranslationZ(5);
        heroBox.setOutlineProvider(null);
        root.addView(heroBox, new FrameLayout.LayoutParams(-1, cardH, Gravity.TOP));
        Runnable follow = () -> heroBox.setTranslationY(heroSpace.getTop() - scroller.getScrollY());
        heroSpace.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> follow.run());
        scroller.setOnScrollChangeListener((v, x, y, ox, oy) -> {
            follow.run();
            boolean seen = y < dp(74);
            if (seen != homeBarVisible) { homeBarVisible = seen; wxAnim(); } // only when crossing the bar's edge
        });
        for (String k : new String[] {"apps", "ctx", "now", "fav", "latest", "upcoming", "suggest", "musicRecent", "musicTop", "music"}) { // settings: own page via the top button
            Section s = new Section(k);
            sections.put(k, s);
            page.addView(s.view);
        }
        sections.get("apps").label.setText("Apps");
        sections.get("latest").label.setText("Neu auf dem Server");
        sections.get("upcoming").label.setText("Demnächst");
        sections.get("now").label.setText("Jetzt läuft");
        sections.get("now").view.setVisibility(View.GONE);
        sections.get("suggest").label.setText("Vorschläge für dich");
        sections.get("fav").label.setText("Merkliste");
        sections.get("musicRecent").label.setText("Zuletzt gehört");
        sections.get("musicTop").label.setText("Oft gehört");
        sections.get("music").label.setText("Musik für dich");
        pageLayer = new FrameLayout(this); // full pages (search, apps, settings) open on top of the home screen
        pageLayer.setTranslationZ(8);
        pageLayer.setOutlineProvider(null);
        pageLayer.setVisibility(View.GONE);
        root.addView(pageLayer, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);

        root.getViewTreeObserver().addOnGlobalFocusChangeListener((o, n) -> onFocus(n));
    }

    /**
     * Top bar, 74 dp: four free-standing nav buttons (BarItem) on the left, a calm status cluster on the right
     * (data rate · weather · sleep · clock), all on one text baseline. No band behind it: legibility comes from the
     * shade baked into the backdrop (Img.scrim) and the same curve over the trailer (topShade).
     * `current`: open page, null = home screen.
     */
    View navBar(String current) {
        FrameLayout bar = new FrameLayout(this);
        bar.setClipChildren(false);
        bar.setClipToPadding(false); // the focus disc's soft glow may reach past the padding
        bar.setPadding(dp(56) - dp(BAR_INSET), dp(14), dp(56), dp(8)); // first glyph on the 56 dp edge of every row
        LinearLayout pill = new LinearLayout(this);
        pill.setClipChildren(false);
        // focus alone switches the page (menu stays focused, like the Fire TV menu); OK opens it and goes into its content
        boolean home = current == null;
        pill.addView(navItem(BarItem.HOME, "Startseite", "home", home,
                () -> { closePage(); homePill.getChildAt(0).requestFocus(); }, () -> { boolean wasHome = !pageOpen(); closePage(); if (wasHome) fullRefresh("manual"); focusHome(); }));
        pill.addView(navItem(BarItem.SEARCH, "Suchen", "search", home, () -> openPage("search", 1), () -> openPage("search")));
        pill.addView(navItem(BarItem.APPS, "Alle Apps", "apps", home, () -> openPage("apps", 2), () -> openPage("apps")));
        pill.addView(navItem(BarItem.SETTINGS, "Einstellungen", "settings", home, () -> openPage("settings", 3), () -> openPage("settings")));
        bar.addView(pill, new FrameLayout.LayoutParams(-2, -2, Gravity.START));
        if (current == null) homePill = pill; else pagePill = pill;

        // status cluster: baseline-aligned row (TOP gravity: LinearLayout applies baselines only then), centred on the discs
        LinearLayout status = new LinearLayout(this);
        status.setBaselineAligned(true);
        TextView w = text(13, INK2, false); // Ethernet: signal bars say nothing, the live data rate does
        w.setText("↓ –");
        w.setAlpha(.8f);
        w.setVisibility(showRate() ? View.VISIBLE : View.GONE);
        status.addView(w);
        WeatherIcon wi = new WeatherIcon(this); // weather: animated symbol + "12°" in the temperature's colour
        LinearLayout.LayoutParams wlp = new LinearLayout.LayoutParams(-2, -2);
        wlp.leftMargin = dp(32);
        wi.setVisibility(View.GONE);
        status.addView(wi, wlp);
        TextView wx = text(18, INK2, false);
        wx.setPadding(dp(8), 0, 0, 0);
        wx.setVisibility(View.GONE);
        status.addView(wx);
        TextView sl = text(13, INK, false); // sleep timer: "Schlaf 24 min" while it runs
        sl.setPadding(dp(10), dp(4), dp(10), dp(4));
        sl.setBackground(new Glass(dp(6), 0x26FFFFFF)); // same chip as the hero's "S1 · E1"
        sl.setVisibility(View.GONE);
        LinearLayout.LayoutParams slp = new LinearLayout.LayoutParams(-2, -2);
        slp.leftMargin = dp(28);
        status.addView(sl, slp);
        TextView cl = text(28, INK, false);
        cl.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        cl.setPadding(dp(32), 0, 0, 0);
        cl.setGravity(Gravity.END);
        status.addView(cl);
        for (TextView tv : new TextView[] {w, wx, sl, cl}) {
            tv.setFontFeatureSettings("tnum"); // fixed-width digits: the clock and rate never wobble
            tv.setIncludeFontPadding(false);
            tv.setShadowLayer(dp(4), 0, dp(1), 0x99000000); // holds on bright art next to the shade
        }
        // fixed widths: a new reading only redraws its text, it never re-measures the home page behind the bar
        w.setWidth((int) Math.ceil(w.getPaint().measureText("↓ 888 Mbit/s")));
        w.setGravity(Gravity.END);
        android.graphics.Rect digit = new android.graphics.Rect();
        cl.getPaint().getTextBounds("8", 0, 1, digit); // icon centre on the middle of the clock's digits = the nav glyphs' centre line
        int clockMid = (-digit.top) / 2; // height of the clock digits' centre above the shared baseline
        wi.setCentreAboveBaseline(clockMid);
        // optical centre, not baseline: the smaller digits are lifted so their middle sits on the clock's middle
        // (translation only: no layout change)
        for (TextView tv : new TextView[] {w, wx, sl}) {
            tv.getPaint().getTextBounds("8", 0, 1, digit);
            tv.setTranslationY(-(clockMid - (-digit.top) / 2f));
        }
        if (current == null) { rate = w; clock = cl; sleepChip = sl; wxChip = wx; wxIcon = wi; } else { pageRate = w; pageClock = cl; pageSleepChip = sl; pageWxChip = wx; pageWxIcon = wi; }
        clockWidth(cl);
        wxShow();
        FrameLayout row = new FrameLayout(this); // as tall as a disc, so the cluster sits on the discs' centre line
        row.addView(status, new FrameLayout.LayoutParams(-2, -2, Gravity.END | Gravity.CENTER_VERTICAL));
        bar.addView(row, new FrameLayout.LayoutParams(-2, dp((int) BarItem.DISC_DP), Gravity.END | Gravity.TOP));
        return bar;
    }

    static final int BAR_INSET = 10; // half of (disc - glyph): the glyph, not the disc, lines up with the rows

    /** Clock width from the widest time in the current format; set once per format change. */
    void clockWidth(TextView cl) {
        if (cl == null) return;
        int want = (int) Math.ceil(cl.getPaint().measureText(pref("clock", 0) == 1 ? "12:88 PM" : "88:88")) + cl.getPaddingLeft();
        if (cl.getWidth() != want && cl.getMinWidth() != want) cl.setWidth(want);
    }

    LinearLayout pagePill; // nav pill of the open page
    final Runnable[] navSwitch = {null};

    /** Is `kind` the page this menu belongs to right now? The home menu always means the home screen. */
    boolean navSelected(String kind, boolean homeBar) {
        return kind.equals(homeBar || currentPage == null ? "home" : currentPage);
    }

    /** New page in the same menu: only the highlight moves, the menu itself stays (no flicker). */
    void tintNav(LinearLayout pill, boolean homeBar) {
        for (int i = 0; pill != null && i < pill.getChildCount(); i++) {
            BarItem b = (BarItem) pill.getChildAt(i);
            b.setSelectedState(navSelected((String) b.getTag(), homeBar), true);
        }
    }

    View navItem(int glyph, String label, String kind, boolean homeBar, Runnable onFocusSwitch, Runnable click) {
        BarItem b = new BarItem(this, glyph);
        b.setContentDescription(label); // icon-only button: name for screen readers (and tests)
        b.setTag(kind);
        b.setSelectedState(navSelected(kind, homeBar), false);
        b.setOnFocusChangeListener((v, has) -> {
            boolean selected = navSelected(kind, homeBar);
            if (navSwitch[0] != null) ui.removeCallbacks(navSwitch[0]);
            if (has && !selected) { // the page follows the focus at once (pages are kept built, so this is cheap)
                navSwitch[0] = () -> { if (b.isFocused()) onFocusSwitch.run(); };
                ui.post(navSwitch[0]); // same frame as the highlight: page and icon move together
            }
        });
        b.setOnClickListener(v -> click.run());
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
        lp.setMargins(0, 0, dp(18), 0); // airy: 60 dp from glyph to glyph
        b.setLayoutParams(lp);
        return b;
    }

    View hero() {
        FrameLayout box = new FrameLayout(this);
        box.setClipChildren(false); // the text block slides below the box while a trailer is unfolded
        heroText = new LinearLayout(this);
        heroText.setOrientation(LinearLayout.VERTICAL);
        heroText.setGravity(Gravity.BOTTOM);
        chip = text(13, INK, true);
        chip.setPadding(dp(8), dp(3), dp(8), dp(3));
        chip.setBackground(new Glass(dp(6), 0x26FFFFFF));
        LinearLayout chipRow = new LinearLayout(this);
        chipRow.addView(chip);
        title = text(48, INK, true);
        title.setTypeface(Typeface.create("sans-serif", Typeface.BOLD));
        title.setLetterSpacing(-0.02f);
        title.setSingleLine(true);
        title.setEllipsize(TextUtils.TruncateAt.END);
        title.setPadding(0, dp(8), 0, dp(4));
        meta = text(13, INK2, false);
        overview = text(15, 0xFFD0D0D6, false);
        overview.setMaxLines(2);
        overview.setEllipsize(TextUtils.TruncateAt.END);
        overview.setLineSpacing(0, 1.25f);
        overview.setPadding(0, dp(8), 0, 0);
        dots = new LinearLayout(this);
        dots.setPadding(0, dp(14), 0, 0);
        LayoutTransition lt = new LayoutTransition();
        lt.enableTransitionType(LayoutTransition.CHANGING);
        dots.setLayoutTransition(lt);
        heroLogo = new ImageView(this);
        heroLogo.setAdjustViewBounds(true);
        heroLogo.setMaxHeight(dp(130));
        heroLogo.setMaxWidth(dp(500));
        heroLogo.setScaleType(ImageView.ScaleType.FIT_START);
        heroLogo.setPadding(0, dp(12), 0, dp(8));
        heroLogo.setVisibility(View.GONE);
        heroText.addView(chipRow);
        heroText.addView(heroLogo, new LinearLayout.LayoutParams(-2, -2));
        heroText.addView(title);
        heroText.addView(meta);
        FrameLayout track = new FrameLayout(this);
        track.setBackground(round(0x40FFFFFF, 2));
        track.setAlpha(0f);
        progressBar = new View(this);
        progressBar.setBackground(round(INK, 2));
        progressBar.setPivotX(0);
        progressBar.setScaleX(0f);
        track.addView(progressBar, new FrameLayout.LayoutParams(dp(260), dp(3)));
        LinearLayout.LayoutParams ltr = new LinearLayout.LayoutParams(dp(260), dp(3));
        ltr.topMargin = dp(14);
        heroText.addView(track, ltr); // right under the meta line; the description below fades out while it runs
        progressTrack = track;
        heroText.addView(overview);
        dots.setPadding(0, dp(18), 0, 0);
        dots.setAlpha(DOTS_IDLE);
        heroText.addView(dots);
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(dp(470), -1); // stays inside the dark part of the backdrop (≈55 % width)
        lp.leftMargin = dp(56);
        lp.bottomMargin = dp(22);
        box.addView(heroText, lp);
        return box;
    }

    final class Section {
        final LinearLayout view, items;
        final TextView label;
        int lastIndex; // the card that was focused here last: up/down returns to it, so the row never slides sideways

        Section(String key) {
            view = new LinearLayout(MainActivity.this);
            view.setOrientation(LinearLayout.VERTICAL);
            view.setClipChildren(false);
            view.setTag(this);
            label = text(15, INK, true);
            label.setPadding(dp(56), 0, 0, 0);
            HorizontalScrollView hs = new FocusRow(MainActivity.this);
            hs.setHorizontalScrollBarEnabled(false);
            hs.setClipChildren(false);
            hs.setClipToPadding(false);
            hs.setPadding(dp(56), dp(10), dp(56), dp(18));
            items = new LinearLayout(MainActivity.this);
            items.setClipChildren(false);
            hs.addView(items);
            view.addView(label);
            view.addView(hs);
        }
    }

    Section sectionOf(View v) {
        for (ViewParent p = v == null ? null : v.getParent(); p instanceof View; p = p.getParent())
            if (((View) p).getTag() instanceof Section) return (Section) ((View) p).getTag();
        return null;
    }

    void focusRow(Section s) {
        if (s.items.getChildCount() > 0) s.items.getChildAt(Math.min(s.lastIndex, s.items.getChildCount() - 1)).requestFocus();
    }

    /** Remote on the focused wheel: left/right browse, OK opens in Moonfin, up to the menu, down to the first row. */
    boolean wheelKey(int k, int action) {
        boolean down = action == KeyEvent.ACTION_DOWN;
        switch (k) {
            case KeyEvent.KEYCODE_DPAD_LEFT:
            case KeyEvent.KEYCODE_DPAD_RIGHT:
                if (down && !featured.isEmpty()) {
                    int n = featured.size();
                    boolean big = trailerOn || holdOpen;
                    if (big) stopTrailer(true); // trailer view open: it stays big, the next trailer fades in over it
                    // from the index actually shown: after a refresh with fewer titles the stored index could point past the end
                    featuredIndex = (featuredIndex % n + (k == KeyEvent.KEYCODE_DPAD_RIGHT ? 1 : n - 1)) % n;
                    showFeatured();
                    if (big) {
                        ui.removeCallbacks(trailerStart);
                        loadTrailer(heroCurrent, true);
                        ui.removeCallbacks(foldIfIdle);
                        ui.postDelayed(foldIfIdle, FOLD_MS); // no trailer for this title: fold after all
                    }
                    ui.removeCallbacks(rotate);
                    if (autoRotate()) ui.postDelayed(rotate, rotateMs()); // your pick stays a full turn before the wheel moves on
                }
                return true;
            case KeyEvent.KEYCODE_DPAD_CENTER:
            case KeyEvent.KEYCODE_ENTER:
                if (!down && heroCurrent != null) openInJellyfin(heroCurrent);
                return true;
            case KeyEvent.KEYCODE_DPAD_UP:
                if (down && homePill != null) homePill.getChildAt(0).requestFocus();
                return true;
            case KeyEvent.KEYCODE_DPAD_DOWN:
                if (down) focusRow(sections.get("apps"));
                return true;
        }
        return false;
    }

    void focusHome() {
        Section apps = sections.get("apps");
        if (apps.items.getChildCount() > 0) apps.items.getChildAt(0).requestFocus();
        scrollTo(0);
    }

    // ------------------------------------------------------------------ focus → backdrop, hero, scroll

    boolean verticalMove;

    /** Row-to-row like Fire TV: land on the row's remembered card (already at its left slot), not the nearest one below. */
    boolean moveRow(boolean down) {
        View f = getCurrentFocus();
        Section cur = sectionOf(f);
        if (cur == null) return false; // nav bar: default focus search
        List<Section> vis = new ArrayList<>();
        for (Section s : sections.values())
            if (s.view.getVisibility() == View.VISIBLE && s.items.getChildCount() > 0) vis.add(s); // alpha may be mid-fade (trailer)
        int i = vis.indexOf(cur) + (down ? 1 : -1);
        if (i < 0) { // above the first row: the suggestion wheel (if there is one), else the nav bar
            if (jf.connected() && !featured.isEmpty()) { heroSpace.requestFocus(); return true; }
            return false;
        }
        if (i >= vis.size()) return true; // bottom: stay
        Section next = vis.get(i);
        verticalMove = true;
        next.items.getChildAt(Math.min(next.lastIndex, next.items.getChildCount() - 1)).requestFocus();
        return true;
    }

    void onFocus(View v) {
        if (pageOpen() || panel != null) return; // a full page or a menu is on top: the home screen behind must not change, scroll or start trailers
        Section fs = sectionOf(v);
        if (fs != null) fs.lastIndex = Math.max(0, fs.items.indexOfChild(v));
        heroCurrent = null; // set again by heroItem if the new focus shows a title
        if (!selectsTitle(v)) stopTheme(); // apps, menu: quiet
        ui.removeCallbacks(trailerStart);
        Section s = sectionOf(v);
        Section apps = sections.get("apps"), ctx = sections.get("ctx"), now = sections.get("now");
        // Top block (apps + continue row) keeps the hero visible; deeper rows scroll up and dim the backdrop.
        boolean top = s == null || s == apps || s == ctx || s == now;
        int H = getResources().getDisplayMetrics().heightPixels;
        // continue row: slide up just enough that it is fully on screen; deeper rows: row at the top
        scrollTo(s == ctx || s == now ? Math.max(0, s.view.getBottom() + dp(16) - H) : top ? 0 : s.view.getTop() - dp(56));
        setBackdropDim(top ? 1f : .35f);
        // The continue row belongs to Moonfin/Jellyfin: hide it softly while another app tile is focused.
        boolean appTile = s == apps && v.getTag() instanceof ResolveInfo;
        boolean mediaTile = appTile && isMediaApp(((ResolveInfo) v.getTag()).activityInfo.packageName);
        if (ctx.view.getVisibility() != View.GONE) fadeTo(ctx.view, appTile && !mediaTile ? 0f : 1f);
        // nothing focused (touch mode, e.g. after mouse input via scrcpy): keep the suggestion wheel turning
        if ((v == null || v == heroSpace) && jf.connected()) startRotation();
        else if (!mediaTile) stopRotation();
        ui.removeCallbacks(heroRun);
        // Along a row: short debounce. Row change: wait until the page has (mostly) scrolled, one motion at a time.
        ui.postDelayed(heroRun, verticalMove ? 320 : 80);
        verticalMove = false;
    }

    /** Hero always follows the view that is focused *now*, so late callbacks can't show a stale app. */
    final java.util.WeakHashMap<View, Runnable> heroOf = new java.util.WeakHashMap<>();
    final Runnable heroRun = () -> {
        Runnable r = heroOf.get(getCurrentFocus());
        if (r != null) r.run();
    };

    void scrollTo(int y) {
        if (scrollAnim != null) scrollAnim.cancel();
        scrollAnim = ValueAnimator.ofInt(scroller.getScrollY(), Math.max(0, y));
        scrollAnim.setDuration(380);
        scrollAnim.setInterpolator(EASE);
        scrollAnim.addUpdateListener(a -> scroller.scrollTo(0, (int) a.getAnimatedValue()));
        scrollAnim.start();
    }

    float dim = 1f;
    void setBackdropDim(float d) {
        if (d == dim) return;
        dim = d;
        bg[bgFront].animate().alpha(d).setDuration(400).start();
    }

    void fadeTo(View v, float a) {
        if (v.getAlpha() == a && (a == 0) == (v.getVisibility() == View.INVISIBLE)) return;
        if (a > 0) v.setVisibility(View.VISIBLE);
        v.animate().alpha(a).translationY(a > 0 ? 0 : dp(10)).setDuration(260).setInterpolator(EASE).withLayer()
                .withEndAction(() -> { if (a == 0) v.setVisibility(View.INVISIBLE); }).start();
    }

    /** Crossfade the ambient backdrop to a bitmap/drawable, with a slow settle-in zoom. */
    void backdrop(String key, Drawable d) {
        if (key.equals(bgKey)) return;
        bgKey = key;
        ImageView in = bg[1 - bgFront], out = bg[bgFront];
        in.animate().cancel();
        in.setImageDrawable(d);
        in.setTranslationZ(1);
        out.setTranslationZ(0);
        in.setAlpha(0f);
        in.setScaleX(1.03f);
        in.setScaleY(1.03f);
        // Short settle-in only: a long full-screen zoom redraws the whole screen and makes the rows stutter.
        in.animate().alpha(dim).scaleX(1f).scaleY(1f).setDuration(600).setInterpolator(EASE).start();
        ui.postDelayed(() -> { if (bg[1 - bgFront] == out) out.setAlpha(0f); }, 650);
        bgFront = 1 - bgFront;
    }

    String wantedBg;

    /** Cached → instant. Otherwise the BlurHash preview fades in at once and the real image follows. */
    android.graphics.drawable.BitmapDrawable bd(Bitmap b) { return new android.graphics.drawable.BitmapDrawable(getResources(), b); }

    /** Full-screen art with the dark gradients baked in. Cached → instant; else BlurHash preview first, then the real image. */
    void backdropPic(Jf.Pic p) {
        String k = p.url + "|s";
        wantedBg = k;
        if (k.equals(bgKey) || (p.url + "#").equals(bgKey)) return;
        Bitmap hit = Img.MEM.get(k);
        if (hit != null) { backdrop(k, bd(hit)); return; }
        if (p.hash != null) Img.POOL.execute(() -> { // off the main thread (≈6 ms = a dropped frame)
            Bitmap blur = Img.blur(p.hash);
            if (blur == null) return;
            Bitmap s = Img.scrim(blur, 320, 180);
            ui.post(() -> { if (k.equals(wantedBg) && !k.equals(bgKey)) backdrop(p.url + "#", bd(s)); });
        });
        bakeBackdrop(p, () -> { if (k.equals(wantedBg)) backdrop(k, bd(Img.MEM.get(k))); });
    }

    /** Download + bake (scrim) off the main thread into the memory cache; then run `done` on the main thread. */
    void bakeBackdrop(Jf.Pic p, Runnable done) {
        String k = p.url + "|s";
        if (Img.MEM.get(k) != null) { if (done != null) done.run(); return; }
        Img.get(this, p.url, b -> {
            if (b == null) return;
            Img.POOL.execute(() -> {
                Img.MEM.put(k, Img.scrim(b, 1280, 720));
                if (done != null) ui.post(done);
            });
        });
    }

    /** Ambient color for apps without artwork: the logo's average color, as a soft glow from the top right. */
    void backdropGlow(String key, Drawable logo) {
        String k = "glow|" + key;
        wantedBg = k;
        Bitmap hit = Img.MEM.get(k);
        if (hit != null) { backdrop(k, bd(hit)); return; }
        Img.POOL.execute(() -> {
            Bitmap baked = glowBitmap(logo);
            Img.MEM.put(k, baked);
            ui.post(() -> { if (k.equals(wantedBg)) backdrop(k, bd(baked)); });
        });
    }

    /** Off the main thread. Called ahead of time for every app tile, so focusing an app switches instantly. */
    static Bitmap glowBitmap(Drawable logo) {
        float[] hsv = new float[3];
        Color.colorToHSV(averageColor(logo), hsv);
        hsv[1] = Math.min(1f, hsv[1] * 1.2f);
        hsv[2] = Math.max(.45f, Math.min(.75f, hsv[2]));
        GradientDrawable g = new GradientDrawable();
        g.setGradientType(GradientDrawable.RADIAL_GRADIENT);
        g.setColors(new int[] {Color.HSVToColor(hsv), Color.HSVToColor(0x66, hsv), 0xFF000000});
        g.setGradientCenter(.78f, .18f);
        g.setGradientRadius(640 * .7f);
        Bitmap src = Bitmap.createBitmap(640, 360, Bitmap.Config.ARGB_8888);
        g.setBounds(0, 0, 640, 360);
        g.draw(new Canvas(src));
        Bitmap baked = Img.scrim(src, 640, 360);
        src.recycle();
        return baked;
    }

    /** Colour of an icon's own opaque background (sampled inside its edges), or 0 if the icon is transparent there. */
    static int edgeColor(Drawable shared) {
        Drawable d = shared.getConstantState() != null ? shared.getConstantState().newDrawable().mutate() : shared;
        Bitmap b = Bitmap.createBitmap(48, 48, Bitmap.Config.ARGB_8888);
        d.setBounds(0, 0, 48, 48);
        d.draw(new Canvas(b));
        int[] p = {b.getPixel(24, 2), b.getPixel(24, 45), b.getPixel(2, 24), b.getPixel(45, 24)}; // edge midpoints: clear of rounded corners
        b.recycle();
        for (int x : p) if (Color.alpha(x) < 250 || Math.abs(Color.red(x) - Color.red(p[0])) + Math.abs(Color.green(x) - Color.green(p[0])) + Math.abs(Color.blue(x) - Color.blue(p[0])) > 40) return 0;
        return p[0] | 0xFF000000;
    }

    /** The icon's strongest colour: colourful pixels count by how vivid they are; grey icons fall back to the average. */
    static int vividColor(Drawable shared) {
        Drawable d = shared.getConstantState() != null ? shared.getConstantState().newDrawable().mutate() : shared;
        Bitmap b = Bitmap.createBitmap(24, 24, Bitmap.Config.ARGB_8888);
        d.setBounds(0, 0, 24, 24);
        d.draw(new Canvas(b));
        double r = 0, g = 0, bl = 0, n = 0;
        float[] hsv = new float[3];
        for (int x = 0; x < 24; x++) for (int y = 0; y < 24; y++) {
            int p = b.getPixel(x, y);
            if (Color.alpha(p) < 128) continue;
            Color.colorToHSV(p, hsv);
            if (hsv[1] < .35f || hsv[2] < .25f) continue;
            double wgt = hsv[1] * hsv[1] * hsv[2];
            r += Color.red(p) * wgt; g += Color.green(p) * wgt; bl += Color.blue(p) * wgt; n += wgt;
        }
        b.recycle();
        return n == 0 ? averageColor(shared) : Color.rgb((int) (r / n), (int) (g / n), (int) (bl / n));
    }

    static int averageColor(Drawable shared) {
        // draw a copy: setBounds on the shared drawable would shrink the app tile's logo
        Drawable d = shared.getConstantState() != null ? shared.getConstantState().newDrawable().mutate() : shared;
        Bitmap b = Bitmap.createBitmap(12, 12, Bitmap.Config.ARGB_8888);
        Canvas c = new Canvas(b);
        d.setBounds(0, 0, 12, 12);
        d.draw(c);
        long r = 0, g = 0, bl = 0, n = 0;
        for (int x = 0; x < 12; x++) for (int y = 0; y < 12; y++) {
            int p = b.getPixel(x, y);
            if (Color.alpha(p) < 128) continue;
            float[] hsv = new float[3];
            Color.colorToHSV(p, hsv);
            int w = hsv[1] > .25f && hsv[2] > .2f ? 4 : 1; // prefer colorful pixels over grey/black
            r += Color.red(p) * w; g += Color.green(p) * w; bl += Color.blue(p) * w; n += w;
        }
        b.recycle();
        return n == 0 ? 0xFF3A3A44 : Color.rgb((int) (r / n), (int) (g / n), (int) (bl / n));
    }

    // ------------------------------------------------------------------ hero text

    final Object heroToken = new Object();

    /** Callers are already debounced (heroRun); the token only drops a not-yet-run older update. */
    void hero(String c, String m, String t, String o, Runnable art) { hero(c, m, t, o, art, null); }

    void hero(String c, String m, String t, String o, Runnable art, Jf.Pic logo) {
        ui.removeCallbacksAndMessages(heroToken);
        ui.postAtTime(() -> {
            if (art != null) art.run();
            if (t.contentEquals(title.getText()) && TextUtils.equals(m, meta.getText())) return;
            if (logo != null) Img.prefetch(this, logo.url); // usually ready by the time the old text has faded out
            heroText.animate().cancel();
            // cancel() above also stops the trailer "unfold" slide-back, so the vertical position is set here too
            heroText.animate().alpha(0f).translationX(-dp(10)).translationY(trailerOn ? heroText.getTranslationY() : 0)
                    .setDuration(90).setInterpolator(EASE).withLayer().withEndAction(() -> {
                chip.setText(c);
                chip.setVisibility(c == null ? View.GONE : View.VISIBLE);
                title.setText(t);
                showLogo(logo);
                meta.setText(m);
                meta.setVisibility(TextUtils.isEmpty(m) ? View.GONE : View.VISIBLE);
                overview.setText(o);
                overview.setVisibility(TextUtils.isEmpty(o) ? View.GONE : View.VISIBLE);
                heroText.setTranslationX(dp(10));
                heroText.animate().alpha(1f).translationX(0).setDuration(280).setInterpolator(EASE).withLayer().withEndAction(null).start();
            }).start();
        }, heroToken, SystemClock.uptimeMillis());
    }

    /** Title logo instead of plain text when the library has one; text stays until the logo is loaded. */
    void showLogo(Jf.Pic logo) {
        heroLogo.setTag(logo == null ? null : logo.url);
        Bitmap hit = logo == null ? null : Img.MEM.get(logo.url);
        heroLogo.setImageBitmap(hit);
        heroLogo.setVisibility(hit != null ? View.VISIBLE : View.GONE);
        title.setVisibility(hit != null ? View.GONE : View.VISIBLE);
        if (logo == null || hit != null) return;
        Img.get(this, logo.url, b -> {
            if (b == null || !logo.url.equals(heroLogo.getTag())) return;
            heroLogo.setImageBitmap(b);
            heroLogo.setVisibility(View.VISIBLE);
            heroLogo.setAlpha(0f);
            heroLogo.animate().alpha(1f).setDuration(300).start();
            title.setVisibility(View.GONE);
        });
    }

    // ------------------------------------------------------------------ trailer (like Amazon: stay a while, it plays)

    static final int FOLD_MS = 8000; // how long the big trailer view waits for the next trailer before folding
    android.view.TextureView trailerView;
    FrameLayout trailerBox;
    android.media.MediaPlayer player;
    Jf.Item heroCurrent, trailerItem; // trailerItem: the title whose trailer is loading or playing
    boolean trailerOn, resumed;

    // only while the hero area is on screen (not when scrolled down into the poster rows)
    final Runnable trailerStart = () -> { if (autoTrailer() && !MainActivity.this.ambientOn && heroCurrent != null && !pageOpen() && scroller.getScrollY() < dp(160)) { ui.removeCallbacks(MainActivity.this.rotate); loadTrailer(heroCurrent, true); } }; // wheel waits while the trailer loads

    /** auto: idle timer, plays only a local trailer file. Manual (Play key): falls back to the YouTube trailer in SmartTube. */
    void loadTrailer(Jf.Item it, boolean auto) {
        if (!jf.connected()) return;
        String id = it.isEpisode() && it.seriesId != null ? it.seriesId : it.id;
        net.execute(() -> {
            String url = jf.localTrailerUrl(id);
            ui.post(() -> {
                if (it != heroCurrent || trailerOn || !resumed) return;
                if (url == null && auto && rotating) ui.postDelayed(rotate, 2000); // no trailer: the wheel moves on
                if (url != null) { trailerItem = it; playTrailer(url); }
                else if (!auto && it.remoteTrailer != null) openInSmartTube(it.remoteTrailer);
                else if (!auto) toast("Kein Trailer vorhanden");
            });
        });
    }

    void playTrailer(String url) {
        android.graphics.SurfaceTexture st = trailerView.getSurfaceTexture();
        if (st == null) return;
        stopTrailer(holdOpen); // between two trailers the big view stays open
        try {
            player = new android.media.MediaPlayer();
            player.setAudioAttributes(new android.media.AudioAttributes.Builder().setUsage(android.media.AudioAttributes.USAGE_MEDIA).setContentType(android.media.AudioAttributes.CONTENT_TYPE_MOVIE).build());
            player.setSurface(new android.view.Surface(st));
            Map<String, String> headers = new HashMap<>();
            headers.put("Authorization", jf.auth()); // header, so the token never ends up in a URL or log
            player.setDataSource(this, Uri.parse(url), headers);
            player.setVolume(0f, 0f);
            player.setOnPreparedListener(p -> {
                // finished loading after we left the screen (or on a stale player): never start sound in the background
                // also when another title is shown by now (quick change while the trailer was loading)
                if (!resumed || p != player || heroCurrent == null || heroCurrent != trailerItem || pageOpen()) { if (p == player) stopTrailer(); else p.release(); return; }
                stopTheme(); // the trailer brings its own sound
                p.start();
                trailerOn = true;
                ui.removeCallbacks(rotate);
            });
            // Reveal only once the first frame is actually on screen: no black flash between still and video.
            player.setOnInfoListener((p, what, extra) -> {
                if (what != android.media.MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START || p != player) return false;
                trailerBox.animate().alpha(1f).setDuration(1100).setInterpolator(EASE).start();
                bg[bgFront].animate().alpha(.45f).setDuration(1100).start(); // the still stays, dimmed: no all-black screen around the video
                if (!holdOpen) unfold(true); // still open from the previous trailer: no fold, no jump
                holdOpen = false;
                ui.removeCallbacks(foldIfIdle);
                overview.animate().alpha(0f).setDuration(500).start(); // the text makes room, logo and rows stay
                float tv = TRAILER_VOL[pref("trailerVol", 2)]; // 0 = mute: the picture still plays
                ValueAnimator vol = ValueAnimator.ofFloat(0f, tv).setDuration(1800); // sound swells in instead of jumping in
                vol.addUpdateListener(a -> { if (p == player) p.setVolume((float) a.getAnimatedValue(), (float) a.getAnimatedValue()); });
                if (tv > 0) vol.start();
                ui.post(progressTick);
                return true;
            });
            player.setOnVideoSizeChangedListener((p, vw, vh) -> { videoW = vw; videoH = vh; centerCrop(vw, vh); });
            player.setOnCompletionListener(p -> { if (p == player) trailerEnded(); });
            player.setOnErrorListener((p, w, x) -> { trailerFailed(); return true; });
            player.prepareAsync();
        } catch (Exception e) {
            trailerFailed();
        }
    }

    /** Trailer played to its end: the wheel goes on to the next title and plays its trailer; focus stays where it is. */
    void trailerEnded() {
        View f = getCurrentFocus();
        // a title you picked in a row stays; from the wheel or the apps row the wheel moves on
        boolean next = !featured.isEmpty() && resumed && !pageOpen() && !(f != heroSpace && selectsTitle(f)) && autoTrailer();
        stopTrailer(next); // going on: the big view stays open and the next trailer fades in over it
        if (!next) return;
        rotating = true; // also from the apps row, where the wheel stood still: next title, next trailer
        featuredIndex = (featuredIndex + 1) % featured.size();
        showFeatured();
        ui.removeCallbacks(rotate);
        ui.removeCallbacks(trailerStart);
        loadTrailer(heroCurrent, true);
        ui.postDelayed(foldIfIdle, FOLD_MS); // no trailer came: fold after all
    }

    /** True while the big trailer view stays open between two trailers. */
    boolean holdOpen;
    final Runnable foldIfIdle = () -> { if (holdOpen && !trailerOn) stopTrailer(); };

    /** Broken file or stream: drop it and let the wheel move on instead of waiting forever. */
    void trailerFailed() {
        stopTrailer();
        if (rotating && resumed) { ui.removeCallbacks(rotate); ui.postDelayed(rotate, 2000); }
    }

    /**
     * Amazon-style "unfold" while a trailer plays: the continue row fades out, the page (apps row) slides
     * down to the bottom edge, and the trailer window grows from its top-right corner into the freed space.
     * Pure transform animations: no relayout, so it stays smooth.
     */
    void unfold(boolean open) {
        int H = getResources().getDisplayMetrics().heightPixels;
        View apps = sections.get("apps").view, ctx = sections.get("ctx").view;
        // menu + clock must stay visible: scroll to the top while the video plays, back afterwards
        if (open) { scrollBeforeTrailer = scroller.getScrollY(); scrollTo(0); } else if (scrollBeforeTrailer > 0) scrollTo(scrollBeforeTrailer);
        int appsBottom = apps.getBottom() - (open ? 0 : scroller.getScrollY());
        // tiles half below the screen edge while the video plays: still there, out of the way
        // tiles 60 % below the screen edge (the row's bottom padding counts too): a peek, not a cut-off row
        float push = open ? Math.max(0, H - appsBottom) + (dp(18) + appW * 9 / 16 * .6f) * APPS_SMALL : 0;
        // the rows slide down; menu + clock (child 0) stay at the top, above the video
        for (int i = 1; i < page.getChildCount(); i++)
            page.getChildAt(i).animate().translationY(push).setDuration(650).setInterpolator(EASE).start();
        ctx.animate().alpha(open ? 0f : 1f).setDuration(open ? 350 : 500).setInterpolator(EASE).start();
        // the apps row shrinks toward the bottom-left corner: more of the video, the row stays usable
        apps.setPivotX(dp(56));
        apps.setPivotY(apps.getHeight());
        apps.animate().scaleX(open ? APPS_SMALL : 1f).scaleY(open ? APPS_SMALL : 1f).setDuration(650).setInterpolator(EASE).start();
        // the trailer window grows from its top-right corner into the freed space (transform only, no relayout)
        progressTrack.animate().alpha(open ? 1f : 0f).setDuration(400).start();
        // Logo + meta travel down with the apps, so they sit just above them (bottom-left, over the video's dark
        // fade) instead of leaving an empty gap in the middle; the position dashes step aside meanwhile.
        // Target: the progress line ends 28 dp above the "Apps" label after the rows have slid down.
        float shift = 0;
        if (open) {
            int[] t = new int[2], a = new int[2];
            heroText.setTranslationY(0);
            progressTrack.getLocationOnScreen(t);
            sections.get("apps").label.getLocationOnScreen(a);
            int[] v = new int[2];
            apps.getLocationOnScreen(v);
            float labelY = a[1] + (1 - APPS_SMALL) * (v[1] + apps.getHeight() - a[1]); // label after the row has shrunk
            shift = Math.max(0, (labelY + push - dp(32)) - (t[1] + progressTrack.getHeight()));
        }
        heroText.animate().translationY(shift).setDuration(650).setInterpolator(EASE).start();
        // Big mode, one compact block on the 56 dp edge: no floating chip (the meta line names the episode),
        // logo or title a bit smaller around its bottom-left corner, so logo · meta · progress read as one unit
        // with an even 32 dp step down to the apps row. Transforms only, same easing as the slide.
        chip.animate().alpha(open ? 0f : 1f).setDuration(open ? 250 : 450).setInterpolator(EASE).start();
        for (View v : new View[] {heroLogo, title}) {
            v.setPivotX(0);
            v.setPivotY(v.getHeight());
            v.animate().scaleX(open ? LOGO_BIG : 1f).scaleY(open ? LOGO_BIG : 1f).setDuration(650).setInterpolator(EASE).start();
        }
        dots.animate().alpha(open ? 0f : heroSpace.isFocused() ? 1f : DOTS_IDLE).setDuration(300).start();
    }

    View progressTrack, progressBar;
    int scrollBeforeTrailer;

    /** Thin progress line under the logo while the trailer runs. */
    final Runnable progressTick = new Runnable() {
        public void run() {
            android.media.MediaPlayer p = player;
            if (p == null || !trailerOn) return;
            try {
                int d = p.getDuration();
                if (d > 0) progressBar.setScaleX(Math.min(1f, p.getCurrentPosition() / (float) d));
                if (d > 20_000 && p.getCurrentPosition() > d - 6_000) { trailerEnded(); return; } // skip the end card
            } catch (IllegalStateException ignored) { return; }
            ui.postDelayed(this, 250);
        }
    };

    /** Fill the 16:9 window without letterboxing, whatever the trailer's own aspect ratio. */
    void centerCrop(int vw, int vh) {
        float w = trailerView.getWidth(), h = trailerView.getHeight();
        if (vw <= 0 || vh <= 0 || w == 0 || h == 0) return;
        float s = Math.max(w / vw, h / vh);
        android.graphics.Matrix m = new android.graphics.Matrix();
        m.setScale(vw * s / w, vh * s / h, w / 2, h / 2);
        trailerView.setTransform(m);
    }

    // ------------------------------------------------------------------ theme songs

    android.media.MediaPlayer themePlayer;
    String themeFor; // id whose theme plays (or is loading)

    boolean themeMusic() { return prefs.getBoolean("themeMusic", true); }

    /** A card in a media row, or the wheel itself: focus that means "this title". */
    boolean selectsTitle(View v) {
        Section s = sectionOf(v);
        return v != null && (v == heroSpace || (s != null && s != sections.get("apps") && s != sections.get("now")));
    }

    final Runnable themeStart = () -> {
        Jf.Item it = heroCurrent;
        if (it == null || !themeMusic() || trailerOn || MainActivity.this.ambientOn || !resumed || pageOpen() || !jf.connected()) return;
        String id = it.isEpisode() && it.seriesId != null ? it.seriesId : it.id;
        if (id.equals(themeFor)) return; // same series: let it play on
        stopTheme();
        themeFor = id;
        net.execute(() -> {
            boolean album = it.isAlbum();
            String url = album ? jf.albumPreviewUrl(id) : jf.themeSongUrl(id); // album: a taste of its first track
            ui.post(() -> { if (url != null && id.equals(themeFor) && resumed && !trailerOn) playTheme(url, album); });
        });
    };

    void playTheme(String url, boolean preview) {
        try {
            android.media.MediaPlayer p = new android.media.MediaPlayer();
            themePlayer = p;
            p.setAudioAttributes(new android.media.AudioAttributes.Builder().setUsage(android.media.AudioAttributes.USAGE_MEDIA).setContentType(android.media.AudioAttributes.CONTENT_TYPE_MUSIC).build());
            Map<String, String> headers = new HashMap<>();
            headers.put("Authorization", jf.auth());
            p.setDataSource(this, Uri.parse(url), headers);
            p.setVolume(0f, 0f);
            p.setLooping(!preview);
            p.setOnPreparedListener(x -> {
                if (x != themePlayer || !resumed || trailerOn) { if (x == themePlayer) stopTheme(); else x.release(); return; }
                if (preview && x.getDuration() > 90_000) x.seekTo(45_000); // past the intro, where the song is
                x.start();
                float tv = THEME_VOL[pref("themeVol", 1)]; // album previews a bit louder than themes
                ValueAnimator vol = ValueAnimator.ofFloat(0f, preview ? tv * 10 / 7 : tv).setDuration(1500); // themes stay in the background
                vol.addUpdateListener(a -> { if (x == themePlayer) x.setVolume((float) a.getAnimatedValue(), (float) a.getAnimatedValue()); });
                vol.start();
            });
            p.setOnErrorListener((x, w, e) -> { if (x == themePlayer) stopTheme(); else x.release(); return true; });
            p.prepareAsync();
        } catch (Exception e) {
            stopTheme();
        }
    }

    /** Short fade, then free the player (no music in the background, ever). */
    void stopTheme() {
        ui.removeCallbacks(themeStart);
        themeFor = null;
        android.media.MediaPlayer p = themePlayer;
        themePlayer = null;
        if (p == null) return;
        if (!resumed) { p.release(); return; }
        ValueAnimator out = ValueAnimator.ofFloat(.4f, 0f).setDuration(350);
        out.addUpdateListener(a -> { try { p.setVolume((float) a.getAnimatedValue(), (float) a.getAnimatedValue()); } catch (IllegalStateException ignored) {} });
        out.addListener(new android.animation.AnimatorListenerAdapter() {
            @Override public void onAnimationEnd(android.animation.Animator a) { p.release(); }
        });
        out.start();
    }

    void stopTrailer() { stopTrailer(false); }

    /** keepOpen: the big view stays (next trailer follows); otherwise it folds back, also after a held-open gap. */
    void stopTrailer(boolean keepOpen) {
        boolean was = trailerOn || holdOpen;
        trailerOn = false;
        android.media.MediaPlayer p = player;
        player = null;
        if (p != null) p.release(); // at once: animation end-actions never run once we're in the background
        ui.removeCallbacks(progressTick);
        progressBar.setScaleX(0f);
        trailerBox.animate().alpha(0f).setDuration(400).start(); // the last video frame fades out
        if (keepOpen && was) { holdOpen = true; return; }
        holdOpen = false;
        ui.removeCallbacks(foldIfIdle);
        overview.animate().alpha(1f).setDuration(300).start();
        if (was) { bg[bgFront].animate().alpha(dim).setDuration(400).start(); unfold(false); }
        if (was && rotating) ui.postDelayed(rotate, rotateMs());
    }

    void openInSmartTube(String youtubeUrl) {
        for (String pkg : new String[] {"org.smarttube.stable", "org.smarttube.beta"}) {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(youtubeUrl)).setPackage(pkg).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                return;
            } catch (Exception ignored) {}
        }
        toast("SmartTube ist nicht installiert");
    }

    void heroItem(Jf.Item it) {
        if (player != null && trailerItem != it) stopTrailer(); // a trailer of the previous title must not play on
        heroCurrent = it;
        ui.removeCallbacks(trailerStart);
        if (!trailerOn) ui.postDelayed(trailerStart, TRAILER_S[pref("trailerDelay", 2)] * 1000L);
        ui.removeCallbacks(themeStart);
        if (selectsTitle(getCurrentFocus())) ui.postDelayed(themeStart, 900); // you picked it: its theme starts softly
        else stopTheme(); // the wheel only turning by itself stays quiet
        List<String> m = new ArrayList<>();
        String c, t = it.name;
        if (it.isEpisode()) {
            c = it.episodeLabel(" · ");
            t = it.series != null ? it.series : it.name;
            m.add("„" + it.name + "“");
        } else if (it.isAlbum()) {
            c = "Album";
            if (it.artist != null) m.add(it.artist);
        } else {
            c = "Series".equals(it.type) ? "Serie" : "Film";
        }
        if (it.year > 0) m.add(String.valueOf(it.year));
        if (it.runTicks > 0) m.add(duration(it.runTicks));
        if (it.stars > 0) m.add(String.format(Locale.GERMANY, "★ %.1f", it.stars));
        if (it.posTicks > 0 && it.runTicks > it.posTicks) m.add("noch " + duration(it.runTicks - it.posTicks));
        if (it.remoteTrailer != null || it.localTrailers > 0) m.add("▶ Trailer");
        hero(c, TextUtils.join("  ·  ", m), t, it.overview, () -> backdropPic(Jf.backdrop(it, 1280)), Jf.logo(it));
    }

    static String duration(long ticks) {
        long min = ticks / 600_000_000L;
        return min >= 60 ? (min / 60) + " Std. " + (min % 60) + " Min." : min + " Min.";
    }

    // Featured rotation (Jellyfin tile focused): next title every rotateSec seconds.
    final Runnable rotate = new Runnable() {
        public void run() {
            if (!rotating || featured.isEmpty() || !autoRotate()) return;
            // wheel selected: you browse with left/right and its theme song plays on; it only moves on by itself again once you leave
            if (heroSpace.isFocused() || ambientOn) { ui.postDelayed(this, rotateMs()); return; } // nothing changes under the quiet screen
            featuredIndex = (featuredIndex + 1) % featured.size();
            showFeatured();
            ui.postDelayed(this, rotateMs());
        }
    };

    void startRotation() {
        if (featured.isEmpty()) { heroWelcome(); return; }
        boolean wasRotating = rotating;
        rotating = true;
        showFeatured();
        if (!wasRotating && autoRotate()) { ui.removeCallbacks(rotate); ui.postDelayed(rotate, rotateMs()); }
    }

    void stopRotation() {
        rotating = false;
        ui.removeCallbacks(rotate);
        updateDots(-1);
    }

    /** Ids the wheel showed lately (newest last, at most 36): they are drawn last when the wheel is mixed again. */
    final java.util.LinkedHashSet<String> recentShown = new java.util.LinkedHashSet<>();

    void showFeatured() {
        String sid = featured.get(featuredIndex % featured.size()).id;
        recentShown.remove(sid);
        recentShown.add(sid);
        while (recentShown.size() > 36) recentShown.remove(recentShown.iterator().next());
        heroItem(featured.get(featuredIndex % featured.size()));
        updateDots(featuredIndex % featured.size());
        Img.prefetch(this, Jf.backdrop(featured.get((featuredIndex + 1) % featured.size()), 1280).url); // next one is ready in time
    }

    void updateDots(int active) {
        // one dash per title (the wheel holds at most 12): with fewer dashes than titles the mark wrapped around and showed
        // the 12th title as the 4th dash
        int n = active < 0 ? 0 : Math.min(featured.size(), 12);
        while (dots.getChildCount() > n) dots.removeViewAt(dots.getChildCount() - 1);
        while (dots.getChildCount() < n) {
            View d = new View(this);
            d.setBackground(round(0xFFFFFFFF, 3));
            dots.addView(d);
        }
        for (int i = 0; i < n; i++) {
            View d = dots.getChildAt(i);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(i == active % n ? dp(22) : dp(10), dp(3)); // dashes, like Moonfin
            lp.setMarginEnd(dp(6));
            d.setLayoutParams(lp);
            d.setAlpha(i == active % n ? 1f : .35f);
        }
    }

    void heroWelcome() {
        hero(null, "", "Fire Free", jf.connected() ? "" : "Verbinde Jellyfin, dann siehst du hier, was du zuletzt geschaut hast.",
                () -> backdropGlow("welcome", round(0xFF4A3AA8, 0)));
    }

    // ------------------------------------------------------------------ Jellyfin

    void refreshJellyfin() {
        boolean first = lastRefresh == 0;
        lastRefresh = System.currentTimeMillis();
        if (jf.prefs.getString("sid", "").isEmpty()) net.execute(() -> { // server id for Moonfin links, fetched once
            try { jf.prefs.edit().putString("sid", new JSONObject(jf.http("GET", "/System/Info/Public", null)).optString("Id")).apply(); }
            catch (Exception ignored) {}
        });
        for (String k : JF_ROWS) {
            if ((k.equals("fav") || k.startsWith("music") || k.equals("upcoming")) && !rowOn(k)) continue; // hidden rows cost no request
            // random picks: new ones every 6 h, never reshuffled while you look at them (unless there is nothing yet)
            if ((k.equals("suggest") || k.equals("music")) && !first && rowJson.get(k) != null && System.currentTimeMillis() - lastSuggest < 6 * 3600_000L) continue;
            if (k.equals("suggest")) lastSuggest = System.currentTimeMillis();
            pending++;
            if (pending == 1 && ctxEmpty()) applyJellyfin("state"); // show the loading placeholders
            net.execute(() -> {
                try {
                    String json = jf.fetchRow(k);
                    ui.post(() -> {
                        pending--;
                        boolean wasDown = serverDown;
                        serverDown = false;
                        if (json.equals(rowJson.get(k))) { if (wasDown) applyJellyfin("state"); return; }
                        rowJson.put(k, json);
                        applyJellyfin(k); // rebuild only what changed
                    });
                } catch (Exception e) {
                    ui.post(() -> {
                        pending--;
                        serverDown = jf.connected(); // not logged out, just unreachable: say so instead of going quiet
                        applyJellyfin("state");
                    });
                }
            });
        }
    }

    int pending;          // row requests still running (loading state)
    boolean serverDown;   // last request failed (error state)

    boolean ctxEmpty() { return Jf.parse(rowJson.get("resume")).isEmpty() && Jf.parse(rowJson.get("next")).isEmpty(); }

    void applyJellyfin() { applyJellyfin(null); }

    /** Rebuilds the rows that depend on `key` (null = all): continue row + featured, or one poster row. */
    void applyJellyfin(String key) {
        if (jf.connected() && key != null && Arrays.asList(POSTER_ROWS).contains(key)) {
            posterRow(key);
            if (!key.equals("latest") && !key.equals("suggest")) return; // only these two also feed the wheel below
        }
        Section ctx = sections.get("ctx");
        boolean ctxOn = !jf.connected() || rowOn("resume");
        if (!ctxOn) ctx.view.setVisibility(View.GONE);
        else if (ctx.view.getVisibility() == View.GONE) { ctx.view.setVisibility(View.VISIBLE); ctx.view.setAlpha(1f); ctx.view.setTranslationY(0); }
        int focusCtx = indexOfFocus(ctx);
        ctx.items.removeAllViews();
        featured.clear();
        if (!jf.connected()) {
            ctx.label.setText("Jellyfin");
            ctx.items.addView(textCard("Jellyfin verbinden", "Weiterschauen und Vorschläge auf der Startseite", dp(300),
                    this::connectDialog, "Einrichten", "Einmal mit deinem Server koppeln, ohne Passwort."));
            for (String k : POSTER_ROWS) sections.get(k).view.setVisibility(View.GONE);
            return;
        }
        // error state in the label (data shown is the saved copy); empty row gets loading tiles or a retry card
        ctx.label.setText("Weiterschauen in Moonfin" + (serverDown ? "  ·  Server nicht erreichbar, gespeicherter Stand" : ""));
        Set<String> seen = new HashSet<>(), nope = blocked();
        List<Jf.Item> mine = new ArrayList<>(), fresh = new ArrayList<>();
        for (String k : new String[] {"resume", "next"})
            for (Jf.Item it : Jf.parse(rowJson.get(k)))
                if (seen.add(it.id)) { if (ctxOn) ctx.items.addView(mediaCard(it, false)); if (!isBlocked(it, nope)) mine.add(it); }
        if (ctxOn && ctx.items.getChildCount() == 0) {
            if (pending > 0) {
                for (int i = 0; i < 4; i++) { // loading: quiet placeholder tiles in the real card size
                    View ph = new View(this);
                    ph.setBackground(round(TILE, 6));
                    ph.setAlpha(.6f);
                    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(wideW, wideW * 9 / 16);
                    lp.setMarginEnd(dp(16));
                    ctx.items.addView(ph, lp);
                }
                ctx.label.setText("Weiterschauen in Moonfin  ·  lädt …");
            } else if (serverDown) {
                ctx.items.addView(textCard("Server nicht erreichbar", "OK: erneut versuchen", wideW, this::refreshJellyfin,
                        "Jellyfin", "Jellyfin antwortet gerade nicht. Prüfe, ob der Server läuft, dann OK für einen neuen Versuch."));
            }
        }
        // Card mix (source per setting): continue + new + suggestions, shuffled once per start, so every start shows something else.
        for (String k : new String[] {"latest", "suggest", "wheel"})
            for (Jf.Item it : Jf.parse(rowJson.get(k))) if (seen.add(it.id) && it.backdropTag != null && !isBlocked(it, nope)) fresh.add(it);
        int src = pref("wheelSource", 0);
        for (int i = 0; i < 2 && featured.isEmpty(); i++) { // second pass: the chosen source is empty, fall back to everything
            if (src == 0 || src == 1 || i == 1) featured.addAll(mine);
            if (src == 0 || src == 2 || i == 1) featured.addAll(fresh);
            if (src == 3 && i == 0) for (Jf.Item it : fresh) if ("Movie".equals(it.type) && !it.isPlayed) featured.add(it);
        }
        Collections.shuffle(featured, new java.util.Random(shuffleSeed));
        // titles shown in the last turns go to the back (stable sort keeps the shuffle otherwise)
        Collections.sort(featured, (a, b) -> Boolean.compare(recentShown.contains(a.id), recentShown.contains(b.id)));
        int max = WHEEL_N[pref("wheelSize", 2)];
        if (featured.size() > max) featured.subList(max, featured.size()).clear();
        // keep showing the same title after a refresh (the list may have changed under the index)
        for (int i = 0; heroCurrent != null && i < featured.size(); i++)
            if (featured.get(i).id.equals(heroCurrent.id)) { featuredIndex = i; break; }
        restoreFocus(ctx, focusCtx);
        for (int i = 0; i < Math.min(3, featured.size()); i++) Img.prefetch(this, Jf.backdrop(featured.get(i), 1280).url);
        if (key == null) for (String k : POSTER_ROWS) posterRow(k);
        if (rotating) showFeatured();
    }

    void posterRow(String key) {
        Section s = sections.get(key);
        int f = indexOfFocus(s);
        s.items.removeAllViews();
        List<Jf.Item> list = rowOn(key) ? Jf.parse(rowJson.get(key)) : new ArrayList<>();
        if (key.equals("latest") || key.equals("suggest")) { Set<String> nope = blocked(); list.removeIf(it -> isBlocked(it, nope)); }
        if (key.equals("upcoming")) { Set<String> once = new HashSet<>(); list.removeIf(it -> !once.add(seriesOrId(it))); } // each series once
        for (Jf.Item it : list) s.items.addView(mediaCard(it, true));
        s.view.setVisibility(list.isEmpty() ? View.GONE : View.VISIBLE);
        restoreFocus(s, f);
    }

    int indexOfFocus(Section s) {
        View f = getCurrentFocus();
        for (int i = 0; f != null && i < s.items.getChildCount(); i++) if (s.items.getChildAt(i) == f) return i;
        return -1;
    }

    void restoreFocus(Section s, int i) {
        if (i >= 0 && s.items.getChildCount() > 0) s.items.getChildAt(Math.min(i, s.items.getChildCount() - 1)).requestFocus();
    }

    View mediaCard(Jf.Item it, boolean poster) {
        int w = poster ? posterW : wideW, h = it.isSquare() ? posterW : poster ? posterW * 3 / 2 : wideW * 9 / 16; // album covers are square
        FrameLayout card = new FrameLayout(this);
        RoundImage img = new RoundImage(this, dp(6));
        card.addView(img, new FrameLayout.LayoutParams(-1, -1));
        Img.into(img, poster ? Jf.poster(it, 320) : Jf.landscape(it, 400));
        if (!poster) {
            View shade = new View(this);
            GradientDrawable sg = new GradientDrawable(GradientDrawable.Orientation.BOTTOM_TOP, new int[] {0xCC000000, 0x00000000});
            sg.setCornerRadii(new float[] {0, 0, 0, 0, dp(6), dp(6), dp(6), dp(6)}); // matches the image's rounded bottom
            shade.setBackground(sg);
            card.addView(shade, new FrameLayout.LayoutParams(-1, h / 2, Gravity.BOTTOM));
            TextView t = text(13, INK, true);
            t.setText(it.isEpisode() ? it.series + " · " + it.episodeLabel(" ") : it.name);
            t.setSingleLine(true);
            t.setEllipsize(TextUtils.TruncateAt.END);
            FrameLayout.LayoutParams lt = new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM);
            lt.setMargins(dp(10), 0, dp(10), dp(10)); // 10 dp inset, same as app tiles and the progress bar
            card.addView(t, lt);
            if (it.played > 0) { // inset progress pill, clear of the rounded corners
                int inset = dp(10), barW = w - 2 * inset;
                View track = new View(this);
                track.setBackground(round(0x40FFFFFF, 2));
                FrameLayout.LayoutParams lt2 = new FrameLayout.LayoutParams(barW, dp(3), Gravity.BOTTOM | Gravity.START);
                lt2.setMargins(inset, 0, 0, dp(6));
                card.addView(track, lt2);
                View bar = new View(this);
                bar.setBackground(round(INK, 2));
                FrameLayout.LayoutParams lb = new FrameLayout.LayoutParams(Math.max(dp(3), (int) (barW * it.played / 100)), dp(3), Gravity.BOTTOM | Gravity.START);
                lb.setMargins(inset, 0, 0, dp(6));
                card.addView(bar, lb);
            }
        }
        // name for VoiceView (poster cards show only an image)
        card.setContentDescription(it.isEpisode() && it.series != null ? it.series + ", Staffel " + it.season + ", Folge " + it.episode + ", " + it.name : it.name);
        decorate(card, w, h, () -> { stopRotation(); heroItem(it); });
        card.setBackground(null); // the picture covers it completely: drawing the glass pane under it was pure overdraw
        card.setTag(it); // the Menu key opens itemMenu for it
        card.setOnClickListener(v -> openInJellyfin(it));
        return card;
    }

    static boolean isMediaApp(String pkg) { return MAIN_APP.equals(pkg) || JELLYFIN.equals(pkg); }

    /**
     * Opens the item's detail page in Moonfin via its own link scheme (Moonfin 3.x:
     * moonfin://item?id=…&serverId=…&userId=…). Falls back to the official Jellyfin app's StartupActivity.
     */
    void openInJellyfin(Jf.Item it) {
        if (isLocked(MAIN_APP)) { askPin("PIN", () -> openItem(it)); return; }
        openItem(it);
    }

    void openItem(Jf.Item it) {
        String sid = jf.prefs.getString("sid", "");
        Uri link = Uri.parse("moonfin://item?id=" + it.id + (sid.isEmpty() ? "" : "&serverId=" + sid) + "&userId=" + jf.user());
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, link).setPackage(MAIN_APP).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            return;
        } catch (Exception ignored) {}
        try {
            startActivity(new Intent().setClassName(JELLYFIN, "org.jellyfin.androidtv.ui.startup.StartupActivity")
                    .putExtra("ItemId", it.id).putExtra("HideSplash", true)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
        } catch (Exception e) {
            toast("Moonfin ist nicht installiert");
        }
    }

    /** Asks for the server address, checks it (GET /System/Info/Public), then starts Quick Connect. */
    void connectDialog() {
        Panel p = openPanel("Jellyfin verbinden", "Adresse deines Servers");
        EditText in = input("http://192.168.x.x:8096");
        in.setText(jf.server());
        in.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        in.setImeOptions(EditorInfo.IME_ACTION_DONE);
        View f = field(in, 0, -1);
        ((LinearLayout.LayoutParams) f.getLayoutParams()).bottomMargin = dp(8);
        p.body.addView(f);
        p.rows.add(in);
        TextView status = text(14, INK2, false);
        status.setPadding(dp(4), 0, 0, dp(12));
        status.setText("http oder https; ohne Angabe wird http:// ergänzt.");
        p.body.addView(status);
        boolean[] busy = {false};
        View next = listRow("Weiter", null, null, 0, () -> {
            String u = in.getText().toString().trim();
            if (u.isEmpty() || busy[0]) return;
            busy[0] = true;
            status.setText("Prüfe …");
            net.execute(() -> {
                String err = null;
                try { jf.setServer(u); jf.checkServer(); } catch (Exception e) { err = "Kein Jellyfin-Server unter dieser Adresse erreichbar."; }
                String msg = err;
                ui.post(() -> {
                    busy[0] = false;
                    if (msg != null) { jf.resetServer(); status.setText(msg); return; }
                    if (p.showing()) { p.close(); quickConnect(); }
                });
            });
        });
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.bottomMargin = dp(4);
        p.body.addView(next, lp);
        p.rows.add(next);
        panelRow(p, "Abbrechen", null, () -> {});
        in.setOnEditorActionListener((v, a, e) -> { hideKeyboard(); next.requestFocus(); return true; });
        p.focus();
    }

    void quickConnect() {
        Panel d = openPanel("Jellyfin verbinden", null);
        TextView code = text(44, INK, true);
        code.setLetterSpacing(0.2f);
        code.setText("…");
        TextView hint = text(15, INK2, false);
        hint.setLineSpacing(0, 1.3f);
        hint.setText("Öffne Jellyfin am Handy oder im Browser:\nProfil → Quick Connect → diesen Code eingeben");
        hint.setPadding(0, dp(12), 0, dp(24));
        d.body.addView(code);
        d.body.addView(hint);
        panelRow(d, "Abbrechen", null, () -> {});
        d.focus();
        Runnable fail = () -> { code.setText("Fehler"); hint.setText("Server nicht erreichbar oder Quick Connect ist aus."); };
        net.execute(() -> {
            try {
                JSONObject q = jf.quickConnectStart();
                ui.post(() -> { code.setText(q.optString("Code")); pollQuickConnect(d, q.optString("Secret"), 100, fail); });
            } catch (Exception e) {
                ui.post(fail);
            }
        });
    }

    /** One short check every 3 s (~5 min), scheduled on the UI handler: the shared `net` thread stays free for the rows. */
    void pollQuickConnect(Panel d, String secret, int left, Runnable fail) {
        if (left <= 0 || !d.showing()) return;
        ui.postDelayed(() -> net.execute(() -> {
            try {
                boolean ok = d.showing() && jf.quickConnectDone(secret);
                ui.post(() -> {
                    if (ok) { d.close(); toast("Jellyfin verbunden"); applyJellyfin(); refreshJellyfin(); refreshPage(); }
                    else pollQuickConnect(d, secret, left - 1, fail);
                });
            } catch (Exception e) { // a network hiccup: the code is still valid, keep asking
                ui.post(() -> pollQuickConnect(d, secret, left - 1, fail));
            }
        }), 3000);
    }

    // ------------------------------------------------------------------ card menu (Menu key)

    final Map<String, Boolean> favOver = new HashMap<>(), playedOver = new HashMap<>(); // just-changed state: cached rows may lag behind

    /** Titles the user turned off for the wheel and the Neu/Vorschläge rows; an episode stands for its series. */
    Set<String> blocked() { return new HashSet<>(prefs.getStringSet("nosuggest", Collections.emptySet())); }

    static String seriesOrId(Jf.Item it) { return it.isEpisode() && it.seriesId != null ? it.seriesId : it.id; }

    static boolean isBlocked(Jf.Item it, Set<String> b) { return b.contains(seriesOrId(it)); }

    void itemMenu(Jf.Item it) {
        String fid = seriesOrId(it); // you remember the series, not one episode
        boolean inList = false; // an episode's series may already be on the Merkliste
        for (Jf.Item f : Jf.parse(rowJson.get("fav"))) inList |= f.id.equals(fid);
        boolean fav = favOver.containsKey(fid) ? favOver.get(fid) : it.isFav || inList;
        boolean seen = playedOver.containsKey(it.id) ? playedOver.get(it.id) : it.isPlayed;
        List<String> labels = new ArrayList<>();
        List<Runnable> acts = new ArrayList<>();
        labels.add(fav ? "Aus Merkliste" : "Merken");
        acts.add(() -> userFlag("/UserFavoriteItems/", fid, fav, favOver));
        labels.add(it.isAlbum() ? (seen ? "Als ungehört markieren" : "Als gehört markieren") : seen ? "Als ungesehen markieren" : "Als gesehen markieren");
        acts.add(() -> userFlag("/UserPlayedItems/", it.id, seen, playedOver));
        if (!it.isAlbum()) {
            labels.add("Nicht mehr vorschlagen");
            acts.add(() -> {
                Set<String> b = blocked();
                b.add(fid);
                prefs.edit().putStringSet("nosuggest", b).apply();
                applyJellyfin();
            });
            labels.add("Trailer abspielen");
            acts.add(() -> { heroCurrent = it; loadTrailer(it, false); });
        }
        menu(it.isEpisode() && it.series != null ? it.series : it.name, null, labels, null, which -> acts.get(which).run());
    }

    /** Sets (POST) or clears (DELETE) a per-user flag on the server, then reloads the rows. */
    void userFlag(String path, String id, boolean wasOn, Map<String, Boolean> state) {
        net.execute(() -> {
            try {
                jf.http(wasOn ? "DELETE" : "POST", path + id + "?userId=" + jf.user(), null);
                ui.post(() -> { state.put(id, !wasOn); refreshJellyfin(); });
            } catch (Exception e) {
                android.util.Log.w("FireFree", "flag " + path + id + ": " + e);
                ui.post(() -> toast("Nicht gespeichert"));
            }
        });
    }

    // ------------------------------------------------------------------ apps

    Set<String> hidden() { return new HashSet<>(prefs.getStringSet("hidden", Collections.emptySet())); }

    List<String> favorites() {
        String s = prefs.getString("favs", null);
        return new ArrayList<>(Arrays.asList(s == null ? DEFAULT_FAVS : TextUtils.split(s, ",")));
    }

    void loadApps() {
        PackageManager pm = getPackageManager();
        Map<String, ResolveInfo> apps = new LinkedHashMap<>();
        for (String cat : new String[] {Intent.CATEGORY_LEANBACK_LAUNCHER, Intent.CATEGORY_LAUNCHER}) {
            for (ResolveInfo ri : pm.queryIntentActivities(new Intent(Intent.ACTION_MAIN).addCategory(cat), 0)) {
                String p = ri.activityInfo.packageName;
                if (p.equals(getPackageName()) || p.equals(HomeService.AMAZON_HOME) || apps.containsKey(p)) continue;
                if (systemStub(ri.activityInfo)) continue;
                apps.put(p, ri); // leanback entry first: it carries the TV banner
            }
        }
        Set<String> hidden = hidden();
        List<ResolveInfo> ordered = new ArrayList<>();
        for (String f : favorites()) { ResolveInfo ri = apps.remove(f); if (ri != null && !hidden.contains(f)) ordered.add(ri); }
        List<ResolveInfo> rest = new ArrayList<>();
        Map<ResolveInfo, String> label = new HashMap<>();
        for (ResolveInfo ri : apps.values())
            if (!hidden.contains(ri.activityInfo.packageName)) { rest.add(ri); label.put(ri, ri.loadLabel(pm).toString()); }
        boolean recent = pref("usageFirst", 0) == 1 && !usage.isEmpty();
        Collections.sort(rest, (a, c) -> {
            if (recent) {
                int u = Long.compare(usage.getOrDefault(c.activityInfo.packageName, 0L), usage.getOrDefault(a.activityInfo.packageName, 0L));
                if (u != 0) return u;
            }
            return label.get(a).compareToIgnoreCase(label.get(c));
        });
        ordered.addAll(rest);
        allApps = ordered; // the Apps page shows the same list

        StringBuilder sig = new StringBuilder();
        for (ResolveInfo ri : ordered) sig.append(ri.activityInfo.packageName).append(',');
        sig.append(favorites());
        if (sig.toString().equals(appsSignature)) return; // nothing changed: don't steal focus
        appsSignature = sig.toString();
        if (pageLayer != null && !"apps".equals(currentPage)) dropPage("apps"); // rebuilt with the new list next time

        Section s = sections.get("apps");
        int focused = indexOfFocus(s);
        s.items.removeAllViews();
        for (ResolveInfo ri : ordered) s.items.addView(appCard(ri));
        restoreFocus(s, focused);
    }

    /** Fire OS system helpers (troubleshooting, profiles, settings shortcuts) that ship only Android's placeholder icon. */
    static final Set<String> SYSTEM_HELPERS = new HashSet<>(Arrays.asList(
            "com.amazon.firetv.troubleshooting", "com.amazon.tv.earlyaccess", "com.amazon.ssm")); // Fire OS tools, not apps you watch

    static boolean systemStub(ActivityInfo ai) {
        if (SYSTEM_HELPERS.contains(ai.packageName)) return true;
        boolean system = (ai.applicationInfo.flags & android.content.pm.ApplicationInfo.FLAG_SYSTEM) != 0;
        int icon = ai.getIconResource();
        boolean placeholder = icon == 0 || (icon >>> 24) == 0x01; // none, or Android's own default robot (framework resource)
        return system && placeholder && ai.banner == 0 && ai.applicationInfo.banner == 0;
    }

    // shortcut: keyed by package only; an app update with a new icon shows it after the launcher restarts
    static final Map<String, Bitmap> TILES = new HashMap<>();
    static final Map<String, Drawable> ICONS = new HashMap<>();
    // apps whose TV banner looks worse than their icon: they get the icon tile
    static final Set<String> ICON_ART = new HashSet<>(Arrays.asList(MAIN_APP, "org.smarttube.stable", "org.smarttube.beta"));

    View appCard(ResolveInfo ri) {
        PackageManager pm = getPackageManager();
        ActivityInfo ai = ri.activityInfo;
        String name = ri.loadLabel(pm).toString();
        int w = appW, h = appW * 9 / 16;
        // Full-bleed art like the Fire TV home: the app's own TV banner, or its big icon on its own colour. No name on
        // the tile: the hero shows it large as soon as the tile is focused, and screen readers read the description.
        FrameLayout v = new FrameLayout(this);
        RoundImage img = new RoundImage(this, dp(6));
        v.addView(img, new FrameLayout.LayoutParams(-1, -1));
        v.setTag(ri);
        v.setContentDescription(name);
        boolean jellyfin = isMediaApp(ai.packageName);
        Drawable[] art = {null};
        decorate(v, w, h, () -> {
            if (jellyfin && jf.connected() && !featured.isEmpty()) { startRotation(); return; }
            // just the app's name: no chip that says nothing, no repeated how-to line (that sits on the Apps page)
            hero(null, "", name, "",
                    () -> { if (art[0] != null) backdropGlow(ai.packageName, art[0]); });
        });
        v.setBackground(null); // the picture fills the tile; RoundImage shows a dark tile until it is ready
        Bitmap ready = TILES.get(ai.packageName);
        if (ready != null) { // baked before (home row): the Apps page shows every tile at once
            img.set(ready, false);
            art[0] = ICONS.get(ai.packageName);
        } else Img.POOL.execute(() -> { // banner/icon decode + baking off the main thread
            Drawable icon = hiResIcon(pm, ai);
            Bitmap tile = tileArt(pm, ai, icon, w, h);
            if (Img.MEM.get("glow|" + ai.packageName) == null) Img.MEM.put("glow|" + ai.packageName, glowBitmap(icon));
            ui.post(() -> {
                TILES.put(ai.packageName, tile);
                ICONS.put(ai.packageName, icon);
                art[0] = icon;
                img.set(tile, true);
                if (v.isFocused()) heroRun.run(); // hero glow needed the icon
            });
        });
        v.setOnClickListener(x -> launch(ai.packageName));
        v.setOnLongClickListener(x -> { appMenu(ri); return true; });
        return v;
    }

    /**
     * Tile picture baked once at tile size: the app's TV banner (android:banner, highest density) cropped to fill,
     * else its icon large and centred on a deep shade of the icon's own colour. Off the main thread.
     */
    static Bitmap tileArt(PackageManager pm, ActivityInfo ai, Drawable icon, int w, int h) {
        Bitmap out = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
        Canvas c = new Canvas(out);
        Drawable banner = null;
        int res = ICON_ART.contains(ai.packageName) ? 0 : ai.banner != 0 ? ai.banner : ai.applicationInfo.banner;
        if (res != 0) {
            try {
                banner = pm.getResourcesForApplication(ai.applicationInfo).getDrawableForDensity(res, android.util.DisplayMetrics.DENSITY_XXXHIGH, null);
            } catch (Exception ignored) {}
        }
        if (banner != null && banner.getIntrinsicWidth() > 0 && banner.getIntrinsicHeight() > 0) {
            float s = Math.max(w / (float) banner.getIntrinsicWidth(), h / (float) banner.getIntrinsicHeight());
            int bw = Math.round(banner.getIntrinsicWidth() * s), bh = Math.round(banner.getIntrinsicHeight() * s);
            banner.setBounds((w - bw) / 2, (h - bh) / 2, (w + bw) / 2, (h + bh) / 2);
            banner.draw(c);
            return out;
        }
        int edge = edgeColor(icon);
        if (edge != 0) { // the icon brings its own background (e.g. Moonfin): continue it over the whole tile, icon big
            c.drawColor(edge);
            Drawable d = icon.getConstantState() != null ? icon.getConstantState().newDrawable().mutate() : icon;
            int s = Math.round(h * .92f);
            d.setBounds((w - s) / 2, (h - s) / 2, (w + s) / 2, (h + s) / 2);
            d.draw(c);
            return out;
        }
        // transparent icon: the icon's most vivid colour as a soft diagonal light-to-deep gradient (a grey average looked dull)
        float[] hsv = new float[3];
        Color.colorToHSV(vividColor(icon), hsv);
        float sat = Math.min(1f, hsv[1] * 1.1f);
        int light = Color.HSVToColor(new float[] {hsv[0], sat, .58f}), deep = Color.HSVToColor(new float[] {hsv[0], sat, .16f});
        android.graphics.Paint bgp = new android.graphics.Paint();
        bgp.setDither(true);
        bgp.setShader(new android.graphics.LinearGradient(0, 0, w, h, light, deep, android.graphics.Shader.TileMode.CLAMP));
        c.drawRect(0, 0, w, h, bgp);
        Drawable d = icon.getConstantState() != null ? icon.getConstantState().newDrawable().mutate() : icon; // the shared icon keeps its bounds
        int s = Math.round(h * .6f);
        d.setBounds((w - s) / 2, (h - s) / 2, (w + s) / 2, (h + s) / 2);
        d.draw(c);
        return out;
    }

    /** The launcher icon at the highest density the app ships, so it stays sharp at tile size on a 1080p TV. */
    Drawable hiResIcon(PackageManager pm, ActivityInfo ai) {
        try {
            int res = ai.getIconResource();
            if (res != 0) {
                Drawable d = pm.getResourcesForApplication(ai.applicationInfo).getDrawableForDensity(res, android.util.DisplayMetrics.DENSITY_XXXHIGH, null);
                if (d != null) return d;
            }
        } catch (Exception ignored) {}
        return ai.loadIcon(pm);
    }

    void launch(String pkg) {
        if (isLocked(pkg)) { askPin("PIN", () -> launchNow(pkg)); return; }
        launchNow(pkg);
    }

    void launchNow(String pkg) {
        prefs.edit().putString("lastApp", pkg).apply();
        PackageManager pm = getPackageManager();
        Intent i = pm.getLeanbackLaunchIntentForPackage(pkg);
        if (i == null) i = pm.getLaunchIntentForPackage(pkg);
        if (i != null) startActivity(i);
    }

    void appMenu(ResolveInfo ri) {
        String pkg = ri.activityInfo.packageName;
        List<String> favs = favorites();
        boolean fav = favs.contains(pkg), locked = isLocked(pkg);
        List<String> opts = new ArrayList<>(Arrays.asList(fav ? "Aus Favoriten entfernen" : "Zu Favoriten (nach vorne)", "Ausblenden", "Deinstallieren"));
        if (fav) { opts.add("Nach links"); opts.add("Nach rechts"); }
        opts.add(locked ? "Entsperren" : "Mit PIN sperren");
        menu(String.valueOf(ri.loadLabel(getPackageManager())), null, opts, null, which -> {
                    String o = opts.get(which);
                    if (which == 0) {
                        if (fav) favs.remove(pkg); else favs.add(pkg);
                        prefs.edit().putString("favs", TextUtils.join(",", favs)).apply();
                    } else if (which == 1) {
                        Set<String> h = hidden();
                        h.add(pkg);
                        prefs.edit().putStringSet("hidden", h).apply();
                    } else if (which == 2) {
                        startActivity(new Intent(Intent.ACTION_DELETE, Uri.parse("package:" + pkg)));
                    } else if (o.startsWith("Nach ")) {
                        moveFavorite(favs, pkg, o.equals("Nach links") ? -1 : 1);
                    } else if (locked) {
                        askPin("PIN", () -> { setLocked(pkg, false); refreshPage(); });
                        return;
                    } else if (!hasPin()) {
                        newPin(() -> setLocked(pkg, true));
                        return;
                    } else {
                        setLocked(pkg, true);
                    }
                    loadApps();
                    refreshPage(); // the Apps page shows the change at once
                });
    }

    /** Swaps a favourite with the next one in that direction that is actually shown (not uninstalled, not hidden). */
    void moveFavorite(List<String> favs, String pkg, int dir) {
        Set<String> shown = new HashSet<>();
        for (ResolveInfo r : allApps) shown.add(r.activityInfo.packageName);
        int i = favs.indexOf(pkg), j = i + dir;
        while (j >= 0 && j < favs.size() && !shown.contains(favs.get(j))) j += dir;
        if (i < 0 || j < 0 || j >= favs.size()) return;
        Collections.swap(favs, i, j);
        prefs.edit().putString("favs", TextUtils.join(",", favs)).apply();
    }

    // ------------------------------------------------------------------ settings

    /** Fire TV settings pages + Fire Free's own options; used by the home row and the settings page. */
    TextView groupLabel(String s) {
        TextView t = text(14, INK2, true);
        t.setText(s);
        t.setPadding(dp(4), dp(24), 0, dp(10));
        return t;
    }

    List<View> fireTvCards() {
        List<View> out = new ArrayList<>();
        for (String[] e : SETTINGS) {
            out.add(textCard(e[0], e[1], fifthW, () -> {
                try {
                    Intent i = e[2] == null ? new Intent(android.provider.Settings.ACTION_SETTINGS) : new Intent().setClassName(SET, SET + e[2]);
                    if (e[2] == null) HomeService.allowAmazonUntil = System.currentTimeMillis() + 4000;
                    startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                } catch (Exception ex) {
                    toast(e[0] + " lässt sich nicht öffnen");
                }
            }, "Einstellungen", e[1]));
        }
        return out;
    }

    /** One settings row (list, full width up to 720 dp): title left, value right, optional one-line note. */
    View setRow(String title, String value, String desc, Runnable click) {
        View r = listRow(title, value, desc, 0x14FFFFFF, click);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Math.min(dp(720), getResources().getDisplayMetrics().widthPixels - 2 * dp(56)), -2);
        lp.bottomMargin = dp(6);
        r.setLayoutParams(lp);
        return r;
    }

    /** "Startseite gestalten": which rows show, what the wheel shows and how it behaves. */
    List<View> homeCards() {
        List<View> out = new ArrayList<>();
        String[] onOff = {"An", "Aus"};
        String[][] rows = {{"Weiterschauen", "resume"}, {"Neu auf dem Server", "latest"}, {"Vorschläge für dich", "suggest"}, {"Musik für dich", "music"},
                {"Merkliste", "fav"}, {"Zuletzt gehört", "musicRecent"}, {"Oft gehört", "musicTop"}};
        for (String[] r : rows) out.add(choiceCard(r[0], "hide_" + r[1], onOff, 0));
        out.add(groupLabel("Vorschlagsrad"));
        out.add(choiceCard("Zeigt", "wheelSource", new String[] {"Alles", "Weiterschauen", "Neu & Vorschläge", "Ungesehene Filme"}, 0));
        out.add(choiceCard("Anzahl Titel", "wheelSize", new String[] {"4", "8", "12"}, 2));
        out.add(choiceCard("Wechselt", "rotateSec", new String[] {"alle 5 s", "alle 8 s", "alle 12 s", "alle 20 s"}, 1));
        out.add(choiceCard("Neu mischen", "shuffleMin", new String[] {"alle 15 Min", "alle 30 Min", "stündlich", "nie"}, 1));
        out.add(groupLabel("Trailer und Ton"));
        out.add(choiceCard("Trailer startet nach", "trailerDelay", new String[] {"3 s", "5 s", "6 s", "8 s"}, 2));
        out.add(choiceCard("Trailer-Lautstärke", "trailerVol", new String[] {"Stumm", "Leise", "Normal"}, 2));
        out.add(choiceCard("Titelmusik-Lautstärke", "themeVol", new String[] {"Leise", "Mittel", "Laut"}, 1));
        out.add(groupLabel("Anzeige"));
        out.add(choiceCard("Uhr", "clock", new String[] {"24 Stunden", "12 Stunden"}, 0));
        out.add(choiceCard("Datenrate", "showRate", onOff, 0));
        out.add(groupLabel("Ruhemodus"));
        out.add(choiceCard("Startet nach", "ambientMin", new String[] {"Aus", "2 Min", "5 Min", "10 Min", "30 Min"}, 2));
        out.add(choiceCard("Zeigt", "ambientMode", new String[] {"Uhr + Karten", "Nur Uhr"}, 0));
        out.add(choiceCard("Wetter", "amb_wx", onOff, 0));
        out.add(choiceCard("Läuft gerade", "amb_now", onOff, 0));
        out.add(choiceCard("Als Nächstes", "amb_next", onOff, 0));
        out.add(choiceCard("Neu in deiner Bibliothek", "amb_new", onOff, 0));
        if (!Local.STATUS_URL.isEmpty()) out.add(choiceCard("Server-Status", "amb_stats", onOff, 0));
        out.add(setRow("Jetzt starten", null, null, () -> showAmbient(false)));
        int n = blocked().size();
        if (n > 0) out.add(setRow("Gesperrte Titel", n + " wieder zulassen", "Zeigt alle mit „Nicht mehr vorschlagen“ gesperrten Titel wieder an.", () -> {
            prefs.edit().remove("nosuggest").apply();
            applyJellyfin();
            refreshPage();
        }));
        return out;
    }

    List<View> fireFreeCards() {
        List<View> out = new ArrayList<>();
        out.add(toggleCard("Trailer abspielen", "autoTrailer"));
        out.add(toggleCard("Titel automatisch wechseln", "autoRotate"));
        out.add(toggleCard("Titelmusik", "themeMusic"));
        int n = hidden().size();
        if (n > 0) out.add(setRow("Ausgeblendete Apps", n + " wieder einblenden", "Zeigt alle ausgeblendeten Apps wieder an.", () -> {
            prefs.edit().remove("hidden").apply();
            loadApps();
            refreshPage();
        }));
        if (jf.connected()) out.add(setRow("Jellyfin abmelden", "Server trennen", "Fire Free vergisst die Anmeldung. Die Jellyfin-App selbst bleibt angemeldet.", () -> {
            jf.logout();
            applyJellyfin();
            refreshPage();
        }));
        else out.add(setRow("Jellyfin verbinden", "Server koppeln", null, this::connectDialog));
        return out;
    }

    // ------------------------------------------------------------------ idle screen (Ruhemodus) and quick menu

    long lastInput, ambientClosed;
    boolean ambientOn, sleepAmbient, ambientBlack, ambLoop;
    FrameLayout ambient;
    View ambBox, ambLine;
    Aurora aurora;
    LinearLayout ambLeft, ambCol, ambWxCard, ambNowCard, ambNewCard, ambStatCard;
    TextView ambTime, ambDate, ambTemp, ambWxWord, ambWxRange, ambNowLabel, ambNowTitle, ambNowSub, ambStatRun, ambStatSum;
    WeatherIcon ambWx;
    RoundImage ambNowThumb;
    RoundImage[] ambPosters = new RoundImage[3];
    Card.Bar ambNowBar, ambStatBar;
    long ambMinute, ambStart, ambDriftAt;
    float ambFromX, ambFromY, ambToX, ambToY;
    JSONObject ambPlaying; // this user's session somewhere, or null
    String[] ambStatus;    // Weather.status(): running stages, fraction, done counts
    static final long AMB_FRAME = 100; // one clock for all quiet-screen motion: 10 fps, every step is about a pixel

    boolean ambWidget(String k) { return pref("amb_" + k, 0) == 0; }
    boolean statusOn() { return !Local.STATUS_URL.isEmpty() && ambWidget("stats"); }
    View homeRoot() { return ((ViewGroup) findViewById(android.R.id.content)).getChildAt(0); }

    final Runnable ambientCheck = new Runnable() {
        @Override public void run() {
            long min = AMBIENT_MIN[pref("ambientMin", 2)] * 60_000L;
            if (min > 0 && !ambientOn && hasWindowFocus() && !pageOpen() && !trailerOn && SystemClock.elapsedRealtime() - lastInput > min) showAmbient(false);
            if (resumed) ui.postDelayed(this, 10_000);
        }
    };

    /**
     * Quiet screen (Ruhemodus): slow light fields in the brand colours, the clock as the
     * anchor on the left, a calm column of cards on the right. Everything that moves runs on one 10 fps clock (ambFrame).
     */
    void buildAmbient() {
        ambient = new FrameLayout(this);
        ambient.setBackgroundColor(BG);
        aurora = new Aurora(this);
        aurora.setOutlineProvider(null);
        ambient.addView(aurora, new FrameLayout.LayoutParams(-1, -1));

        FrameLayout box = new FrameLayout(this); // drifts as a whole (burn-in)
        box.setTranslationZ(3);
        box.setOutlineProvider(null);
        ambBox = box;

        ambLeft = new LinearLayout(this);
        ambLeft.setOrientation(LinearLayout.VERTICAL);
        ambTime = text(112, INK, false);
        ambTime.setTypeface(Typeface.create("sans-serif-thin", Typeface.NORMAL));
        ambTime.setIncludeFontPadding(false);
        ambTime.setFontFeatureSettings("tnum");
        ambTime.setLetterSpacing(-.01f);
        ambDate = text(22, INK2, false);
        ambDate.setPadding(dp(4), dp(4), 0, 0);
        ambLeft.addView(ambTime, new LinearLayout.LayoutParams(-2, -2)); // not the vertical default (match_parent): that clips to the card's width
        ambLeft.addView(ambDate, new LinearLayout.LayoutParams(-2, -2));
        ambLine = new View(this); // the accent, once: a short light line under the date
        GradientDrawable acc = new GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, new int[] {0xFF7FB4F5, 0xFF6FE0CF});
        acc.setCornerRadius(dp(1));
        ambLine.setBackground(acc);
        LinearLayout.LayoutParams ll = new LinearLayout.LayoutParams(dp(44), dp(2));
        ll.setMargins(dp(6), dp(20), 0, 0);
        ambLeft.addView(ambLine, ll);

        ambWxCard = new LinearLayout(this);
        ambWxCard.setGravity(Gravity.CENTER_VERTICAL);
        ambWxCard.setBackground(new Card(dp(14), 1));
        ambWxCard.setPadding(dp(14), dp(12), dp(22), dp(12));
        ambWx = new WeatherIcon(this).sized(30, 40);
        ambWxCard.addView(ambWx);
        ambTemp = text(30, INK, false);
        ambTemp.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
        ambTemp.setIncludeFontPadding(false);
        ambTemp.setFontFeatureSettings("tnum");
        ambTemp.setPadding(dp(10), 0, dp(18), 0);
        ambWxCard.addView(ambTemp);
        LinearLayout wc = new LinearLayout(this);
        wc.setOrientation(LinearLayout.VERTICAL);
        ambWxWord = text(15, INK, false);
        ambWxRange = text(13, INK2, false);
        ambWxRange.setFontFeatureSettings("tnum");
        wc.addView(ambWxWord);
        wc.addView(ambWxRange);
        ambWxCard.addView(wc);
        LinearLayout.LayoutParams lw = new LinearLayout.LayoutParams(-2, -2);
        lw.topMargin = dp(30);
        ambLeft.addView(ambWxCard, lw);
        box.addView(ambLeft, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));

        ambCol = new LinearLayout(this);
        ambCol.setOrientation(LinearLayout.VERTICAL);
        ambNowCard = ambCard("Als Nächstes");
        ambNowLabel = (TextView) ambNowCard.getChildAt(0);
        LinearLayout nr = new LinearLayout(this);
        nr.setGravity(Gravity.CENTER_VERTICAL);
        ambNowThumb = new RoundImage(this, dp(6));
        nr.addView(ambNowThumb, new LinearLayout.LayoutParams(dp(96), dp(54)));
        LinearLayout nc = new LinearLayout(this);
        nc.setOrientation(LinearLayout.VERTICAL);
        nc.setPadding(dp(14), 0, 0, 0);
        ambNowTitle = text(15, INK, true);
        ambNowSub = text(13, INK2, false);
        for (TextView t : new TextView[] {ambNowTitle, ambNowSub}) { t.setSingleLine(true); t.setEllipsize(TextUtils.TruncateAt.END); nc.addView(t); }
        nr.addView(nc, new LinearLayout.LayoutParams(0, -2, 1));
        ambNowCard.addView(nr, cardRow(10));
        ambNowBar = new Card.Bar(this);
        LinearLayout.LayoutParams lb = new LinearLayout.LayoutParams(-1, dp(2));
        lb.topMargin = dp(12);
        ambNowCard.addView(ambNowBar, lb);

        ambNewCard = ambCard("Neu in deiner Bibliothek");
        LinearLayout pr = new LinearLayout(this);
        for (int i = 0; i < 3; i++) {
            ambPosters[i] = new RoundImage(this, dp(6));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(62), dp(93));
            if (i > 0) lp.leftMargin = dp(12);
            pr.addView(ambPosters[i], lp);
        }
        ambNewCard.addView(pr, cardRow(12));

        ambStatCard = ambCard("Server");
        ambStatRun = text(15, INK, false);
        ambStatRun.setSingleLine(true);
        ambStatRun.setEllipsize(TextUtils.TruncateAt.END);
        ambStatCard.addView(ambStatRun, cardRow(8));
        ambStatBar = new Card.Bar(this);
        LinearLayout.LayoutParams ls = new LinearLayout.LayoutParams(-1, dp(2));
        ls.topMargin = dp(10);
        ambStatCard.addView(ambStatBar, ls);
        ambStatSum = text(13, INK2, false);
        ambStatSum.setMaxLines(2);
        ambStatSum.setEllipsize(TextUtils.TruncateAt.END);
        ambStatSum.setLineSpacing(dp(2), 1f);
        ambStatCard.addView(ambStatSum, cardRow(10));

        for (View c : new View[] {ambNowCard, ambNewCard, ambStatCard}) {
            LinearLayout.LayoutParams lc = new LinearLayout.LayoutParams(-1, -2);
            if (ambCol.getChildCount() > 0) lc.topMargin = dp(14);
            ambCol.addView(c, lc);
        }
        FrameLayout.LayoutParams lcol = new FrameLayout.LayoutParams(dp(300), -2, Gravity.END | Gravity.CENTER_VERTICAL);
        lcol.setMarginEnd(dp(76));
        box.addView(ambCol, lcol);
        ambient.addView(box, new FrameLayout.LayoutParams(-1, -1));
        ((ViewGroup) findViewById(android.R.id.content)).addView(ambient, new FrameLayout.LayoutParams(-1, -1));
    }

    LinearLayout ambCard(String label) {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setBackground(new Card(dp(14), 1));
        c.setPadding(dp(18), dp(14), dp(18), dp(16));
        TextView l = text(13, INK2, false);
        l.setLetterSpacing(.04f);
        l.setText(label);
        c.addView(l);
        return c;
    }

    LinearLayout.LayoutParams cardRow(int topDp) {
        LinearLayout.LayoutParams l = new LinearLayout.LayoutParams(-1, -2);
        l.topMargin = dp(topDp);
        return l;
    }

    static void setT(TextView t, String s) { if (!s.contentEquals(t.getText())) t.setText(s); } // same text: no re-layout
    static void show(View v, boolean on) { int vis = on ? View.VISIBLE : View.GONE; if (v.getVisibility() != vis) v.setVisibility(vis); }

    /** black: only a dim clock on black (sleep timer, or the "Nur Uhr" setting). */
    void showAmbient(boolean black) {
        if (ambientOn || !resumed) return;
        if (ambient == null) buildAmbient();
        stopTrailer();
        stopTheme();
        ambientOn = true;
        wxAnim();
        ambientBlack = black || pref("ambientMode", 0) == 1;
        ambLoop = !ambientBlack && motionAllowed();
        show(aurora, !ambientBlack);
        ambTime.setAlpha(ambientBlack ? .6f : .94f);
        show(ambLine, !ambientBlack);
        show(ambCol, !ambientBlack);
        show(ambWxCard, false);
        FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) ambLeft.getLayoutParams();
        lp.gravity = ambientBlack ? Gravity.CENTER : Gravity.START | Gravity.CENTER_VERTICAL;
        lp.setMarginStart(ambientBlack ? 0 : dp(84));
        ambLeft.setLayoutParams(lp);
        ambLeft.setGravity(ambientBlack ? Gravity.CENTER_HORIZONTAL : Gravity.START);
        ambMinute = 0;
        ambStart = SystemClock.uptimeMillis() - new java.util.Random().nextInt(600_000); // a different picture each time
        ambWx.setActive(ambLoop);
        ui.removeCallbacks(tick);
        tick.run(); // clock text and the first drift position
        ambCards();
        ambBox.animate().cancel();
        ambient.animate().cancel();
        ambient.setAlpha(motionAllowed() ? 0f : 1f);
        ambient.setVisibility(View.VISIBLE);
        Runnable covered = () -> { if (ambientOn) homeRoot().setAlpha(0f); }; // nothing under the cover is drawn any more
        if (motionAllowed()) ambient.animate().alpha(1f).setDuration(1500).withEndAction(covered).start(); else covered.run();
        int i = 0;
        for (View v : new View[] {ambWxCard, ambNowCard, ambNewCard, ambStatCard}) { // cards arrive one after the other, once
            v.animate().cancel();
            v.setAlpha(ambLoop ? 0f : 1f);
            v.setTranslationY(ambLoop ? dp(10) : 0);
            if (ambLoop) v.animate().alpha(1f).translationY(0).setStartDelay(700 + 140L * i++).setDuration(900).setInterpolator(EASE).start();
        }
        ui.removeCallbacks(ambFrame);
        if (ambLoop) ambFrame.run(); else { aurora.setTime(ambStart); aurora.invalidate(); }
        ui.removeCallbacks(ambFetch);
        ambFetch.run();
        ui.removeCallbacks(netTick); // the rate under the cover would cost a frame every second
    }

    void hideAmbient() {
        if (!ambientOn) return;
        ambientOn = false;
        homeRoot().setAlpha(1f);
        wxAnim();
        ambientClosed = SystemClock.elapsedRealtime();
        ui.removeCallbacks(ambFrame);
        ui.removeCallbacks(ambFetch);
        ambWx.setActive(false);
        ambient.animate().cancel();
        Runnable done = () -> {
            if (ambientOn) return;
            ambient.setVisibility(View.GONE);
            for (RoundImage r : new RoundImage[] {ambNowThumb, ambPosters[0], ambPosters[1], ambPosters[2]}) { r.set(null, false); r.setTag(null); } // free the bitmaps
        };
        if (motionAllowed()) ambient.animate().alpha(0f).setDuration(400).withEndAction(done).start();
        else done.run();
        if (resumed) { lastRx = -1; netTick.run(); }
    }

    /** The one quiet-screen clock: light fields, burn-in drift, weather glyph. Only while shown. */
    final Runnable ambFrame = new Runnable() {
        @Override public void run() {
            if (!ambientOn || !ambLoop) return;
            long now = SystemClock.uptimeMillis();
            aurora.setTime(now - ambStart);
            aurora.invalidate();
            float k = Math.min(1f, (now - ambDriftAt) / 3000f), e = k * k * (3 - 2 * k);
            ambBox.setTranslationX(ambFromX + (ambToX - ambFromX) * e);
            ambBox.setTranslationY(ambFromY + (ambToY - ambFromY) * e);
            if (ambWxCard.getVisibility() == View.VISIBLE) ambWx.invalidate();
            ui.postDelayed(this, AMB_FRAME);
        }
    };

    /** Session and server status, once a minute while the cards show (weather comes from wxTick). */
    final Runnable ambFetch = new Runnable() {
        @Override public void run() {
            ui.removeCallbacks(this);
            if (!ambientOn || ambientBlack) return;
            boolean now = ambWidget("now") && jf.connected() && !serverDown, st = statusOn();
            if (now || st) net.execute(() -> {
                JSONObject p = null;
                String[] s = null;
                boolean pOk = false, sOk = false;
                if (now) try { List<JSONObject> l = jf.playing(); p = l.isEmpty() ? null : l.get(0); pOk = true; } catch (Exception ignored) {}
                if (st) try { s = Weather.status(Local.STATUS_URL); sOk = true; } catch (Exception e) { android.util.Log.w("FireFree", "status: " + e); }
                JSONObject fp = p;
                String[] fs = s;
                boolean fpOk = pOk, fsOk = sOk;
                ui.post(() -> { if (fpOk) ambPlaying = fp; if (fsOk) ambStatus = fs; ambCards(); });
            });
            ui.postDelayed(this, 60_000);
        }
    };

    /** Fills the cards from what is known; a card without content (or switched off) is not shown. */
    void ambCards() {
        if (ambient == null || !ambientOn || ambientBlack) return;
        int code = prefs.getInt("wxCode", -1);
        boolean wx = ambWidget("wx") && wxOn() && code >= 0;
        show(ambWxCard, wx);
        if (wx) {
            ambWx.set(code, prefs.getBoolean("wxDay", true));
            setT(ambTemp, prefs.getString("wxText", ""));
            ambTemp.setTextColor(BarItem.mix(Weather.tint(prefs.getFloat("wxTemp", 18f)), INK, .55f));
            setT(ambWxWord, Weather.word(code));
            String mx = prefs.getString("wxMax", ""), mn = prefs.getString("wxMin", "");
            setT(ambWxRange, mx.isEmpty() ? prefs.getString("wxCity", "") : "max " + mx + "  ·  min " + mn);
        }

        Jf.Item it = null;
        String label = "Als Nächstes", where = "";
        float prog = -1;
        if (ambWidget("now") && ambPlaying != null && ambPlaying.optJSONObject("NowPlayingItem") != null) {
            it = Jf.item(ambPlaying.optJSONObject("NowPlayingItem"));
            label = "Läuft gerade";
            JSONObject ps = ambPlaying.optJSONObject("PlayState");
            if (ps != null && it.runTicks > 0) prog = ps.optLong("PositionTicks") / (float) it.runTicks;
            where = ambPlaying.optString("DeviceName", "");
        }
        if (it == null && ambWidget("next")) {
            List<Jf.Item> l = rowJson.get("resume") == null ? new ArrayList<>() : Jf.parse(rowJson.get("resume"));
            if (l.isEmpty() && rowJson.get("next") != null) l = Jf.parse(rowJson.get("next"));
            if (!l.isEmpty()) { it = l.get(0); prog = it.played > 0 ? (float) (it.played / 100) : -1; }
        }
        show(ambNowCard, it != null);
        if (it != null) {
            setT(ambNowLabel, label);
            String top = it.isEpisode() && it.series != null ? it.series : it.name;
            String sub = it.isEpisode() ? it.episodeLabel(" · ") + " · " + it.name : it.year > 0 ? String.valueOf(it.year) : "";
            if (!where.isEmpty()) sub = sub.isEmpty() ? where : sub + " · " + where;
            setT(ambNowTitle, top == null ? "" : top);
            setT(ambNowSub, sub);
            Jf.Pic pic = Jf.landscape(it, 320);
            if (pic != null && !pic.url.equals(ambNowThumb.getTag())) Img.into(ambNowThumb, pic);
            show(ambNowBar, prog > 0);
            ambNowBar.set(prog);
        }

        List<Jf.Item> nl = ambWidget("new") && rowJson.get("latest") != null ? Jf.parse(rowJson.get("latest")) : new ArrayList<>();
        show(ambNewCard, nl.size() >= 2);
        for (int i = 0; i < 3; i++) {
            RoundImage p = ambPosters[i];
            show(p, i < nl.size());
            if (i >= nl.size()) continue;
            Jf.Pic pic = Jf.poster(nl.get(i), 300);
            if (pic != null && !pic.url.equals(p.getTag())) Img.into(p, pic);
        }

        boolean st = statusOn() && ambStatus != null;
        show(ambStatCard, st);
        if (st) {
            setT(ambStatRun, ambStatus[0].isEmpty() ? "Alles erledigt" : ambStatus[0]);
            float f = Float.parseFloat(ambStatus[1]);
            show(ambStatBar, f >= 0);
            ambStatBar.set(f);
            show(ambStatSum, !ambStatus[2].isEmpty());
            setT(ambStatSum, "Geschafft: " + ambStatus[2]);
        }
        // no card on the right (switched off, nothing to show, not loaded yet): clock and date move to the centre,
        // otherwise the screen looks lopsided with an empty right half
        boolean right = ambNowCard.getVisibility() == View.VISIBLE || ambNewCard.getVisibility() == View.VISIBLE
                || ambStatCard.getVisibility() == View.VISIBLE;
        FrameLayout.LayoutParams lp = (FrameLayout.LayoutParams) ambLeft.getLayoutParams();
        int g = right ? Gravity.START | Gravity.CENTER_VERTICAL : Gravity.CENTER;
        if (lp.gravity != g) {
            lp.gravity = g;
            lp.setMarginStart(right ? dp(84) : 0);
            ambLeft.setLayoutParams(lp);
            ambLeft.setGravity(right ? Gravity.START : Gravity.CENTER_HORIZONTAL);
        }
    }

    /** Big clock and date; once a minute the whole layout moves a few dp so nothing burns in. */
    void ambientClock(CharSequence now) {
        setT(ambTime, now.toString());
        setT(ambDate, new java.text.SimpleDateFormat("EEEE, d. MMMM", Locale.GERMANY).format(new java.util.Date()));
        // optical left edge: the thin digits carry side bearing (a lot before a "1"), so date and accent line start
        // where the ink of the first digit starts, not where the text box starts
        android.graphics.Rect ink = new android.graphics.Rect(), dInk = new android.graphics.Rect();
        String t = now.toString(), d = ambDate.getText().toString();
        ambTime.getPaint().getTextBounds(t, 0, Math.min(1, t.length()), ink);
        ambDate.getPaint().getTextBounds(d, 0, Math.min(1, d.length()), dInk);
        int pad = Math.max(0, ink.left - dInk.left);
        if (ambDate.getPaddingLeft() != pad) {
            ambDate.setPadding(pad, ambDate.getPaddingTop(), 0, 0);
            ((LinearLayout.LayoutParams) ambLine.getLayoutParams()).setMarginStart(pad + Math.max(0, dInk.left));
            ambLine.requestLayout();
        }
        long m = System.currentTimeMillis() / 60_000;
        if (m == ambMinute) return;
        boolean first = ambMinute == 0;
        ambMinute = m;
        java.util.Random r = new java.util.Random(m);
        float x = ambientBlack ? dp(r.nextInt(81) - 40) : dp(r.nextInt(29) - 14), y = ambientBlack ? dp(r.nextInt(61) - 30) : dp(r.nextInt(21) - 10);
        if (ambLoop) { // the frame clock eases it over 3 s
            ambFromX = first ? x : ambBox.getTranslationX();
            ambFromY = first ? y : ambBox.getTranslationY();
            ambToX = x;
            ambToY = y;
            ambDriftAt = SystemClock.uptimeMillis();
        } else ambBox.animate().translationX(x).translationY(y).setDuration(first || !motionAllowed() ? 0 : 1500).start();
    }

    void toggleAuto(String key) {
        boolean on = prefs.getBoolean(key, true);
        prefs.edit().putBoolean(key, !on).apply();
        if (key.equals("autoTrailer") && on) stopTrailer();
        if (key.equals("themeMusic") && on) stopTheme();
    }

    // ------------------------------------------------------------------ side panel: every menu and dialog
    // One slim surface from the right edge with a dim backdrop. D-pad stays inside it (stops at the ends),
    // BACK closes, focus returns to where it was. Rows and custom content are added by the callers.

    final class Panel {
        FrameLayout root;
        View sheet, dim;
        LinearLayout body;
        View prev; // focus to restore
        final List<View> rows = new ArrayList<>(); // focus order inside the panel
        java.util.function.Predicate<KeyEvent> keys; // extra keys (PIN digits)
        Runnable remove;
        boolean showing() { return panel == this; }
        void close() { closePanel(this, true); }
        void focus() { if (!rows.isEmpty()) rows.get(0).requestFocus(); }
    }

    Panel panel, leaving;

    Panel openPanel(String title, String sub) {
        if (panel != null) closePanel(panel, false);
        if (leaving != null) leaving.remove.run();
        Panel p = new Panel();
        p.prev = getCurrentFocus();
        int w = Math.min(dp(400), getResources().getDisplayMetrics().widthPixels / 2);
        p.root = new FrameLayout(this);
        p.root.setClickable(true);
        p.root.setTranslationZ(20);
        p.dim = new View(this);
        p.dim.setBackgroundColor(0x99000000);
        p.root.addView(p.dim, new FrameLayout.LayoutParams(-1, -1));
        LinearLayout sheet = new LinearLayout(this);
        sheet.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bg = round(0xFF141416, 0);
        float r = dp(20);
        bg.setCornerRadii(new float[] {r, r, 0, 0, 0, 0, r, r});
        sheet.setBackground(bg);
        sheet.setPadding(dp(28), dp(36), dp(28), dp(16));
        TextView t = text(22, INK, true);
        t.setText(title);
        t.setSingleLine(true);
        t.setEllipsize(TextUtils.TruncateAt.END);
        sheet.addView(t);
        if (sub != null) {
            TextView s = text(14, INK2, false);
            s.setText(sub);
            s.setPadding(0, dp(4), 0, 0);
            sheet.addView(s);
        }
        ScrollView sv = new ScrollView(this);
        sv.setVerticalScrollBarEnabled(false);
        sv.setFocusable(false);
        p.body = new LinearLayout(this);
        p.body.setOrientation(LinearLayout.VERTICAL);
        p.body.setPadding(0, dp(20), 0, dp(8));
        sv.addView(p.body);
        sheet.addView(sv, new LinearLayout.LayoutParams(-1, 0, 1f));
        p.sheet = sheet;
        p.root.addView(sheet, new FrameLayout.LayoutParams(w, -1, Gravity.END));
        ((ViewGroup) findViewById(android.R.id.content)).addView(p.root, new FrameLayout.LayoutParams(-1, -1));
        p.remove = () -> {
            if (p.root.getParent() != null) ((ViewGroup) p.root.getParent()).removeView(p.root);
            if (leaving == p) leaving = null;
        };
        if (motionAllowed()) {
            p.dim.setAlpha(0f);
            p.dim.animate().alpha(1f).setDuration(180).start();
            sheet.setTranslationX(w);
            sheet.animate().translationX(0).setDuration(180).setInterpolator(EASE).withLayer().start();
        }
        panel = p;
        return p;
    }

    void closePanel(Panel p, boolean anim) {
        if (p == null || panel != p) return;
        panel = null;
        hideKeyboard();
        if (p.prev != null && p.prev.isAttachedToWindow()) p.prev.requestFocus(); // before the rows vanish: no focus jump
        if (anim && motionAllowed()) {
            leaving = p;
            p.dim.animate().alpha(0f).setDuration(140).start();
            p.sheet.animate().translationX(p.sheet.getWidth()).setDuration(140).setInterpolator(EASE).withEndAction(p.remove).start();
        } else p.remove.run();
    }

    /** One list row: title left, value right, optional second line. Shared by panels and the settings page. */
    View listRow(String title, String value, String desc, int rest, Runnable click) {
        LinearLayout r = new LinearLayout(this);
        r.setGravity(Gravity.CENTER_VERTICAL);
        r.setMinimumHeight(dp(56));
        r.setPadding(dp(20), dp(10), dp(20), dp(10));
        LinearLayout left = new LinearLayout(this);
        left.setOrientation(LinearLayout.VERTICAL);
        TextView a = text(18, INK, false);
        a.setText(title);
        left.addView(a);
        if (desc != null && !desc.isEmpty()) {
            TextView d = text(13, INK2, false);
            d.setText(desc);
            d.setPadding(0, dp(2), 0, 0);
            left.addView(d);
        }
        r.addView(left, new LinearLayout.LayoutParams(0, -2, 1f));
        TextView v = null;
        if (value != null && !value.isEmpty()) {
            v = text(18, INK2, false);
            v.setText(value);
            v.setPadding(dp(24), 0, 0, 0);
            r.addView(v);
        }
        GradientDrawable bg = round(rest, 8), ring = round(0, 8);
        r.setBackground(bg);
        r.setForeground(ring);
        r.setFocusable(true);
        TextView vv = v;
        r.setOnFocusChangeListener((x, has) -> {
            bg.setColor(has ? 0x26FFFFFF : rest);
            ring.setStroke(has ? dp(2) : 0, 0xFFFFFFFF);
            if (vv != null) vv.setTextColor(has ? INK : INK2);
        });
        r.setOnClickListener(x -> click.run());
        return r;
    }

    View panelRow(Panel p, String label, String value, Runnable act) {
        View r = listRow(label, value, null, 0, () -> { p.close(); act.run(); });
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.bottomMargin = dp(4);
        p.body.addView(r, lp);
        p.rows.add(r);
        return r;
    }

    /** Menu of rows; the row closes the panel first, then `pick` runs (it may open the next panel). */
    Panel menu(String title, String sub, List<String> labels, List<String> values, java.util.function.IntConsumer pick) {
        Panel p = openPanel(title, sub);
        for (int i = 0; i < labels.size(); i++) {
            int n = i;
            panelRow(p, labels.get(i), values == null ? null : values.get(i), () -> pick.accept(n));
        }
        p.focus();
        return p;
    }

    /** Keys while a panel is open: nothing reaches the screen behind it. */
    boolean panelKey(KeyEvent e) {
        Panel p = panel;
        int k = e.getKeyCode();
        boolean down = e.getAction() == KeyEvent.ACTION_DOWN;
        if (k == KeyEvent.KEYCODE_BACK) {
            if (!down) {
                if (keyboardShown()) hideKeyboard(); // first BACK only closes the keyboard, the panel stays
                else closePanel(p, true);
            }
            return true;
        }
        if (p.keys != null && p.keys.test(e)) return true;
        View f = getCurrentFocus();
        if (f instanceof EditText && (k == KeyEvent.KEYCODE_DPAD_CENTER || k == KeyEvent.KEYCODE_ENTER)) {
            // the panel takes every key, so the field's own "OK opens the keyboard" never ran: open it here
            if (!down) ((android.view.inputmethod.InputMethodManager) getSystemService(INPUT_METHOD_SERVICE))
                    .showSoftInput(f, android.view.inputmethod.InputMethodManager.SHOW_FORCED);
            return true;
        }
        if (k == KeyEvent.KEYCODE_DPAD_UP || k == KeyEvent.KEYCODE_DPAD_DOWN) {
            if (down && !p.rows.isEmpty()) {
                int i = p.rows.indexOf(getCurrentFocus()), j = i < 0 ? 0 : Math.max(0, Math.min(p.rows.size() - 1, i + (k == KeyEvent.KEYCODE_DPAD_DOWN ? 1 : -1)));
                p.rows.get(j).requestFocus();
            }
            return true;
        }
        if ((k == KeyEvent.KEYCODE_DPAD_LEFT || k == KeyEvent.KEYCODE_DPAD_RIGHT) && !(getCurrentFocus() instanceof EditText)) return true;
        if (k == KeyEvent.KEYCODE_MENU) return true;
        return super.dispatchKeyEvent(e);
    }

    /** Text field in the app's look: rounded dark surface, optional icon, white ring on focus, no stock underline. */
    EditText input(String hint) {
        EditText in = new EditText(this);
        in.setSingleLine(true);
        in.setBackground(null);
        in.setShowSoftInputOnFocus(false); // passing over the field must not pop up the keyboard; OK opens it
        in.setOnClickListener(v -> ((android.view.inputmethod.InputMethodManager) getSystemService(INPUT_METHOD_SERVICE))
                .showSoftInput(v, android.view.inputmethod.InputMethodManager.SHOW_IMPLICIT));
        in.setHint(hint);
        in.setHintTextColor(0xFF8A8A92);
        in.setTextColor(INK);
        in.setTextSize(20);
        in.setPadding(0, dp(12), 0, dp(12));
        return in;
    }

    View field(EditText in, int icon, int w) {
        LinearLayout box = new LinearLayout(this);
        box.setGravity(Gravity.CENTER_VERTICAL);
        box.setPadding(dp(18), 0, dp(18), 0);
        GradientDrawable bg = round(TILE, 12), ring = round(0, 12);
        box.setBackground(bg);
        box.setForeground(ring);
        ImageView iv = null;
        if (icon != 0) {
            iv = new ImageView(this);
            iv.setImageResource(icon);
            iv.setColorFilter(INK2);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(22), dp(22));
            lp.setMarginEnd(dp(14));
            box.addView(iv, lp);
        }
        box.addView(in, new LinearLayout.LayoutParams(0, -2, 1f));
        ImageView icn = iv;
        in.setOnFocusChangeListener((v, has) -> {
            bg.setColor(has ? 0xFF26262C : TILE);
            ring.setStroke(has ? dp(2) : 0, 0xFFFFFFFF);
            if (icn != null) icn.setColorFilter(has ? INK : INK2);
        });
        box.setLayoutParams(new LinearLayout.LayoutParams(w, dp(56)));
        return box;
    }

    /** Menu key in the top bar. */
    void quickMenu() {
        long left = HomeService.sleepAt - System.currentTimeMillis();
        List<String> labels = Arrays.asList("Einschlaftimer", "Titelmusik", "Trailer", "Ruhemodus jetzt", "Jetzt aktualisieren", "Überrasch mich");
        List<String> vals = Arrays.asList(left > 0 ? (left + 59_999) / 60_000 + " Min" : "Aus", themeMusic() ? "An" : "Aus",
                prefs.getBoolean("autoTrailer", true) ? "An" : "Aus", null, null, null);
        menu("Schnellmenü", null, labels, vals, which -> {
            if (which == 0) sleepMenu();
            else if (which == 1) toggleAuto("themeMusic");
            else if (which == 2) toggleAuto("autoTrailer");
            else if (which == 3) showAmbient(false);
            else if (which == 4) fullRefresh("manual");
            else surprise();
        });
    }

    void sleepMenu() {
        List<String> labels = Arrays.asList("Aus", "15 Min", "30 Min", "45 Min", "60 Min", "90 Min");
        menu("Einschlaftimer", null, labels, null, which -> {
            if (which == 0) HomeService.cancelSleep(this); else HomeService.startSleep(this, SLEEP_MIN[which]);
            ui.removeCallbacks(tick);
            tick.run();
        });
    }

    // ---- Jetzt läuft: slim bar while this user plays something (here or on another device); OK = play/pause
    String nowSig = "";

    boolean nowOn() { return jf.connected() && pref("hide_now", 0) == 0; }

    final Runnable nowTick = new Runnable() {
        @Override public void run() {
            ui.removeCallbacks(this);
            if (!resumed) return;
            if (!nowOn()) { nowApply(null); return; }
            if (!pageOpen() && !serverDown) net.execute(() -> {
                try {
                    List<JSONObject> l = jf.playing();
                    ui.post(() -> nowApply(l.isEmpty() ? null : l.get(0)));
                } catch (Exception ignored) {} // silent: the bar just keeps its last state
            });
            ui.postDelayed(this, 15_000);
        }
    };

    void nowApply(JSONObject s) {
        Section sec = sections.get("now");
        if (s == null) {
            if (sec.view.getVisibility() == View.GONE) return;
            boolean had = indexOfFocus(sec) >= 0;
            nowSig = "";
            sec.items.removeAllViews();
            sec.view.setVisibility(View.GONE);
            if (had) focusRow(sections.get("apps"));
            return;
        }
        JSONObject np = s.optJSONObject("NowPlayingItem"), ps = s.optJSONObject("PlayState");
        boolean paused = ps != null && ps.optBoolean("IsPaused");
        String sig = s.optString("Id") + np.optString("Id") + paused;
        if (sig.equals(nowSig)) return; // same state: no rebuild (the page would re-measure)
        nowSig = sig;
        android.util.Log.i("FireFree", "session device=" + s.optString("DeviceName") + " remote=" + s.optBoolean("SupportsRemoteControl") + " paused=" + paused);
        Jf.Item it = Jf.item(np);
        String top = it.isEpisode() && it.series != null ? it.series : it.name;
        String sub = it.isEpisode() ? it.episodeLabel(" · ") + " · „" + it.name + "“" : it.artist != null ? it.artist : it.year > 0 ? String.valueOf(it.year) : "";
        String where = s.optString("DeviceName");
        int h = dp(64), w = wideW * 2 + dp(16);
        FrameLayout bar = new FrameLayout(this);
        RoundImage img = new RoundImage(this, dp(6));
        bar.addView(img, new FrameLayout.LayoutParams(h, h));
        Img.into(img, Jf.poster(it, 160));
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setGravity(Gravity.CENTER_VERTICAL);
        TextView a = text(15, INK, true), b = text(13, INK2, false), st = text(13, INK, true);
        a.setText(top);
        b.setText(sub.isEmpty() ? where : sub + "  ·  " + where);
        for (TextView t : new TextView[] {a, b}) { t.setSingleLine(true); t.setEllipsize(TextUtils.TruncateAt.END); col.addView(t); }
        FrameLayout.LayoutParams lc = new FrameLayout.LayoutParams(-1, -1);
        lc.setMargins(h + dp(14), 0, dp(110), 0);
        bar.addView(col, lc);
        st.setText(paused ? "Weiter" : "Pause");
        st.setPadding(dp(12), dp(5), dp(12), dp(5));
        st.setBackground(new Glass(dp(6), 0x26FFFFFF));
        FrameLayout.LayoutParams ls = new FrameLayout.LayoutParams(-2, -2, Gravity.END | Gravity.CENTER_VERTICAL);
        ls.setMarginEnd(dp(12));
        bar.addView(st, ls);
        bar.setContentDescription("Jetzt läuft: " + top);
        decorate(bar, w, h, () -> hero("Jetzt läuft", where, top, sub, null));
        bar.setBackground(null);
        bar.setOnClickListener(v -> net.execute(() -> {
            try { jf.playPause(s.optString("Id")); ui.postDelayed(nowTick, 700); }
            catch (Exception e) { ui.post(() -> toast("Nicht möglich auf diesem Gerät")); }
        }));
        int f = indexOfFocus(sec);
        sec.items.removeAllViews();
        sec.items.addView(bar);
        sec.view.setVisibility(View.VISIBLE);
        if (f >= 0) bar.requestFocus();
    }

    // ---- weather chip next to the clock (Open-Meteo, off by default)
    TextView wxChip, pageWxChip;
    WeatherIcon wxIcon, pageWxIcon;

    boolean wxOn() { return pref("wxOn", 0) == 1 && !prefs.getString("wxLat", "").isEmpty(); }

    void wxShow() {
        String t = wxOn() ? prefs.getString("wxText", "") : "";
        int code = prefs.getInt("wxCode", -1);
        int tint = Weather.tint(prefs.getFloat("wxTemp", 18f));
        boolean day = prefs.getBoolean("wxDay", true);
        TextView[] chips = {wxChip, pageWxChip};
        WeatherIcon[] icons = {wxIcon, pageWxIcon};
        for (int i = 0; i < 2; i++) if (chips[i] != null) {
            TextView c = chips[i];
            int vis = t.isEmpty() ? View.GONE : View.VISIBLE;
            c.setVisibility(vis);
            c.setTextColor(BarItem.mix(tint, INK, .55f)); // only a hint of the temperature colour
            if (!t.contentEquals(c.getText())) c.setText(t);
            icons[i].setVisibility(code < 0 ? View.GONE : vis);
            icons[i].set(Math.max(code, 0), day);
        }
        wxAnim();
    }

    /**
     * The loop runs only while the activity is resumed, the quiet screen (ambient) is not covering it, motion is
     * allowed, and only in the bar that can be seen: the page's while a page is open, the home one while it is not
     * scrolled away.
     */
    void wxAnim() {
        boolean on = resumed && !ambientOn && motionAllowed();
        if (wxIcon != null) wxIcon.setActive(on && !pageOpen() && homeBarVisible);
        if (pageWxIcon != null) pageWxIcon.setActive(on && pageOpen());
    }

    boolean homeBarVisible = true;

    final Runnable wxTick = new Runnable() {
        @Override public void run() {
            ui.removeCallbacks(this);
            wxShow();
            if (!wxOn() || !resumed) return;
            long age = prefs.contains("wxCode") ? System.currentTimeMillis() - prefs.getLong("wxAt", 0) : Long.MAX_VALUE;
            if (age < 30 * 60_000L) { ui.postDelayed(this, 30 * 60_000L - age); return; }
            net.execute(() -> {
                try {
                    String[] w = Weather.now(prefs.getString("wxLat", ""), prefs.getString("wxLon", ""));
                    prefs.edit().putString("wxText", w[0]).putInt("wxCode", Integer.parseInt(w[1])).putBoolean("wxDay", w[2].equals("1"))
                            .putFloat("wxTemp", Float.parseFloat(w[3])).putString("wxMax", w[4]).putString("wxMin", w[5])
                            .putLong("wxAt", System.currentTimeMillis()).apply();
                } catch (Exception e) { android.util.Log.w("FireFree", "weather: " + e); } // the old reading stays
                ui.post(() -> { wxShow(); ambCards(); ui.removeCallbacks(this); ui.postDelayed(this, 30 * 60_000L); });
            });
        }
    };

    void cityDialog() {
        Panel p = openPanel("Ort für das Wetter", null);
        EditText in = input("Stadt");
        in.setText(prefs.getString("wxCity", ""));
        in.setImeOptions(EditorInfo.IME_ACTION_DONE);
        View f = field(in, 0, -1);
        ((LinearLayout.LayoutParams) f.getLayoutParams()).bottomMargin = dp(12);
        p.body.addView(f);
        p.rows.add(in);
        View save = panelRow(p, "Speichern", null, () -> {
            String c = in.getText().toString().trim();
            if (c.isEmpty()) return;
            net.execute(() -> {
                try {
                    String[] r = Weather.find(c);
                    ui.post(() -> {
                        if (r == null) { toast("Ort nicht gefunden"); return; }
                        prefs.edit().putString("wxCity", r[0]).putString("wxLat", r[1]).putString("wxLon", r[2]).putLong("wxAt", 0).apply();
                        wxTick.run();
                        refreshPage();
                    });
                } catch (Exception e) { android.util.Log.w("FireFree", "geocode: " + e); ui.post(() -> toast("Ort nicht gefunden")); }
            });
        });
        panelRow(p, "Abbrechen", null, () -> {});
        in.setOnEditorActionListener((v, a, e) -> { hideKeyboard(); save.requestFocus(); return true; });
        p.focus();
    }

    // ---- Überrasch mich: a random unwatched film (length and genre from the settings), opened like any card
    void surprise() {
        if (!jf.connected()) { toast("Erst Jellyfin verbinden"); return; }
        toast("Überrasch mich …");
        net.execute(() -> {
            try {
                Jf.Item it = jf.surprise(prefs.getString("surpriseGenre", ""), pref("surpriseLen", 0));
                ui.post(() -> { if (it == null) toast("Nichts Passendes gefunden"); else openInJellyfin(it); });
            } catch (Exception e) { ui.post(() -> toast("Server nicht erreichbar")); }
        });
    }

    /** Cycles through "Alle" + the server's genres; the pref holds the name. */
    View genreCard(String key, String title) {
        List<String> all = new ArrayList<>(jf.genres(false));
        all.add(0, "");
        int i = Math.max(0, all.indexOf(prefs.getString(key, "")));
        if (all.size() == 1 && jf.connected()) net.execute(() -> { if (!jf.genres(true).isEmpty()) ui.post(this::refreshPage); });
        return setRow(title, all.get(i).isEmpty() ? "Alle" : all.get(i), null, () -> {
            prefs.edit().putString(key, all.get((i + 1) % all.size())).apply();
            refreshPage();
        });
    }

    // ---- apps by recent use (needs the usage-access appop)
    Map<String, Long> usage = new HashMap<>();

    boolean usageAllowed() {
        android.app.AppOpsManager ao = (android.app.AppOpsManager) getSystemService(APP_OPS_SERVICE);
        return ao.checkOpNoThrow("android:get_usage_stats", android.os.Process.myUid(), getPackageName()) == android.app.AppOpsManager.MODE_ALLOWED;
    }

    void refreshUsage() {
        if (pref("usageFirst", 0) == 0) return;
        net.execute(() -> {
            try {
                if (!usageAllowed()) return;
                android.app.usage.UsageStatsManager um = (android.app.usage.UsageStatsManager) getSystemService(USAGE_STATS_SERVICE);
                long now = System.currentTimeMillis();
                Map<String, Long> m = new HashMap<>();
                Map<String, android.app.usage.UsageStats> st = um.queryAndAggregateUsageStats(now - 30L * 86400_000L, now);
                if (st != null) for (android.app.usage.UsageStats u : st.values()) m.put(u.getPackageName(), u.getLastTimeUsed());
                ui.post(() -> { usage = m; loadApps(); });
            } catch (Exception ignored) {}
        });
    }

    // ---- PIN lock for chosen apps: 4 digits by D-pad (up/down = digit, OK = next, left = back)
    String pinHash(String p) { return Img.sha1("ff|" + p); }

    boolean hasPin() { return prefs.getString("pin", null) != null; }

    boolean isLocked(String pkg) { return hasPin() && prefs.getStringSet("locked", Collections.emptySet()).contains(pkg); }

    void pinDialog(String title, java.util.function.Consumer<String> done) {
        int[] d = {0, 0, 0, 0};
        int[] at = {0};
        TextView[] t = new TextView[4];
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER);
        row.setPadding(0, dp(4), 0, dp(8));
        for (int i = 0; i < 4; i++) {
            t[i] = text(40, INK, true);
            t[i].setGravity(Gravity.CENTER);
            t[i].setPadding(dp(14), dp(8), dp(14), dp(8));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(64), -2);
            lp.setMarginEnd(dp(10));
            row.addView(t[i], lp);
        }
        Runnable draw = () -> {
            for (int i = 0; i < 4; i++) {
                t[i].setText(i < at[0] ? "•" : i == at[0] ? String.valueOf(d[i]) : "–");
                t[i].setBackground(new Glass(dp(8), i == at[0] ? 0x40FFFFFF : 0x14FFFFFF));
            }
        };
        draw.run();
        Panel p = openPanel(title, null);
        p.body.addView(row);
        p.keys = e -> {
            if (e.getAction() != KeyEvent.ACTION_DOWN) return true;
            switch (e.getKeyCode()) {
                case KeyEvent.KEYCODE_DPAD_UP: d[at[0]] = (d[at[0]] + 1) % 10; break;
                case KeyEvent.KEYCODE_DPAD_DOWN: d[at[0]] = (d[at[0]] + 9) % 10; break;
                case KeyEvent.KEYCODE_DPAD_LEFT: at[0] = Math.max(0, at[0] - 1); break;
                case KeyEvent.KEYCODE_DPAD_RIGHT: at[0] = Math.min(3, at[0] + 1); break;
                case KeyEvent.KEYCODE_DPAD_CENTER:
                case KeyEvent.KEYCODE_ENTER:
                    if (++at[0] == 4) { p.close(); done.accept("" + d[0] + d[1] + d[2] + d[3]); return true; }
                    break;
                default: return false;
            }
            draw.run();
            return true;
        };
    }

    /** Asks for the PIN, then runs `ok`. */
    void askPin(String title, Runnable ok) {
        pinDialog(title, p -> { if (pinHash(p).equals(prefs.getString("pin", ""))) ok.run(); else toast("Falsche PIN"); });
    }

    void newPin(Runnable then) {
        pinDialog("Neue PIN", a -> ui.post(() -> pinDialog("PIN wiederholen", b -> {
            if (!a.equals(b)) { toast("PINs sind verschieden"); return; }
            prefs.edit().putString("pin", pinHash(a)).apply();
            if (then != null) then.run();
            refreshPage();
        })));
    }

    void setLocked(String pkg, boolean on) {
        Set<String> l = new HashSet<>(prefs.getStringSet("locked", Collections.emptySet()));
        if (on) l.add(pkg); else l.remove(pkg);
        prefs.edit().putStringSet("locked", l).apply();
    }

    void pinMenu() {
        if (!hasPin()) { newPin(null); return; }
        menu("App-Sperre", null, Arrays.asList("PIN ändern", "PIN entfernen"), Arrays.asList(null, "Alle Apps frei"), which -> askPin("Aktuelle PIN", () -> {
            if (which == 0) newPin(null);
            else { prefs.edit().remove("pin").remove("locked").apply(); refreshPage(); }
        }));
    }

    // ---- start behaviour: open an app when the TV was switched on (never on a plain Home press)
    boolean bootPending;

    boolean installed(String pkg) {
        PackageManager pm = getPackageManager();
        return pm.getLeanbackLaunchIntentForPackage(pkg) != null || pm.getLaunchIntentForPackage(pkg) != null;
    }

    void openAfterWake() {
        int i = pref("bootApp", 0);
        if (i == 0) return;
        String pkg = GOTO_APPS[i];
        if ("last".equals(pkg)) pkg = prefs.getString("lastApp", null);
        else if (!installed(pkg) && pkg.equals("org.smarttube.stable")) pkg = "org.smarttube.beta";
        if (pkg == null || !installed(pkg)) return;
        String p = pkg;
        ui.postDelayed(() -> { if (resumed && !ambientOn) launch(p); }, 700); // a locked app still asks for the PIN
    }

    /** The "Extras" group of the settings page. */
    List<View> extraCards() {
        List<View> out = new ArrayList<>();
        String[] onOff = {"An", "Aus"};
        out.add(choiceCard("Jetzt läuft", "hide_now", onOff, 0));
        out.add(choiceCard("Demnächst", "hide_upcoming", onOff, 0));
        out.add(choiceCard("Musik in der Suche", "hide_searchMusic", onOff, 0));
        out.add(choiceCard("Letzte Suchen", "hide_recent", onOff, 0));
        out.add(choiceCard("Genres in der Suche", "hide_genres", onOff, 0));
        out.add(choiceCard("Zuletzt benutzte Apps zuerst", "usageFirst", new String[] {"Aus", pref("usageFirst", 0) == 1 && !usageAllowed() ? "An, kein Zugriff" : "An"}, 0));
        out.add(choiceCard("Wetter", "wxOn", new String[] {"Aus", "An"}, 0));
        out.add(setRow("Wetter-Ort", prefs.getString("wxCity", "").isEmpty() ? "Nicht gesetzt" : prefs.getString("wxCity", ""), null, this::cityDialog));
        out.add(choiceCard("Überraschungsfilm: Länge", "surpriseLen", new String[] {"Egal", "Kurz", "Normal", "Lang"}, 0));
        out.add(genreCard("surpriseGenre", "Überraschungsfilm: Genre"));
        out.add(setRow("Überrasch mich", "Zufälligen Film öffnen", null, this::surprise));
        out.add(choiceCard("Nach dem Einschalten", "bootApp", new String[] {"Nichts öffnen", "Moonfin", "SmartTube", "Letzte App"}, 0));
        out.add(setRow("App-Sperre", hasPin() ? prefs.getStringSet("locked", Collections.emptySet()).size() + " Apps gesperrt" : "PIN festlegen", null, this::pinMenu));
        return out;
    }

    // ------------------------------------------------------------------ motion preferences

    /** System "Animationen entfernen" (animator scale 0) switches all automatic motion off. */
    boolean motionAllowed() {
        return android.provider.Settings.Global.getFloat(getContentResolver(), android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f) > 0f;
    }

    boolean autoTrailer() { return prefs.getBoolean("autoTrailer", true) && motionAllowed(); }

    boolean autoRotate() { return prefs.getBoolean("autoRotate", true) && motionAllowed(); }

    /** Setting with a few named choices; OK steps to the next one. The pref stores the index. */
    View choiceCard(String title, String key, String[] labels, int def) {
        int i = Math.min(pref(key, def), labels.length - 1);
        return setRow(title, labels[i], null, () -> {
            prefs.edit().putInt(key, (i + 1) % labels.length).apply();
            onPref(key);
            refreshPage();
        });
    }

    /** A "Startseite" setting changed: apply what is already on screen. */
    void onPref(String key) {
        if (key.equals("hide_now")) {
            nowTick.run();
        } else if (key.equals("wxOn")) {
            wxTick.run();
        } else if (key.equals("hide_recent") || key.equals("hide_genres")) {
            dropPage("search"); // rebuilt with the new setting next time
        } else if (key.equals("usageFirst")) {
            if (pref(key, 0) == 1) refreshUsage(); else { usage = new HashMap<>(); loadApps(); }
        } else if (key.startsWith("hide_") && !key.equals("hide_searchMusic") && !key.equals("hide_recent") && !key.equals("hide_genres")) {
            applyJellyfin();
            if (jf.connected()) refreshJellyfin(); // a row switched on may have nothing loaded yet
        } else if (key.equals("wheelSource") || key.equals("wheelSize")) {
            applyJellyfin();
        } else if (key.equals("clock")) {
            ui.removeCallbacks(tick);
            tick.run();
        } else if (key.equals("showRate")) {
            for (TextView t : new TextView[] {rate, pageRate}) if (t != null) t.setVisibility(showRate() ? View.VISIBLE : View.GONE);
            ui.removeCallbacks(netTick);
            lastRx = -1;
            netTick.run();
        } else if (key.equals("shuffleMin")) {
            scheduleShuffle();
        }
    }

    View toggleCard(String title, String key) {
        boolean on = prefs.getBoolean(key, true), motion = !key.equals("themeMusic");
        String state = motion && !motionAllowed() ? "Aus (System)" : on ? "An" : "Aus";
        return setRow(title, state, null, () -> {
            toggleAuto(key);
            refreshPage();
        });
    }

    // ------------------------------------------------------------------ full pages (top buttons)

    FrameLayout pageLayer;
    List<ResolveInfo> allApps = new ArrayList<>();
    String currentPage;
    View pageReturnFocus;

    boolean pageOpen() { return pageLayer != null && currentPage != null; }

    /** Rebuild the open page (e.g. after a toggle) and keep the focus on the same card. */
    void refreshPage() {
        if (!pageOpen()) return;
        int at = pageLayer.getFocusables(View.FOCUS_DOWN).indexOf(getCurrentFocus());
        dropPage(currentPage);
        openPage(currentPage);
        if (at >= 0) ui.post(() -> {
            List<View> f = pageLayer.getFocusables(View.FOCUS_DOWN);
            if (!f.isEmpty()) f.get(Math.min(at, f.size() - 1)).requestFocus();
        });
    }

    // Pages are built once and kept: switching only shows another one (instant), with a slide in the direction you move.
    final Map<String, View> pageBodies = new HashMap<>();
    final Map<String, View> pageFirst = new HashMap<>();
    View pageNav;

    static int pageOrder(String kind) { return kind == null ? 0 : kind.equals("search") ? 1 : kind.equals("apps") ? 2 : 3; }

    void dropPage(String kind) {
        View v = pageBodies.remove(kind);
        if (v != null) pageLayer.removeView(v);
        pageFirst.remove(kind);
    }

    /** Search, all apps or settings as a full page over the home screen. Back or Home closes it. */
    void openPage(String kind) { openPage(kind, -1); }

    /** navFocus >= 0: keep the focus in the page's menu on that item (switched by moving through the menu). */
    void openPage(String kind, int navFocus) {
        boolean wasOpen = pageOpen();
        if (!wasOpen) pageReturnFocus = getCurrentFocus();
        String from = wasOpen ? currentPage : null;
        currentPage = kind;
        stopTrailer();
        stopTheme();
        stopRotation();
        ui.removeCallbacks(trailerStart);
        pageLayer.setBackgroundColor(BG); // pure black like the Fire TV menus
        View body = pageBodies.get(kind);
        if (body == null) {
            body = buildPage(kind);
            pageBodies.put(kind, body);
            FrameLayout.LayoutParams blp = new FrameLayout.LayoutParams(-1, -1);
            blp.topMargin = dp(74); // below the fixed menu: content is cut at the bar's lower edge, never slides under its icons
            pageLayer.addView(body, 0, blp);
        }
        // the menu stays where it is (same views, so no flicker); only the highlighted item changes
        if (pageNav == null) {
            pageNav = navBar(kind);
            pageLayer.addView(pageNav, new FrameLayout.LayoutParams(-1, -2, Gravity.TOP));
        } else {
            pageNav.bringToFront();
        }
        tintNav(pagePill, false);
        int dir = pageOrder(kind) >= pageOrder(from) ? 1 : -1;
        for (Map.Entry<String, View> e : pageBodies.entrySet()) {
            View v = e.getValue();
            boolean me = e.getKey().equals(kind);
            ((ViewGroup) v).setDescendantFocusability(me ? ViewGroup.FOCUS_AFTER_DESCENDANTS : ViewGroup.FOCUS_BLOCK_DESCENDANTS);
            if (me || v.getVisibility() != View.VISIBLE) continue;
            if (wasOpen && e.getKey().equals(from)) // the old page slides out the other way and fades
                v.animate().alpha(0f).translationX(-dir * dp(32)).setDuration(140).setInterpolator(EASE)
                        .withEndAction(() -> v.setVisibility(View.GONE)).start();
            else v.setVisibility(View.GONE);
        }
        if (!kind.equals(from)) {
            body.animate().cancel();
            body.setVisibility(View.VISIBLE);
            body.setAlpha(.5f); // visible from the first frame: no wait for the content
            body.setTranslationX(dir * dp(32));
            body.animate().alpha(1f).translationX(0).setDuration(200).setInterpolator(EASE).setStartDelay(0).start();
        }
        scroller.setDescendantFocusability(ViewGroup.FOCUS_BLOCK_DESCENDANTS); // focus can't escape to the page behind
        if (!wasOpen) {
            pageLayer.animate().cancel();
            pageLayer.setAlpha(0f);
            pageLayer.setVisibility(View.VISIBLE);
            pageLayer.animate().alpha(1f).setDuration(200).setInterpolator(EASE).start();
        }
        View first = pageFirst.get(kind);
        if (navFocus >= 0 && pagePill != null) pagePill.getChildAt(navFocus).requestFocus(); // at once: the highlight never vanishes
        else if (first != null) ui.post(first::requestFocus);
        if (resumed) { ui.removeCallbacks(tick); tick.run(); } // the page's own clock shows the time at once
        wxAnim(); // the weather loop moves to the page's bar
    }

    /** The scrolling content of one page (below the fixed menu). */
    View buildPage(String kind) {
        ScrollView sv = new ScrollView(this) { // not drawn: only keeps the focused row 24 dp clear of the bar's cut and the screen edge
            @Override public int getVerticalFadingEdgeLength() { return dp(24); }
        };
        sv.setFocusable(false); // otherwise the page itself takes the focus and no card shows it
        sv.setVerticalScrollBarEnabled(false);
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setClipChildren(false);
        body.setClipToPadding(false); // the zoomed focus frame of the first card may reach into the margin
        body.setPadding(dp(56), dp(12), dp(56), dp(60));
        sv.addView(body);
        TextView h = text(30, INK, true);
        h.setPadding(0, 0, 0, dp(20));
        body.addView(h);
        View first;
        switch (kind) {
            case "search":
                h.setText("Suchen");
                first = searchPage(body);
                break;
            case "apps": {
                h.setText("Alle Apps");
                List<View> cards = new ArrayList<>();
                for (ResolveInfo ri : allApps) cards.add(appCard(ri));
                grid(body, cards, 6);
                first = cards.isEmpty() ? null : cards.get(0);
                break;
            }
            default: {
                h.setText("Einstellungen");
                List<View> tv = fireTvCards();
                body.addView(groupLabel("Fire TV"));
                grid(body, tv, 5);
                body.addView(groupLabel("Startseite"));
                for (View v : homeCards()) body.addView(v);
                body.addView(groupLabel("Extras"));
                for (View v : extraCards()) body.addView(v);
                body.addView(groupLabel("Fire Free"));
                for (View v : fireFreeCards()) body.addView(v);
                first = tv.get(0);
            }
        }
        if (first != null) pageFirst.put(kind, first);
        return sv;
    }

    void closePage() {
        if (!pageOpen()) return;
        scroller.setDescendantFocusability(ViewGroup.FOCUS_AFTER_DESCENDANTS);
        for (View v : pageBodies.values()) ((ViewGroup) v).setDescendantFocusability(ViewGroup.FOCUS_BLOCK_DESCENDANTS);
        if (pageNav != null) { pageLayer.removeView(pageNav); pageNav = null; }
        pageLayer.animate().cancel();
        pageLayer.animate().alpha(0f).setDuration(180).setInterpolator(EASE).withEndAction(() -> {
            if (pageLayer.getAlpha() == 0f) pageLayer.setVisibility(View.GONE);
        }).start();
        currentPage = null;
        wxAnim();
        hideKeyboard();
        if (pageReturnFocus != null && pageReturnFocus.getParent() == homePill) homePill.getChildAt(0).requestFocus(); // a menu item would open its page again
        else if (pageReturnFocus != null && pageReturnFocus.isAttachedToWindow()) pageReturnFocus.requestFocus();
        else focusHome();
    }
    /** Cards in rows of `perRow`; each card keeps its own size and 16 dp gap (set by decorate). */
    void grid(LinearLayout col, List<View> cards, int perRow) {
        LinearLayout row = null;
        for (int i = 0; i < cards.size(); i++) {
            if (i % perRow == 0) {
                row = new LinearLayout(this);
                row.setClipChildren(false);
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
                lp.bottomMargin = dp(22);
                col.addView(row, lp);
            }
            row.addView(cards.get(i));
        }
    }

    /** Search field + poster grid of results from Jellyfin. */
    boolean keyboardShown() {
        View d = getWindow().getDecorView();
        if (android.os.Build.VERSION.SDK_INT >= 30 && d.getRootWindowInsets() != null)
            return d.getRootWindowInsets().isVisible(android.view.WindowInsets.Type.ime());
        return false;
    }

    void hideKeyboard() {
        ((android.view.inputmethod.InputMethodManager) getSystemService(INPUT_METHOD_SERVICE))
                .hideSoftInputFromWindow(getWindow().getDecorView().getWindowToken(), 0);
    }

    Runnable recentRebuild; // the search page stays built: its chips are refreshed in place

    List<String> recentSearches() {
        String r = prefs.getString("recent", "");
        return r.isEmpty() ? new ArrayList<>() : new ArrayList<>(Arrays.asList(r.split("\n")));
    }

    /** A horizontal strip of focusable things (chips, genre tiles) that scrolls like a card row. */
    HorizontalScrollView strip(LinearLayout col, String label) {
        LinearLayout wrap = new LinearLayout(this);
        wrap.setOrientation(LinearLayout.VERTICAL);
        wrap.setClipChildren(false);
        TextView l = text(14, INK2, true);
        l.setText(label);
        l.setPadding(dp(2), dp(12), 0, 0);
        wrap.addView(l);
        col.addView(wrap);
        HorizontalScrollView hs = new FocusRow(this);
        hs.setHorizontalScrollBarEnabled(false);
        hs.setClipChildren(false);
        hs.setClipToPadding(false);
        hs.setPadding(dp(8), dp(8), dp(8), dp(8));
        LinearLayout items = new LinearLayout(this);
        items.setClipChildren(false);
        hs.addView(items);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.leftMargin = -dp(8);
        wrap.addView(hs, lp);
        return hs;
    }

    View chip(String label, Runnable click) {
        TextView c = text(14, INK, false);
        c.setText(label);
        c.setSingleLine(true);
        c.setPadding(dp(14), 0, dp(14), 0);
        c.setGravity(Gravity.CENTER_VERTICAL);
        decorate(c, -2, dp(36), null);
        c.setOnClickListener(v -> click.run());
        return c;
    }

    View searchPage(LinearLayout col) {
        EditText in = input("Film, Serie, Folge oder Musik");
        in.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        View box = field(in, R.drawable.ic_search, dp(560));
        ((LinearLayout.LayoutParams) box.getLayoutParams()).bottomMargin = dp(12);
        col.addView(box);
        LinearLayout recent = (LinearLayout) strip(col, "Zuletzt gesucht").getChildAt(0), genres = (LinearLayout) strip(col, "Genres").getChildAt(0);
        ((View) recent.getParent().getParent()).setVisibility(View.GONE);
        ((View) genres.getParent().getParent()).setVisibility(View.GONE);
        TextView status = text(15, INK2, false);
        status.setPadding(0, dp(8), 0, dp(16));
        col.addView(status);
        LinearLayout results = new LinearLayout(this);
        results.setOrientation(LinearLayout.VERTICAL);
        results.setClipChildren(false);
        col.addView(results);
        if (!jf.connected()) { status.setText("Erst Jellyfin verbinden (Einstellungen → Jellyfin verbinden)."); return in; }
        java.util.function.BiConsumer<String, java.util.concurrent.Callable<String>> go = (label, fetch) -> {
            status.setText("Suche „" + label + "“ …");
            net.execute(() -> {
                try {
                    String json = fetch.call();
                    ui.post(() -> {
                        if (!pageOpen()) return;
                        results.removeAllViews();
                        List<View> cards = new ArrayList<>();
                        for (Jf.Item it : Jf.parse(json)) cards.add(mediaCard(it, true));
                        grid(results, cards, 8);
                        status.setText(cards.isEmpty() ? "Nichts gefunden für „" + label + "“." : cards.size() + " Treffer für „" + label + "“");
                        if (!cards.isEmpty()) cards.get(0).requestFocus();
                    });
                } catch (Exception ex) {
                    ui.post(() -> status.setText("Suche fehlgeschlagen. Ist der Server erreichbar?"));
                }
            });
        };
        recentRebuild = () -> {
            recent.removeAllViews();
            List<String> r = pref("hide_recent", 0) == 0 ? recentSearches() : new ArrayList<>();
            for (String t : r) recent.addView(chip(t, () -> { in.setText(t); go.accept(t, () -> jf.search(t, pref("hide_searchMusic", 0) == 0)); }));
            ((View) recent.getParent().getParent()).setVisibility(r.isEmpty() ? View.GONE : View.VISIBLE);
        };
        recentRebuild.run();
        Runnable genreRebuild = () -> {
            genres.removeAllViews();
            List<String> gl = pref("hide_genres", 0) == 0 ? jf.genres(false) : new ArrayList<>();
            for (String t : gl) {
                View c = chip(t, () -> go.accept(t, () -> jf.byGenre(t)));
                genres.addView(c);
            }
            ((View) genres.getParent().getParent()).setVisibility(gl.isEmpty() ? View.GONE : View.VISIBLE);
        };
        genreRebuild.run();
        net.execute(() -> { // genres change rarely: refresh quietly, redraw only if the list changed
            String before = jf.prefs.getString("genres", "");
            jf.genres(true);
            if (!before.equals(jf.prefs.getString("genres", ""))) ui.post(genreRebuild);
        });
        in.setOnEditorActionListener((v, a, e) -> {
            hideKeyboard(); // "Weiter"/search on the keyboard: keyboard away, results get the focus
            String term = in.getText().toString().trim();
            if (term.isEmpty()) return true;
            List<String> r = recentSearches();
            r.remove(term);
            r.add(0, term);
            prefs.edit().putString("recent", TextUtils.join("\n", r.subList(0, Math.min(8, r.size())))).apply();
            recentRebuild.run();
            go.accept(term, () -> jf.search(term, pref("hide_searchMusic", 0) == 0));
            return true;
        });
        return in;
    }

    View textCard(String t, String sub, int w, Runnable click, String heroChip, String heroText) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.BOTTOM);
        box.setPadding(dp(14), dp(10), dp(14), dp(12));
        TextView a = text(15, INK, true);
        a.setText(t);
        a.setSingleLine(true);
        a.setEllipsize(TextUtils.TruncateAt.END);
        TextView b = text(13, INK2, false);
        b.setText(sub);
        b.setSingleLine(true);
        b.setEllipsize(TextUtils.TruncateAt.END);
        box.addView(a);
        box.addView(b);
        decorate(box, w, dp(72), () -> hero(heroChip, "", t, heroText, null));
        box.setOnClickListener(v -> click.run());
        return box;
    }

    // ------------------------------------------------------------------ shared view helpers

    /** Card chrome: rounded, focus ring as foreground (banners can't cover it), eased zoom + lift on focus. */
    void decorate(View v, int w, int h, Runnable onFocus) {
        Glass pane = new Glass(dp(6), 0x14FFFFFF);
        v.setBackground(pane);
        GradientDrawable ring = round(0, 6);
        v.setForeground(ring);
        // no setClipToOutline: per-card clip masks were the GPU's biggest cost; images round themselves (RoundImage)
        v.setFocusable(true);
        v.setOnFocusChangeListener((x, has) -> {
            ring.setStroke(has ? dp(2) : 0, 0xFFFFFFFF);
            if (x.getBackground() instanceof Glass) ((Glass) x.getBackground()).setLit(has);
            x.animate().scaleX(has ? 1.1f : 1f).scaleY(has ? 1.1f : 1f)
                    .setDuration(200).setInterpolator(EASE).withLayer().start(); // one cached texture per frame, not a full card redraw
        });
        heroOf.put(v, onFocus); // run by heroRun for whatever is focused when the debounce fires
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(w, h);
        lp.setMarginEnd(dp(16));
        v.setLayoutParams(lp);
    }

    GradientDrawable round(int color, int radiusDp) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(color);
        g.setCornerRadius(dp(radiusDp));
        return g;
    }

    TextView text(int sp, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setTextSize(sp);
        t.setTextColor(color);
        if (bold) t.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        return t;
    }

    void toast(String s) { Toast.makeText(this, s, Toast.LENGTH_SHORT).show(); }

    int dp(int v) { return Math.round(v * getResources().getDisplayMetrics().density); }

    // ------------------------------------------------------------------ status bar

    final Runnable tick = new Runnable() {
        public void run() {
            CharSequence now = DateFormat.format(pref("clock", 0) == 1 ? "h:mm a" : "HH:mm", System.currentTimeMillis());
            for (TextView t : new TextView[] {clock, pageClock}) if (t != null) { clockWidth(t); if (!now.toString().contentEquals(t.getText())) t.setText(now); }
            long left = HomeService.sleepAt - System.currentTimeMillis();
            String sl = "Schlaf " + (left + 59_999) / 60_000 + " min";
            for (TextView t : new TextView[] {sleepChip, pageSleepChip}) if (t != null) {
                t.setVisibility(left > 0 ? View.VISIBLE : View.GONE);
                if (left > 0 && !sl.contentEquals(t.getText())) t.setText(sl); // a hidden chip is never re-measured
            }
            if (ambientOn) ambientClock(now);
            ui.postDelayed(this, 15_000);
        }
    };

    long lastRx = -1, lastRxAt;

    /** Live download rate of the whole Fire TV (all apps), once a second while the home screen is visible. */
    final Runnable netTick = new Runnable() {
        public void run() {
            if (!showRate()) return;
            long rx = android.net.TrafficStats.getTotalRxBytes(), at = android.os.SystemClock.elapsedRealtime();
            if (lastRx >= 0 && rx >= lastRx && at > lastRxAt) {
                double mbit = (rx - lastRx) * 8.0 / ((at - lastRxAt) / 1000.0) / 1e6;
                String s = "↓ " + (mbit < 10 ? String.format(Locale.GERMANY, "%.1f", mbit) : String.valueOf(Math.round(mbit))) + " Mbit/s";
                for (TextView t : new TextView[] {rate, pageRate}) if (t != null && !s.contentEquals(t.getText())) t.setText(s);
            }
            lastRx = rx;
            lastRxAt = at;
            if (resumed && !ambientOn) ui.postDelayed(this, 1000); // restarted by hideAmbient
        }
    };

    /**
     * Row like on Fire TV: the focused card stays at the left margin and the row glides underneath,
     * so a zoomed card is never cut off at the screen edge.
     */
    static final class FocusRow extends HorizontalScrollView {
        final android.graphics.Rect r = new android.graphics.Rect();
        FocusRow(Context c) { super(c); }

        @Override
        protected int computeScrollDeltaToGetChildRectOnScreen(android.graphics.Rect rect) { return 0; } // we scroll ourselves

        @Override
        public void requestChildFocus(View child, View focused) {
            super.requestChildFocus(child, focused);
            focused.getDrawingRect(r);
            offsetDescendantRectToMyCoords(focused, r);
            smoothScrollTo(r.left - getPaddingLeft(), 0); // r is in content coordinates
        }
    }
}
