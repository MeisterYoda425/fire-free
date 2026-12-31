package de.firefree.launcher;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Update logic without Android imports (runs on the JVM: java -ea UpdateCheck): version compare, release/version.json parsing,
 * host allowlist, hash, the choice between the two sources and the guarded download. Sources: (a) the public GitHub release,
 * (b) optional own server: GET [origin of Local.STATUS_URL]/launcher/version.json. No token or cookie is ever sent.
 */
final class UpdateCheck {
    static final String URL = "https://api.github.com/repos/MeisterYoda425/fire-free/releases/latest";
    static final long MAX_APK = 50L << 20;
    /** The only hosts a GitHub download may touch, including every redirect hop (https, port 443). */
    static final String[] GH_HOSTS = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"};
    private static final Pattern TAG = Pattern.compile("\"tag_name\"\\s*:\\s*\"([^\"]+)\"");
    private static final Pattern DL = Pattern.compile("\"browser_download_url\"\\s*:\\s*\"([^\"]+)\"");
    private static final Pattern NAME = Pattern.compile("\"name\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern SIZE = Pattern.compile("\"size\"\\s*:\\s*(\\d+)");
    private static final Pattern DIGEST = Pattern.compile("\"digest\"\\s*:\\s*\"sha256:([0-9a-fA-F]{64})\"");

    /** One installable update. source "gh" or "local"; sha may be null (GitHub without digest); sums = optional SHA256SUMS asset. */
    static final class Cand {
        String source, name, url, sha, sums, file;
        long code, size;
    }

    // ---------------------------------------------------------------- GitHub release hint (daily check)

    /** Latest release JSON, or null (offline, rate limit, no release yet). Blocking: not on the UI thread. */
    static String latestJson() {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(URL).openConnection();
            c.setConnectTimeout(5000);
            c.setReadTimeout(8000);
            c.setRequestProperty("User-Agent", "FireFree");
            c.setRequestProperty("Accept", "application/vnd.github+json");
            if (c.getResponseCode() != 200) return null;
            return read(c.getInputStream(), 262144);
        } catch (Exception e) {
            return null;
        }
    }

    /** Latest release tag without leading "v", or null. */
    static String latest() {
        String j = latestJson();
        return j == null ? null : tag(j);
    }

    static String tag(String json) {
        Matcher m = TAG.matcher(json);
        if (!m.find()) return null;
        String t = m.group(1).trim();
        return t.matches("[vV]?\\d+(\\.\\d+)*.*") ? t.replaceFirst("^[vV]", "") : null;
    }

    private static String read(InputStream in, int max) throws IOException {
        try (InputStream i = in) {
            java.io.ByteArrayOutputStream o = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            for (int n; (n = i.read(buf)) > 0 && o.size() < max; ) o.write(buf, 0, n);
            return new String(o.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    // ---------------------------------------------------------------- versions

    /** Numeric, part by part ("1.0.10" > "1.0.9", "2.0" == "2.0.0"); anything after the numbers (-beta) is ignored. */
    static boolean newer(String remote, String own) {
        if (remote == null || own == null) return false;
        int[] r = nums(remote), o = nums(own);
        for (int i = 0; i < Math.max(r.length, o.length); i++) {
            int x = i < r.length ? r[i] : 0, y = i < o.length ? o[i] : 0;
            if (x != y) return x > y;
        }
        return false;
    }

    /** The versionCode make-release.ps1 gives a release: major*10000 + minor*100 + patch (0 when the name has no numbers). */
    static long codeOf(String v) {
        if (v == null) return 0;
        int[] n = nums(v);
        if (n.length == 0) return 0;
        return (long) n[0] * 10000 + (n.length > 1 ? n[1] : 0) * 100L + (n.length > 2 ? n[2] : 0);
    }

    private static int[] nums(String v) {
        Matcher m = Pattern.compile("^[vV]?(\\d+(?:\\.\\d+)*)").matcher(v.trim());
        if (!m.find()) return new int[0];
        String[] p = m.group(1).split("\\.");
        int[] out = new int[p.length];
        for (int i = 0; i < p.length; i++) { try { out[i] = Integer.parseInt(p[i]); } catch (NumberFormatException e) { out[i] = 0; } }
        return out;
    }

    // ---------------------------------------------------------------- hosts

    /** "http://host:port" (default ports dropped, lower case) of an absolute URL, or null. */
    static String originOf(String url) {
        try {
            URL u = new URL(url);
            int p = u.getPort();
            return u.getProtocol().toLowerCase(Locale.ROOT) + "://" + u.getHost().toLowerCase(Locale.ROOT) + (p == -1 || p == u.getDefaultPort() ? "" : ":" + p);
        } catch (Exception e) {
            return null;
        }
    }

    /** Download allowed? Exactly the own-server origin (http or https), or https on a GitHub host. No user info, no other port. */
    static boolean hostOk(String url, String origin) {
        try {
            URL u = new URL(url);
            if (u.getUserInfo() != null) return false;
            String p = u.getProtocol().toLowerCase(Locale.ROOT), h = u.getHost().toLowerCase(Locale.ROOT);
            if (origin != null && origin.equals(originOf(url))) return p.equals("http") || p.equals("https");
            if (!p.equals("https") || (u.getPort() != -1 && u.getPort() != 443)) return false;
            for (String g : GH_HOSTS) if (g.equals(h)) return true;
            return false;
        } catch (Exception e) {
            return false;
        }
    }

    /** version.json "url" is a path on the own server only ("/launcher/fire-free.apk"): never absolute, never another host. */
    static String resolveLocal(String origin, String path) {
        if (origin == null || path == null || !path.matches("/[A-Za-z0-9._~%/-]+") || path.startsWith("//") || path.contains("..")) return null;
        return origin + path;
    }

    // ---------------------------------------------------------------- parsing

    /** The .apk asset of a GitHub "latest release" JSON (the zip is ignored); sha from the asset digest when GitHub has one. */
    static Cand github(String json) {
        String t = tag(json);
        int a = json.indexOf("\"assets\"");
        if (t == null || a < 0) return null;
        String s = json.substring(a);
        Cand c = new Cand();
        c.source = "gh";
        c.name = t;
        c.code = codeOf(t);
        Matcher m = DL.matcher(s);
        int from = 0;
        while (m.find()) { // an asset's fields (name, size, digest) come before its browser_download_url
            String chunk = s.substring(from, m.start()), url = m.group(1);
            from = m.end();
            if (!hostOk(url, null)) continue;
            String name = last(NAME, chunk);
            if (name == null) continue;
            String low = name.toLowerCase(Locale.ROOT);
            if (low.endsWith(".apk") && c.url == null) {
                c.url = url;
                c.file = name;
                String sz = last(SIZE, chunk);
                c.size = sz == null ? 0 : Long.parseLong(sz);
                Matcher d = DIGEST.matcher(chunk);
                String dg = null;
                while (d.find()) dg = d.group(1);
                c.sha = dg == null ? null : dg.toLowerCase(Locale.ROOT);
            } else if (low.equals("sha256sums.txt") || low.endsWith(".sha256")) {
                c.sums = url;
            }
        }
        return c.url == null ? null : c;
    }

    private static String last(Pattern p, String s) {
        Matcher m = p.matcher(s);
        String r = null;
        while (m.find()) r = m.group(1);
        return r;
    }

    /** {"versionCode":n,"versionName":"..","sha256":"..","url":"/launcher/fire-free.apk"}; null when anything is missing (sha is mandatory: plain http). */
    static Cand local(String json, String origin) {
        try {
            Matcher vc = Pattern.compile("\"versionCode\"\\s*:\\s*(\\d{1,9})").matcher(json);
            Matcher vn = Pattern.compile("\"versionName\"\\s*:\\s*\"([^\"]{1,40})\"").matcher(json);
            Matcher sh = Pattern.compile("\"sha256\"\\s*:\\s*\"([0-9a-fA-F]{64})\"").matcher(json);
            Matcher ur = Pattern.compile("\"url\"\\s*:\\s*\"([^\"]*)\"").matcher(json);
            if (!vc.find() || !vn.find() || !sh.find() || !ur.find()) return null;
            Cand c = new Cand();
            c.source = "local";
            c.code = Long.parseLong(vc.group(1));
            c.name = vn.group(1);
            c.sha = sh.group(1).toLowerCase(Locale.ROOT);
            c.url = resolveLocal(origin, ur.group(1));
            c.file = "fire-free.apk";
            return c.url == null || c.code <= 0 ? null : c;
        } catch (Exception e) {
            return null;
        }
    }

    /** Hash of `file` from a SHA256SUMS text ("hex  name") or a bare .sha256 file (one line, hex only). */
    static String sumFor(String text, String file) {
        if (text == null) return null;
        String only = null;
        int lines = 0;
        for (String l : text.split("\\r?\\n")) {
            String x = l.trim();
            if (x.isEmpty()) continue;
            lines++;
            Matcher m = Pattern.compile("^([0-9a-fA-F]{64})(?:\\s+\\*?(.+))?$").matcher(x);
            if (!m.matches()) continue;
            if (m.group(2) != null && m.group(2).trim().equals(file)) return m.group(1).toLowerCase(Locale.ROOT);
            if (m.group(2) == null) only = m.group(1).toLowerCase(Locale.ROOT);
        }
        return lines == 1 ? only : null;
    }

    // ---------------------------------------------------------------- choice

    static String badKey(Cand c) { return c.source + ":" + c.code; }

    /** `bad` = comma list of badKey()s whose certificate did not match (never offered again). Newer versionCode wins; a tie goes to the own server. */
    static Cand choose(Cand gh, Cand loc, long ownCode, String ownName, String bad) {
        String b = "," + (bad == null ? "" : bad) + ",";
        boolean g = gh != null && gh.code > ownCode && newer(gh.name, ownName) && !b.contains("," + badKey(gh) + ",");
        boolean l = loc != null && loc.code > ownCode && !b.contains("," + badKey(loc) + ",");
        if (g && l) return loc.code >= gh.code ? loc : gh;
        return l ? loc : g ? gh : null;
    }

    // ---------------------------------------------------------------- network

    interface Progress { void at(long done, long total); }

    /** GET with redirects followed by hand (max 5), every hop must pass hostOk. Returns the answer (check getResponseCode). */
    static HttpURLConnection open(String url, String origin) throws IOException {
        for (int hop = 0; hop <= 5; hop++) {
            if (!hostOk(url, origin)) throw new IOException("Adresse nicht erlaubt");
            HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
            c.setInstanceFollowRedirects(false);
            c.setConnectTimeout(8000);
            c.setReadTimeout(15000);
            c.setRequestProperty("User-Agent", "FireFree");
            int code = c.getResponseCode();
            if (code >= 300 && code < 400) {
                String loc = c.getHeaderField("Location");
                c.disconnect();
                if (loc == null) throw new IOException("Weiterleitung ohne Ziel");
                url = new URL(new URL(url), loc).toString();
                continue;
            }
            return c;
        }
        throw new IOException("Zu viele Weiterleitungen");
    }

    /** Small text (version.json, SHA256SUMS), or null on 404 and any other non-200. */
    static String getText(String url, String origin, int max) throws IOException {
        HttpURLConnection c = open(url, origin);
        if (c.getResponseCode() != 200) { c.disconnect(); return null; }
        return read(c.getInputStream(), max);
    }

    /** Streams to `dest`, hashing while writing; stops over `cap` bytes (header and running count). Returns the SHA-256 hex. */
    static String download(String url, String origin, File dest, long cap, long expect, Progress p) throws Exception {
        HttpURLConnection c = open(url, origin);
        if (c.getResponseCode() != 200) { c.disconnect(); throw new IOException("Server antwortet mit " + c.getResponseCode()); }
        long total = c.getContentLengthLong();
        if (total > cap) { c.disconnect(); throw new IOException("Datei zu groß"); }
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        long done = 0;
        try (InputStream in = c.getInputStream(); FileOutputStream out = new FileOutputStream(dest)) {
            byte[] buf = new byte[32768];
            for (int n; (n = in.read(buf)) > 0; ) {
                done += n;
                if (done > cap) throw new IOException("Datei zu groß");
                out.write(buf, 0, n);
                md.update(buf, 0, n);
                if (p != null) p.at(done, total);
            }
            out.getFD().sync();
        } finally {
            c.disconnect();
        }
        if (done == 0 || (total > 0 && done != total) || (expect > 0 && done != expect)) throw new IOException("Download unvollständig");
        return hex(md.digest());
    }

    static String hex(byte[] b) {
        StringBuilder s = new StringBuilder();
        for (byte x : b) s.append(String.format("%02x", x));
        return s.toString();
    }

    // ---------------------------------------------------------------- self-test

    public static void main(String[] a) throws Exception {
        assert newer("1.0.3", "1.0.2") && !newer("1.0.2", "1.0.3") && !newer("1.0.3", "1.0.3");
        assert newer("1.0.10", "1.0.9") && !newer("1.0.9", "1.0.10");
        assert newer("2.1", "2.0.9") && !newer("2.0", "2.0.0") && !newer("2.0.0", "2.0") && newer("2.0.1", "2.0");
        assert newer("v3.0", "2.9.9") && newer("10.0", "9.99");
        assert !newer("1.0.3-beta", "1.0.3") && newer("1.0.4-beta", "1.0.3");
        assert !newer(null, "1.0") && !newer("1.0", null) && !newer("abc", "1.0");
        assert "1.0.3".equals(tag("{\"url\":\"x\",\"tag_name\": \"v1.0.3\",\"name\":\"n\"}"));
        assert tag("{\"message\":\"Not Found\"}") == null && tag("{\"tag_name\":\"latest\"}") == null;
        assert codeOf("1.0.2") == 10002 && codeOf("v1.2.3-debug") == 10203 && codeOf("2.0") == 20000 && codeOf("x") == 0 && codeOf(null) == 0;

        // hosts: only GitHub over https, or exactly the own origin
        String o = originOf("http://172.20.0.9:8095/status.json");
        assert "http://172.20.0.9:8095".equals(o) && "https://github.com".equals(originOf("https://GitHub.com:443/x"));
        assert hostOk("https://github.com/MeisterYoda425/fire-free/releases/download/v1.0.3/fire-free-1.0.3.apk", null);
        assert hostOk("https://objects.githubusercontent.com/x?y=1", null) && hostOk("https://release-assets.githubusercontent.com/x", null);
        assert !hostOk("http://github.com/x", null) && !hostOk("https://github.com.evil.com/x", null) && !hostOk("https://evilgithub.com/x", null);
        assert !hostOk("https://github.com@evil.com/x", null) && !hostOk("https://user:pw@github.com/x", null) && !hostOk("https://github.com:8443/x", null);
        assert !hostOk("https://raw.githubusercontent.com/x", null) && !hostOk("ftp://github.com/x", null) && !hostOk("nonsense", null);
        assert hostOk("http://172.20.0.9:8095/launcher/fire-free.apk", o) && !hostOk("http://172.20.0.9:8096/x", o) && !hostOk("http://172.20.0.10:8095/x", o);
        assert !hostOk("http://172.20.0.9:8095/x", null);
        assert "http://172.20.0.9:8095/launcher/fire-free.apk".equals(resolveLocal(o, "/launcher/fire-free.apk"));
        assert resolveLocal(o, "http://evil.com/x") == null && resolveLocal(o, "//evil.com/x") == null && resolveLocal(o, "/a/../b") == null && resolveLocal(o, "x") == null && resolveLocal(null, "/x") == null;

        // GitHub release JSON (field order as the API writes it; uploader object in between; one asset without digest)
        String gh = "{\"url\":\"u\",\"assets_url\":\"a\",\"tag_name\":\"v1.0.3\",\"name\":\"Fire Free 1.0.3\",\"body\":\"text\",\"assets\":["
                + "{\"url\":\"u1\",\"id\":1,\"name\":\"fire-free-1.0.3.zip\",\"label\":null,\"uploader\":{\"login\":\"x\",\"id\":2},\"content_type\":\"application/zip\",\"size\":99,\"digest\":\"sha256:" + "a".repeat(64) + "\",\"browser_download_url\":\"https://github.com/o/r/releases/download/v1.0.3/fire-free-1.0.3.zip\"},"
                + "{\"url\":\"u2\",\"id\":3,\"name\":\"fire-free-1.0.3.apk\",\"label\":\"\",\"uploader\":{\"login\":\"x\"},\"content_type\":\"application/vnd.android.package-archive\",\"size\":4242,\"digest\":\"sha256:" + "B".repeat(64) + "\",\"download_count\":0,\"browser_download_url\":\"https://github.com/o/r/releases/download/v1.0.3/fire-free-1.0.3.apk\"},"
                + "{\"url\":\"u3\",\"id\":4,\"name\":\"SHA256SUMS.txt\",\"size\":10,\"digest\":null,\"browser_download_url\":\"https://github.com/o/r/releases/download/v1.0.3/SHA256SUMS.txt\"}]}";
        Cand c = github(gh);
        assert c != null && c.code == 10003 && "1.0.3".equals(c.name) && c.size == 4242 && "fire-free-1.0.3.apk".equals(c.file);
        assert c.url.endsWith("fire-free-1.0.3.apk") && ("b".repeat(64)).equals(c.sha) && c.sums.endsWith("SHA256SUMS.txt");
        Cand c2 = github(gh.replace("sha256:" + "B".repeat(64), "x").replace("\"digest\":\"x\"", "\"digest\":null"));
        assert c2 != null && c2.sha == null && c2.sums != null;
        assert github("{\"tag_name\":\"v1.0.3\",\"assets\":[]}") == null && github("{\"message\":\"Not Found\"}") == null;
        assert github(gh.replace("https://github.com/o/r/releases/download/v1.0.3/fire-free-1.0.3.apk", "https://evil.com/a.apk")) == null;

        // own server version.json
        String lj = "{\"versionCode\":3,\"versionName\":\"1.0.2\",\"sha256\":\"" + "c".repeat(64) + "\",\"url\":\"/launcher/fire-free.apk\"}";
        Cand l = local(lj, o);
        assert l != null && l.code == 3 && "1.0.2".equals(l.name) && ("c".repeat(64)).equals(l.sha) && l.url.equals(o + "/launcher/fire-free.apk");
        assert local(lj.replace("/launcher/fire-free.apk", "http://evil.com/x.apk"), o) == null && local("{}", o) == null && local("nonsense", o) == null;
        assert local(lj.replace("\"sha256\"", "\"x\""), o) == null && local(lj, null) == null;

        // sums
        String sums = "6eeb  fire-free-1.0.2.zip\n" + "93fffa8ad3df9eb6fa15c9b6811e1932e05458408d9422095cea63e6ae8be4f6  fire-free-1.0.2.apk\n";
        String sums2 = "6eeb58eb4dadbf0b42dead76b6d459c79e93a5216882663609c7fa6ef9f7a611  fire-free-1.0.2.zip\r\n93fffa8ad3df9eb6fa15c9b6811e1932e05458408d9422095cea63e6ae8be4f6  fire-free-1.0.2.apk\r\n";
        assert sumFor(sums, "fire-free-1.0.2.apk").startsWith("93fffa8a") && sumFor(sums2, "fire-free-1.0.2.apk").startsWith("93fffa8a");
        assert sumFor(sums2, "other.apk") == null && sumFor("", "x") == null && sumFor(null, "x") == null;
        assert ("d".repeat(64)).equals(sumFor("d".repeat(64) + "\n", "any.apk")) && sumFor("d".repeat(64) + "  fire-free-1.0.2.zip\n", "fire-free-1.0.2.apk") == null;

        // choice: owner's TV is versionCode 2 / 1.0.2; GitHub 1.0.2 (code 10002) must NOT count as an update, 1.0.3 does
        Cand g102 = github(gh.replace("1.0.3", "1.0.2")), g103 = c;
        assert choose(g102, null, 2, "1.0.2", "") == null;
        assert choose(g103, null, 2, "1.0.2", "") == g103;
        assert choose(g103, null, 2, "1.0.2", "gh:10003") == null;
        assert choose(g103, l, 2, "1.0.2", "gh:10003") == l && choose(null, l, 2, "1.0.2", "") == l;
        assert choose(null, l, 3, "1.0.2", "") == null && choose(null, null, 2, "1.0.2", "") == null;
        assert choose(g103, l, 2, "1.0.2", "") == g103 && choose(g103, l, 2, "1.0.2", "local:3") == g103;
        assert choose(g102, l, 2, "1.0.2", "") == l;
        Cand g109 = github(gh.replace("1.0.3", "1.0.9")), g1010 = github(gh.replace("1.0.3", "1.0.10")), g1011 = github(gh.replace("1.0.3", "1.0.11"));
        assert g1010.code == 10010 && choose(g109, null, 10010, "1.0.10", "") == null && choose(g1010, null, 10010, "1.0.10", "") == null : "never back to an older one";
        assert choose(g1011, null, 10010, "1.0.10", "") == g1011;

        // guarded download against a local server: ok, too big, wrong size, redirect to another host, 404
        com.sun.net.httpserver.HttpServer s = com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1", 0), 0);
        byte[] body = new byte[1000];
        for (int i = 0; i < body.length; i++) body[i] = (byte) i;
        s.createContext("/ok", x -> { x.sendResponseHeaders(200, body.length); x.getResponseBody().write(body); x.close(); });
        s.createContext("/chunk", x -> { x.sendResponseHeaders(200, 0); x.getResponseBody().write(body); x.close(); }); // no length: running count must stop it
        s.createContext("/redir", x -> { x.getResponseHeaders().add("Location", "http://example.com/x.apk"); x.sendResponseHeaders(302, -1); x.close(); });
        s.createContext("/same", x -> { x.getResponseHeaders().add("Location", "/ok"); x.sendResponseHeaders(302, -1); x.close(); });
        s.createContext("/gone", x -> { x.sendResponseHeaders(404, -1); x.close(); });
        s.start();
        String origin = "http://127.0.0.1:" + s.getAddress().getPort(), base = origin;
        File f = File.createTempFile("ffupd", ".apk");
        try {
            assert hex(MessageDigest.getInstance("SHA-256").digest(body)).equals(download(base + "/ok", origin, f, 5000, 1000, null)) && f.length() == 1000;
            assert hex(MessageDigest.getInstance("SHA-256").digest(body)).equals(download(base + "/same", origin, f, 5000, 0, null));
            assert fails(() -> download(base + "/ok", origin, f, 500, 0, null));     // header over the cap
            assert fails(() -> download(base + "/chunk", origin, f, 500, 0, null));  // running count over the cap
            assert fails(() -> download(base + "/ok", origin, f, 5000, 999, null));  // not the announced size
            assert fails(() -> download(base + "/redir", origin, f, 5000, 0, null)); // redirect leaves the origin
            assert fails(() -> download(base + "/gone", origin, f, 5000, 0, null));
            assert fails(() -> download(base + "/ok", null, f, 5000, 0, null));     // no origin given: http 127.0.0.1 is not GitHub
            assert getText(base + "/gone", origin, 100) == null;
        } finally {
            s.stop(0);
            f.delete();
        }
        System.out.println("UpdateCheck OK");
    }

    private interface Thrower { void run() throws Exception; }

    private static boolean fails(Thrower t) {
        try { t.run(); return false; } catch (Exception e) { return true; }
    }
}
