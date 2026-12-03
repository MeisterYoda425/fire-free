package de.firefree.launcher;

import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.net.Uri;
import android.os.Build;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.Log;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.Arrays;
import java.util.HashSet;

/**
 * Update from the Fire TV itself: look, download, verify, hand over to the system installer (which asks the user; never silent).
 * Logic that needs no Android is in UpdateCheck. All work runs on its own thread (the shared `net` executor stays free).
 */
final class Updater {
    interface Listener { void state(String value, String desc, boolean busy); }

    static volatile Listener hook; // MainActivity: where results arrive, also from UpdateResult
    static volatile boolean active; // a run is in this process (cleanup must not touch its session)
    static volatile boolean reached; // last find(): at least one source answered
    static final String TAG = "FireFree";

    static String hint() {
        return "Fire Free darf noch keine Apps installieren. Einstellungen › Mein Fire TV › Entwickleroptionen › Apps unbekannter Herkunft: Fire Free erlauben. Danach hier erneut OK drücken.";
    }

    /** Looks at both sources, stores what the Einstellungen row shows (updNext/updCode) and returns the winner or null. Blocking. */
    static UpdateCheck.Cand find(Context c, SharedPreferences prefs) {
        long own = 0;
        String name = "";
        try {
            PackageInfo me = c.getPackageManager().getPackageInfo(c.getPackageName(), 0);
            own = me.versionCode;
            name = me.versionName;
        } catch (Exception e) {
            return null;
        }
        String j = UpdateCheck.latestJson();
        UpdateCheck.Cand gh = j == null ? null : UpdateCheck.github(j), loc = null;
        boolean ok = j != null;
        String origin = Svc.url.isEmpty() ? null : UpdateCheck.originOf(Svc.url);
        if (origin != null) {
            try {
                String lj = UpdateCheck.getText(origin + "/launcher/version.json", origin, 8192); // 404 = none
                ok = true;
                if (lj != null) loc = UpdateCheck.local(lj, origin);
            } catch (Exception e) {
                Log.i(TAG, "update: own server: " + e);
            }
        }
        reached = ok;
        UpdateCheck.Cand pick = UpdateCheck.choose(gh, loc, own, name, prefs.getString("updBad", ""));
        if (ok) prefs.edit().putLong("updCode", pick == null ? 0 : pick.code)
                .putString("updNext", pick == null ? "" : pick.name + ("local".equals(pick.source) ? " (eigener Server)" : "")).apply();
        return pick;
    }

    /** "Nach Updates suchen" by hand: only looks. */
    static void check(Context c, SharedPreferences prefs, Listener l) {
        Context app = c.getApplicationContext();
        new Thread(() -> {
            l.state("Suche …", null, true);
            UpdateCheck.Cand p = find(app, prefs);
            if (p != null) l.state("Update auf " + prefs.getString("updNext", p.name) + " verfügbar", null, false);
            else if (!reached) l.state("Keine Verbindung", "Weder GitHub noch dein Server haben geantwortet.", false);
            else l.state("Aktuell", "Es gibt kein neueres Update für diese Installation.", false);
        }).start();
    }

    /** Download, verify, install. Every refusal ends with a German sentence in the row; nothing is installed unchecked. */
    static void install(Context c, SharedPreferences prefs, Listener l) {
        Context app = c.getApplicationContext();
        active = true;
        new Thread(() -> {
            File f = new File(app.getCacheDir(), "update/fire-free-update.apk");
            try {
                l.state("Suche …", null, true);
                UpdateCheck.Cand cand = find(app, prefs);
                if (cand == null) { l.state(reached ? "Aktuell" : "Keine Verbindung", reached ? "Es gibt kein neueres Update für diese Installation." : "Weder GitHub noch dein Server haben geantwortet.", false); return; }
                if (!installAllowed(app)) {
                    openUnknownSources(app);
                    l.state("Erlaubnis nötig", hint(), false);
                    return;
                }
                String origin = "local".equals(cand.source) ? UpdateCheck.originOf(Svc.url) : null;
                String sha = cand.sha;
                if (sha == null && cand.sums != null) {
                    try { sha = UpdateCheck.sumFor(UpdateCheck.getText(cand.sums, null, 65536), cand.file); } catch (Exception e) { Log.i(TAG, "update: sums: " + e); }
                }
                if (sha == null) Log.w(TAG, "update: no checksum published, relying on https + certificate");
                f.getParentFile().mkdirs();
                f.delete();
                long[] last = {0};
                String got = UpdateCheck.download(cand.url, origin, f, UpdateCheck.MAX_APK, cand.size, (d, t) -> {
                    long now = SystemClock.elapsedRealtime();
                    if (now - last[0] < 500) return;
                    last[0] = now;
                    l.state(t > 0 ? "Lädt " + (int) (d * 100 / t) + " %" : "Lädt " + (d >> 20) + " MB", null, true);
                });
                l.state("Prüft …", null, true);
                if (sha != null && !sha.equalsIgnoreCase(got)) { l.state("Prüfsumme falsch", "Die heruntergeladene Datei ist nicht die veröffentlichte. Sie wurde verworfen.", false); return; }
                String bad = verify(app, f);
                if (bad != null) {
                    if (bad.startsWith("!")) { // certificate: never offer this version again
                        String old = prefs.getString("updBad", "");
                        prefs.edit().putString("updBad", old.isEmpty() ? UpdateCheck.badKey(cand) : old + "," + UpdateCheck.badKey(cand)).apply();
                        bad = bad.substring(1);
                    }
                    l.state("Nicht installiert", bad, false);
                    return;
                }
                prefs.edit().putLong("updFrom", app.getPackageManager().getPackageInfo(app.getPackageName(), 0).versionCode).apply();
                commit(app, f);
                l.state("Bitte bestätigen", "Das System fragt jetzt nach. Nach dem Einspielen „Öffnen“ wählen, dann ist Fire Free wieder die Startseite.", false);
            } catch (Exception e) {
                Log.w(TAG, "update failed: " + e);
                l.state("Fehlgeschlagen", e.getMessage() == null ? e.toString() : e.getMessage(), false);
            } finally {
                f.delete(); // the session holds its own copy
                active = false;
            }
        }).start();
    }

    /** null = fine, else the reason; a leading "!" marks a certificate mismatch. Fails closed when the signature cannot be read. */
    static String verify(Context c, File f) {
        PackageManager pm = c.getPackageManager();
        PackageInfo a = pm.getPackageArchiveInfo(f.getPath(), PackageManager.GET_SIGNATURES);
        if (a == null) return "Die Datei ist keine gültige App.";
        if (!c.getPackageName().equals(a.packageName)) return "Das ist nicht Fire Free.";
        try {
            PackageInfo me = pm.getPackageInfo(c.getPackageName(), PackageManager.GET_SIGNATURES);
            if (a.versionCode <= me.versionCode) return "Die Version ist nicht neuer als die installierte.";
            if (a.signatures == null || a.signatures.length == 0 || me.signatures == null || me.signatures.length == 0) {
                Log.w(TAG, "update: signature not readable");
                return "Die Signatur lässt sich auf diesem Gerät nicht prüfen. Aus Sicherheitsgründen wird nichts installiert.";
            }
            if (!new HashSet<>(Arrays.asList(a.signatures)).equals(new HashSet<>(Arrays.asList(me.signatures))))
                return "!Dieses Update ist mit einem anderen Schlüssel signiert als die installierte App und lässt sich nicht darüberspielen. Einmal per PC (adb) oder nach Deinstallieren (Einstellungen gehen verloren) installieren.";
        } catch (Exception e) {
            return "Die installierte Version lässt sich nicht lesen.";
        }
        return null;
    }

    static boolean installAllowed(Context c) {
        if (Build.VERSION.SDK_INT >= 26) return c.getPackageManager().canRequestPackageInstalls();
        return Settings.Secure.getInt(c.getContentResolver(), Settings.Secure.INSTALL_NON_MARKET_APPS, 0) == 1;
    }

    /** The system screen that lets Fire Free install apps. Amazon's settings live behind its home activity: pause the bounce first. */
    static void openUnknownSources(Context c) {
        HomeService.allowAmazonUntil = System.currentTimeMillis() + 15000;
        Intent[] tries = {
                Build.VERSION.SDK_INT >= 26 ? new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + c.getPackageName())) : new Intent(Settings.ACTION_SECURITY_SETTINGS),
                new Intent(Settings.ACTION_SETTINGS)};
        for (Intent i : tries) {
            try { c.startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)); return; } catch (Exception e) { Log.i(TAG, "update: settings: " + e); }
        }
    }

    /** Streams the checked file into a PackageInstaller session; the result (confirm dialog, failure) comes to UpdateResult. */
    static void commit(Context c, File f) throws Exception {
        PackageInstaller pi = c.getPackageManager().getPackageInstaller();
        for (PackageInstaller.SessionInfo s : pi.getMySessions()) pi.abandonSession(s.getSessionId()); // an old, unanswered one
        PackageInstaller.SessionParams sp = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        sp.setAppPackageName(c.getPackageName());
        sp.setSize(f.length());
        int id = pi.createSession(sp);
        try (PackageInstaller.Session s = pi.openSession(id)) {
            try (InputStream in = new FileInputStream(f); OutputStream out = s.openWrite("fire-free", 0, f.length())) {
                byte[] buf = new byte[65536];
                for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
                s.fsync(out);
            }
            Intent i = new Intent(c, UpdateResult.class);
            s.commit(android.app.PendingIntent.getBroadcast(c, id, i, android.app.PendingIntent.FLAG_UPDATE_CURRENT).getIntentSender());
        } catch (Exception e) {
            try { pi.abandonSession(id); } catch (Exception ignored) {}
            throw e;
        }
    }

    /** At app start (new process): leftover download and unanswered sessions. */
    static void cleanup(Context c) {
        if (active) return;
        try {
            File d = new File(c.getCacheDir(), "update");
            File[] fs = d.listFiles();
            if (fs != null) for (File x : fs) x.delete();
            PackageInstaller pi = c.getPackageManager().getPackageInstaller();
            for (PackageInstaller.SessionInfo s : pi.getMySessions()) pi.abandonSession(s.getSessionId());
        } catch (Exception e) {
            Log.i(TAG, "update cleanup: " + e);
        }
    }

    static String failText(int status, String msg) {
        switch (status) {
            case PackageInstaller.STATUS_FAILURE_ABORTED: return "Abgebrochen.";
            case PackageInstaller.STATUS_FAILURE_BLOCKED: return hint();
            case PackageInstaller.STATUS_FAILURE_CONFLICT: return "Das Update passt nicht zur installierten Version.";
            case PackageInstaller.STATUS_FAILURE_INCOMPATIBLE: return "Das Update ist mit dieser Installation nicht verträglich (anderer Schlüssel oder niedrigere Version).";
            case PackageInstaller.STATUS_FAILURE_STORAGE: return "Nicht genug Speicherplatz auf dem Fernseher.";
            default: return "Installation fehlgeschlagen" + (msg == null ? "" : " (" + msg + ")") + ".";
        }
    }
}
