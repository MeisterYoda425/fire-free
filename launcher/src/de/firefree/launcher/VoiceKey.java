package de.firefree.launcher;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.media.AudioManager;
import android.media.AudioRecordingConfiguration;
import android.os.Handler;
import android.os.SystemClock;
import android.util.Log;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;
import android.widget.Toast;
import java.util.ArrayList;
import java.util.List;

/**
 * The voice key always starts Alexa. Here her results page is covered, read, closed, and the words go to Fire Free. Only that one page
 * is ever read, only for seconds after it appears. Words never reach the log (tag ffsprache), only lengths.
 * Nothing happens before the results page: dictating into Amazon's keyboard shows Alexa's bar too (it never holds words), but not that page.
 * `adb shell setprop log.tag.ffsprache DEBUG` (until the next restart): only watches and logs windows and nodes, takes no words.
 */
final class VoiceKey {
    static final String TAG = "ffsprache", SAY = "de.firefree.player.SAY";
    private static final int MAX_NODES = 150;

    static volatile boolean shown; // our activity is resumed
    static volatile String said;   // for MainActivity.onResume; not in the intent, which any app could send

    private final HomeService service;
    private final Handler h = new Handler();
    private String front = "", windows = "", last = "";
    private android.widget.TextView cover;
    private android.graphics.Bitmap still; // main thread: Fire Free as it was when the key was pressed, only in memory
    private long stillAt = -5000;
    private final Runnable uncover = this::uncover, forget = () -> { if (cover == null) still = null; };
    private int target;
    private boolean running;
    private volatile boolean closed;
    private AccessibilityEvent page; // null = nothing to read
    private long pageAt;
    private long start, actedAt = -Voice.LATE_MS;
    volatile long quiet; // elapsedRealtime until which Amazon's home screen under the closed page is left alone
    private AudioManager.AudioRecordingCallback mic;

    VoiceKey(HomeService s) {
        service = s;
        if (shown) front = Voice.OWN; // re-bound under the open home screen: no event will tell
    }

    static boolean watching() { return Log.isLoggable(TAG, Log.DEBUG); }

    private Intent say(String text) {
        Intent i = new Intent(SAY).setPackage(MediaApp.FIREFREE).putExtra("text", text).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_NO_ANIMATION);
        return i.putExtra("auth", PendingIntent.getBroadcast(service, 0, new Intent("de.firefree.launcher.AUTH").setPackage(service.getPackageName()), PendingIntent.FLAG_IMMUTABLE)); // proves the sender, as in PlayRelay
    }

    /** A window came to the front. */
    synchronized void event(AccessibilityEvent e) {
        String pkg = String.valueOf(e.getPackageName()), cls = String.valueOf(e.getClassName());
        boolean watch = watching();
        if (watch) { watchMore(); Log.d(TAG, "fenster " + pkg + "/" + cls + " #" + e.getWindowId() + " vorn=" + front); }
        if (!Voice.page(pkg, cls)) {
            if (pkg.equals(Voice.ALEXA) && !watch) still();
            if (Voice.passing(pkg, cls) || pkg.equals(HomeService.AMAZON_HOME) && (running || cover != null)) return;
            front = pkg;
            if (!running) uncover(); // Fire Free (or another app) is there
            return;
        }
        boolean on = service.getSharedPreferences("ui", Context.MODE_PRIVATE).getInt("voiceKey", 0) == 0;
        target = Voice.target(on, front, service.getPackageManager().resolveActivity(say(""), android.content.pm.PackageManager.MATCH_DEFAULT_ONLY) != null, System.currentTimeMillis() < HomeService.allowAmazonUntil);
        if (target == Voice.LEAVE && !watch) { uncover(); return; }
        long now = SystemClock.elapsedRealtime();
        page = AccessibilityEvent.obtain(e);
        pageAt = now;
        if (running) return;
        if (!watch) cover();
        running = true;
        start = now;
        new Thread(this::read, "ff-voice").start(); // asking another app for its nodes can hang: never on the thread that handles the keys
    }

    private void read() {
        String seen = "";
        while (true) {
            boolean watch = watching(), over;
            AccessibilityEvent p;
            synchronized (this) {
                over = Voice.over(SystemClock.elapsedRealtime(), start, pageAt);
                p = page;
                if (closed || p == null || watch && over) { stop(); return; } // no page: Back or Home (cancel)
            }
            String text = "";
            try {
                List<String[]> n = nodes(p, HomeService.AMAZON_HOME);
                if (watch) seen = dump("seite", n, seen); else text = Voice.pick(n);
            } catch (RuntimeException x) { Log.w(TAG, "lesen: " + x.getClass().getSimpleName()); } // the window went away under our hands
            if (!text.isEmpty() || over) {
                String said = text;
                synchronized (this) {
                    int to = target;
                    long ms = SystemClock.elapsedRealtime() - start;
                    if (page != null) h.post(() -> act(p.getWindowId(), said, to, ms));
                    stop();
                }
                return;
            }
            SystemClock.sleep(200);
        }
    }

    private void stop() { running = false; page = null; }

    /** Back or Home while the cover is up: the key does its own work (Back closes Amazon's page), the words are dropped. */
    synchronized void cancel(boolean back) {
        if (cover == null) return;
        page = null; // ends the reading thread
        h.removeCallbacksAndMessages(null);
        quiet = SystemClock.elapsedRealtime() + 1500;
        h.postDelayed(uncover, 1000); // sooner when the app below comes to the front
        int to = target;
        if (back) h.postDelayed(() -> { // Amazon's home may lie under the page: bring back what was in front. Home does that itself.
            if (to == Voice.LAUNCHER) HomeService.goHome(service, false);
            else try { service.startActivity(say("")); } catch (RuntimeException x) { Log.w(TAG, "player: " + x.getClass().getSimpleName()); }
        }, 250);
    }

    /** Alexa starts listening over Fire Free: keep that picture, so the app seems to stand still while Amazon's page works below the cover. */
    private void still() {
        long now = SystemClock.elapsedRealtime();
        if (android.os.Build.VERSION.SDK_INT < 30 || cover != null || running || now - stillAt < 3000 || !front.equals(Voice.OWN) && !front.equals(MediaApp.FIREFREE)) return;
        stillAt = now;
        try {
            service.takeScreenshot(android.view.Display.DEFAULT_DISPLAY, service.getMainExecutor(), new AccessibilityService.TakeScreenshotCallback() {
                @Override public void onSuccess(AccessibilityService.ScreenshotResult r) {
                    try (android.hardware.HardwareBuffer b = r.getHardwareBuffer()) {
                        android.graphics.Bitmap hw = android.graphics.Bitmap.wrapHardwareBuffer(b, r.getColorSpace());
                        still = hw == null || closed ? null : hw.copy(android.graphics.Bitmap.Config.ARGB_8888, false); // the overlay may draw in software
                    }
                    h.removeCallbacks(forget);
                    h.postDelayed(forget, 30_000); // a sentence can be long
                }
                @Override public void onFailure(int code) { Log.w(TAG, "standbild: " + code); }
            });
        } catch (RuntimeException e) { Log.w(TAG, "standbild: " + e.getClass().getSimpleName()); } // then the cover is black
    }

    /** The standing picture (black without one) over Amazon's page until Fire Free has the words. It takes no focus, so the page below runs on (else it never fills) and gets the keys. */
    private void cover() {
        h.removeCallbacks(uncover);
        h.postDelayed(uncover, Voice.COVER_MS);
        if (cover != null) return;
        Context c = Look.scaled(service);
        Logo logo = new Logo(c, 28);
        logo.measure(0, 0);
        android.graphics.Bitmap was = still;
        // a TextView like Notice: HomeService knows that class of ours as "not an app in front"
        android.widget.TextView v = new android.widget.TextView(c) {
            @Override protected void onDraw(android.graphics.Canvas g) {
                if (was != null) { g.drawBitmap(was, null, new android.graphics.Rect(0, 0, getWidth(), getHeight()), null); return; }
                g.translate((getWidth() - logo.getMeasuredWidth()) / 2f, (getHeight() - logo.getMeasuredHeight()) / 2f);
                logo.draw(g);
            }
        };
        v.setBackgroundColor(Look.BG);
        WindowManager.LayoutParams p = new WindowManager.LayoutParams(-1, -1, WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
                        | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS, android.graphics.PixelFormat.OPAQUE);
        p.setTitle("Fire Free");
        try { ((WindowManager) service.getSystemService(Context.WINDOW_SERVICE)).addView(v, p); }
        catch (RuntimeException e) { Log.w(TAG, "abdeckung: " + e.getClass().getSimpleName()); return; } // the service is just being unbound
        cover = v;
    }

    private void uncover() {
        h.removeCallbacks(uncover);
        if (cover == null) return;
        try { ((WindowManager) service.getSystemService(Context.WINDOW_SERVICE)).removeViewImmediate(cover); } catch (RuntimeException gone) {} // Fire OS took the window with the binding
        cover = null;
        still = null;
    }

    /** {class, text, id, "depth"} of one window of `pkg`; empty when it cannot be read. */
    private List<String[]> nodes(AccessibilityEvent e, String pkg) {
        List<String[]> out = new ArrayList<>();
        AccessibilityNodeInfo root = null;
        for (AccessibilityWindowInfo w : service.getWindows()) if (w.getId() == e.getWindowId()) root = w.getRoot();
        if (root == null) root = e.getSource(); // a bar that takes no touch is not in the list
        if (root != null && pkg.contentEquals(String.valueOf(root.getPackageName()))) walk(root, 0, out, SystemClock.elapsedRealtime() + 800);
        return out;
    }

    private void walk(AccessibilityNodeInfo n, int depth, List<String[]> out, long end) {
        if (closed || SystemClock.elapsedRealtime() > end || out.size() >= MAX_NODES || depth > 40 || !n.refresh()) return; // refresh: without content events the system's copy would stay old
        boolean hint = android.os.Build.VERSION.SDK_INT >= 26 && n.isShowingHintText();
        CharSequence t = n.getText(), d = n.getContentDescription();
        out.add(new String[] {String.valueOf(n.getClassName()), t != null && !hint ? t.toString() : d != null ? d.toString() : "", String.valueOf(n.getViewIdResourceName()), String.valueOf(depth)});
        for (int i = 0; i < n.getChildCount(); i++) { AccessibilityNodeInfo c = n.getChild(i); if (c != null) walk(c, depth + 1, out, end); }
    }

    /** Main thread. Gone meanwhile (Home, Back): the user has decided otherwise. */
    private void act(int id, String text, int to, long ms) {
        boolean there = false, focused = false;
        for (AccessibilityWindowInfo w : service.getWindows()) if (w.getId() == id) { there = true; focused = w.isFocused(); }
        Log.i(TAG, "seite nach " + ms + " ms, laenge=" + text.length() + " ziel=" + to + " da=" + there + " fokus=" + focused);
        if (closed) return;
        if (!there || to == Voice.LEAVE) { if (!running) uncover(); return; } // running: a newer page has come
        h.postDelayed(uncover, 1500); // normally gone sooner, with the window of Fire Free
        long now = SystemClock.elapsedRealtime();
        boolean late = Voice.late(now - actedAt, text, last);
        actedAt = now;
        if (!text.isEmpty()) last = text;
        if (text.isEmpty() && !late) Toast.makeText(service, "Nicht verstanden", Toast.LENGTH_SHORT).show();
        if (to == Voice.LAUNCHER) {
            if (!late && !text.isEmpty()) said = Voice.wish(text);
            HomeService.goHome(service, false);
            return;
        }
        quiet = now + 1500;
        if (focused) service.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK); // else it would end the film below
        h.postDelayed(() -> {
            try { service.startActivity(say(late ? "" : text)); } catch (RuntimeException x) { Log.w(TAG, "player: " + x.getClass().getSimpleName()); }
        }, 250);
    }

    // ---------------------------------------------------------------- watching (diagnosis)

    private void watchMore() {
        if (mic != null) return;
        AccessibilityServiceInfo i = service.getServiceInfo();
        i.eventTypes |= AccessibilityEvent.TYPE_WINDOWS_CHANGED; // shows a bar that never sends an event of its own
        service.setServiceInfo(i);
        mic = new AudioManager.AudioRecordingCallback() {
            @Override public void onRecordingConfigChanged(List<AudioRecordingConfiguration> c) { Log.d(TAG, "mikrofon aufnahmen=" + c.size()); }
        };
        ((AudioManager) service.getSystemService(Context.AUDIO_SERVICE)).registerAudioRecordingCallback(mic, h);
    }

    /** The list of windows as the system tells it, nothing out of them. */
    void windows() {
        if (!watching()) return;
        StringBuilder s = new StringBuilder();
        android.graphics.Rect r = new android.graphics.Rect();
        for (AccessibilityWindowInfo w : service.getWindows()) {
            w.getBoundsInScreen(r);
            s.append(" #").append(w.getId()).append(" typ").append(w.getType()).append(w.isFocused() ? " fokus" : "").append(w.isActive() ? " aktiv " : " ").append(r.toShortString());
        }
        if (s.toString().equals(windows)) return;
        windows = s.toString();
        Log.d(TAG, "liste" + windows);
    }

    private String dump(String what, List<String[]> n, String before) {
        StringBuilder s = new StringBuilder();
        for (String[] x : n) s.append('\n').append(x[3]).append(' ').append(x[0].substring(x[0].lastIndexOf('.') + 1)).append(' ').append(x[2]).append(" laenge=").append(x[1].length())
                .append(" woerter=").append(x[1].trim().isEmpty() ? 0 : x[1].trim().split("\\s+").length);
        if (s.toString().equals(before)) return before;
        long ms = SystemClock.elapsedRealtime() - start;
        Log.d(TAG, what + " +" + ms + " ms, knoten=" + n.size());
        for (String l : s.toString().split("\n")) if (!l.isEmpty()) Log.d(TAG, what + " " + l); // line by line: logcat cuts long entries
        return s.toString();
    }

    void close() {
        closed = true;
        h.removeCallbacksAndMessages(null);
        uncover();
        if (mic != null) ((AudioManager) service.getSystemService(Context.AUDIO_SERVICE)).unregisterAudioRecordingCallback(mic);
    }
}
