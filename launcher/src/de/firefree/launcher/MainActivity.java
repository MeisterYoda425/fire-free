package de.firefree.launcher;

import android.animation.LayoutTransition;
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
 * Fire Free home screen, laid out like the start page of the player app: one bar on top (Header), the hero over a full-screen
 * picture, the apps right below it, then the rows. Pages (search, apps, settings) open under the same bar.
 */
public class MainActivity extends Activity {
    static final int BG = Look.BG, INK = Look.INK, INK2 = Look.INK2;
    static final String[] DEFAULT_FAVS = {"org.smarttube.stable", "org.smarttube.beta"}; // behind the media app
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
    static final String[] JF_ROWS = {"resume", "next", "latest", "suggest", "wheel", "fav", "musicRecent", "musicTop", "music", "upcoming", "sets"};
    static final String[] POSTER_ROWS = {"latest", "upcoming", "suggest", "sets", "fav", "musicRecent", "musicTop", "music"};
    // choices of the "Startseite" settings; the pref stores the index, the defaults are the old fixed values
    static final int[] WHEEL_N = {4, 8, 12}, ROTATE_S = {5, 8, 12, 20}, TRAILER_S = {3, 5, 6, 8}, SHUFFLE_MIN = {15, 30, 60, 0};
    static final int[] AMBIENT_MIN = {0, 2, 5, 10, 30}, SLEEP_MIN = {0, 15, 30, 45, 60, 90};
    static final String[] GOTO_APPS = {null, "media", "org.smarttube.stable", "last"}; // "Nach dem Einschalten": index = pref "bootApp"
    static final float[] TRAILER_VOL = {0f, .3f, .6f}, THEME_VOL = {.2f, .35f, .6f};
    static final DecelerateInterpolator EASE = new DecelerateInterpolator(1.6f);
    static final float APPS_SMALL = .8f; // apps row while a trailer plays
    static final float LOGO_BIG = .78f; // title logo while the trailer is unfolded: present, never dominant

    final Handler ui = new Handler();
    final ExecutorService net = Executors.newSingleThreadExecutor();
    final Map<String, String> rowJson = new HashMap<>();
    final Map<String, Section> sections = new LinkedHashMap<>();
    Jf jf;
    SharedPreferences prefs;
    PinLock pin;
    long lastRefresh;
    String appsSignature = "";

    ImageView[] bg = new ImageView[2];
    int bgFront;
    String bgKey;
    int appW, tileH, heroH, videoW, videoH;
    // featured order: reshuffled at start and after 30 min away from the home screen (a launcher rarely restarts)
    long shuffleSeed = System.nanoTime(), lastShuffle = System.currentTimeMillis(), lastSuggest, lastSets;
    Header header;
    LinearLayout heroText, dots, heroBtns;
    ImageView heroLogo, heroPlus;
    View heroPlay, heroInfo, heroTrailer;
    TextView title, meta, overview, heroPlayText;
    int heroSel; // the hero button that has the selection while heroSpace is focused
    View heroSpace; // the hero's one focus target: its buttons are drawn as selected, the titles beyond them follow with left/right
    ScrollView scroller;
    LinearLayout page;

    List<Jf.Item> featured = new ArrayList<>();
    int featuredIndex;
    boolean rotating;

    // ------------------------------------------------------------------ time of day, update hint

    View todDim;

    int todPhase() { return pref("tod", 0) == 1 ? TimeOfDay.phase(java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY)) : TimeOfDay.DAY; }
    boolean night() { return todPhase() == TimeOfDay.NIGHT; }

    /** Dims at night and orders the movable rows by the hour. Called when the home screen is entered, never while a movable row holds the focus. */
    void applyTimeOfDay(boolean animate) {
        int ph = todPhase();
        float a = ph == TimeOfDay.NIGHT ? .24f : 0f;
        if (animate && motionAllowed()) todDim.animate().alpha(a).setDuration(900).setInterpolator(EASE).start(); else todDim.setAlpha(a);
        if (ph == TimeOfDay.NIGHT && player != null) try { player.setVolume(0f, 0f); } catch (Exception ignored) {}
        Section fs = sectionOf(getCurrentFocus());
        if (fs != null && TimeOfDay.BASE.contains(keyOf(fs))) return; // not under the user's focus: next time
        List<String> want = TimeOfDay.order(ph);
        int from = page.indexOfChild(sections.get("now").view) + 1;
        boolean same = true;
        for (int i = 0; i < want.size() && same; i++) same = page.getChildAt(from + i) == sections.get(want.get(i)).view;
        if (same) return;
        for (String k : want) page.removeView(sections.get(k).view);
        for (int i = 0; i < want.size(); i++) page.addView(sections.get(want.get(i)).view, from + i);
    }

    String keyOf(Section s) {
        for (Map.Entry<String, Section> e : sections.entrySet()) if (e.getValue() == s) return e.getKey();
        return "";
    }

    String ownVersion() {
        try { return getPackageManager().getPackageInfo(getPackageName(), 0).versionName; } catch (Exception e) { return ""; }
    }

    long ownCode() {
        try { return getPackageManager().getPackageInfo(getPackageName(), 0).versionCode; } catch (Exception e) { return 0; }
    }

    /** Once a day (off switch: Einstellungen > Konto und Update): looks at the public release and, if set, your own server. Downloads nothing. */
    void checkUpdate() {
        String srv = jf.server();
        net.execute(() -> Svc.find(prefs, srv)); // resumed again and again: a remembered address costs nothing
        if (pref("updCheck", 0) != 0 || System.currentTimeMillis() - prefs.getLong("updAt", 0) < 24 * 3600_000L) return;
        prefs.edit().putLong("updAt", System.currentTimeMillis()).apply();
        Context app = getApplicationContext();
        net.execute(() -> Updater.find(app, prefs));
    }

    // ---- "Home-Taste wieder verbinden": Fire OS switches the HomeService off after an update; with WRITE_SECURE_SETTINGS
    // (adb shell pm grant de.firefree.launcher android.permission.WRITE_SECURE_SETTINGS) ensureEnabled fixes it silently and no card shows.
    boolean homeFixShown;

    /** Background thread, after ensureEnabled: asks the card to show when the service is still off and we cannot switch it on ourselves. */
    void checkHomeFix() {
        if (checkSelfPermission("android.permission.WRITE_SECURE_SETTINGS") == PackageManager.PERMISSION_GRANTED) return;
        boolean on;
        try {
            on = HomeFix.serviceOn(android.provider.Settings.Secure.getString(getContentResolver(), android.provider.Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES),
                    android.provider.Settings.Secure.getInt(getContentResolver(), android.provider.Settings.Secure.ACCESSIBILITY_ENABLED, 0), getPackageName(), HomeService.class.getName());
        } catch (RuntimeException e) { return; }
        ui.post(() -> {
            boolean changed = HomeFix.versionChanged(prefs.getLong("seenCode", 0), ownCode());
            if (on) { prefs.edit().putLong("seenCode", ownCode()).apply(); return; }
            if (HomeFix.show(false, changed, prefs.getLong("fixLater", 0), System.currentTimeMillis())) showHomeFix();
        });
    }

    void showHomeFix() {
        if (homeFixShown || !resumed || panel != null || detail != null || review != null || ambientOn) return; // retried on the next resume
        homeFixShown = true;
        prefs.edit().putLong("seenCode", ownCode()).apply();
        Panel p = openPanel("Home-Taste wieder verbinden",
                "Nach einem Update schaltet Fire OS die Home-Taste für Fire Free aus.\n\nBedienungshilfen → Fire Free → Ein");
        panelRow(p, "Einstellungen öffnen", null, () -> {
            try { startActivity(new Intent(android.provider.Settings.ACTION_ACCESSIBILITY_SETTINGS)); }
            catch (Exception e) {
                try { startActivity(new Intent(android.provider.Settings.ACTION_SETTINGS)); }
                catch (Exception e2) { toast("Einstellungen lassen sich nicht öffnen."); }
            }
        });
        panelRow(p, "Später", null, () -> prefs.edit().putLong("fixLater", System.currentTimeMillis()).apply());
        p.focus();
    }

    // ---- "Update" row (Einstellungen > Konto und Update); state lives here because refreshPage rebuilds the rows
    String updValue, updDesc;
    boolean updBusy;
    TextView updView;

    void updState(String v, String d, boolean busy) {
        ui.post(() -> {
            boolean rebuild = busy != updBusy || !java.util.Objects.equals(d, updDesc);
            updValue = v;
            updDesc = d;
            updBusy = busy;
            if (rebuild && "settings".equals(currentPage)) refreshPage();
            else if (updView != null) updView.setText(v);
        });
    }

    boolean updAvailable() { return prefs.getLong("updCode", 0) > ownCode() && !prefs.getString("updNext", "").isEmpty(); }

    View updateRow() {
        String v = updValue != null ? updValue : updAvailable() ? "Update auf " + prefs.getString("updNext", "") + " verfügbar" : "Version " + ownVersion();
        View r = setRow("Update", v, updDesc, () -> {
            if (updBusy) return;
            updValue = null;
            updDesc = null;
            if (!updAvailable()) { Updater.check(this, prefs, this::updState); return; }
            Runnable go = () -> { updBusy = true; Updater.install(this, prefs, this::updState); };
            if (hasPin()) askPin("PIN", go); else go.run(); // like the other locked settings: the PIN, when one is set
        });
        updView = (TextView) ((ViewGroup) r).getChildAt(1);
        return r;
    }

    /** Right after a start: tell that an update went in, drop leftovers of an earlier download or unanswered install. */
    void updateStartup() {
        Updater.hook = this::updState; // cleared in onDestroy
        long from = prefs.getLong("updFrom", 0);
        if (from > 0) {
            prefs.edit().remove("updFrom").apply();
            if (ownCode() > from) toast("Fire Free ist jetzt auf Version " + ownVersion());
        }
        new Thread(() -> Updater.cleanup(getApplicationContext())).start();
    }

    // ------------------------------------------------------------------ lifecycle

    @Override
    protected void attachBaseContext(Context base) { super.attachBaseContext(Look.scaled(base)); }

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        // new process (e.g. after an update): Fire OS may keep a dead binding that looks alive, so re-bind once, off the UI thread
        new Thread(() -> HomeService.ensureEnabled(getApplicationContext(), true)).start();
        int W = getResources().getDisplayMetrics().widthPixels;
        appW = (W - 2 * Look.u(Look.EDGE) + Look.u(Look.GAP)) / 6 - Look.u(Look.GAP); // six whole tiles between the margins
        tileH = appW * 9 / 16;
        jf = new Jf(this);
        prefs = getSharedPreferences("ui", MODE_PRIVATE);
        pin = new PinLock(new PinLock.Store() {
            public String get(String k) { return prefs.getString(k.equals("pin") ? "pin" : "pl_" + k, null); }
            public void put(String k, String v) { prefs.edit().putString(k.equals("pin") ? "pin" : "pl_" + k, v).apply(); }
            public void remove(String k) { prefs.edit().remove(k.equals("pin") ? "pin" : "pl_" + k).apply(); }
        }, new PinLock.Clock() {
            public long elapsed() { return SystemClock.elapsedRealtime(); }
            public long boot() { return android.provider.Settings.Global.getInt(getContentResolver(), "boot_count", 0); }
        }, Img::sha1);
        buildUi();
        updateStartup();
        ui.postDelayed(MainActivity::deepGc, 8000); // decoding the app icons opened every app's resources (~25 MB of native heap)
        bootPending = SystemClock.elapsedRealtime() < 180_000; // the TV was just switched on: "Nach dem Einschalten" may open an app
        if (jf.connected()) for (String k : JF_ROWS) rowJson.put(k, jf.cachedRow(k));
        applyJellyfin();
        checkReview();
        // screen off (sleep, TV off): waking up starts at the top of the home screen, like the Fire TV home
        registerReceiver(screenOff = new android.content.BroadcastReceiver() {
            @Override public void onReceive(Context c, Intent i) { screenWasOff = true; hideAmbient(); }
        }, new android.content.IntentFilter(Intent.ACTION_SCREEN_OFF));
        android.content.IntentFilter pf = new android.content.IntentFilter(Intent.ACTION_PACKAGE_ADDED);
        pf.addAction(Intent.ACTION_PACKAGE_REMOVED);
        pf.addAction(Intent.ACTION_PACKAGE_CHANGED); // switched off or on in the system settings
        pf.addDataScheme("package");
        registerReceiver(packages = new android.content.BroadcastReceiver() { // app installed/removed while home is open (hidden: the next onResume does it)
            @Override public void onReceive(Context c, Intent i) {
                if (i.getData() != null) { ART.remove(i.getData().getSchemeSpecificPart()); LABELS.remove(i.getData().getSchemeSpecificPart()); } // an update may bring a new icon
                if (resumed) loadApps(); else appsStale = true;
            }
        }, pf);
    }

    boolean screenWasOff;
    boolean appsStale = true; // apps came or went while hidden; otherwise coming home asks the system for nothing
    android.content.BroadcastReceiver packages, screenOff;

    // reshuffle the wheel and refetch all rows incl. suggestions/music (ignores the 6 h guard)
    void fullRefresh(String why) {
        android.util.Log.i("FireFree", "refresh " + why);
        long now = System.currentTimeMillis();
        lastShuffle = now;
        shuffleSeed = System.nanoTime();
        heroCurrent = null;
        featuredIndex = 0;
        lastSuggest = 0;
        lastSets = 0;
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
        HomeNet.check(jf, houseBar);
        VoiceKey.shown = true;
        if (cover != null) {
            boolean calm = !sleepAmbient && !screenWasOff && motionAllowed();
            if (calm) overridePendingTransition(R.anim.home_in, R.anim.home_out);
            uncover(calm);
        }
        if (detail != null) detail.resume();
        wxAnim();
        new Thread(() -> { HomeService.ensureEnabled(getApplicationContext()); checkHomeFix(); }).start(); // also here; may pause briefly, never on the UI thread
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
        if (appsStale) loadApps();
        applyTimeOfDay(false);
        checkUpdate();
        if (jf.connected() && (serverDown || System.currentTimeMillis() - lastRefresh > 60_000)) refreshJellyfin();
        if (screenWasOff) { // woken up: start position (first tile, top, no page open)
            screenWasOff = false;
            closePage();
            Section apps = sections.get("apps");
            if (apps != null) apps.lastIndex = 0;
            focusHome();
        }
        if (getCurrentFocus() == null) focusHome();
        ui.post(() -> onFocus(getCurrentFocus())); // initial focus is set before our listener sees it
        String said = VoiceKey.said;
        VoiceKey.said = null;
        if (said != null) ui.post(() -> { if (resumed) spokenSearch(said); });
    }

    /** Words from the voice key: the search with its results, whatever was open. */
    void spokenSearch(String t) {
        HomeSheet.say(this, jf, t, () -> searchSpoken(t), this::toast); // "Licht aus"
    }

    void searchSpoken(String t) {
        hideKeyboard();
        closePanel(panel, false);
        closeDetail(false);
        closeReview(false);
        hideAmbient();
        openPage("search");
        if (!jf.connected()) return; // the page says so
        EditText in = (EditText) pageFirst.get("search");
        in.setText(t);
        in.onEditorAction(EditorInfo.IME_ACTION_SEARCH); // as if typed and finished
    }

    // ---- memory: while the launcher is hidden (a film plays in Moonfin) it holds no pictures; the disk cache brings them back
    boolean started, memFreed;
    String bgRestore;
    final Runnable freeRun = this::freeMemory;

    @Override
    protected void onStart() {
        super.onStart();
        started = true;
        settleMotion(); // nothing from before we left plays now
        ui.removeCallbacks(freeRun);
        ui.removeCallbacks(gpuPurge);
        ui.postDelayed(gpuPurge, 10_000);
        if (memFreed) restoreMemory();
    }

    @Override
    protected void onStop() {
        super.onStop();
        hideKeyboard();
        started = false;
        if (cover != null) cover.blank();
        settleMotion(); // an animation cannot run while stopped: it would show up late when we come back
        stoppedAt = SystemClock.elapsedRealtime();
        ui.removeCallbacks(freeRun);
        ui.postDelayed(freeRun, Trim.HIDE_DELAY_MS);
    }

    /** Press dip, pending OK action, panel/page/detail fades: all brought to their end state, nothing left to play later. */
    void settleMotion() {
        Press.reset();
        if (pageLayer == null) return;
        if (leaving != null) { leaving.sheet.animate().cancel(); leaving.dim.animate().cancel(); leaving.remove.run(); }
        if (panel != null) { panel.sheet.animate().cancel(); panel.sheet.setAlpha(1f); panel.dim.animate().cancel(); panel.dim.setAlpha(1f); }
        pageLayer.animate().cancel();
        boolean open = pageOpen();
        pageLayer.setAlpha(open ? 1f : 0f);
        pageLayer.setVisibility(open ? View.VISIBLE : View.GONE);
        for (Map.Entry<String, View> e : pageBodies.entrySet()) {
            View v = e.getValue();
            v.animate().cancel();
            boolean me = open && e.getKey().equals(currentPage);
            v.setAlpha(1f);
            if (!me) v.setVisibility(View.GONE);
        }
        if (detail != null) { detail.animate().cancel(); detail.setAlpha(1f); }
        if (review != null) { review.animate().cancel(); review.setAlpha(1f); }
    }

    @Override
    public void onTrimMemory(int level) {
        super.onTrimMemory(level);
        int d = Trim.decide(level, started);
        if (d == Trim.FULL) { ui.removeCallbacks(freeRun); freeMemory(); }
        else if (d == Trim.SOFT) Img.MEM.trimToSize(Img.MEM.maxSize() / 4);
    }

    @Override
    protected void onDestroy() {
        ui.removeCallbacksAndMessages(null);
        unregisterReceiver(packages);
        unregisterReceiver(screenOff);
        if (Updater.hook != null) Updater.hook = null; // static: must not keep this activity alive
        super.onDestroy();
    }

    void collect(View v, List<RoundImage> out) {
        if (v instanceof RoundImage) out.add((RoundImage) v);
        else if (v instanceof ViewGroup) { ViewGroup g = (ViewGroup) v; for (int i = 0; i < g.getChildCount(); i++) collect(g.getChildAt(i), out); }
    }

    /** Twice: the first run only finds what finalizers (other apps' icon resources, shaders) still have to let go. */
    static void deepGc() {
        new Thread(() -> {
            android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_BACKGROUND);
            System.gc();
            System.runFinalization();
            SystemClock.sleep(1500);
            System.gc();
        }).start();
    }

    void freeMemory() {
        if (started || resumed) return;
        int n = 0;
        List<RoundImage> all = new ArrayList<>();
        collect(getWindow().getDecorView(), all);
        for (RoundImage r : all) if (r.release()) n++; // app tiles stay (no url to reload them from, 4 MB in all): home looks complete at once
        for (String k : new ArrayList<>(pageBodies.keySet())) if (!k.equals(currentPage) || !pageOpen()) dropPage(k); // rebuilt when opened
        if (bgKey != null && bgKey.endsWith("|s")) { // the baked backdrop (1280x720) comes back from the disk cache
            bgRestore = bgKey.substring(0, bgKey.length() - 2);
            bg[1 - bgFront].setImageDrawable(null);
            Drawable d = bg[bgFront].getDrawable();
            Bitmap full = d instanceof android.graphics.drawable.BitmapDrawable ? ((android.graphics.drawable.BitmapDrawable) d).getBitmap() : null;
            bg[bgFront].setImageDrawable(full == null ? null : bd(Bitmap.createScaledBitmap(full, 320, 180, true))); // a small stand-in until the real one is back: never a black backdrop
            bgKey = null;
            bgAccentKey = null;
            n += 2;
        }
        Img.hidden = true;
        cardInfo.evictAll();
        Img.MEM.evictAll();
        memFreed = true;
        android.util.Log.i("FireFree", "speicher frei: " + n + " Bitmaps");
        deepGc();
        trailerBox.removeView(trailerView); // gives its video buffers back (the player is gone since onPause)
    }

    /**
     * The renderer hoards textures (measured 95 MB after scrolling the rows once; 45 MB of GL at rest) and only drops what was
     * unused for 30 s when a renderer ends. (As an accessibility service this process never gets the system's UI_HIDDEN trim.)
     * So: every 10 s a 16x16 frame into nowhere, never while keys are pressed, until 50 s after the screen was left.
     */
    final Runnable gpuPurge = this::purgeGpu;
    long stoppedAt;

    void purgeGpu() {
        if (android.os.Build.VERSION.SDK_INT < 29) return;
        long now = SystemClock.elapsedRealtime();
        if (started || now - stoppedAt < 50_000) ui.postDelayed(gpuPurge, 10_000);
        if (started && now - lastInput < 2000) return;
        android.media.ImageReader ir = android.media.ImageReader.newInstance(16, 16, android.graphics.PixelFormat.RGBA_8888, 2);
        android.graphics.HardwareRenderer hr = new android.graphics.HardwareRenderer();
        android.graphics.RenderNode n = new android.graphics.RenderNode("x");
        n.setPosition(0, 0, 16, 16);
        n.beginRecording().drawColor(0xFF000000);
        n.endRecording();
        hr.setContentRoot(n);
        hr.setSurface(ir.getSurface());
        hr.createRenderRequest().syncAndDraw();
        hr.destroy();
        ir.close();
    }

    /** Back on screen: backdrop first, then the visible pictures, then the rest; each fades in from the disk cache. */
    void restoreMemory() {
        memFreed = false;
        Img.hidden = false;
        if (trailerView.getParent() == null) trailerBox.addView(trailerView, 0, new FrameLayout.LayoutParams(-1, -1));
        if (bgRestore != null) {
            String u = bgRestore;
            bgRestore = null;
            backdropPic(new Jf.Pic(u, null));
        }
        windowRun.run(); // home rows: only what is on or near the screen
        List<RoundImage> all = new ArrayList<>();
        collect(getWindow().getDecorView(), all);
        for (RoundImage r : all) if (r.released && sectionOf(r) == null) Img.reload(r); // open page, detail, quiet screen
    }

    /** Home rows hold pictures only near the screen: loaded one screen ahead, dropped two screens away (the BlurHash preview stays). */
    final Runnable windowRun = () -> {
        if (Img.hidden) return;
        int h = scroller.getHeight(), w = scroller.getWidth(), y = scroller.getScrollY();
        if (h == 0) return;
        for (Section s : sections.values()) {
            if (s.view.getVisibility() != View.VISIBLE) continue;
            int top = s.view.getTop() - y, bottom = s.view.getBottom() - y, x = ((View) s.items.getParent()).getScrollX();
            for (int i = 0; i < s.items.getChildCount(); i++) {
                View card = s.items.getChildAt(i);
                if (!(card instanceof Tile)) continue;
                RoundImage pic = ((Tile) card).image;
                int cl = card.getLeft() - x, cr = card.getRight() - x;
                if (top < 2 * h && bottom > -h && cl < w * 1.5f && cr > -w / 2) Img.reload(pic);
                else if (top > 3 * h || bottom < -2 * h || cl > w * 2.5f || cr < -w * 1.5f) pic.release();
            }
        }
    };

    void windowSoon() { ui.removeCallbacks(windowRun); ui.post(windowRun); }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
        VoiceKey.shown = false;
        foldCard(false);
        wxAnim();
        ui.removeCallbacks(autoRefresh);
        ui.removeCallbacks(nowTick);
        ui.removeCallbacks(jfRetry);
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
        if (detail != null) detail.pause(); // an open detail page stays; only its trailer stops
    }

    @Override
    protected void onNewIntent(Intent i) { // Home pressed while already home
        super.onNewIntent(i);
        hideKeyboard();
        if (i.getBooleanExtra("sleepAmbient", false)) { // the sleep timer ran out: black clock
            if (resumed) showAmbient(true); else sleepAmbient = true;
            return;
        }
        hideAmbient();
        // a real Home press resets to the start; a bounce back from Amazon's settings keeps the open page
        if (!i.getBooleanExtra("homeKey", true)) return;
        closePanel(panel, false);
        HomeSheet.close();
        closeDetail(false);
        closeReview(false);
        stopTrailer(); // also ends a held-open big view: it folds back cleanly
        closePage();
        Section apps = sections.get("apps");
        if (apps != null) apps.lastIndex = 0;
        applyTimeOfDay(true);
        focusHome();
    }

    @Override
    public void onBackPressed() {
        if (!pageOpen()) focusHome();
        else if (currentPage.equals("settings") && setGroup != null) openGroup(null);
        else if (currentPage.equals("search") && searchResults != null && getCurrentFocus() != null && inside(getCurrentFocus(), searchResults)) pageFirst.get("search").requestFocus(); // from a hit to the field first
        else closePage();
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        lastInput = SystemClock.elapsedRealtime();
        if (e.getAction() == KeyEvent.ACTION_UP && Press.isOk(e.getKeyCode())) Press.release(); // the dip ends even if this UP is for another view
        if (cover != null) return true; // the player is opening: a second OK must not start it twice
        if (e.getAction() == KeyEvent.ACTION_DOWN) foldCard(true);
        if (ambientOn && panel == null) { // the quiet screen decides on its own (QuietKeys); whatever goes wrong in there, the screen is left
            try { return ambKey(e); }
            catch (RuntimeException x) {
                android.util.Log.w("FireFree", "quiet key: " + x);
                try { ambKeys.reset(); hideAmbient(); } catch (RuntimeException y) { ambientOn = false; homeRoot().setAlpha(1f); ambient.setVisibility(View.GONE); }
                return true;
            }
        }
        if (e.getAction() == KeyEvent.ACTION_UP && lastInput - ambientClosed < 1000) return true; // the key that just left the quiet screen
        if (panel != null) return panelKey(e);
        if (review != null) { // the year review: Back leaves, left/right move, nothing else reaches the home screen
            int rk = e.getKeyCode();
            if (rk == KeyEvent.KEYCODE_BACK) { if (e.getAction() == KeyEvent.ACTION_UP) closeReview(true); return true; }
            if (e.getAction() == KeyEvent.ACTION_DOWN) review.key(rk);
            return true;
        }
        if (detail != null) { // the detail page: Back steps back / closes, every other key is plain focus movement inside it
            if (e.getKeyCode() == KeyEvent.KEYCODE_BACK) {
                if (e.getAction() == KeyEvent.ACTION_UP && detail.back()) {
                    boolean quiet = ambReturn; // opened from a quiet-screen card: back to the quiet screen, same card
                    int qi = ambReturnIdx;
                    closeDetail(true);
                    if (quiet) ambRestore(qi);
                }
                return true;
            }
            return super.dispatchKeyEvent(e);
        }
        if (e.getAction() == KeyEvent.ACTION_DOWN && e.getRepeatCount() == 0) keyBig = trailerOn || holdOpen;
        boolean browse = (e.getKeyCode() == KeyEvent.KEYCODE_DPAD_LEFT || e.getKeyCode() == KeyEvent.KEYCODE_DPAD_RIGHT) && getCurrentFocus() == heroSpace && !pageOpen(); // wheelKey keeps the big view open
        if (trailerOn && !browse && e.getAction() == KeyEvent.ACTION_DOWN) { // like Amazon: any key ends the trailer and still does its job
            stopTrailer();
            if (e.getKeyCode() == KeyEvent.KEYCODE_BACK) return true;
        }
        int k = e.getKeyCode();
        if (k == KeyEvent.KEYCODE_BACK && keyboardShown()) { // first Back closes the keyboard, the page stays
            if (e.getAction() == KeyEvent.ACTION_UP) hideKeyboard();
            return true;
        }
        if ((k == KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE || k == KeyEvent.KEYCODE_MEDIA_PLAY) && heroCurrent != null) {
            if (e.getAction() == KeyEvent.ACTION_UP) loadTrailer(heroCurrent, false);
            return true;
        }
        if (isChannel(k) && !pageOpen()) { // three rows at once
            if (e.getAction() == KeyEvent.ACTION_DOWN) moveRow(k == KeyEvent.KEYCODE_CHANNEL_UP ? -3 : 3);
            return true;
        }
        View f = getCurrentFocus();
        if (f != null && f == heroSpace && !pageOpen() && wheelKey(k, e.getAction())) return true;
        boolean side = k == KeyEvent.KEYCODE_DPAD_LEFT || k == KeyEvent.KEYCODE_DPAD_RIGHT;
        if (header.has(f)) {
            if (side) { if (e.getAction() == KeyEvent.ACTION_DOWN) header.step(f, k == KeyEvent.KEYCODE_DPAD_LEFT ? -1 : 1); return true; }
            if (k == KeyEvent.KEYCODE_DPAD_DOWN && !pageOpen()) { // the hero's buttons, else the first row
                if (e.getAction() == KeyEvent.ACTION_DOWN && !toHero()) focusRow(sections.get("apps"));
                return true;
            }
            if (k == KeyEvent.KEYCODE_DPAD_DOWN && e.getAction() == KeyEvent.ACTION_DOWN && pageFirst.get(currentPage) != null) { pageFirst.get(currentPage).requestFocus(); return true; }
        } else if (pageOpen() && f != null && side) { // nothing beside a full-width row: stay put instead of jumping up into the bar
            boolean left = k == KeyEvent.KEYCODE_DPAD_LEFT;
            boolean caret = f instanceof EditText && (left ? ((EditText) f).getSelectionStart() > 0 : ((EditText) f).getSelectionEnd() < ((EditText) f).length());
            if (!caret) {
                View n = f.focusSearch(left ? View.FOCUS_LEFT : View.FOCUS_RIGHT);
                if (n == null || header.has(n) || rowOf(n) != rowOf(f)) return true; // nor into another row of hits
            }
        }
        Section row = pageOpen() ? null : sectionOf(f);
        if (row != null && e.getAction() == KeyEvent.ACTION_DOWN && (k == KeyEvent.KEYCODE_DPAD_LEFT || k == KeyEvent.KEYCODE_DPAD_RIGHT)) {
            View n = f.focusSearch(k == KeyEvent.KEYCODE_DPAD_LEFT ? View.FOCUS_LEFT : View.FOCUS_RIGHT);
            if (n == null || sectionOf(n) != row) return true; // the row ends here: never slip into another row
        }
        if ((k == KeyEvent.KEYCODE_DPAD_DOWN || k == KeyEvent.KEYCODE_DPAD_UP) && e.getAction() == KeyEvent.ACTION_DOWN) {
            if (moveRow(k == KeyEvent.KEYCODE_DPAD_DOWN ? 1 : -1)) return true;
        }
        if (e.getKeyCode() == KeyEvent.KEYCODE_MENU && e.getAction() == KeyEvent.ACTION_UP) {
            if (header.has(f)) { quickMenu(); return true; }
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
        // with the dark gradients already baked into its pixels (Img.heroScrim), then the rows. No other full-screen layers.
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

        scroller = new ScrollView(this) { // as Page in the player: Android's own jump to the focus is off, only scrollTo moves the page
            @Override protected int computeScrollDeltaToGetChildRectOnScreen(android.graphics.Rect r) { return 0; }
        };
        scroller.setOverScrollMode(View.OVER_SCROLL_NEVER);
        scroller.setVerticalScrollBarEnabled(false);
        scroller.setClipChildren(false);
        scroller.setTranslationZ(4); // above the backdrop layers' Z; no outline, so no shadow
        scroller.setOutlineProvider(null);
        page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> { // rows rebuilt: load what is near
            windowSoon();
            if (b - t == ob - ot || ob == ot) return;
            ui.post(() -> { // a row came or went above (e.g. "Jetzt läuft" ended): the focused row stays in place
                Section s = sectionOf(getCurrentFocus());
                if (s != null && resumed && !pageOpen() && !bigOpen) scrollTo(scrollFor(s));
            });
        });
        page.setClipChildren(false);
        page.setPadding(0, 0, 0, Look.u(Look.GAP)); // with the row's own air: the last row rests clear of the edge
        scroller.addView(page);
        // Trailer window like Amazon: 16:9 at the top right where the backdrop's art is, faded into black at the
        // left and bottom, so logo, apps and rows stay visible. Box alpha 0 = not drawn at all while idle.
        // Big from the start (full width) and never scaled: scaling a video view softens it. The "unfold" only
        // slides the rows away to reveal more of it.
        int tw = (int) (getResources().getDisplayMetrics().widthPixels), th = tw * 9 / 16; // full width: the video runs edge to edge, only symmetric shades (top, bottom): a left one read as a lopsided black bar
        trailerBox = new FrameLayout(this);
        trailerBox.setAlpha(0f);
        trailerBox.setTranslationZ(2);
        trailerBox.setOutlineProvider(null);
        trailerView = new android.view.TextureView(this);
        trailerView.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> centerCrop(videoW, videoH));
        trailerBox.addView(trailerView, new FrameLayout.LayoutParams(-1, -1));
        View tt = new View(this); // top shade over the video: the same curve as the one baked into every backdrop
        GradientDrawable tg = Look.fade(GradientDrawable.Orientation.TOP_BOTTOM, Img.TOP_SHADE);
        tt.setBackground(tg);
        trailerBox.addView(tt, new FrameLayout.LayoutParams(-1, (int) (H * .16f), Gravity.TOP));
        View tb = new View(this);
        // full width, eased, never fully black: carries logo, meta line and apps on any picture
        tb.setBackground(Look.fade(GradientDrawable.Orientation.BOTTOM_TOP, 0xE0000000, 0xC4000000, 0x8C000000, 0x3C000000, 0x00000000));
        trailerBox.addView(tb, new FrameLayout.LayoutParams(-1, (int) (th * .5f), Gravity.BOTTOM));
        root.addView(trailerBox, new FrameLayout.LayoutParams(tw, th, Gravity.TOP | Gravity.END));
        root.addView(scroller, new FrameLayout.LayoutParams(-1, -1));

        // Hero text on its own layer above the page, following the scroll: changing its text then
        // re-measures only the hero, not the whole page with all rows (that cost a dropped frame per row jump).
        Section first = new Section("apps");
        first.items.setMinimumHeight(tileH); // the rows below stay put when the tiles come
        first.label.measure(0, 0);
        heroH = H - Look.u(10) - tileH - Look.u(Look.ROW_TOP) - first.label.getMeasuredHeight(); // the app tiles end just above the screen edge
        heroSpace = new View(this);
        heroSpace.setFocusable(true);
        if (android.os.Build.VERSION.SDK_INT >= 26) heroSpace.setDefaultFocusHighlightEnabled(false);
        heroSpace.setContentDescription("Vorschläge");
        heroSpace.setOnFocusChangeListener((v, has) -> paintHeroSel());
        page.addView(heroSpace, new LinearLayout.LayoutParams(-1, heroH));
        View heroBox = hero();
        heroBox.setTranslationZ(5);
        heroBox.setOutlineProvider(null);
        root.addView(heroBox, new FrameLayout.LayoutParams(-1, heroH, Gravity.TOP));
        header = new Header(this, new Header.Cb() {
            public void tab(int i) {
                if (i > 0) { openPage(PAGES[i]); return; }
                boolean wasHome = !pageOpen();
                closePage();
                if (wasHome) fullRefresh("manual");
                focusHome();
            }
            public void tabFocus(int i) { if (i == 0) closePage(); else openPage(PAGES[i], true); }
            public void search() { openPage("search"); }
            public void house() { MainActivity.this.house(); }
        });
        header.setTranslationZ(9); // over the home screen and every page
        header.setOutlineProvider(null);
        root.addView(header, new FrameLayout.LayoutParams(-1, -2, Gravity.TOP));
        header.rate.setVisibility(showRate() ? View.VISIBLE : View.GONE);
        scroller.setOnScrollChangeListener((v, x, y, ox, oy) -> {
            for (View w : new View[] {heroBox, bg[0], bg[1]}) w.setTranslationY(-y); // text and picture leave with the page: the rows stand on black
            header.setScroll(y);
            if (y / dp(80) != oy / dp(80)) windowSoon();
        });
        sections.put("apps", first);
        page.addView(first.view);
        for (String k : new String[] {"ctx", "now", "ff", "eve", "fav", "latest", "upcoming", "suggest", "sets", "musicRecent", "musicTop", "music", "mv"}) { // settings: own page via the top button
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
        sections.get("sets").label.setText("Filmreihen");
        sections.get("musicRecent").label.setText("Zuletzt gehört");
        sections.get("musicTop").label.setText("Oft gehört");
        sections.get("music").label.setText("Musik für dich");
        sections.get("mv").label.setText("Musikvideos");
        sections.get("ff").label.setText("Fire Free");
        sections.get("ff").view.setVisibility(View.GONE);
        sections.get("eve").label.setText("Auf einen Druck");
        sections.get("eve").view.setVisibility(View.GONE);
        sections.get("mv").view.setVisibility(View.GONE);
        pageLayer = new FrameLayout(this); // full pages (search, apps, settings) open on top of the home screen
        pageLayer.setTranslationZ(8);
        pageLayer.setOutlineProvider(null);
        pageLayer.setBackgroundColor(BG);
        pageLayer.setVisibility(View.GONE);
        root.addView(pageLayer, new FrameLayout.LayoutParams(-1, -1));
        todDim = new View(this); // night: everything on the home screen a little darker; one translucent quad, under the pages
        todDim.setBackgroundColor(0xFF000000);
        todDim.setAlpha(0f);
        todDim.setTranslationZ(7);
        todDim.setOutlineProvider(null);
        root.addView(todDim, root.indexOfChild(pageLayer), new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);

        root.getViewTreeObserver().addOnGlobalFocusChangeListener((o, n) -> onFocus(n));
    }

    View hero() {
        FrameLayout box = new FrameLayout(this);
        box.setClipChildren(false); // the text block slides below the box while a trailer is unfolded
        heroText = new LinearLayout(this);
        heroText.setOrientation(LinearLayout.VERTICAL);
        heroText.setGravity(Gravity.BOTTOM);
        heroText.setClipChildren(false);
        title = Look.text(this, "", Look.T_HERO, INK, Look.BOLD);
        title.setMaxLines(2);
        title.setEllipsize(TextUtils.TruncateAt.END);
        heroLogo = new ImageView(this);
        heroLogo.setScaleType(ImageView.ScaleType.FIT_XY);
        heroLogo.setVisibility(View.GONE);
        meta = Look.line(this, "", Look.T_META, Look.META, Look.REGULAR);
        meta.setEllipsize(null); // see Look.meta
        overview = Look.text(this, "", Look.T_BODY, Look.BODY, Look.REGULAR);
        overview.setMaxLines(3);
        overview.setEllipsize(TextUtils.TruncateAt.END);
        overview.setLineSpacing(0, 1.45f);
        heroText.addView(heroLogo, new LinearLayout.LayoutParams(-2, -2));
        heroText.addView(title, new LinearLayout.LayoutParams(-2, -2));
        heroText.addView(meta, below(-2, 10));
        FrameLayout track = new FrameLayout(this); // the trailer's progress; it lies in the gap above the description
        track.setBackground(Look.box(Look.TRACK, 1.5f));
        track.setAlpha(0f);
        track.setTranslationY(Look.u(6));
        progressBar = new View(this);
        progressBar.setBackground(Look.box(INK, 1.5f));
        progressBar.setPivotX(0);
        progressBar.setScaleX(0f);
        track.addView(progressBar, new FrameLayout.LayoutParams(-1, -1));
        LinearLayout.LayoutParams ltr = new LinearLayout.LayoutParams(Look.u(240), Look.u(3));
        ltr.topMargin = Look.u(Look.S0);
        heroText.addView(track, ltr);
        progressTrack = track;
        track.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> { if (t != ot || b != ob) keepBigShift(); });
        for (View pv : new View[] {heroLogo, title}) {
            pv.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> { v.setPivotX(0); v.setPivotY(b - t); }); // scale around the bottom-left corner whatever the size
        }
        heroText.addView(overview, below(-2, 3));

        heroBtns = new LinearLayout(this);
        heroBtns.setGravity(Gravity.CENTER_VERTICAL);
        heroBtns.setClipChildren(false);
        LinearLayout play = new LinearLayout(this);
        play.setGravity(Gravity.CENTER);
        play.setPadding(Look.u(28), 0, Look.u(28), 0);
        play.setBackground(Look.box(INK, Look.CTA / 2f));
        play.addView(Look.icon(this, Look.Icon.PLAY, 16, 0xFF000000));
        heroPlayText = Look.text(this, "Abspielen", Look.T_BODY, 0xFF000000, Look.BOLD);
        LinearLayout.LayoutParams tl = new LinearLayout.LayoutParams(-2, -2);
        tl.leftMargin = Look.u(Look.S1);
        play.addView(heroPlayText, tl);
        heroPlay = play;
        heroBtns.addView(play, new LinearLayout.LayoutParams(-2, Look.u(Look.CTA)));
        heroPlus = heroButton(Look.Icon.PLUS, "Merken");
        heroInfo = heroButton(Look.Icon.INFO, "Infos");
        heroTrailer = heroButton(Look.Icon.TRAILER, "Trailer");
        heroText.addView(heroBtns, below(-2, 18));
        heroBtns.setVisibility(View.INVISIBLE);

        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(Look.u(Look.HERO_TEXT_W), -1);
        lp.leftMargin = Look.u(Look.EDGE);
        lp.bottomMargin = Look.u(Look.HERO_BOTTOM);
        box.addView(heroText, lp);
        dots = new LinearLayout(this);
        dots.setGravity(Gravity.CENTER_VERTICAL);
        LayoutTransition lt = new LayoutTransition();
        lt.enableTransitionType(LayoutTransition.CHANGING);
        lt.setDuration(Look.PAGE_MS);
        dots.setLayoutTransition(lt);
        FrameLayout.LayoutParams ld = new FrameLayout.LayoutParams(-2, Look.u(5), Gravity.END | Gravity.BOTTOM);
        ld.rightMargin = Look.u(Look.EDGE);
        ld.bottomMargin = Look.u(36);
        box.addView(dots, ld);
        return box;
    }

    static LinearLayout.LayoutParams below(int w, int top) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(w, -2);
        lp.topMargin = Look.u(top);
        return lp;
    }

    ImageView heroButton(int icon, String name) {
        ImageView b = Look.icon(this, icon, Look.ICON, INK);
        b.setBackground(Look.glass(Look.CTRL / 2f, Look.BAR_FILL));
        b.setContentDescription(name);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Look.u(Look.CTRL), Look.u(Look.CTRL));
        lp.leftMargin = Look.u(Look.S1);
        heroBtns.addView(b, lp);
        return b;
    }

    /** What the hero's buttons can do for `it`; null (welcome text, a tile without a title) = no buttons. */
    void heroButtons(Jf.Item it) {
        heroBtns.setVisibility(it == null ? View.INVISIBLE : View.VISIBLE); // keeps its room: the text never jumps
        if (it == null) return;
        heroPlayText.setText(!canPlay(it) ? "Öffnen" : it.posTicks > 0 ? "Fortsetzen" : "Abspielen");
        heroPlus.setImageDrawable(new Look.Icon(isMarked(it) ? Look.Icon.CHECK : Look.Icon.PLUS, Look.u(Look.ICON), INK));
        heroTrailer.setVisibility(it.localTrailers > 0 || it.remoteTrailer != null ? View.VISIBLE : View.GONE);
        paintHeroSel();
    }

    List<View> heroButtonList() {
        List<View> l = new ArrayList<>();
        for (int i = 0; heroBtns.getVisibility() == View.VISIBLE && i < heroBtns.getChildCount(); i++)
            if (heroBtns.getChildAt(i).getVisibility() == View.VISIBLE) l.add(heroBtns.getChildAt(i));
        return l;
    }

    void paintHeroSel() {
        List<View> l = heroButtonList();
        heroSel = Math.max(0, Math.min(heroSel, l.size() - 1));
        for (int i = 0; i < l.size(); i++) {
            View b = l.get(i);
            boolean on = heroSpace.isFocused() && i == heroSel;
            if (b.isSelected() == on) continue;
            b.setSelected(on);
            if (b.getForeground() == null) b.setForeground(new Look.Ring((b == heroPlay ? Look.CTA : Look.CTRL) / 2f));
            Look.lift(b, on, Look.ZOOM);
        }
    }

    /** Focus onto the hero's buttons; false when there is no title to act on. */
    boolean toHero() {
        if (!jf.connected() || featured.isEmpty()) return false;
        heroSel = 0;
        heroSpace.requestFocus();
        return true;
    }

    /** The player plays films and episodes from here (a series: its next episode); any other app only opens the title. */
    boolean canPlay(Jf.Item it) { return MediaApp.FIREFREE.equals(mediaApp) && ("Movie".equals(it.type) || "Series".equals(it.type) || it.isEpisode()); }

    void playItem(Jf.Item it) {
        if (!canPlay(it)) { openInJellyfin(it); return; }
        gate(() -> {
            if (!"Series".equals(it.type)) { playNow(it); return; }
            net.execute(() -> {
                List<Jf.Item> next = null;
                try { next = Jf.parse(jf.nextUp(it.id)); } catch (Exception ignored) {} // no answer: the title page opens instead
                Jf.Item ep = next == null || next.isEmpty() ? null : next.get(0);
                ui.post(() -> { if (!resumed) return; if (ep == null) openItem(it); else playNow(ep); });
            });
        }, mediaApp);
    }

    void playNow(Jf.Item it) { playNow(it, it.posTicks); }

    void playNow(Jf.Item it, long ticks) {
        try {
            startPlayer(titleIntent(MediaApp.FIREFREE, it).putExtra("play", true).putExtra("startTicks", ticks).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), it);
        } catch (Exception e) { openItem(it); }
    }

    void heroPress(View b) {
        Jf.Item it = heroCurrent;
        if (it == null) return;
        if (b == heroPlay) playItem(it);
        else if (b == heroPlus) { boolean on = isMarked(it); userFlag("/UserFavoriteItems/", seriesOrId(it), on, favOver); }
        else if (b == heroInfo) { if (canPlay(it)) openTitle(it); else if (detail == null) openDetail(it); }
        else loadTrailer(it, false);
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
            label = Look.text(MainActivity.this, "", Look.T_ROW, INK, Look.BOLD);
            label.setPadding(Look.u(Look.EDGE), 0, 0, 0);
            HorizontalScrollView hs = new FocusRow(MainActivity.this);
            hs.setHorizontalScrollBarEnabled(false);
            hs.setClipChildren(false);
            hs.setClipToPadding(false);
            hs.setPadding(Look.u(Look.EDGE), Look.u(Look.ROW_TOP), Look.u(Look.EDGE), Look.u(Look.ROW_BOTTOM));
            hs.setOnScrollChangeListener((v, x, y, ox, oy) -> { if (x / dp(80) != ox / dp(80)) windowSoon(); });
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

    boolean keyBig; // the big trailer view was open when the key went down
    View heroDown;

    /** Remote on the hero: left/right through its buttons and beyond them to the next title, OK presses, up to the bar, down to the first row. */
    boolean wheelKey(int k, int action) {
        boolean down = action == KeyEvent.ACTION_DOWN;
        switch (k) {
            case KeyEvent.KEYCODE_DPAD_LEFT:
            case KeyEvent.KEYCODE_DPAD_RIGHT:
                if (down && !featured.isEmpty()) {
                    int n = featured.size(), to = heroSel + (k == KeyEvent.KEYCODE_DPAD_RIGHT ? 1 : -1);
                    boolean big = trailerOn || holdOpen;
                    if (!big && to >= 0 && to < heroButtonList().size()) { heroSel = to; paintHeroSel(); return true; }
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
                if (heroCurrent == null) return true;
                if (down) { // in the big view the buttons are away: OK opens the title, its text dips
                    List<View> l = heroButtonList();
                    heroDown = keyBig || l.isEmpty() ? heroText : l.get(heroSel);
                    Press.down(heroDown, heroDown == heroText ? 1f : Look.ZOOM, heroDown == heroText ? .97f : .94f);
                } else if (heroDown != null) {
                    Jf.Item t = heroCurrent;
                    View b = heroDown;
                    heroDown = null;
                    Press.finish(b, () -> { if (b == heroText) openTitle(t); else heroPress(b); });
                }
                return true;
            case KeyEvent.KEYCODE_DPAD_UP:
                if (down) header.focusActive();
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

    /** The channel keys of the Fire TV Remote Pro. */
    static boolean isChannel(int k) { return k == KeyEvent.KEYCODE_CHANNEL_UP || k == KeyEvent.KEYCODE_CHANNEL_DOWN; }

    /** Row-to-row like Fire TV: land on the row's remembered card (already at its left slot), not the nearest one below. */
    boolean moveRow(int by) {
        View f = getCurrentFocus();
        Section cur = sectionOf(f);
        if (cur == null && Math.abs(by) == 1) return false; // nav bar: default focus search
        List<Section> vis = new ArrayList<>();
        for (int c = 0; c < page.getChildCount(); c++) { // page order (the time-of-day home may have moved rows)
            if (!(page.getChildAt(c).getTag() instanceof Section)) continue; // the hero's space is in `page` too, without a Section
            Section s = (Section) page.getChildAt(c).getTag();
            if (s.view.getVisibility() == View.VISIBLE && s.items.getChildCount() > 0) vis.add(s); // alpha may be mid-fade (trailer)
        }
        int at = vis.indexOf(cur), i = Geom.rowAt(at, vis.size(), by); // hero and bar count as -1
        if (i < 0) { // above the first row: the suggestion wheel (if there is one), else the nav bar
            if (cur == null || !toHero()) header.focusActive();
            return true;
        }
        if (i == at) return true; // bottom: stay
        Section next = vis.get(i);
        verticalMove = true;
        next.items.getChildAt(Math.min(next.lastIndex, next.items.getChildCount() - 1)).requestFocus();
        return true;
    }

    /** Apps: the top. Any other row rests at the same height, its title Look.ANCHOR below the edge (scrollTo stops at the page's end). */
    int scrollFor(Section s) { return s == null || s == sections.get("apps") ? 0 : s.view.getTop() - Look.u(Look.ANCHOR); }

    /** The focused thing belongs to the hero: the bar, the hero itself, an app tile or a card of the continue row. */
    boolean heroFocus(Section s) { return s == null || s == sections.get("apps") || s == sections.get("ctx") || s == sections.get("now"); }

    /** With the focus here the hero shows the wheel (or the welcome text while there is nothing to show). */
    boolean turnsWheel(View v) { return v == null || v == heroSpace || header.has(v) || sectionOf(v) == sections.get("apps"); }

    void onFocus(View v) {
        if (pageOpen() || panel != null) return; // a full page or a menu is on top: the home screen behind must not change, scroll or start trailers
        Section s = sectionOf(v), apps = sections.get("apps");
        if (s != null) s.lastIndex = Math.max(0, s.items.indexOfChild(v));
        ui.removeCallbacks(trailerStart);
        scrollTo(scrollFor(s));
        header.setHidden(s != null && s != apps);
        if (header.has(v)) { stopTheme(); if (heroCurrent == null) startRotation(); return; } // the title below stays as it is
        heroCurrent = null; // set again by heroItem if the new focus shows a title
        if (!selectsTitle(v)) stopTheme(); // apps, menu: quiet
        // app tiles leave the wheel turning, and so does no focus at all (touch mode, e.g. after mouse input via scrcpy)
        if (turnsWheel(v)) startRotation(); else stopRotation();
        ui.removeCallbacks(heroRun);
        // One motion at a time: picture and text of the hero change when the row or page has come to rest.
        ui.postDelayed(heroRun, verticalMove ? 420 : 220);
        verticalMove = false;
    }

    /** Hero always follows the view that is focused *now*, so late callbacks can't show a stale app. */
    final java.util.WeakHashMap<View, Runnable> heroOf = new java.util.WeakHashMap<>();
    final Runnable heroRun = () -> {
        Runnable r = heroOf.get(getCurrentFocus());
        if (r != null) r.run();
    };

    void scrollTo(int y) {
        int end = Math.max(0, page.getHeight() - scroller.getHeight()); // the page's real end, so the glide eases out there instead of stopping dead
        Glide.y(scroller, Math.max(0, page.getHeight() == 0 ? y : Math.min(y, end)));
    }

    /** Crossfade the backdrop to a bitmap/drawable. */
    void backdrop(String key, Drawable d) {
        if (key.equals(bgKey)) return;
        bgKey = key;
        ImageView in = bg[1 - bgFront], out = bg[bgFront];
        in.animate().cancel();
        in.setImageDrawable(d);
        in.setTranslationZ(1);
        out.setTranslationZ(0);
        in.setAlpha(0f);
        in.animate().alpha(1f).setDuration(Look.PAGE_MS).setInterpolator(EASE).start();
        ui.postDelayed(() -> { if (bg[1 - bgFront] == out) out.setAlpha(0f); }, Look.PAGE_MS + 50);
        bgFront = 1 - bgFront;
        applyAccent(d, key);
    }

    String bgAccentKey;

    /** Accent from the backdrop: sampled off the UI thread, cached per picture, then the quiet screen's light fields glide to it. */
    void applyAccent(Drawable d, String key) {
        if (pref("accentImg", 0) != 0 || !(d instanceof android.graphics.drawable.BitmapDrawable) || key == null) return;
        boolean preview = key.endsWith("#"); // the blurred first look: used, but not remembered
        String ck = preview ? null : key;
        if (key.equals(bgAccentKey)) return;
        bgAccentKey = key;
        int[] hit = ck == null ? null : Accent.cached(ck);
        if (hit != null) { Accent.glideTo(hit, motionAllowed()); return; }
        Bitmap bm = ((android.graphics.drawable.BitmapDrawable) d).getBitmap();
        Img.POOL.execute(() -> {
            int[] c = Accent.pick(ck, bm);
            ui.post(() -> { if (key.equals(bgAccentKey) && pref("accentImg", 0) == 0) Accent.glideTo(c, motionAllowed()); });
        });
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
            Bitmap s = Img.heroScrim(blur, 320, 180);
            ui.post(() -> { if (k.equals(wantedBg) && !k.equals(bgKey)) backdrop(p.url + "#", bd(s)); });
        });
        Img.baked(this, p, b -> { if (k.equals(wantedBg)) backdrop(k, bd(b)); });
    }

    // ------------------------------------------------------------------ hero text

    // ---- unfolding card (setting "Karten ausklappen"): 700 ms after the last key the focused media card shows a few facts
    Unfold unfoldCard;
    final android.util.LruCache<String, org.json.JSONObject[]> cardInfo = new android.util.LruCache<>(40);
    final Runnable unfoldRun = this::unfoldFocused;
    volatile int foldSeq; // counts key presses: an answer for an older one is only cached

    boolean unfoldOk(View v) {
        return resumed && v != null && v == getCurrentFocus() && v.getTag() instanceof Jf.Item && v instanceof Tile && sectionOf(v) != null && pref("cardInfo", 0) == 0 && jf.connected()
                && !pageOpen() && panel == null && detail == null && review == null && !ambientOn && !bigOpen && !trailerOn && !holdOpen;
    }

    /** Any key: the panel is gone before the key does its work; it comes back 700 ms after the last one. */
    void foldCard(boolean again) {
        foldSeq++;
        ui.removeCallbacks(unfoldRun);
        if (unfoldCard != null) unfoldCard.close(again && motionAllowed());
        if (again) ui.postDelayed(unfoldRun, 700);
    }

    void unfoldFocused() {
        View v = getCurrentFocus();
        if (!unfoldOk(v)) return;
        Jf.Item it = (Jf.Item) v.getTag();
        org.json.JSONObject[] hit = cardInfo.get(it.id);
        if (hit != null) { unfoldWith(v, hit); return; }
        int seq = foldSeq;
        Detail.POOL.execute(() -> {
            try {
                if (seq != foldSeq) return; // a key came meanwhile: nothing is asked
                org.json.JSONObject[] got = jf.cardInfo(it);
                ui.post(() -> { cardInfo.put(it.id, got); if (seq == foldSeq && unfoldOk(v)) unfoldWith(v, got); });
            } catch (Exception ignored) {} // no answer: the card simply stays a card
        });
    }

    void unfoldWith(View v, org.json.JSONObject[] d) {
        Section s = sectionOf(v);
        CardInfo c = CardInfo.of(d[0], d.length > 1 ? d[1].optJSONArray("Items") : null);
        if (((Tile) v).frame.getWidth() > ((Tile) v).frame.getHeight()) c.underCaption();
        if (!c.worth()) return;
        if (unfoldCard == null) unfoldCard = new Unfold(this);
        View hs = (View) s.items.getParent();
        unfoldCard.open((Tile) v, s.items, hs.getScrollX() - hs.getPaddingLeft(), hs.getWidth(), c, motionAllowed());
    }

    final Object heroToken = new Object();

    /** Callers are already debounced (heroRun); the token only drops a not-yet-run older update. `it`: the title its buttons act on. */
    void hero(Jf.Item it, CharSequence m, String t, String o, Runnable art, Jf.Pic logo) {
        ui.removeCallbacksAndMessages(heroToken);
        ui.postAtTime(() -> {
            if (art != null) art.run();
            if (t.contentEquals(title.getText()) && TextUtils.equals(m.toString(), meta.getText().toString())) { heroButtons(it); return; }
            if (logo != null) Img.prefetch(this, logo.url); // usually ready by the time the old text has faded out
            heroText.animate().cancel();
            // cancel() above also stops the trailer "unfold" slide-back, so the vertical position is set here too
            heroText.setTranslationY(bigOpen ? bigShift() : 0); // big mode (also between two trailers) keeps its target, never the middle
            heroText.animate().alpha(0f).setDuration(Look.FOCUS_MS).setInterpolator(EASE).withLayer().withEndAction(() -> {
                title.setText(t);
                meta.setText(m);
                meta.setVisibility(m.length() == 0 ? View.GONE : View.VISIBLE);
                overview.setText(o);
                overview.setVisibility(TextUtils.isEmpty(o) ? View.GONE : View.VISIBLE);
                heroButtons(it);
                showLogo(logo);
                heroText.animate().alpha(1f).setDuration(Look.FOCUS_MS).setInterpolator(EASE).withLayer().withEndAction(null).start();
            }).start();
        }, heroToken, SystemClock.uptimeMillis());
    }

    /** Title logo instead of plain text when the library has one; text stays until the logo is loaded. */
    void showLogo(Jf.Pic logo) {
        heroLogo.setTag(logo == null ? null : logo.url);
        Bitmap hit = logo == null ? null : Img.MEM.get(logo.url);
        fitHero(hit);
        if (logo == null || hit != null) return;
        Img.get(this, logo.url, b -> {
            if (b == null || !logo.url.equals(heroLogo.getTag())) return;
            fitHero(b);
            heroLogo.setAlpha(0f);
            heroLogo.animate().alpha(1f).setDuration(Look.PAGE_MS).start();
        });
    }

    /** Logo in its box, and the block never into the bar: a tall one first gets a smaller logo, then a shorter description, then a smaller logo still. */
    void fitHero(Bitmap logo) {
        heroLogo.setImageBitmap(logo);
        heroLogo.setVisibility(logo != null ? View.VISIBLE : View.GONE);
        title.setVisibility(logo != null ? View.GONE : View.VISIBLE);
        overview.setMaxLines(3);
        float s = logo == null ? 0 : Math.min(Look.u(Look.LOGO_W) / (float) logo.getWidth(), Look.u(Look.LOGO_H) / (float) logo.getHeight());
        int room = heroH - Look.u(Look.HERO_BOTTOM + Look.BAR_TOP + Look.BAR + 16);
        for (int step = 0; ; step++) {
            int h = logo == null ? 0 : Math.round(logo.getHeight() * s);
            if (logo != null) { ViewGroup.LayoutParams lp = heroLogo.getLayoutParams(); lp.width = Math.round(logo.getWidth() * s); lp.height = h; heroLogo.setLayoutParams(lp); }
            heroText.measure(View.MeasureSpec.makeMeasureSpec(Look.u(Look.HERO_TEXT_W), View.MeasureSpec.EXACTLY), View.MeasureSpec.UNSPECIFIED);
            if (heroText.getMeasuredHeight() <= room || step > 20) return;
            if (h > Look.u(Look.LOGO_MIN)) s *= .85f;
            else if (overview.getMaxLines() > 2) overview.setMaxLines(2);
            else if (h > Look.u(28)) s *= .85f;
            else return;
        }
    }

    // ------------------------------------------------------------------ trailer (like Amazon: stay a while, it plays)

    static final int FOLD_MS = 8000; // how long the big trailer view waits for the next trailer before folding
    android.view.TextureView trailerView;
    FrameLayout trailerBox;
    android.media.MediaPlayer player;
    Jf.Item heroCurrent, trailerItem; // trailerItem: the title whose trailer is loading or playing
    boolean trailerOn, resumed;

    // only from the hero's own block (not from the poster rows, not from the bar)
    final Runnable trailerStart = () -> { if (autoTrailer() && hasWindowFocus() && !MainActivity.this.ambientOn && heroCurrent != null && !pageOpen() && MainActivity.this.panel == null && !header.has(getCurrentFocus()) && heroFocus(sectionOf(getCurrentFocus()))) { ui.removeCallbacks(MainActivity.this.rotate); loadTrailer(heroCurrent, true); } }; // wheel waits while the trailer loads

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
        trailerGone(); // one surface for all trailers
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
                if (!resumed || p != player || heroCurrent == null || heroCurrent != trailerItem || pageOpen() || panel != null) { if (p == player) stopTrailer(); else p.release(); return; }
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
                float tv = night() ? 0f : TRAILER_VOL[pref("trailerVol", 2)]; // 0 = mute: the picture still plays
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
        if (open) foldCard(false);
        View apps = sections.get("apps").view, ctx = sections.get("ctx").view;
        // menu + clock must stay visible: scroll to the top while the video plays, back afterwards
        if (open) { scrollBeforeTrailer = scroller.getScrollY(); scrollTo(0); } else if (scrollBeforeTrailer > 0) scrollTo(scrollBeforeTrailer);
        // tiles half below the screen edge while the video plays: still there, out of the way
        // tiles 60 % below the screen edge (the row's bottom padding counts too): a peek, not a cut-off row
        float push = open ? bigPush() : 0;
        header.setHidden(!open && !(sectionOf(getCurrentFocus()) == null || sectionOf(getCurrentFocus()) == sections.get("apps")));
        // the rows slide down; the bar stays at the top, above the video
        for (int i = 1; i < page.getChildCount(); i++)
            page.getChildAt(i).animate().translationY(push).setDuration(650).setInterpolator(EASE).start();
        ctx.animate().alpha(open ? 0f : 1f).setDuration(open ? 350 : 500).setInterpolator(EASE).start();
        // the apps row shrinks toward the bottom-left corner: more of the video, the row stays usable
        apps.setPivotX(Look.u(Look.EDGE));
        apps.setPivotY(apps.getHeight());
        apps.animate().scaleX(open ? APPS_SMALL : 1f).scaleY(open ? APPS_SMALL : 1f).setDuration(650).setInterpolator(EASE).start();
        // the trailer window grows from its top-right corner into the freed space (transform only, no relayout)
        progressTrack.animate().alpha(open ? 1f : 0f).setDuration(400).start();
        // Logo + meta travel down with the apps, so they sit just above them (bottom-left, over the video's dark
        // fade) instead of leaving an empty gap in the middle; the position dashes step aside meanwhile.
        // Target: the progress line ends 28 dp above the "Apps" label after the rows have slid down.
        bigOpen = open;
        float shift = open ? bigShift(push) : 0;
        heroText.animate().translationY(shift).setDuration(650).setInterpolator(EASE).start();
        // Big mode, one compact block on the left edge: logo or title a bit smaller around its bottom-left corner, so
        // logo · meta · progress read as one unit with an even step down to the apps row. Transforms only, same easing.
        for (View v : new View[] {heroLogo, title}) {
            v.animate().scaleX(open ? LOGO_BIG : 1f).scaleY(open ? LOGO_BIG : 1f).setDuration(650).setInterpolator(EASE).start();
        }
        for (View v : new View[] {dots, heroBtns}) v.animate().alpha(open ? 0f : 1f).setDuration(300).start();
    }

    View progressTrack, progressBar;
    int scrollBeforeTrailer;

    /** True from unfold(true) to unfold(false): the big trailer layout, also in the gap between two trailers. */
    boolean bigOpen;
    static final int BIG_GAP_DP = 32; // progress line to the "Apps" label

    /** y of a view's top inside `up`, from layout positions only (no animation, scroll or transform involved). */
    static int topIn(View v, View up) {
        int y = 0;
        while (v != up && v != null) { y += v.getTop(); v = v.getParent() instanceof View ? (View) v.getParent() : null; }
        return y;
    }

    /** push of the rows while big (same formula unfold uses), at scroll 0. */
    float bigPush() {
        int H = getResources().getDisplayMetrics().heightPixels;
        View apps = sections.get("apps").view;
        int appsBottom = scrollTop() + topIn(apps, scroller.getChildAt(0)) + apps.getHeight();
        return Math.max(0, H - appsBottom) + (Look.u(Look.ROW_BOTTOM) + tileH * .6f) * APPS_SMALL;
    }

    /** Screen y of the scroller's content origin when scrolled to the top. */
    int scrollTop() { int[] l = new int[2]; scroller.getLocationOnScreen(l); return l[1]; }

    /**
     * THE position of logo + meta + progress in big mode: the progress line ends BIG_GAP_DP above the "Apps" label as it
     * sits after the rows have slid down and shrunk. Computed from layout coordinates only, so it is the same whenever it
     * runs (first trailer, next trailer, logo arriving late, other title, any focus, any scroll).
     */
    float bigShift() { return bigShift(bigPush()); }

    float bigShift(float push) {
        View apps = sections.get("apps").view;
        int[] h = new int[2];
        heroText.getLocationOnScreen(h);
        float trackBottom = h[1] - heroText.getTranslationY() + progressTrack.getBottom(); // layout position, translation taken out
        float py = apps.getHeight(), labelTop = topIn(sections.get("apps").label, apps);
        float labelY = scrollTop() + topIn(apps, scroller.getChildAt(0)) + py - (py - labelTop) * APPS_SMALL + push;
        return Math.max(0, labelY - dp(BIG_GAP_DP) - trackBottom);
    }

    /** Layout of the hero text changed (title/logo/meta swapped, logo arrived): in big mode the block snaps to its target in the same frame. */
    void keepBigShift() {
        if (!bigOpen) return;
        float s = bigShift();
        if (Math.abs(s - heroText.getTranslationY()) > .5f) {
            heroText.setTranslationY(s); // no animation: it happens while the text is swapped (invisible) or sizes change
        }
    }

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
        if (!resumed) { free(p); return; }
        ValueAnimator out = ValueAnimator.ofFloat(.4f, 0f).setDuration(350);
        out.addUpdateListener(a -> { try { p.setVolume((float) a.getAnimatedValue(), (float) a.getAnimatedValue()); } catch (IllegalStateException ignored) {} });
        out.addListener(new android.animation.AnimatorListenerAdapter() {
            @Override public void onAnimationEnd(android.animation.Animator a) { free(p); }
        });
        out.start();
    }

    /** "Zuhause" covers everything: nothing sounds on behind it. */
    void house() {
        stopTrailer();
        stopTheme();
        HomeSheet.open(this, jf, false);
    }

    void stopTrailer() { stopTrailer(false); }

    private Thread trailerEnd;

    /** release() waits for the media server (110 ms on the Fire TV): never on the UI thread while keys come in. */
    private static Thread free(android.media.MediaPlayer p) {
        Thread t = new Thread(() -> { try { p.setVolume(0f, 0f); } catch (IllegalStateException ignored) {} p.release(); }, "ff-player-end");
        t.start();
        return t;
    }

    /** The last trailer has let go of the picture surface and the decoder. */
    private void trailerGone() {
        Thread t = trailerEnd;
        trailerEnd = null;
        if (t != null) try { t.join(1000); } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
    }

    /** keepOpen: the big view stays (next trailer follows); otherwise it folds back, also after a held-open gap. */
    void stopTrailer(boolean keepOpen) {
        boolean was = trailerOn || holdOpen;
        trailerOn = false;
        android.media.MediaPlayer p = player;
        player = null;
        if (p != null) trailerEnd = free(p); // at once: animation end-actions never run once we're in the background
        if (!resumed) trailerGone(); // another app may need the video decoder now, also when the trailer was stopped just before
        ui.removeCallbacks(progressTick);
        progressBar.setScaleX(0f);
        trailerBox.animate().alpha(0f).setDuration(400).start(); // the last video frame fades out
        if (keepOpen && was) { holdOpen = true; return; }
        holdOpen = false;
        ui.removeCallbacks(foldIfIdle);
        overview.animate().alpha(1f).setDuration(300).start();
        if (was) { bg[bgFront].animate().alpha(1f).setDuration(400).start(); unfold(false); }
        if (was && rotating) ui.postDelayed(rotate, rotateMs());
    }

    void openInSmartTube(String youtubeUrl) {
        gate(() -> openInSmartTubeNow(youtubeUrl), "org.smarttube.stable", "org.smarttube.beta");
    }

    void openInSmartTubeNow(String youtubeUrl) {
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
        if (!heroFocus(sectionOf(getCurrentFocus()))) return; // deep in the rows nobody sees the hero
        List<String> m = new ArrayList<>();
        String fsk = CardInfo.fsk(it.rating);
        if (it.isEpisode()) { m.add(it.episodeLabel(" · ")); m.add("„" + it.name + "“"); }
        else if (it.artist != null && it.isSquare()) m.add(it.artist);
        if (it.year > 0) m.add(String.valueOf(it.year));
        if (!fsk.isEmpty()) m.add("\u0001" + fsk);
        if (it.posTicks > 0 && it.runTicks > it.posTicks) m.add(remaining(it)); else if (it.runTicks > 0) m.add(duration(it.runTicks));
        if (it.stars > 0) m.add(String.format(Locale.GERMANY, "★ %.1f", it.stars));
        if (!it.isEpisode()) {
            List<String> g = it.isSquare() ? it.genres : Genres.show(it.genres); // music genres stay as they are
            m.addAll(g.subList(0, Math.min(3, g.size())));
        }
        hero(it, Look.meta(m, Look.u(Look.HERO_TEXT_W)), it.isEpisode() && it.series != null ? it.series : it.name, it.overview, () -> backdropPic(Jf.backdrop(it, 1280)), Jf.logo(it));
    }

    /** "Noch 29 Min.", "Noch 2 Std. 33 Min." */
    static String remaining(Jf.Item it) {
        long left = it.runTicks - it.posTicks;
        return left < 600_000_000L ? "Weniger als 1 Min." : "Noch " + duration(left);
    }

    static String duration(long ticks) {
        long min = ticks / 600_000_000L;
        return min >= 60 ? CardInfo.dur(ticks) : min + " Min.";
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
        // one dot per title (the wheel holds at most 12)
        int n = active < 0 ? 0 : Math.min(featured.size(), 12);
        while (dots.getChildCount() > n) dots.removeViewAt(dots.getChildCount() - 1);
        while (dots.getChildCount() < n) {
            View d = new View(this);
            d.setBackground(Look.box(INK, 2.5f));
            dots.addView(d);
        }
        for (int i = 0; i < n; i++) {
            View d = dots.getChildAt(i);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Look.u(i == active % n ? 22 : 5), Look.u(5));
            if (i > 0) lp.leftMargin = Look.u(Look.S1);
            d.setLayoutParams(lp);
            d.setAlpha(i == active % n ? 1f : .3f);
        }
    }

    void heroWelcome() {
        hero(null, "", "Fire Free", jf.connected() ? "" : "Verbinde Jellyfin, dann siehst du hier, was du zuletzt geschaut hast.",
                () -> { wantedBg = null; backdrop("none", new android.graphics.drawable.ColorDrawable(BG)); }, null);
    }

    // ------------------------------------------------------------------ Jellyfin

    void refreshJellyfin() {
        boolean first = lastRefresh == 0;
        lastRefresh = System.currentTimeMillis();
        long round = ++jfRound;
        if (jf.prefs.getString("sid", "").isEmpty()) net.execute(() -> { // server id for Moonfin links, fetched once
            try { jf.prefs.edit().putString("sid", new JSONObject(jf.http("GET", "/System/Info/Public", null)).optString("Id")).apply(); }
            catch (Exception ignored) {}
        });
        if (jf.connected() && System.currentTimeMillis() - lastMv > 3 * 3600_000L) { // does the library have music videos? rarely changes
            lastMv = System.currentTimeMillis();
            net.execute(() -> {
                boolean had = jf.hasMusicVideos(), has = jf.refreshMusicVideos();
                if (has) jf.musicVideoGenres(true);
                if (has != had) ui.post(this::mvRow);
            });
        }
        for (String k : JF_ROWS) {
            if ((k.equals("fav") || k.startsWith("music") || k.equals("upcoming") || k.equals("sets")) && !rowOn(k)) continue; // hidden rows cost no request
            // random picks: new ones every 6 h, never reshuffled while you look at them (unless there is nothing yet)
            if ((k.equals("suggest") || k.equals("music")) && !first && rowJson.get(k) != null && System.currentTimeMillis() - lastSuggest < 6 * 3600_000L) continue;
            if (k.equals("sets")) { // few requests: the collections row is refreshed every 3 h at most (a watched film moves the card on then)
                if (!first && rowJson.get(k) != null && System.currentTimeMillis() - lastSets < 3 * 3600_000L) continue;
                lastSets = System.currentTimeMillis();
            }
            if (k.equals("suggest")) lastSuggest = System.currentTimeMillis();
            pending++;
            if (pending == 1 && ctxEmpty()) applyJellyfin("state"); // show the loading placeholders
            net.execute(() -> {
                try {
                    if (downRound == round) throw new java.io.IOException("server down"); // not 4 s of waiting for each of the other rows
                    String json = jf.fetchRow(k);
                    okRound = round;
                    ui.post(() -> {
                        pending--;
                        boolean wasDown = serverDown;
                        serverDown = false;
                        if (json.equals(rowJson.get(k))) { if (wasDown) applyJellyfin("state"); return; }
                        rowJson.put(k, json);
                        applyJellyfin(k); // rebuild only what changed
                    });
                } catch (Exception e) {
                    if (e instanceof java.io.IOException && okRound != round) downRound = round; // no connection; one slow or broken row does not cost the others
                    ui.post(() -> {
                        pending--;
                        boolean was = serverDown;
                        serverDown = jf.connected() && okRound != round; // not logged out, just unreachable: say so instead of going quiet
                        if (k.equals("suggest")) lastSuggest = 0; // nothing came: the hours until the next fetch do not count
                        if (k.equals("sets")) lastSets = 0;
                        if (serverDown != was || pending == 0) applyJellyfin("state");
                        ui.removeCallbacks(jfRetry);
                        if (serverDown && resumed) ui.postDelayed(jfRetry, 30_000);
                    });
                }
            });
        }
    }

    long jfRound;
    volatile long okRound, downRound; // the last round with at least one answer; the round in which the server did not answer

    /** Switched on before the WLAN was there, or the server restarts: one small question every 30 s, the rows as soon as it answers. */
    final Runnable jfRetry = new Runnable() {
        @Override public void run() {
            if (!resumed || !serverDown || !jf.connected()) return;
            net.execute(() -> {
                boolean up = false;
                try { jf.http("GET", "/System/Info/Public", null); up = true; } catch (Exception ignored) {}
                boolean ok = up;
                ui.post(() -> {
                    if (!resumed || !serverDown) return;
                    if (ok) { refreshJellyfin(); return; }
                    ui.removeCallbacks(this);
                    ui.postDelayed(this, 30_000);
                });
            });
        }
    };

    int pending;          // row requests still running (loading state)
    boolean serverDown;   // last request failed (error state)

    boolean ctxEmpty() { return Jf.parse(rowJson.get("resume")).isEmpty() && Jf.parse(rowJson.get("next")).isEmpty(); }

    void applyJellyfin() { applyJellyfin(null); }

    /** Rebuilds the rows that depend on `key` (null = all): continue row + featured, or one poster row. */
    void applyJellyfin(String key) {
        mvRow();
        if (jf.connected() && key != null && Arrays.asList(POSTER_ROWS).contains(key)) {
            posterRow(key);
            if (!key.equals("latest") && !key.equals("suggest")) return; // only these two also feed the wheel below
        }
        Section ctx = sections.get("ctx");
        boolean ctxOn = !jf.connected() || rowOn("resume");
        if (!ctxOn) ctx.view.setVisibility(View.GONE);
        else if (ctx.view.getVisibility() == View.GONE) ctx.view.setVisibility(View.VISIBLE);
        int focusCtx = indexOfFocus(ctx);
        if (focusCtx >= 0) foldCard(true);
        ctx.items.removeAllViews();
        featured.clear();
        eveEpisode = null;
        if (!jf.connected()) {
            ctx.label.setText("Jellyfin");
            ctx.items.addView(textCard("Jellyfin verbinden", "Mit deinem Server koppeln", this::connectDialog));
            for (String k : POSTER_ROWS) sections.get(k).view.setVisibility(View.GONE);
            stopRotation();
            heroCurrent = null;
            heroWelcome();
            return;
        }
        // error state in the label (data shown is the saved copy); empty row gets loading tiles or a retry card
        ctx.label.setText("Weiterschauen" + (serverDown ? " · Server nicht erreichbar, gespeicherter Stand" : ""));
        Set<String> seen = new HashSet<>(), nope = blocked();
        List<Jf.Item> mine = new ArrayList<>(), fresh = new ArrayList<>();
        List<Jf.Item> cands = Jf.parse(rowJson.get("resume"));
        int nRes = cands.size();
        cands.addAll(Jf.parse(rowJson.get("next")));
        int n = cands.size();
        String[] cId = new String[n], cSer = new String[n], cDate = new String[n];
        boolean[] cRes = new boolean[n];
        for (int i = 0; i < n; i++) { Jf.Item it = cands.get(i); cId[i] = it.id; cSer[i] = it.seriesId; cDate[i] = it.date; cRes[i] = i < nRes; }
        for (int i : ContinueRow.pick(cId, cSer, cDate, cRes, 16)) { // one per series, the newer of half-watched and next-up wins
            Jf.Item it = cands.get(i);
            seen.add(it.id);
            if (it.seriesId != null) seen.add("s:" + it.seriesId);
            if (ctxOn) ctx.items.addView(mediaCard(it, false, true, null));
            if (!isBlocked(it, nope)) mine.add(it);
            if (eveEpisode == null && it.isEpisode()) eveEpisode = it;
        }
        if (ctxOn && ctx.items.getChildCount() == 0) {
            if (pending > 0) {
                for (int i = 0; i < 4; i++) { // loading: quiet placeholder tiles in the real card size
                    View ph = new View(this);
                    ph.setBackground(Look.box(Look.CARD, Look.R_CARD));
                    ph.setAlpha(.6f);
                    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Look.u(Look.WIDE_W), Look.u(Look.WIDE_H));
                    lp.setMarginEnd(Look.u(Look.GAP));
                    ctx.items.addView(ph, lp);
                }
                ctx.label.setText("Weiterschauen · lädt …");
            } else if (serverDown) {
                ctx.items.addView(textCard("Server nicht erreichbar", "Erneut versuchen", this::refreshJellyfin));
            } else ctx.view.setVisibility(View.GONE); // nothing started: no empty heading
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
        if (key == null) for (int i = 0; i < POSTER_ROWS.length; i++) {
            String k = POSTER_ROWS[i];
            Section s = sections.get(k);
            if (s.items.getChildCount() > 0) { posterRow(k); continue; }
            s.view.setVisibility(View.GONE); // at the start one row every other frame, not all in the first
            ui.postDelayed(() -> { if (s.items.getChildCount() == 0 && !isDestroyed()) posterRow(k); }, 60 + i * 34);
        }
        if (rotating || heroCurrent == null && !pageOpen() && panel == null && turnsWheel(getCurrentFocus())) startRotation(); // also the first titles after connecting
    }

    void posterRow(String key) {
        Section s = sections.get(key);
        int f = indexOfFocus(s);
        if (f >= 0) foldCard(true);
        s.items.removeAllViews();
        List<Jf.Item> list = rowOn(key) ? Jf.parse(rowJson.get(key)) : new ArrayList<>();
        if (key.equals("latest") || key.equals("suggest")) { Set<String> nope = blocked(); list.removeIf(it -> isBlocked(it, nope)); }
        if (key.equals("upcoming")) { Set<String> once = new HashSet<>(); list.removeIf(it -> !once.add(seriesOrId(it))); // each series once
            if (list.size() < 3) list.clear(); } // one or two lonely posters look broken: no row then
        for (Jf.Item it : list) s.items.addView(mediaCard(it, true, true, it.caption != null || it.isSquare() ? it.name : null));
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

    /** lazy: home rows, windowRun loads the picture when the card comes near the screen. `name`: the line under a poster, null = none. */
    View mediaCard(Jf.Item it, boolean poster, boolean lazy, String name) {
        int w = Look.u(it.isSquare() ? Look.SQUARE : poster ? Look.POSTER_W : Look.WIDE_W), h = it.isSquare() ? w : Look.u(poster ? Look.POSTER_H : Look.WIDE_H);
        Tile card = new Tile(this, w, h, Look.R_CARD);
        Jf.Pic pic = poster ? Jf.poster(it, 360) : Jf.landscape(it, 400);
        if (lazy) Img.later(card.image, pic); else Img.into(card.image, pic);
        String left = it.posTicks > 0 && it.runTicks > it.posTicks ? remaining(it) : null, year = it.year > 0 ? String.valueOf(it.year) : null;
        if (!poster) card.caption(it.isEpisode() && it.series != null ? it.series : it.name,
                it.isEpisode() ? it.episodeLabel(" ") + (left != null ? " · " + left : "") : left != null ? left : year);
        else if (name != null && it.isEpisode() && it.series != null && it.caption == null) card.caption(it.series, it.episodeLabel(" "), it.name);
        else if (name != null) card.caption(name, it.caption != null ? it.caption : it.isSquare() ? it.artist : year);
        if (!poster && it.played > 0) card.progress((float) it.played / 100);
        if (poster && "Series".equals(it.type) && it.unplayed > 0) card.count(it.unplayed);
        // name for VoiceView (poster cards show only an image)
        card.setContentDescription(it.isEpisode() && it.series != null ? it.series + ", Staffel " + it.season + ", Folge " + it.episode + ", " + it.name : it.name);
        heroOf.put(card, () -> { stopRotation(); heroItem(it); }); // run by heroRun for whatever is focused when the debounce fires
        card.setTag(it); // the Menu key opens itemMenu for it
        Press.click(card, Look.ZOOM, .94f, () -> openTitle(it));
        return card;
    }

    // ---- detail page (setting "OK auf Titel": 0 = straight to Moonfin, 1 = Detailseite)
    Detail detail;
    View detailPrev;
    int detailBlock;
    boolean detailDirty;

    /** OK on a title card: its detail page when chosen or when no media app is installed (films, series, episodes), else the media app. */
    void openTitle(Jf.Item it) {
        boolean can = "Movie".equals(it.type) || "Series".equals(it.type) || it.isEpisode();
        if ((pref("okDetail", 0) == 1 || mediaApp == null) && can && jf.connected() && detail == null) openDetail(it);
        else openInJellyfin(it);
    }

    void openDetail(Jf.Item it) {
        stopTrailer();
        stopTheme();
        stopRotation();
        ui.removeCallbacks(trailerStart);
        detailPrev = getCurrentFocus();
        ViewGroup content = (ViewGroup) findViewById(android.R.id.content);
        ViewGroup home = (ViewGroup) content.getChildAt(0);
        detailBlock = home.getDescendantFocusability();
        home.setDescendantFocusability(ViewGroup.FOCUS_BLOCK_DESCENDANTS); // focus cannot wander to the page behind
        detail = new Detail(this, jf, new Detail.Host() {
            public void play(Jf.Item x) { openInJellyfin(x); }
            public void remoteTrailer(String url) { openInSmartTube(url); }
            public void flagged(String path, String id, boolean on) {
                if (path.contains("Favorite")) favOver.put(id, on); else playedOver.put(id, on);
                detailDirty = true;
            }
            public boolean motion() { return motionAllowed(); }
            public float trailerVolume() { return TRAILER_VOL[pref("trailerVol", 2)]; }
        });
        content.addView(detail, new FrameLayout.LayoutParams(-1, -1));
        detail.open(it);
        if (mediaApp == null) toast(NO_APP);
    }

    /** Back to the home screen exactly where it was: same focused card, and the rows refresh only if a flag changed. */
    void closeDetail(boolean restoreFocus) {
        Detail d = detail;
        if (d == null) return;
        detail = null;
        ambReturn = false;
        d.release();
        ViewGroup content = (ViewGroup) findViewById(android.R.id.content);
        ((ViewGroup) content.getChildAt(0)).setDescendantFocusability(detailBlock);
        View prev = detailPrev;
        detailPrev = null;
        Runnable gone = () -> content.removeView(d);
        if (restoreFocus && prev != null && prev.isAttachedToWindow()) prev.requestFocus();
        if (motionAllowed()) d.animate().alpha(0f).setDuration(220).setInterpolator(EASE).withEndAction(gone).start(); else gone.run();
        if (detailDirty) { detailDirty = false; refreshJellyfin(); }
    }

    // ---- Jahresrückblick (entry only when Jellyfin has plays; see YearReview for what the numbers mean)
    ReviewView review;
    View reviewPrev;
    int reviewBlock, reviewYear; // reviewYear 0 = no data (no entry)

    /** One cheap request in the background: the entry appears only when something was played. */
    void checkReview() {
        if (!jf.connected()) { reviewYear = 0; return; }
        net.execute(() -> { int y = jf.latestPlayYear(); ui.post(() -> { if (y != reviewYear) { reviewYear = y; if (!pageOpen()) dropPage("settings"); } }); });
    }

    void openReview() {
        if (review != null || reviewYear == 0) return;
        int year = reviewYear;
        stopTrailer();
        stopTheme();
        stopRotation();
        ui.removeCallbacks(trailerStart);
        reviewPrev = getCurrentFocus();
        ViewGroup content = (ViewGroup) findViewById(android.R.id.content);
        ViewGroup home = (ViewGroup) content.getChildAt(0);
        reviewBlock = home.getDescendantFocusability();
        home.setDescendantFocusability(ViewGroup.FOCUS_BLOCK_DESCENDANTS);
        if (panel != null) closePanel(panel, false);
        ReviewView rv = new ReviewView(this, motionAllowed());
        review = rv;
        content.addView(rv, new FrameLayout.LayoutParams(-1, -1));
        if (motionAllowed()) { rv.setAlpha(0f); rv.animate().alpha(1f).setDuration(600).setInterpolator(EASE).start(); }
        loadReview(rv, year);
    }

    void loadReview(ReviewView rv, int year) {
        net.execute(() -> {
            List<YearReview.Card> cards = null;
            try { cards = YearReview.build(jf.played(year), year); } catch (Exception e) { android.util.Log.w("FireFree", "review: " + e); }
            List<YearReview.Card> c = cards;
            ui.post(() -> {
                if (review != rv) return;
                if (c == null) rv.failed("Server nicht erreichbar.", () -> loadReview(rv, year));
                else if (c.isEmpty()) rv.failed("Noch keine Wiedergaben in " + year + ".");
                else rv.setCards(c);
            });
        });
    }

    void closeReview(boolean restoreFocus) {
        ReviewView rv = review;
        if (rv == null) return;
        review = null;
        rv.release();
        ViewGroup content = (ViewGroup) findViewById(android.R.id.content);
        ((ViewGroup) content.getChildAt(0)).setDescendantFocusability(reviewBlock);
        View prev = reviewPrev;
        reviewPrev = null;
        Runnable gone = () -> content.removeView(rv);
        if (restoreFocus && prev != null && prev.isAttachedToWindow()) prev.requestFocus();
        if (motionAllowed()) rv.animate().alpha(0f).setDuration(260).setInterpolator(EASE).withEndAction(gone).start(); else gone.run();
    }

    String mediaApp; // the app titles open in (MediaApp.pick), null = none installed; kept current by updateMediaApp

    /** On every resume, package change and choice. */
    void updateMediaApp() {
        String was = mediaApp;
        mediaApp = MediaApp.pick(prefs.getString("mediaApp", ""), this::installed);
        if (!java.util.Objects.equals(was, mediaApp) && pageLayer != null && !"settings".equals(currentPage)) dropPage("settings"); // its labels name the app
    }

    String appLabel(String pkg, String none) {
        try {
            PackageManager pm = getPackageManager();
            return pm.getApplicationLabel(pm.getApplicationInfo(pkg, 0)).toString();
        } catch (Exception e) { return none; }
    }

    String mediaLabel(String none) { return mediaApp == null ? none : appLabel(mediaApp, none); }

    View mediaRow() {
        List<String> apps = MediaApp.candidates(this::installed), labels = new ArrayList<>();
        labels.add("Automatisch" + (mediaApp == null ? "" : " (" + appLabel(MediaApp.pick("", this::installed), "") + ")"));
        for (String a : apps) labels.add(appLabel(a, a));
        if (apps.isEmpty()) return setRow("Medien-App", "Keine installiert", null, () -> toast(NO_APP));
        return choiceRow("Medien-App", labels.toArray(new String[0]), () -> apps.indexOf(prefs.getString("mediaApp", "")) + 1, n -> {
            prefs.edit().putString("mediaApp", n == 0 ? "" : apps.get(n - 1)).apply();
            updateMediaApp();
        });
    }

    /**
     * Opens the item in the media app: Moonfin 3.x by its link (moonfin://item?id=…&serverId=…&userId=…), Jellyfin by its
     * StartupActivity, Wholphin by extras, any other just starts. Falls back to the Jellyfin app.
     */
    void openInJellyfin(Jf.Item it) {
        if ("MusicVideo".equals(it.type) && ffInstalled()) { gate(() -> openGo("musikvideo", it.id), MediaApp.FIREFREE); return; }
        if (mediaApp == null) {
            boolean can = "Movie".equals(it.type) || "Series".equals(it.type) || it.isEpisode();
            if (detail == null && can && jf.connected()) openDetail(it);
            else toast(NO_APP); // the detail page is open already
            return;
        }
        gate(() -> openItem(it), mediaApp);
    }

    static final String NO_APP = "Zum Abspielen bitte eine Jellyfin-App installieren";

    Intent titleIntent(String app, Jf.Item it) {
        if (MediaApp.FIREFREE.equals(app)) // the own player: its public intent opens the title page
            return new Intent("de.firefree.player.OPEN").setPackage(app).putExtra("id", it.id);
        if (MediaApp.MOONFIN.equals(app)) {
            String sid = jf.prefs.getString("sid", "");
            return new Intent(Intent.ACTION_VIEW, Uri.parse("moonfin://item?id=" + it.id + (sid.isEmpty() ? "" : "&serverId=" + sid) + "&userId=" + jf.user())).setPackage(app);
        }
        if (MediaApp.JELLYFIN.equals(app))
            return new Intent().setClassName(app, "org.jellyfin.androidtv.ui.startup.StartupActivity")
                    .putExtra("ItemId", it.id).putExtra("HideSplash", true).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK);
        if (MediaApp.WHOLPHIN.equals(app))
            return new Intent(Intent.ACTION_VIEW).setClassName(app, app + ".MainActivity").putExtra("itemId", it.id).putExtra("itemType", it.type);
        PackageManager pm = getPackageManager();
        Intent i = pm.getLeanbackLaunchIntentForPackage(app);
        return i != null ? i : pm.getLaunchIntentForPackage(app);
    }

    void openItem(Jf.Item it) {
        if (openIn(mediaApp, it)) return;
        if (MediaApp.JELLYFIN.equals(mediaApp) || !installed(MediaApp.JELLYFIN)) { toast(mediaLabel("Die Medien-App") + " lässt sich nicht öffnen"); return; }
        gate(() -> { if (!openIn(MediaApp.JELLYFIN, it)) toast(mediaLabel("Die Medien-App") + " lässt sich nicht öffnen"); }, MediaApp.JELLYFIN); // another app: its own lock
    }

    boolean openIn(String app, Jf.Item it) {
        try {
            Intent i = titleIntent(app, it).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            if (MediaApp.FIREFREE.equals(app)) startPlayer(i, it); else startActivity(i);
            return true;
        } catch (Exception e) { return false; }
    }

    /** Asks for the server address, checks it (GET /System/Info/Public), then starts Quick Connect. */
    void connectDialog() {
        Panel p = openPanel("Jellyfin verbinden", "Adresse deines Servers");
        EditText in = input("http://192.168.x.x:8096");
        in.setText(jf.server());
        in.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        in.setImeOptions(EditorInfo.IME_ACTION_DONE);
        TextView status = dialogField(p, in, "http oder https; ohne Angabe wird http:// ergänzt.");
        boolean[] busy = {false};
        View next = menuRow("Weiter", null, () -> {
            String u = in.getText().toString().trim();
            if (u.isEmpty() || busy[0]) return;
            busy[0] = true;
            status.setText("Prüfe …");
            net.execute(() -> {
                String err = null, found = null;
                try { found = Jf.probe(u); } catch (Exception e) { err = "Kein Jellyfin-Server unter dieser Adresse erreichbar."; }
                String msg = err, addr = found;
                ui.post(() -> {
                    busy[0] = false;
                    if (msg != null) { status.setText(msg); return; } // the working address and login stay untouched
                    jf.adoptServer(addr); // a different server drops the old token first
                    if (p.showing()) { p.close(); quickConnect(); }
                });
            });
        });
        p.body.addView(next);
        p.rows.add(next);
        panelRow(p, "Abbrechen", null, () -> {});
        in.setOnEditorActionListener((v, a, e) -> { hideKeyboard(); next.requestFocus(); return true; });
        p.focus();
    }

    /** Address of the optional Fire Free service; empty = look for it next to Jellyfin. */
    void svcDialog() {
        Panel p = openPanel("Fire-Free-Server", "Adresse des Dienstes auf deinem NAS");
        EditText in = input("192.168.x.x:8095");
        in.setText(prefs.getString("svcManual", "").replaceAll("/status[.]json$", ""));
        in.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        in.setImeOptions(EditorInfo.IME_ACTION_DONE);
        TextView status = dialogField(p, in, "Leer lassen: wird neben Jellyfin gesucht (Port 8095).");
        boolean[] busy = {false};
        View save = menuRow("Speichern", null, () -> {
            String u = Svc.typed(in.getText().toString());
            if (busy[0]) return;
            if (u.isEmpty() && !in.getText().toString().trim().isEmpty()) { status.setText("Diese Adresse ist nicht gültig."); return; }
            busy[0] = true;
            status.setText("Prüfe …");
            net.execute(() -> {
                boolean ok = u.isEmpty() || Svc.answers(u);
                if (ok) {
                    prefs.edit().putString("svcManual", u).remove("svcUrl").apply();
                    Svc.find(prefs, jf.server());
                }
                ui.post(() -> {
                    busy[0] = false;
                    if (!ok) { status.setText("Dort antwortet kein Fire-Free-Server."); return; }
                    if (p.showing()) p.close();
                    refreshPage();
                });
            });
        });
        p.body.addView(save);
        p.rows.add(save);
        panelRow(p, "Abbrechen", null, () -> {});
        in.setOnEditorActionListener((v, a, e) -> { hideKeyboard(); save.requestFocus(); return true; });
        p.focus();
    }

    void quickConnect() {
        Panel d = openPanel("Jellyfin verbinden", null);
        TextView code = Look.text(this, "…", 40, INK, Look.BOLD);
        code.setLetterSpacing(0.2f);
        code.setPadding(Look.u(Look.S1H), 0, 0, 0);
        TextView hint = Look.text(this, "Öffne Jellyfin am Handy oder im Browser:\nProfil → Quick Connect → diesen Code eingeben", Look.T_BODY, INK2, Look.REGULAR);
        hint.setLineSpacing(0, 1.3f);
        hint.setPadding(Look.u(Look.S1H), Look.u(Look.S1H), Look.u(Look.S1H), Look.u(Look.GAP));
        d.body.addView(code);
        d.body.addView(hint);
        panelRow(d, "Abbrechen", null, () -> {});
        d.focus();
        Runnable fail = () -> { code.setText("Fehler"); hint.setText("Server nicht erreichbar."); };
        net.execute(() -> {
            try {
                JSONObject q = jf.quickConnectStart();
                ui.post(() -> { code.setText(q.optString("Code")); pollQuickConnect(d, q.optString("Secret"), 100, fail); });
            } catch (Exception e) {
                boolean off = "HTTP 401".equals(e.getMessage()) || "HTTP 404".equals(e.getMessage()); // switched off on the server
                ui.post(() -> { if (!d.showing()) return; if (off) { d.close(); passwordDialog(); } else fail.run(); });
            }
        });
    }

    /** Quick Connect is off on the server: name and password instead. */
    void passwordDialog() {
        Panel p = openPanel("Jellyfin verbinden", "Benutzername und Passwort");
        EditText name = input("Benutzername"), pw = input("Passwort");
        name.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        pw.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD); // hides it, also in the line of the keyboard
        name.setImeOptions(EditorInfo.IME_ACTION_DONE);
        pw.setImeOptions(EditorInfo.IME_ACTION_DONE);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, Look.u(Look.CTA));
        lp.bottomMargin = Look.u(Look.S1);
        p.body.addView(name, lp);
        p.rows.add(name);
        TextView status = dialogField(p, pw, "Quick Connect ist auf dem Server aus.");
        boolean[] busy = {false};
        View go = menuRow("Anmelden", null, () -> {
            String u = name.getText().toString().trim(), w = pw.getText().toString();
            if (busy[0]) return;
            if (u.isEmpty()) { status.setText("Bitte Benutzername eingeben"); return; }
            busy[0] = true;
            status.setText("Melde an …");
            net.execute(() -> {
                String err = null;
                try { jf.login(u, w); }
                catch (Exception e) { err = "HTTP 401".equals(e.getMessage()) ? "Name oder Passwort stimmt nicht" : "Anmeldung nicht möglich, bitte später noch einmal"; }
                String msg = err;
                ui.post(() -> {
                    busy[0] = false;
                    if (msg != null) { status.setText(msg); return; }
                    pw.setText("");
                    if (p.showing()) p.close();
                    connected();
                });
            });
        });
        p.body.addView(go);
        p.rows.add(go);
        panelRow(p, "Abbrechen", null, () -> {});
        name.setOnEditorActionListener((v, a, e) -> { hideKeyboard(); pw.requestFocus(); return true; });
        pw.setOnEditorActionListener((v, a, e) -> { hideKeyboard(); go.requestFocus(); return true; });
        p.focus();
    }

    void connected() { toast("Jellyfin verbunden"); checkReview(); applyJellyfin(); refreshJellyfin(); refreshPages(); if (!pageOpen()) focusHome(); }

    /** One short check every 3 s (~5 min), scheduled on the UI handler: the shared `net` thread stays free for the rows. */
    void pollQuickConnect(Panel d, String secret, int left, Runnable fail) {
        if (left <= 0 || !d.showing()) return;
        ui.postDelayed(() -> net.execute(() -> {
            try {
                boolean ok = d.showing() && jf.quickConnectDone(secret);
                ui.post(() -> {
                    if (ok) { d.close(); connected(); } // the pressed "Jellyfin verbinden" card is gone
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

    /** On the Merkliste? An episode counts for its series. */
    boolean isMarked(Jf.Item it) {
        String id = seriesOrId(it);
        if (favOver.containsKey(id)) return favOver.get(id);
        String fav = rowJson.get("fav");
        if (fav != favFrom) { // read once per answer, not at every turn of the wheel
            favFrom = fav;
            favIds.clear();
            for (Jf.Item f : Jf.parse(fav)) favIds.add(f.id);
        }
        return it.isFav || favIds.contains(id);
    }

    String favFrom;
    final Set<String> favIds = new HashSet<>();

    void itemMenu(Jf.Item it) {
        String fid = seriesOrId(it); // you remember the series, not one episode
        boolean fav = isMarked(it);
        boolean seen = playedOver.containsKey(it.id) ? playedOver.get(it.id) : it.isPlayed;
        List<String> labels = new ArrayList<>();
        List<Runnable> acts = new ArrayList<>();
        if (canPlay(it)) {
            labels.add(it.posTicks > 0 ? "Fortsetzen" : "Abspielen");
            acts.add(() -> playItem(it));
            if (it.posTicks > 0 && !"Series".equals(it.type)) { labels.add("Von vorn"); acts.add(() -> gate(() -> playNow(it, 0), mediaApp)); }
            if (pref("okDetail", 0) == 1) { labels.add("In Fire Free öffnen"); acts.add(() -> openInJellyfin(it)); }
        }
        labels.add(fav ? "Von der Merkliste nehmen" : "Merken");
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
                ui.post(() -> { state.put(id, !wasOn); if (heroCurrent != null) heroButtons(heroCurrent); refreshJellyfin(); });
            } catch (Exception e) {
                android.util.Log.w("FireFree", "flag " + path + id + ": " + e);
                ui.post(() -> toast("Nicht gespeichert"));
            }
        });
    }

    // ------------------------------------------------------------------ apps

    Set<String> hidden() { return new HashSet<>(prefs.getStringSet("hidden", Collections.emptySet())); }

    /** Hidden apps that are still installed, package -> name, by name. */
    Map<String, String> hiddenApps() {
        PackageManager pm = getPackageManager();
        Map<String, String> names = new HashMap<>();
        for (String p : hidden())
            try { names.put(p, pm.getApplicationInfo(p, 0).loadLabel(pm).toString()); } catch (PackageManager.NameNotFoundException gone) { }
        List<String> pkgs = new ArrayList<>(names.keySet());
        Collections.sort(pkgs, (a, b) -> names.get(a).compareToIgnoreCase(names.get(b)));
        Map<String, String> out = new LinkedHashMap<>();
        for (String p : pkgs) out.put(p, names.get(p));
        return out;
    }

    /** One OK brings one app back; the list stays open until BACK or until it is empty. */
    void hiddenMenu() {
        Map<String, String> apps = hiddenApps();
        if (apps.isEmpty()) return;
        List<String> pkgs = new ArrayList<>(apps.keySet()), rows = new ArrayList<>(apps.values());
        if (rows.size() > 1) rows.add("Alle einblenden");
        Panel p = openPanel("Ausgeblendete Apps", "Welche App soll zurück?", true); // in the middle: beside a tile it would jump with every app that returns
        for (int i = 0; i < rows.size(); i++) {
            int w = i;
            panelRow(p, rows.get(i), null, () -> {
                Set<String> h = hidden();
                if (w < pkgs.size()) h.remove(pkgs.get(w)); else h.clear();
                prefs.edit().putStringSet("hidden", h).apply();
                loadApps();
                refreshPage();
                ui.post(this::hiddenMenu); // after refreshPage has put the focus back on the page
            });
        }
        p.focus();
    }

    List<String> favorites() {
        String s = prefs.getString("favs", null);
        List<String> out = new ArrayList<>(Arrays.asList(s == null ? DEFAULT_FAVS : TextUtils.split(s, ",")));
        if (s == null && mediaApp != null) out.add(0, mediaApp);
        return out;
    }

    void loadApps() {
        appsStale = false;
        ffRow();
        updateMediaApp();
        int run = ++appsRun;
        if (!allApps.isEmpty()) { showApps(findApps()); return; }
        long at = lastInput;
        new Thread(() -> { // start: reading every app's name opens its resources, up to half a second
            Map<String, ResolveInfo> found = findApps();
            ui.post(() -> {
                if (run != appsRun || isDestroyed()) return;
                showApps(found);
                if (lastInput == at && !pageOpen() && panel == null) focusHome(); // no key yet: the first tile, as always
            });
        }).start();
    }

    int appsRun;
    static final Map<String, String> LABELS = new java.util.concurrent.ConcurrentHashMap<>();

    static String label(PackageManager pm, ResolveInfo ri) { return LABELS.computeIfAbsent(ri.activityInfo.packageName, p -> ri.loadLabel(pm).toString()); }

    /** All apps with a start entry, their names read ahead. Any thread. */
    Map<String, ResolveInfo> findApps() {
        PackageManager pm = getPackageManager();
        Map<String, ResolveInfo> apps = new LinkedHashMap<>();
        for (String cat : new String[] {Intent.CATEGORY_LEANBACK_LAUNCHER, Intent.CATEGORY_LAUNCHER}) {
            for (ResolveInfo ri : pm.queryIntentActivities(new Intent(Intent.ACTION_MAIN).addCategory(cat), 0)) {
                String p = ri.activityInfo.packageName;
                if (p.equals(getPackageName()) || p.equals(HomeService.AMAZON_HOME) || apps.containsKey(p)) continue;
                if (systemStub(ri.activityInfo)) continue;
                apps.put(p, ri); // leanback entry first: it carries the TV banner
                label(pm, ri);
            }
        }
        return apps;
    }

    void showApps(Map<String, ResolveInfo> apps) {
        PackageManager pm = getPackageManager();
        Set<String> hidden = hidden();
        List<ResolveInfo> ordered = new ArrayList<>();
        for (String f : favorites()) { ResolveInfo ri = apps.remove(f); if (ri != null && !hidden.contains(f)) ordered.add(ri); }
        List<ResolveInfo> rest = new ArrayList<>();
        Map<ResolveInfo, String> label = new HashMap<>();
        for (ResolveInfo ri : apps.values())
            if (!hidden.contains(ri.activityInfo.packageName)) { rest.add(ri); label.put(ri, label(pm, ri)); }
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

    // shortcut: keyed by package only; an app update with a new picture shows it after the launcher restarts
    static final Map<String, Bitmap> ART = new HashMap<>();
    // apps whose TV banner looks worse than their icon: they get the icon tile
    static final Set<String> ICON_ART = new HashSet<>(Arrays.asList(MediaApp.MOONFIN, "org.smarttube.stable", "org.smarttube.beta"));

    /** App tile: its picture over the whole surface. The name is only said (screen reader) and stands over the app's menu. */
    View appCard(ResolveInfo ri) {
        PackageManager pm = getPackageManager();
        ActivityInfo ai = ri.activityInfo;
        String name = label(pm, ri);
        Tile v = new Tile(this, appW, tileH, Look.R_CARD);
        v.setTag(ri);
        v.setContentDescription(name);
        Bitmap ready = ART.get(ai.packageName);
        if (ready != null) v.image.set(ready, false);
        else Img.POOL.execute(() -> { // decoded and baked off the main thread
            Bitmap b = tileArt(pm, ai, hiResIcon(pm, ai), appW, tileH);
            b.prepareToDraw(); // to the GPU now, not while the row glides
            ui.post(() -> { ART.put(ai.packageName, b); v.image.set(b, false); });
        });
        Press.click(v, Look.ZOOM, .94f, () -> launch(ai.packageName));
        v.setOnLongClickListener(x -> { Press.up(x); appMenu(ri); return true; }); // long OK: the dip ends, the menu opens
        return v;
    }

    /** The picture of a tile, with a fine edge: a black banner would have no outline on the black page. */
    static Bitmap tileArt(PackageManager pm, ActivityInfo ai, Drawable icon, int w, int h) {
        Bitmap out = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
        Canvas c = new Canvas(out);
        drawArt(c, pm, ai, icon, w, h);
        Paint edge = new Paint(Paint.ANTI_ALIAS_FLAG);
        edge.setStyle(Paint.Style.STROKE);
        edge.setColor(0x1FFFFFFF);
        edge.setStrokeWidth(2);
        float r = Look.u(Look.R_CARD);
        c.drawRoundRect(1, 1, w - 1, h - 1, r - 1, r - 1, edge);
        return out;
    }

    /**
     * Tile picture baked once at tile size: the app's TV banner (android:banner, highest density) cropped to fill,
     * else its icon. Off the main thread.
     */
    static void drawArt(Canvas c, PackageManager pm, ActivityInfo ai, Drawable icon, int w, int h) {
        Drawable banner = null;
        // the hand-made ICON_ART list is only a fallback: bad banners are recognised automatically (badBanner)
        int res = ICON_ART.contains(ai.packageName) ? 0 : ai.banner != 0 ? ai.banner : ai.applicationInfo.banner;
        if (res != 0) {
            try {
                banner = pm.getResourcesForApplication(ai.applicationInfo).getDrawableForDensity(res, TileArt.bannerDpi(w), null);
            } catch (Exception ignored) {}
        }
        if (banner != null && !bannerIsBad(banner)) {
            int[] r = TileArt.bannerRect(banner.getIntrinsicWidth(), banner.getIntrinsicHeight(), w, h);
            Bitmap b = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
            Canvas bc = new Canvas(b);
            bc.drawColor(Color.BLACK); // under a banner with clear parts
            banner = copyOf(banner);
            banner.setBounds(r[0], r[1], r[2], r[3]);
            banner.draw(bc);
            int[] px = new int[w * h], edge = new int[2 * (w + h)];
            b.getPixels(px, 0, w, 0, 0, w, h);
            int n = 0;
            for (int x = 0; x < w; x++) { edge[n++] = px[x]; edge[n++] = px[(h - 1) * w + x]; }
            for (int y = 0; y < h; y++) { edge[n++] = px[y * w]; edge[n++] = px[y * w + w - 1]; }
            int grey = TileArt.greyEdge(edge);
            if (grey != 0) {
                for (int i = 0; i < px.length; i++) px[i] = TileArt.onBlack(px[i], grey);
                b.setPixels(px, 0, w, 0, 0, w, h);
            }
            c.drawBitmap(b, 0, 0, null);
            return;
        }
        drawIcon(c, icon, w, h);
    }

    /**
     * Every icon in one manner: its bare symbol, cut to what is visible and brought to one height, on a calm dark shade of its own colour, or on black if it has none.
     * One that is nothing without its background (dark symbol, photo, plate) keeps it, as a rounded square of one size.
     */
    static void drawIcon(Canvas c, Drawable icon, int w, int h) {
        int n = 192, back = 0;
        Bitmap b = Bitmap.createBitmap(n, n, Bitmap.Config.ARGB_8888);
        Canvas bc = new Canvas(b);
        Drawable under = null, d = copyOf(icon);
        if (android.os.Build.VERSION.SDK_INT >= 26 && icon instanceof android.graphics.drawable.AdaptiveIconDrawable) {
            android.graphics.drawable.AdaptiveIconDrawable ad = (android.graphics.drawable.AdaptiveIconDrawable) icon;
            under = copyOf(ad.getBackground());
            if (ad.getForeground() != null) d = copyOf(ad.getForeground());
            if (under != null) back = edgeColor(under);
        }
        int[] r = under != null ? new int[] {0, 0, n, n} : TileArt.fitRect(d.getIntrinsicWidth(), d.getIntrinsicHeight(), n, n, n);
        d.setBounds(r[0], r[1], r[2], r[3]);
        d.draw(bc);
        int[] px = new int[n * n], box = {n, n, 0, 0};
        b.getPixels(px, 0, n, 0, 0, n, n);
        int plain = under == null ? edgeColor(icon) : back;
        boolean onWhite = Color.alpha(plain) > 0 && Math.min(Color.red(plain), Math.min(Color.green(plain), Color.blue(plain))) > 200;
        if (onWhite) { // drawn for a white plate: the white goes, black writing turns white
            for (int i = 0; i < px.length; i++) px[i] = TileArt.offWhite(px[i], under == null);
            b.setPixels(px, 0, n, 0, 0, n, n);
        }
        long light = 0, seen = 0, top = 0;
        for (int i = 0; i < px.length; i++) {
            if (Color.alpha(px[i]) < 60) continue;
            int x = i % n, y = i / n;
            box[0] = Math.min(box[0], x); box[1] = Math.min(box[1], y); box[2] = Math.max(box[2], x + 1); box[3] = Math.max(box[3], y + 1);
            light += Color.red(px[i]) * 3 + Color.green(px[i]) * 6 + Color.blue(px[i]);
            top += Math.max(Color.red(px[i]), Math.max(Color.green(px[i]), Color.blue(px[i])));
            seen++;
        }
        boolean plate = seen == 0 || light / seen < 700 && plain != 0 && !onWhite || seen > n * n * .8 || under == null && plain != 0 && !onWhite; // 2550 = white
        float[] hsv = new float[3], own = new float[3];
        Color.colorToHSV(vividColor(new android.graphics.drawable.BitmapDrawable(null, b)), hsv);
        if (back != 0) { Color.colorToHSV(back, own); if (own[1] > hsv[1]) hsv = own; } // white symbol on a colour: that colour
        boolean deep = !plate && light / seen < 1000; // a dark colour alone would sink into its own shade
        float sat = hsv[1] < .15f || deep || hsv[0] > 180 && hsv[0] < 230 ? 0 : Math.min(.75f, hsv[1]); // a dark shade of blue reads as grey on the TV
        boolean black = sat == 0 || seen > 0 && light / seen < 700 && !plate;
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
        p.setDither(true);
        if (black) c.drawColor(Color.BLACK);
        else {
            p.setShader(new android.graphics.LinearGradient(0, 0, w, h, Color.HSVToColor(new float[] {hsv[0], sat, .36f}), Color.HSVToColor(new float[] {hsv[0], sat, .17f}), android.graphics.Shader.TileMode.CLAMP));
            c.drawRect(0, 0, w, h, p);
        }
        p.setShader(null);
        if (!plate) {
            float t = black ? TileArt.lift((int) (top / seen)) : 0;
            if (t > 0) p.setColorFilter(new android.graphics.ColorMatrixColorFilter(new float[] {1 - t, 0, 0, 0, 255 * t, 0, 1 - t, 0, 0, 255 * t, 0, 0, 1 - t, 0, 255 * t, 0, 0, 0, 1, 0}));
            float bw = box[2] - box[0], bh = box[3] - box[1], s = Math.min(h * .5f / bh, w * .6f / bw);
            c.drawBitmap(b, new android.graphics.Rect(box[0], box[1], box[2], box[3]), new android.graphics.RectF((w - bw * s) / 2, (h - bh * s) / 2, (w + bw * s) / 2, (h + bh * s) / 2), p);
            return;
        }
        float side = h * .6f;
        android.graphics.RectF at = new android.graphics.RectF((w - side) / 2, (h - side) / 2, (w + side) / 2, (h + side) / 2);
        if (under != null) { // both layers; of their 108 dp the middle 72 are the icon
            Bitmap whole = Bitmap.createBitmap(n, n, Bitmap.Config.ARGB_8888);
            Canvas wc = new Canvas(whole);
            for (Drawable l : new Drawable[] {under, d}) { l.setBounds(-n / 4, -n / 4, n + n / 4, n + n / 4); l.draw(wc); }
            b = whole;
        }
        android.graphics.BitmapShader sh = new android.graphics.BitmapShader(b, android.graphics.Shader.TileMode.CLAMP, android.graphics.Shader.TileMode.CLAMP);
        android.graphics.Matrix m = new android.graphics.Matrix();
        m.setScale(side / n, side / n);
        m.postTranslate(at.left, at.top);
        sh.setLocalMatrix(m);
        p.setShader(sh);
        c.drawRoundRect(at, side * .22f, side * .22f, p);
    }

    static Drawable copyOf(Drawable d) { // the shared picture keeps its bounds
        return d == null ? null : d.getConstantState() != null ? d.getConstantState().newDrawable().mutate() : d;
    }

    /** Samples the banner at 64 x 36 and asks TileArt whether the icon tile would look better (wrong aspect, tiny, empty, small logo on a white plate). */
    static boolean bannerIsBad(Drawable shared) {
        int bw = shared.getIntrinsicWidth(), bh = shared.getIntrinsicHeight();
        int nativeW = shared instanceof android.graphics.drawable.BitmapDrawable ? ((android.graphics.drawable.BitmapDrawable) shared).getBitmap().getWidth() : 0;
        if (bw <= 0 || bh <= 0 || !TileArt.fillsTile(bw, bh)) return true;
        Drawable d = copyOf(shared);
        Bitmap b = Bitmap.createBitmap(64, 36, Bitmap.Config.ARGB_8888);
        d.setBounds(0, 0, 64, 36);
        d.draw(new Canvas(b));
        int[] edge = new int[2 * (64 + 36)];
        int n = 0;
        for (int x = 0; x < 64; x++) { edge[n++] = b.getPixel(x, 0); edge[n++] = b.getPixel(x, 35); }
        for (int y = 0; y < 36; y++) { edge[n++] = b.getPixel(0, y); edge[n++] = b.getPixel(63, y); }
        long er = 0, eg = 0, eb = 0, ea = 0;
        for (int p : edge) { er += Color.red(p); eg += Color.green(p); eb += Color.blue(p); ea += Color.alpha(p); }
        int cr = (int) (er / n), cg = (int) (eg / n), cb = (int) (eb / n);
        int pale = 0;
        for (int p : edge) if (Color.alpha(p) > 200 && Math.min(Color.red(p), Math.min(Color.green(p), Color.blue(p))) > 150) pale++;
        boolean lightFlat = pale > n * .9; // white or silver, also with a pattern
        int clear = 0, opaque = 0, differs = 0;
        for (int x = 0; x < 64; x++) for (int y = 0; y < 36; y++) {
            int p = b.getPixel(x, y);
            if (Color.alpha(p) < 40) { clear++; continue; }
            opaque++;
            if (Math.abs(Color.red(p) - cr) + Math.abs(Color.green(p) - cg) + Math.abs(Color.blue(p) - cb) > 60) differs++;
        }
        b.recycle();
        return TileArt.badBanner(bw, bh, nativeW, clear / (64 * 36.0), opaque == 0 ? 0 : differs / (64 * 36.0), lightFlat);
    }

    /** Colour of an icon's own opaque background (sampled inside its edges), or 0 if the icon is transparent there. */
    static int edgeColor(Drawable shared) {
        Drawable d = copyOf(shared);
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
        Drawable d = copyOf(shared);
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
        Drawable d = copyOf(shared);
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
        gate(() -> launchNow(pkg), pkg);
    }

    void launchNow(String pkg) {
        prefs.edit().putString("lastApp", pkg).apply();
        PackageManager pm = getPackageManager();
        Intent i = pm.getLeanbackLaunchIntentForPackage(pkg);
        if (i == null) i = pm.getLaunchIntentForPackage(pkg);
        if (i == null) return;
        if (MediaApp.FIREFREE.equals(pkg)) i = new Intent("de.firefree.player.OPEN").setPackage(pkg).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK); // its own pages again, not the title the launcher opened last
        if (HomeService.STORE.equals(pkg)) HomeService.storeUntil = System.currentTimeMillis() + HomeService.STORE_MS;
        if (MediaApp.FIREFREE.equals(pkg)) startPlayer(i, null); else startActivity(i);
    }

    // ---- the way into the player and back
    Cover cover;
    final Runnable coverLate = () -> { if (resumed) uncover(true); }; // the player never came

    /** Starts the player at once; meanwhile the pressed card grows over the screen. `what` = the title or the part of the app, null = the app itself. */
    void startPlayer(Intent i, Object what) {
        if (!motionAllowed()) { startActivity(i); return; }
        View f = getCurrentFocus();
        Object tag = f instanceof Tile ? f.getTag() : null; // only the card of what opens; after a switch-on or from a button there is none
        Jf.Item it = what instanceof Jf.Item ? (Jf.Item) what : null;
        boolean own = what instanceof String ? what.equals(tag) : it == null ? tag instanceof ResolveInfo && MediaApp.FIREFREE.equals(((ResolveInfo) tag).activityInfo.packageName)
                : tag instanceof Jf.Item && it.id.equals(((Jf.Item) tag).id);
        Jf.Pic art = it == null ? null : Jf.backdrop(it, 1280);
        Cover c = new Cover(this, own ? (Tile) f : null, what != null, art == null ? null : Img.MEM.get(art.url + "|s"));
        uncover(false);
        startActivity(i, android.app.ActivityOptions.makeCustomAnimation(this, R.anim.player_in, R.anim.hold).toBundle()); // fails: the caller goes on, nothing is covered
        cover = c;
        ((ViewGroup) findViewById(android.R.id.content)).addView(c, new FrameLayout.LayoutParams(-1, -1));
        c.open();
        ui.postDelayed(coverLate, 1000);
    }

    /** Back from the player (or it never came): the launcher appears out of black. */
    void uncover(boolean fade) {
        Cover c = cover;
        if (c == null) return;
        cover = null;
        ui.removeCallbacks(coverLate);
        Runnable gone = () -> ((ViewGroup) findViewById(android.R.id.content)).removeView(c);
        if (fade && motionAllowed()) c.animate().alpha(0f).setDuration(Look.PAGE_MS).setInterpolator(EASE).withEndAction(gone).start(); else gone.run();
    }

    void appMenu(ResolveInfo ri) {
        String pkg = ri.activityInfo.packageName;
        List<String> favs = favorites();
        boolean fav = favs.contains(pkg), locked = isLocked(pkg);
        List<String> opts = new ArrayList<>(Arrays.asList(fav ? "Aus Favoriten entfernen" : "Zu Favoriten (nach vorne)", "Ausblenden"));
        if (fav) { opts.add("Nach links"); opts.add("Nach rechts"); }
        opts.add(locked ? "Entsperren" : "Mit PIN sperren");
        if (!hiddenApps().isEmpty()) opts.add("Ausgeblendete Apps");
        opts.add("Deinstallieren");
        menu(String.valueOf(ri.loadLabel(getPackageManager())), null, opts, null, which -> {
                    String o = opts.get(which);
                    if (which == 0) {
                        if (fav) favs.remove(pkg); else favs.add(pkg);
                        prefs.edit().putString("favs", TextUtils.join(",", favs)).apply();
                    } else if (which == 1) {
                        Set<String> h = hidden();
                        h.add(pkg);
                        prefs.edit().putStringSet("hidden", h).apply();
                    } else if (o.equals("Deinstallieren")) {
                        gate(() -> startActivity(new Intent(Intent.ACTION_DELETE, Uri.parse("package:" + pkg))), pkg); // a locked app is not removed without the PIN
                    } else if (o.startsWith("Nach ")) {
                        moveFavorite(favs, pkg, o.equals("Nach links") ? -1 : 1);
                    } else if (o.equals("Ausgeblendete Apps")) {
                        hiddenMenu();
                        return;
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

    TextView groupLabel(String s) {
        TextView t = Look.text(this, s, Look.T_CAPTION, Look.INK3, Look.BOLD);
        t.setAllCaps(true);
        t.setLetterSpacing(.06f);
        t.setPadding(Look.u(Look.S0), Look.u(Look.S3), 0, Look.u(Look.S1));
        return t;
    }

    List<View> fireTvCards() {
        List<View> out = new ArrayList<>();
        for (String[] e : SETTINGS) {
            out.add(setRow(e[0], e[1], null, () -> {
                try {
                    Intent i = e[2] == null ? new Intent(android.provider.Settings.ACTION_SETTINGS) : new Intent().setClassName(SET, SET + e[2]);
                    if (e[2] == null) HomeService.allowAmazonUntil = System.currentTimeMillis() + 4000;
                    startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                } catch (Exception ex) {
                    toast(e[0] + " lässt sich nicht öffnen");
                }
            }));
        }
        out.add(choiceCard("Sprachtaste", "voiceKey", new String[] {"Fire Free", "Alexa"}, 0));
        return out;
    }

    /** One settings row like the player's: title left (with an optional note), then `end` (a value and arrow, or a switch). */
    LinearLayout settingsRow(String title, String desc, Runnable click) {
        LinearLayout r = new LinearLayout(this);
        r.setGravity(Gravity.CENTER_VERTICAL);
        r.setMinimumHeight(Look.u(44));
        r.setPadding(Look.u(Look.GAP), Look.u(Look.S1), Look.u(Look.GAP), Look.u(Look.S1));
        r.setBackground(Look.box(Look.CARD, Look.R_CARD));
        LinearLayout left = new LinearLayout(this);
        left.setOrientation(LinearLayout.VERTICAL);
        left.addView(Look.line(this, title, Look.T_BODY, INK, Look.MEDIUM));
        if (desc != null) left.addView(Look.text(this, desc, Look.T_CAPTION, Look.INK3, Look.REGULAR), below(-2, 3));
        r.addView(left, new LinearLayout.LayoutParams(0, -2, 1f));
        Look.focus(r, Look.R_CARD, 1f);
        Press.click(r, 1f, .97f, click);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Look.u(Look.SET_W), -2);
        lp.bottomMargin = Look.u(Look.S0);
        r.setLayoutParams(lp);
        return r;
    }

    /** Title, value (child 1), arrow. */
    LinearLayout setRow(String title, String value, String desc, Runnable click) {
        LinearLayout r = settingsRow(title, desc, click);
        TextView v = Look.line(this, value, Look.T_META, Look.INK3, Look.REGULAR);
        v.setMaxWidth(Look.u(260)); // a long value never pushes the title out of the row
        LinearLayout.LayoutParams lv = new LinearLayout.LayoutParams(-2, -2);
        lv.leftMargin = Look.u(Look.GAP);
        r.addView(v, lv);
        LinearLayout.LayoutParams lc = new LinearLayout.LayoutParams(Look.u(16), Look.u(16));
        lc.leftMargin = Look.u(Look.S0);
        r.addView(Look.icon(this, Look.Icon.CHEVRON, 16, Look.INK3), lc);
        return r;
    }

    /** Title and switch; the switch turns in place, `set` stores and applies. */
    View switchRow(String title, boolean on, java.util.function.Consumer<Boolean> set) {
        Switch sw = new Switch(this, on);
        LinearLayout r = settingsRow(title, null, () -> { sw.set(!sw.on); set.accept(sw.on); sw.say(title); });
        sw.row = r;
        sw.say(title);
        r.addView(sw, new LinearLayout.LayoutParams(Look.u(44), Look.u(24)));
        return r;
    }

    static final class Switch extends View {
        final android.graphics.Paint p = new android.graphics.Paint(android.graphics.Paint.ANTI_ALIAS_FLAG);
        boolean on;
        float at; // 0 off .. 1 on
        View row;

        Switch(Context c, boolean on) { super(c); this.on = on; at = on ? 1 : 0; }

        void say(String title) { row.setContentDescription(title + ", " + (on ? "An" : "Aus")); }

        void set(boolean b) {
            on = b;
            ValueAnimator v = ValueAnimator.ofFloat(at, b ? 1 : 0).setDuration(Look.FOCUS_MS);
            v.addUpdateListener(a -> { at = (float) a.getAnimatedValue(); invalidate(); });
            v.start();
        }

        @Override protected void onDraw(Canvas c) {
            float w = getWidth(), h = getHeight(), pad = h * .12f, k = h / 2 - pad;
            p.setColor(Look.mix(0xFF3A3A3E, 0xFFFFFFFF, at));
            c.drawRoundRect(0, 0, w, h, h / 2, h / 2, p);
            p.setColor(Look.mix(0xFFB0B0B0, 0xFF000000, at));
            c.drawCircle(h / 2 + (w - h) * at, h / 2, k, p);
        }
    }

    // ---- the settings: a short first page, one short list behind each of its rows
    static final String[] GROUPS = {"Fire TV", "Startseite", "Trailer und Ton", "Anzeige", "Ruhemodus", "Apps", "Konto und Update"};
    String setGroup, setFrom; // the open group (null = first page), the one just left

    List<View> groupCards(String group) {
        switch (group) {
            case "Fire TV": return fireTvCards();
            case "Startseite": return homeCards();
            case "Trailer und Ton": return trailerCards();
            case "Anzeige": return displayCards();
            case "Ruhemodus": return quietCards();
            case "Apps": return appCards();
            default: return accountCards();
        }
    }

    /** Into a group, or back (null) to the first page and the row it was opened from. */
    void openGroup(String group) {
        setFrom = setGroup;
        setGroup = group;
        View old = pageBodies.remove("settings");
        pageFirst.remove("settings");
        openPage("settings", true);
        View to = pageFirst.get("settings");
        old.setAlpha(0f); // keeps the focus until the new list has it, else the focus would jump into the bar
        ui.post(() -> {
            to.requestFocus();
            pageLayer.removeView(old);
        });
    }

    List<View> homeCards() {
        List<View> out = new ArrayList<>();
        String[] onOff = {"An", "Aus"};
        String[][] rows = {{"Weiterschauen", "resume"}, {"Neu auf dem Server", "latest"}, {"Vorschläge für dich", "suggest"}, {"Musik für dich", "music"},
                {"Fire Free", "ff"}, {"Serienabend und Sonntagmorgen", "eve"}, {"Filmreihen", "sets"}, {"Merkliste", "fav"}, {"Zuletzt gehört", "musicRecent"}, {"Oft gehört", "musicTop"}};
        for (String[] r : rows) if (!r[1].equals("ff") && !r[1].equals("eve") || ffInstalled()) out.add(choiceCard(r[0], "hide_" + r[1], onOff, 0));
        out.add(choiceCard("Jetzt läuft", "hide_now", onOff, 0));
        out.add(choiceCard("Demnächst", "hide_upcoming", onOff, 0));
        out.add(choiceCard("Filmabend", "fa_on", new String[] {"An", "Aus"}, 0));
        out.add(choiceCard("Musikvideo-Kanal", "mv_on", new String[] {"An", "Aus"}, 0));
        if (jf.hasMusicVideos() && !ffInstalled()) out.add(genreCard("mvGenre", "Musikvideos: Genre", true));
        out.add(groupLabel("Vorschlagsrad"));
        out.add(toggleCard("Titel automatisch wechseln", "autoRotate"));
        out.add(choiceCard("Zeigt", "wheelSource", new String[] {"Alles", "Weiterschauen", "Neu & Vorschläge", "Ungesehene Filme"}, 0));
        out.add(choiceCard("Anzahl Titel", "wheelSize", new String[] {"4", "8", "12"}, 2));
        out.add(choiceCard("Wechselt", "rotateSec", new String[] {"alle 5 s", "alle 8 s", "alle 12 s", "alle 20 s"}, 1));
        out.add(choiceCard("Neu mischen", "shuffleMin", new String[] {"alle 15 Min", "alle 30 Min", "stündlich", "nie"}, 1));
        int n = blocked().size();
        if (n > 0) out.add(setRow("Gesperrte Titel", n + " wieder zulassen", "Zeigt alle mit „Nicht mehr vorschlagen“ gesperrten Titel wieder an.", () -> {
            prefs.edit().remove("nosuggest").apply();
            applyJellyfin();
            refreshPage();
        }));
        out.add(groupLabel("Überraschungsfilm"));
        out.add(setRow("Überrasch mich", "Zufälligen Film öffnen", null, this::surprise));
        out.add(choiceCard("Überraschungsfilm: Länge", "surpriseLen", new String[] {"Egal", "Kurz", "Normal", "Lang"}, 0));
        out.add(genreCard("surpriseGenre", "Überraschungsfilm: Genre"));
        out.add(groupLabel("Suche"));
        out.add(choiceCard("Musik in der Suche", "hide_searchMusic", onOff, 0));
        out.add(choiceCard("Letzte Suchen", "hide_recent", onOff, 0));
        out.add(choiceCard("Genres in der Suche", "hide_genres", onOff, 0));
        return out;
    }

    List<View> trailerCards() {
        List<View> out = new ArrayList<>();
        out.add(toggleCard("Trailer abspielen", "autoTrailer"));
        out.add(choiceCard("Trailer startet nach", "trailerDelay", new String[] {"3 s", "5 s", "6 s", "8 s"}, 2));
        out.add(choiceCard("Trailer-Lautstärke", "trailerVol", new String[] {"Stumm", "Leise", "Normal"}, 2));
        out.add(toggleCard("Titelmusik", "themeMusic"));
        out.add(choiceCard("Titelmusik-Lautstärke", "themeVol", new String[] {"Leise", "Mittel", "Laut"}, 1));
        return out;
    }

    List<View> displayCards() {
        List<View> out = new ArrayList<>();
        String[] onOff = {"An", "Aus"};
        out.add(choiceCard("Uhr", "clock", new String[] {"24 Stunden", "12 Stunden"}, 0));
        out.add(choiceCard("Datenrate", "showRate", onOff, 0));
        out.add(choiceCard("Wetter", "wxOn", new String[] {"Aus", "An"}, 0));
        out.add(setRow("Wetter-Ort", prefs.getString("wxCity", "").isEmpty() ? "Nicht gesetzt" : prefs.getString("wxCity", ""), null, this::cityDialog));
        out.add(choiceCard("Tageszeit-Startseite", "tod", new String[] {"Aus", "An"}, 0));
        out.add(choiceCard("Karten ausklappen", "cardInfo", onOff, 0));
        out.add(choiceCard("OK auf Titel", "okDetail", new String[] {mediaApp == null ? "Direkt öffnen" : "Direkt " + mediaLabel(""), "Detailseite"}, 0));
        if (reviewYear > 0) out.add(setRow("Jahresrückblick", String.valueOf(reviewYear), null, this::openReview));
        return out;
    }

    List<View> quietCards() {
        List<View> out = new ArrayList<>();
        String[] onOff = {"An", "Aus"};
        out.add(choiceCard("Startet nach", "ambientMin", new String[] {"Aus", "2 Min", "5 Min", "10 Min", "30 Min"}, 2));
        out.add(choiceCard("Zeigt", "ambientMode", new String[] {"Uhr + Karten", "Nur Uhr"}, 0));
        out.add(choiceCard("Farben aus dem Bild", "accentImg", onOff, 0));
        out.add(choiceCard("Wetter", "amb_wx", onOff, 0));
        out.add(choiceCard("Läuft gerade", "amb_now", onOff, 0));
        out.add(choiceCard("Als Nächstes", "amb_next", onOff, 0));
        out.add(choiceCard("Neu in deiner Bibliothek", "amb_new", onOff, 0));
        out.add(choiceCard("Musik mit Liedtext", "amb_music", onOff, 0));
        if (!Svc.url.isEmpty()) out.add(choiceCard("Server-Status", "amb_stats", onOff, 0));
        out.add(setRow("Termine", calUrl().isEmpty() ? "Aus" : "Eingerichtet", "Die nächsten Termine und die Müllabfuhr aus deinem Kalender.", this::calDialog));
        out.add(setRow("Jetzt starten", "", null, () -> showAmbient(false)));
        return out;
    }

    List<View> appCards() {
        List<View> out = new ArrayList<>();
        out.add(choiceCard("Zuletzt benutzte Apps zuerst", "usageFirst", new String[] {"Aus", pref("usageFirst", 0) == 1 && !usageAllowed() ? "An, kein Zugriff" : "An"}, 0));
        int n = hiddenApps().size();
        if (n > 0) out.add(setRow("Ausgeblendete Apps", n == 1 ? "1 App" : n + " Apps", "Holt einzelne Apps zurück oder alle auf einmal.", this::hiddenMenu));
        out.add(setRow("App-Sperre", hasPin() ? prefs.getStringSet("locked", Collections.emptySet()).size() + " Apps gesperrt" : "PIN festlegen", null, this::pinMenu));
        out.add(mediaRow());
        out.add(choiceCard("Nach dem Einschalten", "bootApp", new String[] {"Nichts öffnen", mediaLabel("Medien-App"), "SmartTube", "Letzte App"}, 0));
        return out;
    }

    List<View> accountCards() {
        List<View> out = new ArrayList<>();
        out.add(updateRow());
        out.add(choiceCard("Nach Updates suchen", "updCheck", new String[] {"Täglich", "Aus"}, 0));
        out.add(setRow("Fire-Free-Server", Svc.url.isEmpty() ? "nicht gefunden" : Svc.host(), "Optionaler Dienst auf dem NAS: Server-Karte, Wörter zum Mitlesen, eigene Updates. Wird neben Jellyfin gesucht oder hier eingetragen.", this::svcDialog));
        if (jf.connected()) out.add(setRow("Jellyfin abmelden", "Server trennen", "Fire Free vergisst die Anmeldung. Die Jellyfin-App selbst bleibt angemeldet.", () ->
                menu("Jellyfin abmelden?", null, Arrays.asList("Abbrechen", "Abmelden"), null, w -> { // one stray OK must not cost the login
                    if (w != 1) return;
                    jf.logout();
                    applyJellyfin();
                    refreshPages();
                })));
        else out.add(setRow("Jellyfin verbinden", "Server koppeln", null, this::connectDialog));
        out.add(setRow("Fire Free deinstallieren", "", "Entfernt Fire Free vom Fire TV. Danach führt die Home-Taste wieder zu Amazons Startseite.", () -> {
            Runnable go = () -> startActivity(new Intent(Intent.ACTION_DELETE, Uri.parse("package:" + getPackageName()))); // Fire OS asks once more
            menu("Fire Free deinstallieren?", "Einstellungen, Anmeldung und PIN werden gelöscht.", java.util.Arrays.asList("Abbrechen", "Deinstallieren"), java.util.Arrays.asList((String) null, null),
                    w -> { if (w == 1) { if (hasPin()) askPin("PIN", go); else go.run(); } });
        }));
        return out;
    }

    // ------------------------------------------------------------------ idle screen (Ruhemodus) and quick menu

    long lastInput, ambientClosed;
    boolean ambientOn, sleepAmbient, ambientBlack, ambLoop;
    FrameLayout ambient;
    View ambBox, ambLine;
    Aurora aurora;
    MusicStage music; // cover + lyrics while this user plays music
    LinearLayout ambLeft, ambCol, ambWxCard, ambDays, ambCalCard, ambHouse, ambNowCard, ambNewCard, ambStatCard;
    TextView ambTime, ambDate, ambTemp, ambWxWord, ambWxRange, ambNowLabel, ambNowTitle, ambNowSub, ambStatRun, ambStatSum;
    WeatherIcon ambWx;
    RoundImage ambNowThumb;
    RoundImage[] ambPosters = new RoundImage[3];
    Card.Bar ambNowBar, ambStatBar;
    long ambMinute, ambStart, ambDriftAt;
    float ambFromX, ambFromY, ambToX, ambToY;
    JSONObject ambPlaying; // this user's session somewhere, or null
    String[] ambStatus;    // Weather.status(): running stages, fraction, done counts
    final QuietKeys ambKeys = new QuietKeys();
    boolean ambReturn, ambDirty, ambFrozen, ambNowLive; // ambReturn: a page opened from a card is on top of the (hidden) quiet screen
    int ambReturnIdx = -1;
    Jf.Item ambNowItem, ambNewItem; // what the cards show right now (OK opens these)
    TextView ambHint;
    final GradientDrawable[] ambRing = new GradientDrawable[4];
    static final long AMB_FRAME = 100; // one clock for all quiet-screen motion: 10 fps, every step is about a pixel

    boolean ambWidget(String k) { return pref("amb_" + k, 0) == 0; }
    boolean statusOn() { return !Svc.url.isEmpty() && ambWidget("stats"); }
    View homeRoot() { return ((ViewGroup) findViewById(android.R.id.content)).getChildAt(0); }

    final Runnable ambientCheck = new Runnable() {
        @Override public void run() {
            long min = AMBIENT_MIN[pref("ambientMin", 2)] * 60_000L;
            if (min > 0 && !ambientOn && hasWindowFocus() && !pageOpen() && (detail == null || ambReturn) && review == null && !trailerOn && SystemClock.elapsedRealtime() - lastInput > min) showAmbient(false);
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
        aurora = Aurora.layer(this); // small texture: lyrics sweeping at 30 fps above it must not redraw the fields
        aurora.setOutlineProvider(null);
        ambient.addView(aurora, Aurora.liveSize(this));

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
        ambDate.setPadding(dp(Look.S0), dp(Look.S0), 0, 0);
        ambLeft.addView(ambTime, new LinearLayout.LayoutParams(-2, -2)); // not the vertical default (match_parent): that clips to the card's width
        ambLeft.addView(ambDate, new LinearLayout.LayoutParams(-2, -2));
        ambLine = new View(this); // the accent, once: a short light line under the date
        GradientDrawable acc = Look.fade(GradientDrawable.Orientation.LEFT_RIGHT, 0xFF7FB4F5, 0xFF6FE0CF);
        acc.setCornerRadius(dp(1));
        ambLine.setBackground(acc);
        LinearLayout.LayoutParams ll = new LinearLayout.LayoutParams(dp(44), dp(2));
        ll.setMargins(dp(Look.S1), dp(20), 0, 0);
        ambLeft.addView(ambLine, ll);

        ambWxCard = new LinearLayout(this);
        ambWxCard.setOrientation(LinearLayout.VERTICAL);
        LinearLayout wn = new LinearLayout(this); // now; under it the next days
        wn.setGravity(Gravity.CENTER_VERTICAL);
        ambWxCard.setBackground(new Card(dp(14), 1));
        ambWxCard.setPadding(dp(Look.S1H), dp(Look.S1H), dp(Look.S3), dp(Look.S1H));
        ambWx = new WeatherIcon(this).sized(30, 40);
        wn.addView(ambWx);
        ambTemp = text(30, INK, false);
        ambTemp.setTypeface(Typeface.create("sans-serif-light", Typeface.NORMAL));
        ambTemp.setIncludeFontPadding(false);
        ambTemp.setFontFeatureSettings("tnum");
        ambTemp.setPadding(dp(Look.S1H), 0, dp(Look.GAP), 0);
        wn.addView(ambTemp);
        LinearLayout wc = new LinearLayout(this);
        wc.setOrientation(LinearLayout.VERTICAL);
        ambWxWord = text(15, INK, false);
        ambWxRange = text(13, INK2, false);
        ambWxRange.setFontFeatureSettings("tnum");
        wc.addView(ambWxWord);
        wc.addView(ambWxRange);
        wn.addView(wc);
        ambWxCard.addView(wn);
        ambDays = new LinearLayout(this);
        for (int i = 0; i < 3; i++) {
            LinearLayout d = new LinearLayout(this);
            d.setGravity(Gravity.CENTER_VERTICAL);
            d.addView(new WeatherIcon(this).sized(18, 22)); // never set active: stands still
            TextView t = text(13, INK2, false);
            t.setFontFeatureSettings("tnum");
            t.setPadding(dp(Look.S1), 0, dp(i < 2 ? 18 : 0), 0);
            d.addView(t);
            ambDays.addView(d);
        }
        LinearLayout.LayoutParams ld = cardRow(10);
        ld.leftMargin = dp(Look.S1);
        ambWxCard.addView(ambDays, ld);
        LinearLayout.LayoutParams lw = new LinearLayout.LayoutParams(-2, -2);
        lw.topMargin = dp(30);
        ambLeft.addView(ambWxCard, lw);
        ambCalCard = ambCard("Termine"); // only to be read: nothing opens, so it cannot be selected
        for (int i = 0; i < 3; i++) {
            TextView t = text(15, INK, false);
            t.setSingleLine(true);
            t.setEllipsize(TextUtils.TruncateAt.END);
            t.setMaxWidth(dp(360));
            LinearLayout.LayoutParams lt = new LinearLayout.LayoutParams(-2, -2);
            lt.topMargin = dp(i == 0 ? 8 : 4);
            ambCalCard.addView(t, lt);
        }
        LinearLayout.LayoutParams lk = new LinearLayout.LayoutParams(-2, -2);
        lk.topMargin = dp(Look.S1H);
        ambLeft.addView(ambCalCard, lk);
        ambHouse = ambCard("Zuhause"); // only to be read, too
        for (int i = 0; i < HOUSE_LINES; i++) {
            LinearLayout r = new LinearLayout(this);
            TextView n = text(15, INK2, false), v = text(15, INK, false);
            n.setSingleLine(true);
            n.setEllipsize(TextUtils.TruncateAt.MIDDLE);
            v.setSingleLine(true);
            v.setFontFeatureSettings("tnum");
            v.setPadding(dp(Look.GAP), 0, 0, 0);
            r.addView(n, new LinearLayout.LayoutParams(0, -2, 1));
            r.addView(v);
            ambHouse.addView(r, cardRow(i == 0 ? 8 : 4));
        }
        LinearLayout.LayoutParams lho = new LinearLayout.LayoutParams(dp(340), -2);
        lho.topMargin = dp(Look.S1H);
        ambLeft.addView(ambHouse, lho);
        box.addView(ambLeft, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));

        ambCol = new LinearLayout(this);
        ambCol.setOrientation(LinearLayout.VERTICAL);
        ambNowCard = ambCard("Als Nächstes");
        ambNowLabel = (TextView) ambNowCard.getChildAt(0);
        LinearLayout nr = new LinearLayout(this);
        nr.setGravity(Gravity.CENTER_VERTICAL);
        ambNowThumb = new RoundImage(this, dp(10));
        nr.addView(ambNowThumb, new LinearLayout.LayoutParams(dp(96), dp(54)));
        LinearLayout nc = new LinearLayout(this);
        nc.setOrientation(LinearLayout.VERTICAL);
        nc.setPadding(dp(Look.S1H), 0, 0, 0);
        ambNowTitle = text(15, INK, true);
        ambNowSub = text(13, INK2, false);
        for (TextView t : new TextView[] {ambNowTitle, ambNowSub}) { t.setSingleLine(true); t.setEllipsize(TextUtils.TruncateAt.END); nc.addView(t); }
        nr.addView(nc, new LinearLayout.LayoutParams(0, -2, 1));
        ambNowCard.addView(nr, cardRow(10));
        ambNowBar = new Card.Bar(this);
        LinearLayout.LayoutParams lb = new LinearLayout.LayoutParams(-1, dp(2));
        lb.topMargin = dp(Look.S1H);
        ambNowCard.addView(ambNowBar, lb);

        ambNewCard = ambCard("Neu in deiner Bibliothek");
        LinearLayout pr = new LinearLayout(this);
        for (int i = 0; i < 3; i++) {
            ambPosters[i] = new RoundImage(this, dp(10));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(62), dp(93));
            if (i > 0) lp.leftMargin = dp(Look.S1H);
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
        ls.topMargin = dp(Look.S1);
        ambStatCard.addView(ambStatBar, ls);
        ambStatSum = text(13, INK2, false);
        ambStatSum.setMaxLines(2);
        ambStatSum.setEllipsize(TextUtils.TruncateAt.END);
        ambStatSum.setLineSpacing(dp(2), 1f);
        ambStatCard.addView(ambStatSum, cardRow(10));

        for (View c : new View[] {ambNowCard, ambNewCard, ambStatCard}) {
            LinearLayout.LayoutParams lc = new LinearLayout.LayoutParams(-1, -2);
            if (ambCol.getChildCount() > 0) lc.topMargin = dp(Look.S1H);
            ambCol.addView(c, lc);
        }
        FrameLayout.LayoutParams lcol = new FrameLayout.LayoutParams(dp(300), -2, Gravity.END | Gravity.CENTER_VERTICAL);
        lcol.setMarginEnd(dp(76));
        box.addView(ambCol, lcol);
        music = new MusicStage(this);
        box.addView(music, new FrameLayout.LayoutParams(-1, -1));
        ambient.addView(box, new FrameLayout.LayoutParams(-1, -1));
        View[] cv = ambViews();
        for (int i = 0; i < 4; i++) { ambRing[i] = round(0, 14); cv[i].setForeground(ambRing[i]); } // white ring only while a card is selected
        ambHint = text(16, INK2, false);
        ambHint.setText("Nochmal Zurück für die Startseite");
        ambHint.setVisibility(View.GONE);
        ambHint.setBackground(Look.box(Look.SHEET_FILL, Look.R_PANEL)); // with every card on it lies over the lowest one
        ambHint.setPadding(dp(Look.S1H), dp(Look.S1), dp(Look.S1H), dp(Look.S1));
        ambHint.setTranslationZ(4);
        FrameLayout.LayoutParams lh = new FrameLayout.LayoutParams(-2, -2, Gravity.BOTTOM | Gravity.START); // under the clock column, clear of the cards
        lh.leftMargin = dp(84);
        lh.bottomMargin = dp(56);
        ambient.addView(ambHint, lh);
        ((ViewGroup) findViewById(android.R.id.content)).addView(ambient, new FrameLayout.LayoutParams(-1, -1));
    }

    static final int HOUSE_LINES = 4;
    List<String[]> houseLines = new ArrayList<>();

    LinearLayout ambCard(String label) {
        LinearLayout c = new LinearLayout(this);
        c.setOrientation(LinearLayout.VERTICAL);
        c.setBackground(new Card(dp(14), 1));
        c.setPadding(dp(Look.GAP), dp(Look.S1H), dp(Look.GAP), dp(Look.GAP));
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
        hideKeyboard();
        foldCard(false);
        closeReview(false);
        if (detail != null) closeDetail(false); // the sleep timer / "Ruhemodus jetzt" always win: the screen shows the clock, not a page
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
        show(ambLeft, true);
        show(ambWxCard, false);
        show(ambCalCard, false);
        show(ambHouse, false);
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
        for (View v : new View[] {ambWxCard, ambCalCard, ambHouse, ambNowCard, ambNewCard, ambStatCard}) { // cards arrive one after the other, once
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
        if (!ambientBlack && ambWidget("music") && jf.connected()) music.start(!ambLoop);
    }

    /** Music plays: cover and lyrics take the place of clock and cards; music over: back to them. */
    void musicShown(boolean on) {
        if (!ambientOn || ambient == null) return;
        if (on) { ambKeys.reset(); ambShowFocus(); } // cards are gone: no selection left behind
        show(ambLeft, !on);
        show(ambCol, !on && !ambientBlack);
        if (!on) ambCards();
    }

    void hideAmbient() {
        if (!ambientOn) return;
        ambientOn = false;
        ambKeys.reset();
        ambFrozen = false;
        ambDirty = false;
        ui.removeCallbacks(ambFade);
        ui.removeCallbacks(ambHintOff);
        for (GradientDrawable g : ambRing) if (g != null) g.setStroke(0, 0);
        if (ambHint != null) ambHint.setVisibility(View.GONE);
        homeRoot().setAlpha(1f);
        wxAnim();
        ambientClosed = SystemClock.elapsedRealtime();
        ui.removeCallbacks(ambFrame);
        ui.removeCallbacks(ambFetch);
        ambWx.setActive(false);
        music.stop(); // no poll, no lyrics, no cover bitmap while the screen is not shown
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
            if (!ambFrozen) { // a selected card holds still
                float k = Math.min(1f, (now - ambDriftAt) / 3000f), e = k * k * (3 - 2 * k);
                ambBox.setTranslationX(ambFromX + (ambToX - ambFromX) * e);
                ambBox.setTranslationY(ambFromY + (ambToY - ambFromY) * e);
            }
            if (ambWxCard.getVisibility() == View.VISIBLE) ambWx.invalidate();
            music.frame();
            ui.postDelayed(this, AMB_FRAME);
        }
    };

    /** Session and server status, once a minute while the cards show (weather comes from wxTick). */
    final Runnable ambFetch = new Runnable() {
        @Override public void run() {
            ui.removeCallbacks(this);
            if (!ambientOn || ambientBlack) return;
            calFetch();
            HomeNet.check(jf, houseBar);
            if (HomeNet.on) net.execute(() -> {
                try {
                    List<String[]> l = HomeLogic.card(HomeNet.of(jf).load().devs, HOUSE_LINES);
                    ui.post(() -> { houseLines = l; ambCards(); });
                } catch (Exception e) { ui.post(() -> { houseLines = new ArrayList<>(); ambCards(); }); } // old readings would be wrong ones
            });
            boolean now = ambWidget("now") && jf.connected() && !serverDown, st = statusOn();
            if (now || st) net.execute(() -> {
                JSONObject p = null;
                String[] s = null;
                boolean pOk = false, sOk = false;
                if (now) try { List<JSONObject> l = jf.playing(); p = l.isEmpty() ? null : l.get(0); pOk = true; } catch (Exception ignored) {}
                if (st) try { s = Weather.status(Svc.url); sOk = true; } catch (Exception e) { android.util.Log.w("FireFree", "status: " + e); }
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
        if (ambFrozen) { ambDirty = true; return; } // nothing changes or vanishes under the selection; caught up when it goes
        int code = prefs.getInt("wxCode", -1);
        boolean wx = ambWidget("wx") && wxOn() && code >= 0;
        show(ambWxCard, wx);
        if (wx) {
            ambWx.set(code, prefs.getBoolean("wxDay", true));
            setT(ambTemp, prefs.getString("wxText", ""));
            ambTemp.setTextColor(Look.mix(Weather.tint(prefs.getFloat("wxTemp", 18f)), INK, .55f));
            setT(ambWxWord, Weather.word(code));
            String mx = prefs.getString("wxMax", ""), mn = prefs.getString("wxMin", "");
            setT(ambWxRange, mx.isEmpty() ? prefs.getString("wxCity", "") : "max " + mx + "  ·  min " + mn);
            StringBuilder say = new StringBuilder("Wetter: " + ambTemp.getText() + ", " + ambWxWord.getText() + ", " + ambWxRange.getText());
            List<String[]> days = wxDays();
            show(ambDays, !days.isEmpty());
            for (int i = 0; i < 3; i++) {
                LinearLayout d = (LinearLayout) ambDays.getChildAt(i);
                show(d, i < days.size());
                if (i >= days.size()) continue;
                String[] f = days.get(i);
                ((WeatherIcon) d.getChildAt(0)).set(Integer.parseInt(f[1]), true);
                setT((TextView) d.getChildAt(1), f[0] + "  " + f[2] + " / " + f[3]);
                say.append(", ").append(f[0]).append(' ').append(Weather.word(Integer.parseInt(f[1]))).append(' ').append(f[2]);
            }
            ambWxCard.setContentDescription(say.toString());
        }

        List<String> cal = Ical.lines(calEvents, System.currentTimeMillis(), java.util.TimeZone.getDefault(), 3);
        show(ambCalCard, !cal.isEmpty());
        for (int i = 0; i < 3; i++) {
            TextView t = (TextView) ambCalCard.getChildAt(1 + i);
            show(t, i < cal.size());
            if (i < cal.size()) setT(t, cal.get(i));
        }

        int lines = !HomeNet.on ? 0 : Math.min(houseLines.size(), cal.isEmpty() ? HOUSE_LINES : 2); // clock, weather, dates and this must fit the height
        show(ambHouse, lines > 0);
        for (int i = 0; i < HOUSE_LINES; i++) {
            LinearLayout r = (LinearLayout) ambHouse.getChildAt(1 + i);
            show(r, i < lines);
            if (i < lines) for (int k = 0; k < 2; k++) setT((TextView) r.getChildAt(k), houseLines.get(i)[k]);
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
        ambNowItem = it;
        ambNowLive = it != null && label.equals("Läuft gerade");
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
            ambNowCard.setContentDescription(label + ": " + ambNowTitle.getText() + ", " + ambNowSub.getText());
        }

        List<Jf.Item> nl = ambWidget("new") && rowJson.get("latest") != null ? Jf.parse(rowJson.get("latest")) : new ArrayList<>();
        show(ambNewCard, nl.size() >= 2);
        ambNewItem = nl.size() >= 2 ? nl.get(0) : null;
        StringBuilder names = new StringBuilder("Neu in deiner Bibliothek");
        for (int i = 0; i < Math.min(3, nl.size()); i++) names.append(i == 0 ? ": " : ", ").append(nl.get(i).name);
        ambNewCard.setContentDescription(names.toString());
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
            ambStatCard.setContentDescription("Server: " + ambStatRun.getText() + (ambStatus[2].isEmpty() ? "" : ". Geschafft: " + ambStatus[2]));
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

    // ---- selecting cards on the quiet screen (decisions in QuietKeys; this only carries them out)

    View[] ambViews() { return new View[] {ambWxCard, ambNowCard, ambNewCard, ambStatCard}; }

    boolean ambKey(KeyEvent e) {
        if (e.getAction() != KeyEvent.ACTION_DOWN) return true;
        if (isChannel(e.getKeyCode()) && !ambientBlack && music != null && music.visible()) {
            if (e.getRepeatCount() == 0) music.skip(e.getKeyCode() == KeyEvent.KEYCODE_CHANNEL_UP);
            return true;
        }
        QuietKeys.Key key;
        switch (e.getKeyCode()) {
            case KeyEvent.KEYCODE_DPAD_UP: key = QuietKeys.Key.UP; break;
            case KeyEvent.KEYCODE_DPAD_DOWN: key = QuietKeys.Key.DOWN; break;
            case KeyEvent.KEYCODE_DPAD_LEFT: key = QuietKeys.Key.LEFT; break;
            case KeyEvent.KEYCODE_DPAD_RIGHT: key = QuietKeys.Key.RIGHT; break;
            case KeyEvent.KEYCODE_DPAD_CENTER: case KeyEvent.KEYCODE_ENTER: case KeyEvent.KEYCODE_NUMPAD_ENTER: key = QuietKeys.Key.OK; break;
            case KeyEvent.KEYCODE_BACK: key = QuietKeys.Key.BACK; break;
            default: key = QuietKeys.Key.OTHER;
        }
        int mode = ambientBlack ? QuietKeys.CLOCK : music != null && music.visible() ? QuietKeys.MUSIC : QuietKeys.CARDS;
        int[][] r = new int[4][4];
        boolean[] vis = new boolean[4];
        View[] cv = ambViews();
        int[] xy = new int[2];
        if (mode == QuietKeys.CARDS) for (int i = 0; i < 4; i++) {
            vis[i] = cv[i] != null && cv[i].isShown();
            if (!vis[i]) continue;
            cv[i].getLocationOnScreen(xy);
            r[i] = new int[] {xy[0], xy[1], xy[0] + cv[i].getWidth(), xy[1] + cv[i].getHeight()};
        }
        switch (ambKeys.key(key, e.getRepeatCount() > 0, SystemClock.elapsedRealtime(), mode, r, vis)) {
            case LEAVE: ambKeys.reset(); hideAmbient(); if (key == QuietKeys.Key.BACK) focusHome(); break;
            case FOCUS: ambShowFocus(); break;
            case ACTIVATE: { // the selected card dips, then it opens
                int sel = ambKeys.focus;
                View[] cv2 = ambViews();
                Press.tap(sel >= 0 && sel < 4 ? cv2[sel] : null, .96f, () -> { if (ambientOn && ambKeys.focus == sel) ambActivate(); });
                break;
            }
            case CLEAR_HINT: ambShowFocus(); ambShowHint(); break;
            case HINT: ambShowHint(); break;
            default: break;
        }
        return true;
    }

    /** Ring on the selected card (none = no ring); a selection freezes drift, glyph and card contents until it is gone. */
    void ambShowFocus() {
        int f = ambKeys.focus;
        for (int i = 0; i < 4; i++) if (ambRing[i] != null) ambRing[i].setStroke(i == f ? dp(2) : 0, 0xFFFFFFFF);
        if (f >= 0 && ambHint != null) { ui.removeCallbacks(ambHintOff); ambHint.setVisibility(View.GONE); }
        ui.removeCallbacks(ambFade);
        if (f >= 0) {
            if (!ambFrozen) { ambFrozen = true; ambWx.setActive(false); }
            ui.postDelayed(ambFade, 1000);
        } else if (ambFrozen) {
            ambFrozen = false;
            ambFromX = ambBox.getTranslationX(); // drift goes on from where it stands
            ambFromY = ambBox.getTranslationY();
            ambDriftAt = SystemClock.uptimeMillis();
            ambWx.setActive(ambLoop);
            if (ambDirty) { ambDirty = false; ambCards(); }
        }
    }

    final Runnable ambFade = new Runnable() {
        @Override public void run() {
            try {
                if (!ambientOn || ambKeys.focus < 0) return;
                if (panel == null && ambKeys.fade(SystemClock.elapsedRealtime(), lastInput)) ambShowFocus(); // a page on top of it keeps the selection
                else ui.postDelayed(this, 1000);
            } catch (RuntimeException x) { android.util.Log.w("FireFree", "quiet fade: " + x); }
        }
    };

    void ambShowHint() {
        if (ambHint == null) return;
        ambHint.setAlpha(motionAllowed() ? 0f : 1f);
        ambHint.setVisibility(View.VISIBLE);
        if (motionAllowed()) ambHint.animate().alpha(1f).setDuration(200).start();
        ui.removeCallbacks(ambHintOff);
        ui.postDelayed(ambHintOff, QuietKeys.HINT_MS);
    }

    final Runnable ambHintOff = () -> { if (ambHint != null) ambHint.setVisibility(View.GONE); };

    /** OK on the selected card. */
    void ambActivate() {
        int f = ambKeys.focus;
        if (f == 0) { ambWeather(); return; }
        if (f == 3) { ambServer(); return; }
        Jf.Item it = f == 1 ? ambNowItem : ambNewItem; // "new": the first poster
        if (it == null) return;
        if (f == 1 && ambNowLive) {
            if ("Audio".equals(it.type) && ambWidget("music") && jf.connected()) music.start(!ambLoop); // the stage with the lyrics takes over
            else openInJellyfin(it); // plays elsewhere: its app, behind the PIN
            return;
        }
        boolean can = "Movie".equals(it.type) || "Series".equals(it.type) || it.isEpisode();
        if (can && jf.connected() && detail == null) {
            ambReturn = true;
            ambReturnIdx = f;
            hideAmbient();
            openDetail(it);
        } else openInJellyfin(it);
    }

    /** Back from a page opened by a card: quiet screen again, same card selected. */
    void ambRestore(int idx) {
        showAmbient(false);
        if (!ambientOn || idx < 0 || idx > 3) return;
        View v = ambViews()[idx];
        if (v != null && v.getVisibility() == View.VISIBLE) { ambKeys.focus = idx; ambShowFocus(); }
    }

    View infoRow(Panel p, String label, String value) {
        View r = menuRow(label, value, p::close);
        p.body.addView(r);
        p.rows.add(r);
        return r;
    }

    List<String[]> wxDays() { return Forecast.days(prefs.getString("wxDays", ""), iso("yyyy-MM-dd")); }

    void ambWeather() {
        String city = prefs.getString("wxCity", "");
        Panel p = openPanel("Wetter", city.isEmpty() ? null : city, false);
        infoRow(p, "Jetzt", prefs.getString("wxText", "") + "  ·  " + Weather.word(prefs.getInt("wxCode", 0)));
        String mx = prefs.getString("wxMax", ""), mn = prefs.getString("wxMin", "");
        if (!mx.isEmpty()) { infoRow(p, "Heute höchstens", mx); infoRow(p, "Heute mindestens", mn); }
        for (String[] f : wxDays()) infoRow(p, f[0], f[2] + " / " + f[3] + "  ·  " + Weather.word(Integer.parseInt(f[1])));
        p.focus();
    }

    void ambServer() {
        if (ambStatus == null) return;
        Panel p = openPanel("Server", null, false);
        if (ambStatus[0].isEmpty()) infoRow(p, "Läuft", "Alles erledigt");
        else for (String s : ambStatus[0].split(" · ")) infoRow(p, "Läuft", s);
        if (!ambStatus[2].isEmpty()) for (String s : ambStatus[2].split(" · ")) infoRow(p, "Geschafft", s);
        p.focus();
    }

    // ---- Termine: the user's own iCal link. It is a secret (whoever has it reads the calendar): kept in a file of its own on this
    // device, never shown, never logged, sent to nobody but the calendar itself.
    List<Ical.Event> calEvents = new ArrayList<>(); // only in memory
    long calNext; // elapsedRealtime of the next look
    boolean calBusy;

    String calUrl() { return getSharedPreferences("cal", MODE_PRIVATE).getString("url", ""); }

    /** Blocking; null = not readable. */
    static List<Ical.Event> calRead(String url) {
        java.net.HttpURLConnection c = null;
        try {
            c = (java.net.HttpURLConnection) new java.net.URL(url).openConnection(); // follows no redirect out of https
            c.setConnectTimeout(6000);
            c.setReadTimeout(15_000);
            if (c.getResponseCode() != 200) throw new java.io.IOException();
            try (java.io.InputStream in = c.getInputStream()) { return Ical.read(in, System.currentTimeMillis(), java.util.TimeZone.getDefault()); }
        } catch (Exception e) {
            android.util.Log.w("FireFree", "calendar: " + e.getClass().getSimpleName()); // not the message: it can hold the address
            return null;
        } finally { if (c != null) c.disconnect(); }
    }

    /** Every 3 hours while the quiet screen shows. A thread of its own: a slow calendar must not hold up Jellyfin. */
    void calFetch() {
        String url = calUrl();
        if (url.isEmpty() || calBusy || SystemClock.elapsedRealtime() < calNext) return;
        calBusy = true;
        new Thread(() -> {
            List<Ical.Event> got = calRead(url);
            ui.post(() -> {
                calBusy = false;
                if (url.equals(calUrl())) calTake(got); // else: changed meanwhile
            });
        }).start();
    }

    void calTake(List<Ical.Event> got) {
        calNext = SystemClock.elapsedRealtime() + (got == null ? 10 : 180) * 60_000L;
        if (got != null) calEvents = got; // not reachable: what is known stays
        ambCards();
    }

    void calDialog() {
        boolean set = !calUrl().isEmpty();
        Panel p = openPanel("Termine", "iCal-Link deines Kalenders. Er bleibt auf diesem Gerät.");
        EditText in = input(set ? "Neuer Link" : "https://…");
        in.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD);
        in.setImeOptions(EditorInfo.IME_ACTION_DONE);
        TextView status = dialogField(p, in, set ? "Ein Link ist gespeichert." : "");
        boolean[] busy = {false};
        View save = menuRow("Speichern", null, () -> {
            if (busy[0]) return;
            String u = Ical.url(in.getText().toString());
            if (u == null) { status.setText("Der Link muss mit https:// beginnen."); return; }
            busy[0] = true;
            status.setText("Prüfe …");
            new Thread(() -> {
                List<Ical.Event> got = calRead(u);
                ui.post(() -> {
                    busy[0] = false;
                    if (!p.showing()) return; // left with Zurück: nothing is saved
                    if (got == null) { status.setText("Dort ist kein lesbarer Kalender."); return; }
                    getSharedPreferences("cal", MODE_PRIVATE).edit().putString("url", u).apply();
                    calTake(got);
                    p.close();
                    refreshPage();
                });
            }).start();
        });
        p.body.addView(save);
        p.rows.add(save);
        if (set) panelRow(p, "Link löschen", null, () -> {
            getSharedPreferences("cal", MODE_PRIVATE).edit().clear().apply();
            calEvents = new ArrayList<>();
            calNext = 0;
            refreshPage();
        });
        panelRow(p, "Abbrechen", null, () -> {});
        in.setOnEditorActionListener((v, a, e) -> { hideKeyboard(); save.requestFocus(); return true; });
        p.focus();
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
        if (ambFrozen) return; // the next move waits until the selection is gone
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

    // ------------------------------------------------------------------ panel: every menu and dialog
    // A small glass sheet. A menu hangs beside the thing it belongs to, a dialog (text fields, PIN) stands in the middle.
    // D-pad stays inside it (stops at the ends), BACK closes, focus returns to where it was.

    final class Panel {
        FrameLayout root;
        LinearLayout sheet;
        View dim;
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

    Panel openPanel(String title, String sub) { return openPanel(title, sub, true); }

    Panel openPanel(String title, String sub, boolean dialog) {
        if (panel != null) closePanel(panel, false);
        if (leaving != null) leaving.remove.run();
        Panel p = new Panel();
        View by = p.prev = getCurrentFocus();
        boolean mid = !dialog && "settings".equals(currentPage) && !header.has(by); // the settings' menus stand in the middle like their column
        p.root = new FrameLayout(this);
        p.root.setClickable(true);
        p.root.setTranslationZ(20);
        p.dim = new View(this);
        p.dim.setBackgroundColor(dialog || mid ? 0x80000000 : 0);
        p.root.addView(p.dim, new FrameLayout.LayoutParams(-1, -1));
        int maxH = Look.u(dialog ? 440 : 300), pad = Look.u(dialog ? 16 : 8);
        LinearLayout sheet = new LinearLayout(this) {
            @Override protected void onMeasure(int w, int h) { super.onMeasure(w, MeasureSpec.makeMeasureSpec(Math.min(maxH, MeasureSpec.getSize(h)), MeasureSpec.AT_MOST)); }
        };
        sheet.setOrientation(LinearLayout.VERTICAL);
        sheet.setBackground(Look.glass(Look.R_PANEL, Look.SHEET_FILL));
        sheet.setPadding(pad, pad, pad, pad);
        TextView t = dialog ? Look.line(this, title, Look.T_ROW, INK, Look.BOLD) : Look.line(this, title, Look.T_CAPTION, Look.INK3, Look.BOLD);
        t.setPadding(Look.u(Look.S1H), Look.u(Look.S1), Look.u(Look.S1H), Look.u(Look.S0));
        sheet.addView(t);
        if (sub != null) {
            TextView s = Look.text(this, sub, dialog ? Look.T_BODY : Look.T_CAPTION, INK2, Look.REGULAR);
            s.setLineSpacing(0, 1.3f);
            s.setPadding(Look.u(Look.S1H), Look.u(Look.NUDGE), Look.u(Look.S1H), Look.u(Look.S1));
            sheet.addView(s);
        }
        ScrollView sv = new SoftScroll(this);
        sv.setVerticalScrollBarEnabled(false);
        sv.setFocusable(false);
        p.body = new LinearLayout(this);
        p.body.setOrientation(LinearLayout.VERTICAL);
        if (dialog) p.body.setPadding(0, Look.u(Look.S1), 0, 0);
        sv.addView(p.body);
        sheet.addView(sv, new LinearLayout.LayoutParams(-1, -2, 1f)); // as tall as its rows, scrolls when they do not fit
        p.sheet = sheet;
        int W = getResources().getDisplayMetrics().widthPixels, H = getResources().getDisplayMetrics().heightPixels, w = Look.u(dialog ? Look.DIALOG_W : Look.PANEL_W);
        FrameLayout.LayoutParams at = new FrameLayout.LayoutParams(w, -2, dialog ? Gravity.CENTER_HORIZONTAL | Gravity.TOP : Gravity.TOP | Gravity.START);
        if (dialog) at.topMargin = Look.u(60); // the keyboard has the lower half
        else if (mid) at.gravity = Gravity.CENTER;
        else {
            int[] xy = new int[2];
            int bw = 0, bh = 0;
            if (by != null && by.isShown() && !ambientOn) { by.getLocationOnScreen(xy); bw = by.getWidth(); bh = by.getHeight(); }
            else xy[0] = W; // nothing to hang on (quiet screen): the right edge
            if (by == heroSpace && !ambientOn) { xy[1] += bh - Look.u(120); bh = 0; bw = 0; }
            at.leftMargin = Math.max(Look.u(Look.EDGE), Math.min(W - w - Look.u(Look.EDGE), xy[0] + (int) (Math.min(bw, Look.u(260)) * .6f)));
            int want = header.has(by) ? xy[1] + bh + Look.u(8) : xy[1] + (int) (bh * .25f);
            sheet.addOnLayoutChangeListener((v, l, tp, r, b, ol, ot, or, ob) -> v.setTranslationY(Math.max(Look.u(24), Math.min(H - Look.u(24) - (b - tp), want)) - tp));
        }
        p.root.addView(sheet, at);
        ((ViewGroup) findViewById(android.R.id.content)).addView(p.root, new FrameLayout.LayoutParams(-1, -1));
        p.remove = () -> {
            if (p.root.getParent() != null) ((ViewGroup) p.root.getParent()).removeView(p.root);
            if (leaving == p) leaving = null;
        };
        if (motionAllowed()) for (View v : new View[] {p.dim, sheet}) {
            v.setAlpha(0f);
            v.animate().alpha(1f).setDuration(Look.FOCUS_MS).setInterpolator(EASE).withLayer().start();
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
            p.dim.animate().alpha(0f).setDuration(120).start();
            p.sheet.animate().alpha(0f).setDuration(120).setInterpolator(EASE).withEndAction(p.remove).start();
        } else p.remove.run();
    }

    /** One menu row: label, small value or check mark (`value` = CHECKED) on the right, a soft bar as focus. */
    static final String CHECKED = "\u2713";

    View menuRow(String label, String value, Runnable click) {
        LinearLayout r = new LinearLayout(this);
        r.setGravity(Gravity.CENTER_VERTICAL);
        r.setPadding(Look.u(Look.S1H), 0, Look.u(Look.S1H), 0);
        boolean red = label.startsWith("Deinstallieren") || label.equals("PIN entfernen") || label.equals("Abmelden");
        r.addView(Look.line(this, label, Look.T_BODY, red ? Look.RED : INK, Look.MEDIUM), new LinearLayout.LayoutParams(0, -2, 1f));
        if (CHECKED.equals(value)) r.addView(Look.icon(this, Look.Icon.CHECK, 16, INK));
        else if (value != null) {
            TextView v = Look.line(this, value, Look.T_CAPTION, Look.INK3, Look.MEDIUM);
            v.setMaxWidth(Look.u(170));
            LinearLayout.LayoutParams lv = new LinearLayout.LayoutParams(-2, -2);
            lv.leftMargin = Look.u(Look.S1H);
            r.addView(v, lv);
        }
        r.setLayoutParams(new LinearLayout.LayoutParams(-1, Look.u(38)));
        r.setFocusable(true);
        if (android.os.Build.VERSION.SDK_INT >= 26) r.setDefaultFocusHighlightEnabled(false);
        GradientDrawable on = Look.box(Look.ROW_ON, Look.R_CARD);
        r.setOnFocusChangeListener((x, has) -> x.setBackground(has ? on : null));
        Press.click(r, 1f, .97f, click);
        return r;
    }

    View panelRow(Panel p, String label, String value, Runnable act) {
        View r = menuRow(label, value, () -> { p.close(); act.run(); });
        p.body.addView(r);
        p.rows.add(r);
        return r;
    }

    /** Choices with a check mark on the current one, where the focus starts. */
    void choose(String title, String[] labels, int current, java.util.function.IntConsumer pick) {
        List<String> vals = new ArrayList<>();
        for (int i = 0; i < labels.length; i++) vals.add(i == current ? CHECKED : null);
        Panel p = menu(title, null, Arrays.asList(labels), vals, pick);
        p.rows.get(Math.max(0, Math.min(current, labels.length - 1))).requestFocus();
    }

    /** Menu of rows; the row closes the panel first, then `pick` runs (it may open the next panel). */
    Panel menu(String title, String sub, List<String> labels, List<String> values, java.util.function.IntConsumer pick) {
        Panel p = openPanel(title, sub, false);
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
            if (!down) f.performClick();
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

    /** Text field in the player's look: dark pill, white ring on focus, no stock underline. */
    EditText input(String hint) {
        EditText in = new EditText(this);
        in.setSingleLine(true);
        in.setShowSoftInputOnFocus(false); // passing over the field must not pop up the keyboard; OK opens it
        TvKeyboard.bind(this, in);
        in.setHint(hint);
        in.setHintTextColor(Look.INK3);
        in.setTextColor(INK);
        in.setTextSize(android.util.TypedValue.COMPLEX_UNIT_PX, Look.u(Look.T_BODY));
        in.setPadding(Look.u(20), 0, Look.u(20), 0);
        in.setGravity(Gravity.CENTER_VERTICAL);
        in.setBackground(Look.box(Look.CARD, Look.CTA / 2f));
        Look.focus(in, Look.CTA / 2f, 1f);
        return in;
    }

    /** Text field, then a status line under it. */
    TextView dialogField(Panel p, EditText in, String note) {
        p.body.addView(in, new LinearLayout.LayoutParams(-1, Look.u(Look.CTA)));
        p.rows.add(in);
        TextView st = Look.text(this, note, Look.T_CAPTION, INK2, Look.REGULAR);
        st.setPadding(Look.u(Look.S1H), Look.u(Look.S1), Look.u(Look.S1H), Look.u(Look.S1));
        p.body.addView(st);
        return st;
    }

    /** Menu key in the top bar. */
    final Runnable houseBar = () -> ui.post(() -> header.house(HomeNet.on));

    void quickMenu() {
        long left = HomeService.sleepAt - System.currentTimeMillis();
        long egg = KitchenTimer.left(this);
        List<String> labels = new ArrayList<>(Arrays.asList("Einschlaftimer", "Küchentimer", "Titelmusik", "Trailer", "Ruhemodus jetzt", "Jetzt aktualisieren", "Überrasch mich"));
        List<String> vals = new ArrayList<>(Arrays.asList(left > 0 ? (left + 59_999) / 60_000 + " Min" : "Aus", egg > 0 ? (egg + 59_999) / 60_000 + " Min" : "Aus", themeMusic() ? "An" : "Aus",
                prefs.getBoolean("autoTrailer", true) ? "An" : "Aus", null, null, null));
        List<Runnable> acts = new ArrayList<>(Arrays.asList(this::sleepMenu, () -> kitchenMenu(""), () -> toggleAuto("themeMusic"), () -> toggleAuto("autoTrailer"),
                () -> showAmbient(false), () -> fullRefresh("manual"), this::surprise));
        if (HomeNet.on) { labels.add(0, "Zuhause"); vals.add(0, null); acts.add(0, this::house); }
        if (filmabendOn()) { labels.add("Filmabend"); vals.add(null); acts.add(this::filmabend); }
        if (mvOn()) { labels.add("Musikvideos"); vals.add(null); acts.add(this::musicVideos); }
        if (reviewYear > 0) { labels.add("Jahresrückblick"); vals.add(String.valueOf(reviewYear)); acts.add(this::openReview); }
        menu("Schnellmenü", null, labels, vals, which -> acts.get(which).run());
    }

    // ---- Musikvideo-Kanal and Filmabend: full-screen activities of their own (see MusicVideoActivity, FilmAbendActivity)
    boolean filmabendOn() { return jf.connected() && pref("fa_on", 0) == 0; }
    boolean mvOn() { return jf.connected() && pref("mv_on", 0) == 0 && jf.hasMusicVideos(); }
    long lastMv;

    void musicVideos() { gate(this::musicVideosNow, MediaApp.KNOWN); } // plays library videos itself: same lock as the media apps

    /** The channel plays in the player; without it, here. */
    void musicVideosNow() {
        if (ffInstalled()) { openGo("musikvideo", null); return; }
        stopTrailer();
        stopTheme();
        startActivity(new Intent(this, MusicVideoActivity.class));
    }

    boolean ffInstalled() { return installed(MediaApp.FIREFREE); }

    int playerCode() {
        try { return getPackageManager().getPackageInfo(MediaApp.FIREFREE, 0).versionCode; } catch (PackageManager.NameNotFoundException e) { return 0; }
    }

    /** The player's parts, as tiles like its own mixes: name, what its OPEN intent calls it, symbol, colours. */
    static final Object[][] FF = {
            {"DJ", "dj", Look.Icon.HEADPHONES, 0xFF00C2A8, 0xFF7B2FF7},
            {"Mix der Woche", "woche", Look.Icon.CALENDAR, 0xFF3A1C9E, 0xFF0FB5A8},
            {"Mix zur Tageszeit", "tageszeit", Look.Icon.SUN, 0xFF9E1C5B, 0xFFE08A2B},
            {"Musikvideos", "musikvideos", Look.Icon.TRAILER, 0xFFD02E7A, 0xFF6A3BD6},
            {"Film-Berater", "berater", Look.Icon.CHAT, 0xFF1E9AD0, 0xFF7A3BD6},
            {"Radio", "radio", Look.Icon.RADIO, 0xFF2BB07A, 0xFF1E6BD0},
            {"Podcasts", "podcasts", Look.Icon.MIC, 0xFFB5562B, 0xFFD02E7A}};

    /** Two evenings (and mornings) on one press. */
    static final Object[][] EVE = {
            {"Serienabend", "", Look.Icon.PLAY, 0xFF2B2F8F, 0xFF8A3BB5},
            {"Sonntagmorgen", "ruhig", Look.Icon.SUN, 0xFF1F7A8C, 0xFFE0A050}};

    /** The newest started series goes on where it stopped, and the TV goes to sleep after 90 minutes. */
    void seriesEvening() {
        Jf.Item it = eveEpisode;
        if (it == null) { toast(jf.connected() ? "Keine angefangene Serie gefunden" : "Erst Jellyfin verbinden"); return; }
        HomeService.startSleep(this, 90);
        playNow(it);
    }

    Jf.Item eveEpisode; // the first episode in "Weiterschauen"

    /** The home rows into the player, only while it is installed (and their switch is on). */
    void ffRow() {
        playerRow("ff", FF, f -> openGo((String) f[1], null));
        playerRow("eve", EVE, f -> { if (f == EVE[0]) seriesEvening(); else openGo(playerCode() > 23 ? (String) f[1] : "tageszeit", null); }); // up to 23 the player has no quiet mix
        mvRow(); // shows only without the tile above
    }

    void playerRow(String key, Object[][] tiles, java.util.function.Consumer<Object[]> open) {
        Section s = sections.get(key);
        boolean on = rowOn(key) && ffInstalled(), has = s.items.getChildCount() > 0;
        s.view.setVisibility(on ? View.VISIBLE : View.GONE);
        if (on == has) return;
        if (on) { for (Object[] f : tiles) s.items.addView(ffTile(f, () -> open.accept(f))); return; }
        boolean here = indexOfFocus(s) >= 0;
        s.items.removeAllViews();
        if (here) focusRow(sections.get("apps"));
    }

    View ffTile(Object[] f, Runnable open) {
        String name = (String) f[0];
        int w = Look.u(Look.WIDE_W), h = Look.u(Look.WIDE_H);
        Tile v = new Tile(this, w, h, Look.R_CARD);
        Bitmap b = Bitmap.createBitmap(w / 2, h / 2, Bitmap.Config.ARGB_8888); // only a gradient; Cover grows it over the screen
        GradientDrawable g = Look.fade(GradientDrawable.Orientation.TL_BR, (int) f[3], (int) f[4]);
        g.setBounds(0, 0, w / 2, h / 2);
        g.draw(new Canvas(b));
        v.image.set(b, false);
        FrameLayout.LayoutParams li = new FrameLayout.LayoutParams(Look.u(36), Look.u(36), Gravity.END | Gravity.TOP);
        li.setMargins(0, Look.u(Look.S1H), Look.u(Look.S1H), 0);
        v.frame.addView(Look.icon(this, (int) f[2], 36, 0x8CFFFFFF), li);
        FrameLayout.LayoutParams lt = new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM);
        lt.setMargins(Look.u(Look.S1H), 0, Look.u(Look.S1H), Look.u(Look.S1));
        v.frame.addView(Look.line(this, name, Look.T_BODY, INK, Look.BOLD), lt);
        v.setTag(f[1]);
        v.setContentDescription(name);
        Press.click(v, Look.ZOOM, .94f, () -> gate(open, MediaApp.FIREFREE));
        return v;
    }

    /** Opens a part of the player; `id` = the music video to begin with. Behind gate() like every app. */
    void openGo(String go, String id) {
        Intent i = new Intent("de.firefree.player.OPEN").setPackage(MediaApp.FIREFREE).putExtra("go", go).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        if (id != null) i.putExtra("id", id);
        stopTrailer();
        stopTheme();
        try { startPlayer(i, go); } catch (Exception e) { toast("Fire Free lässt sich nicht öffnen"); }
    }

    void filmabend() { startActivityForResult(new Intent(this, FilmAbendActivity.class), 41); }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        if (req != 41 || res != RESULT_OK || data == null || data.getStringExtra("id") == null) return;
        Jf.Item it = new Jf.Item();
        it.id = data.getStringExtra("id");
        openInJellyfin(it); // like any card, PIN lock included
    }

    /** The home row for the channel: one wide card, only when the library has music videos (and the switch is on) and the row "Fire Free" has no tile for them. */
    void mvRow() {
        Section s = sections.get("mv");
        boolean on = mvOn() && !(rowOn("ff") && ffInstalled()), has = s.items.getChildCount() > 0;
        if (!on) {
            if (has) { boolean f = indexOfFocus(s) >= 0; s.items.removeAllViews(); if (f) focusRow(sections.get("apps")); }
            s.view.setVisibility(View.GONE);
            return;
        }
        s.view.setVisibility(View.VISIBLE);
        if (has) return;
        View box = textCard("Endlos gemischt", "Video nach Video", this::musicVideos);
        s.items.addView(box);
    }

    void sleepMenu() {
        List<String> labels = Arrays.asList("Aus", "15 Min", "30 Min", "45 Min", "60 Min", "90 Min");
        menu("Einschlaftimer", null, labels, null, which -> {
            if (which == 0) HomeService.cancelSleep(this); else HomeService.startSleep(this, SLEEP_MIN[which]);
            ui.removeCallbacks(tick);
            tick.run();
        });
    }

    static final int[] KITCHEN_MIN = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30, 45, 60, 90};

    /** Name (optional) and minutes; while one runs, first of all its end. */
    void kitchenMenu(String name) {
        List<String> labels = new ArrayList<>(), vals = new ArrayList<>();
        List<Runnable> acts = new ArrayList<>();
        if (KitchenTimer.left(this) > 0) { labels.add("Beenden"); vals.add(prefs.getString("ktName", "")); acts.add(() -> KitchenTimer.cancel(this)); }
        labels.add("Name");
        vals.add(name.isEmpty() ? "Ohne" : name);
        acts.add(() -> kitchenName(name));
        for (int m : KITCHEN_MIN) {
            labels.add(m + " Min");
            vals.add(null);
            acts.add(() -> toast(KitchenTimer.start(this, m, name) ? "Küchentimer: " + m + " Min" : "Der Küchentimer braucht Fire Free in den Bedienungshilfen"));
        }
        menu("Küchentimer", null, labels, vals, w -> acts.get(w).run());
    }

    void kitchenName(String name) {
        Panel p = openPanel("Küchentimer", null);
        EditText in = input("Name, zum Beispiel Nudeln");
        in.setText(name);
        in.setFilters(new android.text.InputFilter[] {new android.text.InputFilter.LengthFilter(24)});
        in.setImeOptions(EditorInfo.IME_ACTION_DONE);
        dialogField(p, in, "");
        View next = panelRow(p, "Weiter", null, () -> kitchenMenu(in.getText().toString().trim()));
        in.setOnEditorActionListener((v, a, e) -> { hideKeyboard(); next.requestFocus(); return true; });
        p.focus();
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
        int h = Look.u(60), w = Look.u(2 * Look.WIDE_W + Look.GAP);
        FrameLayout bar = new FrameLayout(this);
        RoundImage img = new RoundImage(this, Look.u(Look.R_CARD));
        bar.addView(img, new FrameLayout.LayoutParams(h, h));
        Img.into(img, Jf.poster(it, 160));
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setGravity(Gravity.CENTER_VERTICAL);
        col.addView(Look.line(this, top, Look.T_META, INK, Look.MEDIUM));
        col.addView(Look.line(this, sub.isEmpty() ? where : sub + " · " + where, Look.T_CAPTION, Look.INK3, Look.REGULAR), below(-2, 2));
        FrameLayout.LayoutParams lc = new FrameLayout.LayoutParams(-1, -1);
        lc.setMargins(h + Look.u(Look.S1H), 0, Look.u(84), 0);
        bar.addView(col, lc);
        TextView st = Look.text(this, paused ? "Weiter" : "Pause", Look.T_CAPTION, INK, Look.BOLD);
        FrameLayout.LayoutParams ls = new FrameLayout.LayoutParams(-2, -2, Gravity.END | Gravity.CENTER_VERTICAL);
        ls.setMarginEnd(Look.u(16));
        bar.addView(st, ls);
        bar.setContentDescription("Jetzt läuft: " + top);
        card(bar, w, h);
        Press.click(bar, Look.ZOOM, .94f, () -> net.execute(() -> {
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
    boolean wxOn() { return pref("wxOn", 0) == 1 && !prefs.getString("wxLat", "").isEmpty(); }

    void wxShow() {
        String t = wxOn() ? prefs.getString("wxText", "") : "";
        int code = prefs.getInt("wxCode", -1);
        int tint = Weather.tint(prefs.getFloat("wxTemp", 18f));
        boolean day = prefs.getBoolean("wxDay", true);
        header.wx.setVisibility(t.isEmpty() ? View.GONE : View.VISIBLE);
        header.wx.setTextColor(Look.mix(tint, INK, .8f)); // only a hint of the temperature colour
        wxLine();
        header.wxIcon.setVisibility(code < 0 || t.isEmpty() ? View.GONE : View.VISIBLE);
        header.wxIcon.set(Math.max(code, 0), day);
        wxAnim();
    }

    static String iso(String pattern) { return new java.text.SimpleDateFormat(pattern, Locale.US).format(new java.util.Date()); }

    /** The temperature, and "Regen ab 17 Uhr" beside the logo when that is near, in place of the data rate. */
    void wxLine() {
        String t = wxOn() ? prefs.getString("wxText", "") : "", rain = "";
        boolean sleep = HomeService.sleepAt > System.currentTimeMillis();
        if (!t.isEmpty() && !sleep && System.currentTimeMillis() - prefs.getLong("wxAt", 0) < 3 * 3600_000L)
            rain = Forecast.rain(prefs.getString("wxHours", ""), iso("yyyy-MM-dd'T'HH:mm"), prefs.getInt("wxCode", 0));
        if (pref("clock", 0) == 1) rain = rain.replace(" ab ", " "); // the 12-hour clock is wider
        setT(header.wx, t);
        setT(header.rain, rain);
        header.rain.setVisibility(rain.isEmpty() ? View.GONE : View.VISIBLE);
        header.rate.setVisibility(showRate() && rain.isEmpty() ? View.VISIBLE : View.GONE);
    }

    /** The loop runs only while its bar can be seen: resumed, not under the quiet screen, motion allowed. */
    void wxAnim() { if (header != null) header.wxIcon.setActive(resumed && !ambientOn && motionAllowed()); }

    final Runnable wxTick = new Runnable() {
        @Override public void run() {
            ui.removeCallbacks(this);
            wxShow();
            if (!wxOn() || !resumed) return;
            long age = prefs.contains("wxDays") ? System.currentTimeMillis() - prefs.getLong("wxAt", 0) : Long.MAX_VALUE;
            if (age < 30 * 60_000L) { ui.postDelayed(this, 30 * 60_000L - age); return; }
            net.execute(() -> {
                boolean got = false;
                try {
                    String[] w = Weather.now(prefs.getString("wxLat", ""), prefs.getString("wxLon", ""));
                    prefs.edit().putString("wxText", w[0]).putInt("wxCode", Integer.parseInt(w[1])).putBoolean("wxDay", w[2].equals("1"))
                            .putFloat("wxTemp", Float.parseFloat(w[3])).putString("wxMax", w[4]).putString("wxMin", w[5])
                            .putString("wxHours", w[6]).putString("wxDays", w[7]).putLong("wxAt", System.currentTimeMillis()).apply();
                    got = true;
                } catch (Exception e) { android.util.Log.w("FireFree", "weather: " + e); } // the old reading stays
                long next = got ? 30 * 60_000L : 2 * 60_000L; // just switched on: the WLAN is there in a moment
                ui.post(() -> { wxShow(); ambCards(); ui.removeCallbacks(this); if (resumed) ui.postDelayed(this, next); });
            });
        }
    };

    void cityDialog() {
        Panel p = openPanel("Ort für das Wetter", null);
        EditText in = input("Stadt");
        in.setText(prefs.getString("wxCity", ""));
        in.setImeOptions(EditorInfo.IME_ACTION_DONE);
        dialogField(p, in, "");
        View save = panelRow(p, "Speichern", null, () -> {
            String c = in.getText().toString().trim();
            if (c.isEmpty()) return;
            net.execute(() -> {
                try {
                    String[] r = Weather.find(c);
                    ui.post(() -> {
                        if (r == null) { toast("Ort nicht gefunden"); return; }
                        prefs.edit().putString("wxCity", r[0]).putString("wxLat", r[1]).putString("wxLon", r[2]).putLong("wxAt", 0)
                                .remove("wxText").remove("wxCode").remove("wxHours").remove("wxDays").apply(); // the old place's weather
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

    /** The server's film and series genres under their short German names. */
    List<String> filmGenres() {
        List<String> l = Genres.show(jf.genres(false));
        l.sort(java.text.Collator.getInstance(Locale.GERMANY));
        return l;
    }

    /** "Alle" + the genres; the pref holds the name. */
    View genreCard(String key, String title) { return genreCard(key, title, false); }

    View genreCard(String key, String title, boolean musicVideos) {
        List<String> all = musicVideos ? new ArrayList<>(jf.musicVideoGenres(false)) : filmGenres();
        all.add(0, "Alle");
        String kept = prefs.getString(key, "");
        if (!musicVideos && !kept.isEmpty()) kept = Genres.show(Arrays.asList(kept)).get(0); // an older version stored the server's name
        if (!kept.isEmpty() && !all.contains(kept)) all.add(kept); // still filters, so it must be seen
        if ((musicVideos ? jf.musicVideoGenres(false) : jf.genres(false)).isEmpty() && jf.connected()) net.execute(() -> { if (!(musicVideos ? jf.musicVideoGenres(true) : jf.genres(true)).isEmpty()) ui.post(this::refreshPage); });
        return choiceRow(title, all.toArray(new String[0]), () -> {
                    String g = prefs.getString(key, "");
                    return Math.max(0, all.indexOf(musicVideos || g.isEmpty() ? g : Genres.show(Arrays.asList(g)).get(0)));
                },
                n -> prefs.edit().putString(key, n == 0 ? "" : all.get(n)).apply());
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
    boolean hasPin() { return pin.has(); }

    /** The one door to other apps: runs `go` at once, or after the PIN when one of the packages is locked. */
    void gate(Runnable go, String... pkgs) {
        for (String p : pkgs) if (isLocked(p)) { askPin("PIN", go); return; }
        go.run();
    }

    boolean isLocked(String pkg) { return hasPin() && prefs.getStringSet("locked", Collections.emptySet()).contains(pkg); }

    void pinDialog(String title, java.util.function.Consumer<String> done) {
        int[] d = {0, 0, 0, 0};
        int[] at = {0};
        TextView[] t = new TextView[4];
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER);
        row.setPadding(0, Look.u(Look.S0), 0, Look.u(Look.S1));
        for (int i = 0; i < 4; i++) {
            t[i] = Look.text(this, "", Look.T_PAGE, INK, Look.BOLD);
            t[i].setGravity(Gravity.CENTER);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(Look.u(56), Look.u(64));
            lp.leftMargin = i == 0 ? 0 : Look.u(Look.S1H);
            t[i].setForeground(new Look.Ring(Look.R_CARD));
            row.addView(t[i], lp);
        }
        Runnable draw = () -> {
            for (int i = 0; i < 4; i++) {
                t[i].setText(i < at[0] ? "•" : i == at[0] ? String.valueOf(d[i]) : "–");
                t[i].setBackground(Look.box(Look.CARD, Look.R_CARD));
                ((Look.Ring) t[i].getForeground()).on(i == at[0]);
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
        if (pin.waitSeconds() > 0) { toast("Zu viele Versuche. Bitte in " + pin.waitSeconds() + " s erneut."); return; }
        pinDialog(title, p -> {
            if (pin.check(p)) ok.run();
            else if (pin.waitSeconds() > 0) toast("Zu viele Versuche. Bitte in " + pin.waitSeconds() + " s erneut.");
            else toast("Falsche PIN");
        });
    }

    void newPin(Runnable then) {
        pinDialog("Neue PIN", a -> ui.post(() -> pinDialog("PIN wiederholen", b -> {
            if (!a.equals(b)) { toast("PINs sind verschieden"); return; }
            pin.set(a);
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
            else { pin.clear(); prefs.edit().remove("locked").apply(); refreshPage(); }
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
        if ("media".equals(pkg)) pkg = mediaApp;
        else if ("last".equals(pkg)) pkg = prefs.getString("lastApp", null);
        else if (!installed(pkg) && pkg.equals("org.smarttube.stable")) pkg = "org.smarttube.beta";
        if (pkg == null || !installed(pkg)) return;
        String p = pkg;
        ui.postDelayed(() -> { if (resumed && !ambientOn) launch(p); }, 700); // a locked app still asks for the PIN
    }

    // ------------------------------------------------------------------ motion preferences

    /** System "Animationen entfernen" (animator scale 0) switches all automatic motion off. */
    boolean motionAllowed() {
        return android.provider.Settings.Global.getFloat(getContentResolver(), android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f) > 0f;
    }

    boolean autoTrailer() { return prefs.getBoolean("autoTrailer", true) && motionAllowed(); }

    boolean autoRotate() { return prefs.getBoolean("autoRotate", true) && motionAllowed(); }

    /** Row whose choices open in a menu; the value changes in place. */
    View choiceRow(String title, String[] labels, java.util.function.IntSupplier get, java.util.function.IntConsumer set) {
        LinearLayout[] r = {null};
        r[0] = setRow(title, labels[get.getAsInt()], null, () -> choose(title, labels, get.getAsInt(), n -> {
            set.accept(n);
            setT((TextView) r[0].getChildAt(1), labels[n]);
        }));
        return r[0];
    }

    /** Setting with a few named choices: An/Aus is a switch, anything else a menu. The pref stores the index. */
    View choiceCard(String title, String key, String[] labels, int def) {
        java.util.function.IntConsumer set = n -> { prefs.edit().putInt(key, n).apply(); onPref(key); };
        java.util.function.IntSupplier get = () -> Math.min(pref(key, def), labels.length - 1);
        int an = Arrays.asList(labels).indexOf("An");
        if (labels.length == 2 && an >= 0 && labels[1 - an].equals("Aus")) return switchRow(title, get.getAsInt() == an, on -> set.accept(on ? an : 1 - an));
        return choiceRow(title, labels, get, set);
    }

    /** A "Startseite" setting changed: apply what is already on screen. */
    void onPref(String key) {
        if (key.equals("accentImg")) {
            if (pref(key, 0) == 0) { bgAccentKey = null; applyAccent(bg[bgFront].getDrawable(), bgKey); } else Accent.brand(true);
        } else if (key.equals("tod")) {
            applyTimeOfDay(true);
        } else if (key.equals("mv_on")) {
            mvRow();
        } else if (key.equals("hide_ff") || key.equals("hide_eve")) {
            ffRow();
        } else if (key.equals("hide_now")) {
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
            tick.run();
            ui.removeCallbacks(netTick);
            lastRx = -1;
            netTick.run();
        } else if (key.equals("shuffleMin")) {
            scheduleShuffle();
        }
    }

    View toggleCard(String title, String key) {
        if (!key.equals("themeMusic") && !motionAllowed()) return setRow(title, "Aus (System)", null, () -> toggleAuto(key));
        return switchRow(title, prefs.getBoolean(key, true), on -> toggleAuto(key));
    }

    // ------------------------------------------------------------------ full pages (top buttons)

    static final String[] PAGES = {null, "apps", "settings"}; // behind Header.TABS; the search has no tab
    FrameLayout pageLayer;
    List<ResolveInfo> allApps = new ArrayList<>();
    String currentPage;
    View pageReturnFocus;

    boolean pageOpen() { return pageLayer != null && currentPage != null; }

    /** Rebuild the open page (e.g. after a toggle) and keep the focus on the same card. */
    /** Connected or logged out: search and settings look different, also the ones kept in the background. */
    void refreshPages() {
        for (String k : new ArrayList<>(pageBodies.keySet())) if (!k.equals(currentPage)) dropPage(k);
        refreshPage();
    }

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

    // Pages are built once and kept: switching only shows another one.
    final Map<String, View> pageBodies = new HashMap<>();
    final Map<String, View> pageFirst = new HashMap<>();

    void dropPage(String kind) {
        View v = pageBodies.remove(kind);
        if (v != null) pageLayer.removeView(v);
        pageFirst.remove(kind);
    }

    /** Search, all apps or settings as a full page over the home screen. Back or Home closes it. */
    void openPage(String kind) { openPage(kind, false); }

    /** stay: the focus stays in the bar (switched by moving through it). */
    void openPage(String kind, boolean stay) {
        boolean wasOpen = pageOpen(), fresh = !kind.equals(currentPage);
        if (!wasOpen) pageReturnFocus = getCurrentFocus();
        currentPage = kind;
        if (fresh && kind.equals("settings")) { // always starts at its first page
            setGroup = setFrom = null;
            dropPage(kind);
        }
        stopTrailer();
        stopTheme();
        stopRotation();
        ui.removeCallbacks(trailerStart);
        View body = pageBodies.get(kind);
        if (body == null) {
            body = buildPage(kind);
            pageBodies.put(kind, body);
            pageLayer.addView(body, new FrameLayout.LayoutParams(-1, -1));
        }
        header.setHidden(false);
        header.setScroll(0);
        header.setActive(Arrays.asList(PAGES).indexOf(kind));
        for (Map.Entry<String, View> e : pageBodies.entrySet()) {
            boolean me = e.getKey().equals(kind);
            ((ViewGroup) e.getValue()).setDescendantFocusability(me ? ViewGroup.FOCUS_AFTER_DESCENDANTS : ViewGroup.FOCUS_BLOCK_DESCENDANTS);
            e.getValue().setVisibility(me ? View.VISIBLE : View.GONE);
        }
        scroller.setDescendantFocusability(ViewGroup.FOCUS_BLOCK_DESCENDANTS); // focus can't escape to the page behind
        if (!wasOpen) {
            pageLayer.animate().cancel();
            pageLayer.setAlpha(0f);
            pageLayer.setVisibility(View.VISIBLE);
            pageLayer.animate().alpha(1f).setDuration(Look.PAGE_MS).setInterpolator(EASE).withLayer().start();
        } else if (fresh) { // every page fades in, like the player's
            body.setAlpha(0f);
            body.animate().alpha(1f).setDuration(Look.PAGE_MS).setInterpolator(EASE).withLayer().start();
        }
        View first = pageFirst.get(kind);
        if (!stay && first != null) ui.post(first::requestFocus);
    }

    /** One page under the fixed bar: its title stands, the content scrolls below it. */
    View buildPage(String kind) {
        FrameLayout pg = new FrameLayout(this);
        boolean search = kind.equals("search");
        TextView h = Look.text(this, search ? "Suchen" : kind.equals("apps") ? "Apps" : setGroup != null ? setGroup : "Einstellungen", Look.T_PAGE, INK, Look.BOLD);
        FrameLayout.LayoutParams lh = new FrameLayout.LayoutParams(-2, -2);
        lh.setMargins(Look.u(Look.EDGE), Look.u(search ? 106 : Look.PAGE_TOP), 0, 0);
        if (search || kind.equals("settings")) { lh.gravity = Gravity.CENTER_HORIZONTAL; lh.leftMargin = 0; }
        pg.addView(h, lh);
        ScrollView sv = new SoftScroll(this) { // not drawn: only keeps the focused row clear of the cut below the title and the screen edge
            @Override public int getVerticalFadingEdgeLength() { return Look.u(24); }
        };
        sv.setFocusable(false); // otherwise the page itself takes the focus and no card shows it
        sv.setVerticalScrollBarEnabled(false);
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setClipChildren(false);
        body.setClipToPadding(false); // zoom and ring of the first card reach into the margin
        int side = kind.equals("settings") ? (getResources().getDisplayMetrics().widthPixels - Look.u(Look.SET_W)) / 2 : Look.u(Look.EDGE); // the settings stand in the middle
        body.setPadding(side, Look.u(Look.S1H), side, Look.u(60));
        sv.addView(body);
        FrameLayout.LayoutParams ls = new FrameLayout.LayoutParams(-1, -1);
        ls.topMargin = Look.u(search ? 204 : Look.PAGE_BODY);
        pg.addView(sv, ls);
        View first;
        switch (kind) {
            case "search":
                first = searchPage(pg, body);
                break;
            case "apps": {
                List<View> cards = new ArrayList<>();
                for (ResolveInfo ri : allApps) cards.add(appCard(ri));
                grid(body, cards, 6, Look.GAP);
                first = cards.isEmpty() ? null : cards.get(0);
                break;
            }
            default: {
                List<View> cards = new ArrayList<>();
                if (setGroup != null) cards = groupCards(setGroup);
                else for (String n : GROUPS) cards.add(setRow(n, n.equals("Konto und Update") && updAvailable() ? "Update verfügbar" : "", null, () -> openGroup(n)));
                for (View v : cards) body.addView(v);
                first = cards.get(setGroup != null ? 0 : Math.max(0, Arrays.asList(GROUPS).indexOf(setFrom)));
            }
        }
        if (first != null) pageFirst.put(kind, first);
        return pg;
    }

    void closePage() {
        if (!pageOpen()) return;
        scroller.setDescendantFocusability(ViewGroup.FOCUS_AFTER_DESCENDANTS);
        for (View v : pageBodies.values()) ((ViewGroup) v).setDescendantFocusability(ViewGroup.FOCUS_BLOCK_DESCENDANTS);
        pageLayer.animate().cancel();
        pageLayer.animate().alpha(0f).setDuration(Look.PAGE_MS).setInterpolator(EASE).withLayer().withEndAction(() -> {
            if (pageLayer.getAlpha() == 0f) pageLayer.setVisibility(View.GONE);
        }).start();
        currentPage = null;
        hideKeyboard();
        header.setActive(0);
        header.setScroll(scroller.getScrollY());
        View back = pageReturnFocus;
        if (header.has(getCurrentFocus()) || header.has(back)) header.focusTab(0); // another tab would open its page again
        else if (back != null && back.isAttachedToWindow()) back.requestFocus();
        else focusHome();
    }

    /** Cards in rows of `perRow`; each card keeps its own size and gap. */
    void grid(LinearLayout col, List<View> cards, int perRow, int below) {
        LinearLayout row = null;
        for (int i = 0; i < cards.size(); i++) {
            if (i % perRow == 0) {
                row = new LinearLayout(this);
                row.setClipChildren(false);
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
                lp.bottomMargin = Look.u(below);
                col.addView(row, lp);
            }
            row.addView(cards.get(i));
        }
    }

    boolean keyboardShown() { return TvKeyboard.shown(); }

    void stillHere() { lastInput = SystemClock.elapsedRealtime(); }

    void hideKeyboard() { TvKeyboard.close(); }

    List<String> recentSearches() {
        String r = prefs.getString("recent", "");
        return r.isEmpty() ? new ArrayList<>() : new ArrayList<>(Arrays.asList(r.split("\n")));
    }

    TextView rowTitle(String s, int top) {
        TextView t = Look.text(this, s, Look.T_ROW, INK, Look.BOLD);
        t.setLayoutParams(below(-2, top));
        return t;
    }

    View chip(String label, Runnable click) {
        TextView c = Look.line(this, label, Look.T_CAPTION, 0xFFF0F0F2, Look.BOLD);
        c.setPadding(Look.u(Look.S1H), 0, Look.u(Look.S1H), 0);
        c.setGravity(Gravity.CENTER_VERTICAL);
        GradientDrawable bg = Look.box(Look.CARD, 15);
        bg.setStroke(Look.u(1), Look.LINE);
        c.setBackground(bg);
        Look.focus(c, 15, Look.ZOOM);
        Press.click(c, Look.ZOOM, .94f, click);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, Look.u(30));
        lp.setMarginEnd(Look.u(8));
        c.setLayoutParams(lp);
        return c;
    }

    /** Coloured genre tile with a big faint symbol; `n` spreads the hues. */
    View genreTile(String name, int n, Runnable click) {
        int c = Look.tileColor(n * 137.5f % 360), w = (getResources().getDisplayMetrics().widthPixels - 2 * Look.u(Look.EDGE) - 4 * Look.u(12)) / 5;
        FrameLayout v = new FrameLayout(this);
        GradientDrawable g = Look.fade(GradientDrawable.Orientation.TL_BR, Look.mix(c, 0xFFFFFFFF, .10f), Look.mix(c, 0xFF000000, .14f));
        g.setCornerRadius(Look.u(Look.R_CARD));
        v.setBackground(g);
        FrameLayout.LayoutParams li = new FrameLayout.LayoutParams(Look.u(48), Look.u(48), Gravity.END | Gravity.TOP);
        li.setMargins(0, Look.u(Look.S1), Look.u(Look.S1), 0);
        v.addView(new GenreIcon(this, name, Look.mix(c, 0xFFFFFFFF, .55f) & 0xFFFFFF | 0x59000000), li);
        FrameLayout.LayoutParams lt = new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM);
        lt.setMargins(Look.u(Look.S1H), 0, Look.u(Look.S1H), Look.u(Look.S1));
        v.addView(Look.line(this, name, Look.T_BODY, INK, Look.BOLD), lt);
        Look.focus(v, Look.R_CARD, Look.ZOOM);
        Press.click(v, Look.ZOOM, .94f, click);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(w, w * 9 / 16);
        lp.setMarginEnd(Look.u(12));
        v.setLayoutParams(lp);
        return v;
    }

    LinearLayout searchResults;
    int searchRun; // counts searches: an answer to an older one is dropped

    /** Field over the full width; below it the last searches and the genres, or the results of what is typed. */
    View searchPage(FrameLayout pg, LinearLayout col) {
        EditText in = input("Filme, Serien, Musik");
        in.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        FrameLayout.LayoutParams li = new FrameLayout.LayoutParams(-1, Look.u(Look.CTA));
        li.setMargins(Look.u(Look.EDGE), Look.u(148), Look.u(Look.EDGE), 0);
        pg.addView(in, li);
        TextView status = Look.text(this, "", Look.T_BODY, INK2, Look.REGULAR);
        LinearLayout results = new LinearLayout(this), start = new LinearLayout(this), recent = new LinearLayout(this), genres = new LinearLayout(this), chips = new LinearLayout(this);
        for (LinearLayout l : new LinearLayout[] {results, start, recent, genres}) { l.setOrientation(LinearLayout.VERTICAL); l.setClipChildren(false); }
        col.addView(status);
        col.addView(results);
        col.addView(start);
        start.addView(recent);
        start.addView(genres);
        searchResults = results;
        if (!jf.connected()) { status.setText("Erst Jellyfin verbinden (Einstellungen → Konto und Update)."); return in; }
        status.setVisibility(View.GONE);
        recent.addView(rowTitle("Zuletzt gesucht", 0));
        HorizontalScrollView hs = new FocusRow(this);
        hs.setHorizontalScrollBarEnabled(false);
        hs.setClipToPadding(false);
        hs.setPadding(0, Look.u(Look.S1), 0, Look.u(Look.S3));
        hs.addView(chips);
        recent.addView(hs);

        java.util.function.Consumer<String> say = t -> { status.setText(t); status.setVisibility(t.isEmpty() ? View.GONE : View.VISIBLE); };
        Runnable idle = () -> { searchRun++; results.removeAllViews(); in.setNextFocusDownId(View.NO_ID); say.accept(""); start.setVisibility(View.VISIBLE); };
        // focus: the first result takes it (after "Fertig", a chip or a genre), never while typing
        Search go = (term, fetch, focus) -> { // term: what was typed, null for a genre (no best hit there)
            int run = ++searchRun;
            net.execute(() -> {
                List<Jf.Item> got = null;
                try { got = Jf.parse(fetch.call()); } catch (Exception ignored) {}
                List<Jf.Item> items = got;
                ui.post(() -> {
                    if (run != searchRun || !"search".equals(currentPage)) return;
                    View f = getCurrentFocus();
                    boolean in2 = f != null && inside(f, results); // new hits keep the focus on the same title
                    String had = in2 && f.getTag() instanceof Jf.Item ? ((Jf.Item) f.getTag()).id : null;
                    if (in2) in.requestFocus();
                    results.removeAllViews();
                    in.setNextFocusDownId(View.NO_ID);
                    start.setVisibility(View.GONE);
                    if (items == null) { say.accept("Server nicht erreichbar."); return; }
                    List<View> shown = new ArrayList<>(); // what can be focused, in order
                    if (term == null) {
                        for (Jf.Item it : items) shown.add(mediaCard(it, true, false, it.name));
                        grid(results, shown, 6, 20);
                    } else {
                        items.sort(java.util.Comparator.<Jf.Item>comparingInt(it -> Best.rank(it.name, term)).thenComparingInt(it -> Best.kind(it.type)));
                        if (items.size() > 30) items.subList(30, items.size()).clear();
                        hits(results, items, term, shown);
                    }
                    say.accept(shown.isEmpty() ? "Keine Treffer." : "");
                    if (shown.isEmpty()) return;
                    shown.get(0).setId(View.generateViewId());
                    in.setNextFocusDownId(shown.get(0).getId()); // not the tile that happens to stand below the middle of the field
                    if (focus) shown.get(0).requestFocus();
                    else if (had != null) for (View v : shown) if (v.getTag() instanceof Jf.Item && had.equals(((Jf.Item) v.getTag()).id)) { v.requestFocus(); break; }
                });
            });
        };
        java.util.function.Function<String, java.util.concurrent.Callable<String>> find = t -> () -> jf.search(t, pref("hide_searchMusic", 0) == 0);
        Runnable typed = () -> { String t = in.getText().toString().trim(); if (t.length() < 2) idle.run(); else go.run(t, find.apply(t), false); };
        in.addTextChangedListener(new android.text.TextWatcher() {
            public void beforeTextChanged(CharSequence c, int a, int b, int d) {}
            public void onTextChanged(CharSequence c, int a, int b, int d) {}
            public void afterTextChanged(android.text.Editable e) { ui.removeCallbacks(typed); ui.postDelayed(typed, 400); }
        });
        java.util.function.Consumer<String> open = t -> { in.setText(t); ui.removeCallbacks(typed); go.run(t, find.apply(t), true); };
        Runnable recentRebuild = () -> {
            chips.removeAllViews();
            List<String> r = pref("hide_recent", 0) == 0 ? recentSearches() : new ArrayList<>();
            for (String t : r) chips.addView(chip(t, () -> open.accept(t)));
            recent.setVisibility(r.isEmpty() ? View.GONE : View.VISIBLE);
        };
        recentRebuild.run();
        Runnable genreRebuild = () -> {
            genres.removeAllViews();
            List<String> gl = pref("hide_genres", 0) == 0 ? filmGenres() : new ArrayList<>();
            if (gl.isEmpty()) return;
            genres.addView(rowTitle("Nach Genre durchsuchen", 0));
            genres.getChildAt(0).setPadding(0, 0, 0, Look.u(Look.S1H));
            List<View> tiles = new ArrayList<>();
            for (String t : gl) tiles.add(genreTile(t, tiles.size(), () -> { in.setText(t); ui.removeCallbacks(typed); go.run(null, () -> jf.byGenre(t), true); }));
            grid(genres, tiles, 5, 12);
        };
        genreRebuild.run();
        net.execute(() -> { // genres change rarely: refresh quietly, redraw only if the list changed
            String before = jf.prefs.getString("genres", "");
            jf.genres(true);
            if (!before.equals(jf.prefs.getString("genres", ""))) ui.post(genreRebuild);
        });
        in.setOnEditorActionListener((v, a, e) -> {
            hideKeyboard(); // "Fertig": keyboard away, the results get the focus
            String term = in.getText().toString().trim();
            if (term.isEmpty()) return true;
            List<String> r = recentSearches();
            r.remove(term);
            r.add(0, term);
            prefs.edit().putString("recent", TextUtils.join("\n", r.subList(0, Math.min(8, r.size())))).apply();
            recentRebuild.run();
            open.accept(term);
            return true;
        });
        return in;
    }

    interface Search { void run(String term, java.util.concurrent.Callable<String> fetch, boolean focus); }

    static boolean inside(View v, View parent) {
        for (android.view.ViewParent p = v.getParent(); p != null; p = p.getParent()) if (p == parent) return true;
        return false;
    }

    /** The row of hits v belongs to, null elsewhere. */
    static View rowOf(View v) {
        for (Object p = v; p instanceof View; p = ((View) p).getParent()) if ("hits".equals(((View) p).getTag())) return (View) p;
        return null;
    }

    /** The best hit large on the left, the other titles beside it and in rows below, each kind with its heading; then the songs as a list. */
    void hits(LinearLayout results, List<Jf.Item> items, String term, List<View> shown) {
        View best = !items.isEmpty() && Best.rank(items.get(0).name, term) <= Best.STARTS ? bestCard(items.remove(0)) : null;
        List<List<View>> groups = new ArrayList<>();
        List<Integer> heads = new ArrayList<>(), widths = new ArrayList<>();
        int gap = Look.u(Look.GAP), edge = Look.u(Look.EDGE);
        for (int k = 0; k < Best.TILES.length; k++) {
            List<View> g = new ArrayList<>();
            int w = -gap;
            for (Jf.Item it : items) if (Best.TILES[k].equals(it.type)) {
                View c = mediaCard(it, !it.isEpisode(), false, it.name);
                if (it.isEpisode() && it.series != null) ((Tile) c).third(it.name); // two hits of one series must not look alike
                g.add(c);
                w += c.getLayoutParams().width + gap;
            }
            if (!g.isEmpty()) { groups.add(g); heads.add(k); widths.add(w); }
        }
        int[] ws = new int[widths.size()];
        for (int i = 0; i < ws.length; i++) ws[i] = widths.get(i);
        int[] at = Best.rows(best == null ? 0 : best.getLayoutParams().width, ws, gap, getResources().getDisplayMetrics().widthPixels - 2 * edge);
        int n = best == null ? 0 : 1;
        for (int r : at) n = Math.max(n, r + 1);
        for (int r = 0; r < n; r++) {
            HorizontalScrollView hs = new FocusRow(this);
            hs.setTag("hits");
            hs.setHorizontalScrollBarEnabled(false);
            hs.setFocusable(false);
            hs.setClipToPadding(false);
            hs.setPadding(edge, 0, edge, Look.u(Look.ROW_BOTTOM));
            LinearLayout row = new LinearLayout(this);
            row.setClipChildren(false);
            hs.addView(row);
            if (r == 0 && best != null) { row.addView(headed("Bester Treffer", best)); shown.add(best); }
            for (int i = 0; i < at.length; i++) if (at[i] == r) {
                List<View> g = groups.get(i);
                for (View v : g) row.addView(headed(v == g.get(0) ? Best.HEADS[heads.get(i)] : "", v));
                shown.addAll(g);
            }
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
            lp.leftMargin = lp.rightMargin = -edge; // the row runs to the screen edges
            results.addView(hs, lp);
        }
        boolean head = false;
        for (Jf.Item it : items) if ("Audio".equals(it.type)) {
            if (!head) results.addView(rowTitle("Lieder", 0));
            head = true;
            View s = songRow(it);
            results.addView(s);
            shown.add(s);
        }
    }

    /** A tile under a heading (the first of its kind) or under the same empty space, so all pictures of a row start at one height. */
    View headed(String title, View tile) {
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setClipChildren(false);
        TextView h = Look.text(this, title, Look.T_ROW, INK, Look.BOLD);
        h.setSingleLine(true);
        col.addView(h, new LinearLayout.LayoutParams(-2, Look.u(36)));
        col.addView(tile);
        return col;
    }

    View songRow(Jf.Item it) {
        LinearLayout box = new LinearLayout(this);
        box.setGravity(Gravity.CENTER_VERTICAL);
        box.setPadding(Look.u(Look.S1), 0, Look.u(Look.GAP), 0);
        RoundImage img = new RoundImage(this, Look.u(6));
        Img.into(img, Jf.poster(it, 120));
        box.addView(img, new LinearLayout.LayoutParams(Look.u(40), Look.u(40)));
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.addView(Look.line(this, it.name, Look.T_BODY, INK, Look.BOLD));
        if (it.artist != null) col.addView(Look.line(this, it.artist, Look.T_CAPTION, INK2, Look.REGULAR));
        LinearLayout.LayoutParams lc = new LinearLayout.LayoutParams(0, -2, 1f);
        lc.leftMargin = Look.u(Look.S1H);
        box.addView(col, lc);
        Look.focus(box, Look.R_CARD, 1f);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, Look.u(56));
        lp.topMargin = Look.u(Look.S0);
        box.setLayoutParams(lp);
        box.setContentDescription(it.name + (it.artist != null ? ", " + it.artist : "") + ", Lied");
        box.setTag(it); // the Menu key opens itemMenu for it
        Press.click(box, 1f, .98f, () -> openTitle(it));
        return box;
    }

    /** The hit whose name fits best: large, first in the first row. */
    View bestCard(Jf.Item it) {
        int h = Look.u(it.isSquare() ? Look.SQUARE : Look.POSTER_H), w = it.isSquare() ? h : Look.u(Look.POSTER_W);
        LinearLayout box = new LinearLayout(this);
        box.setGravity(Gravity.CENTER_VERTICAL);
        RoundImage img = new RoundImage(this, Look.u(Look.R_CARD));
        box.addView(img, new LinearLayout.LayoutParams(w, h));
        Img.into(img, Jf.poster(it, 360));
        String kind = it.isEpisode() ? "Folge" : it.isAlbum() ? "Album" : "MusicArtist".equals(it.type) ? "Künstler" : "Audio".equals(it.type) ? "Lied" : "Series".equals(it.type) ? "Serie" : "Film";
        List<String> m = new ArrayList<>();
        m.add(kind);
        if (it.isEpisode()) { if (it.series != null) m.add(it.series); m.add(it.episodeLabel(" ")); }
        else if (it.isSquare() && it.artist != null && !it.artist.equals(it.name)) m.add(it.artist);
        if (it.year > 0) m.add(String.valueOf(it.year));
        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        TextView t = Look.text(this, it.name, Look.T_ROW, INK, Look.BOLD);
        t.setMaxLines(3);
        t.setEllipsize(TextUtils.TruncateAt.END);
        col.addView(t);
        col.addView(Look.line(this, TextUtils.join(" · ", m), Look.T_BODY, INK2, Look.REGULAR), below(-2, 8));
        LinearLayout.LayoutParams lc = new LinearLayout.LayoutParams(0, -2, 1f);
        lc.setMargins(Look.u(Look.GAP), 0, Look.u(Look.S1), 0);
        box.addView(col, lc);
        card(box, w + Look.u(192), h);
        box.setContentDescription("Bester Treffer: " + it.name + ", " + kind);
        box.setTag(it); // the Menu key opens itemMenu for it
        Press.click(box, Look.ZOOM, .94f, () -> openTitle(it));
        return box;
    }

    /** A card without a picture, as large as the ones beside it. */
    View textCard(String t, String sub, Runnable click) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.BOTTOM);
        box.setPadding(Look.u(Look.S1H), Look.u(Look.S1), Look.u(Look.S1H), Look.u(Look.S1H));
        box.addView(Look.line(this, t, Look.T_META, INK, Look.MEDIUM));
        box.addView(Look.line(this, sub, Look.T_CAPTION, Look.INK3, Look.REGULAR), below(-2, 2));
        card(box, Look.u(Look.WIDE_W), Look.u(Look.WIDE_H));
        Press.click(box, Look.ZOOM, .94f, click);
        return box;
    }

    // ------------------------------------------------------------------ shared view helpers

    /** Surface, size and focus look of a card that is not a Tile. */
    void card(View v, int w, int h) {
        v.setBackground(Look.box(Look.CARD, Look.R_CARD));
        Look.focus(v, Look.R_CARD, Look.ZOOM);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(w, h);
        lp.setMarginEnd(Look.u(Look.GAP));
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
            header.clockFormat(pref("clock", 0) == 1);
            setT(header.clock, now.toString());
            long left = HomeService.sleepAt - System.currentTimeMillis();
            header.sleep.setVisibility(left > 0 ? View.VISIBLE : View.GONE);
            if (left > 0) setT(header.sleep, "Schlaf " + (left + 59_999) / 60_000 + " Min");
            wxLine();
            if (ambientOn) ambientClock(now);
            ui.removeCallbacks(this);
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
                setT(header.rate, s);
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
            View c = getChildAt(0);
            Glide.x(this, Math.max(0, Math.min(r.left - getPaddingLeft(), c.getWidth() + getPaddingLeft() + getPaddingRight() - getWidth()))); // r is in content coordinates
        }
    }
}
