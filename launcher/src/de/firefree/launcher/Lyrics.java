package de.firefree.launcher;

import java.util.ArrayList;
import java.util.List;

/**
 * Time-synced lyrics (Jellyfin /Audio/{id}/Lyrics). Starts are in ticks (100 ns). Optional per-word cues: each cue is a time
 * window [ws, we) and the characters [cs, ce) of the line it lights. Cues come from Jellyfin itself or, per line, from the
 * word-timing service (withWords). The JSON readers are the only parts that need org.json; the rest runs on the JVM (java -ea Lyrics).
 */
final class Lyrics {
    static final long MS = 10_000L; // ticks per millisecond
    static final int MAX_LINES = 5000, MAX_WORDS = 400, MAX_TOTAL = 60_000, MAX_BYTES = 2 << 20;
    static final double MAX_SEC = 86_400;
    static final long TOL = 3_500_000L; // 0.35 s: how far a service line may sit from the Jellyfin line

    final long[] start;
    final String[] text;
    final long[][] ws, we;  // per line: window of each cue (ticks), or null
    final int[][] cs, ce;   // per line: characters each cue lights [cs, ce)

    Lyrics(long[] start, String[] text, long[][] ws, long[][] we, int[][] cs, int[][] ce) {
        this.start = start;
        this.text = text;
        this.ws = ws;
        this.we = we;
        this.cs = cs;
        this.ce = ce;
        from = hold(start, ws, we);
    }

    private final long[] from; // when a line takes over on screen

    /**
     * Many files start a line a moment before the last word of the line above is over; the words left then flashed by.
     * The line above stays until it is sung, at most to the first word of the new line, 1.5 s or the line after that.
     */
    static long[] hold(long[] start, long[][] ws, long[][] we) {
        long[] f = start.clone();
        for (int i = 1; i < f.length; i++) {
            if (we[i - 1] == null || we[i - 1].length == 0) continue;
            long end = Math.min(we[i - 1][we[i - 1].length - 1], start[i] + 1500 * MS);
            if (ws[i] != null && ws[i].length > 0) end = Math.min(end, ws[i][0]);
            if (i + 1 < f.length) end = Math.min(end, start[i + 1]);
            f[i] = Math.max(f[i], end);
        }
        return f;
    }

    int size() { return start.length; }

    boolean hasWords(int line) { return line >= 0 && line < ws.length && ws[line] != null; }

    boolean hasCues() {
        for (long[] c : ws) if (c != null && c.length > 0) return true;
        return false;
    }

    /** Index of the line that is sung at `ticks` (the last one that has started), -1 before the first line. */
    int lineAt(long ticks) {
        int lo = 0, hi = from.length - 1, r = -1;
        while (lo <= hi) {
            int mid = (lo + hi) >>> 1;
            if (from[mid] <= ticks) { r = mid; lo = mid + 1; } else hi = mid - 1;
        }
        return r;
    }

    /**
     * Sung part of the line at `ticks` as a character position: finished words whole (also across gaps), the running word
     * partly (smooth) or whole as soon as it starts (!smooth), later words not at all. The whole line when it has no cues.
     */
    float litPos(int line, long ticks, boolean smooth) {
        if (line < 0 || line >= start.length) return 0;
        long[] s = ws[line];
        if (s == null) return text[line].length();
        if (ticks < s[0]) return 0;
        int i = 0;
        while (i + 1 < s.length && s[i + 1] <= ticks) i++;
        long e = we[line][i];
        int a = cs[line][i], b = ce[line][i];
        if (ticks >= e || !smooth || e <= s[i]) return b;
        return a + (b - a) * ((ticks - s[i]) / (float) (e - s[i]));
    }

    /** A cue of this line is running (or about to, 100 ms ahead): the view then wants frames faster than the 10 fps clock. */
    boolean running(int line, long ticks) {
        if (!hasWords(line)) return false;
        long[] s = ws[line];
        return ticks >= s[0] - 100 * MS && ticks < we[line][s.length - 1];
    }

    /** Checks and normalises one line's cues: in range, in order, windows not overlapping (end clipped to the next start). */
    private static boolean cuesOk(long[] s, long[] e, int[] a, int[] b, int len) {
        if (s.length == 0 || s.length > MAX_WORDS || s[0] < 0) return false;
        for (int i = 0; i < s.length; i++) {
            if (e[i] < s[i] || a[i] < 0 || b[i] < a[i] || b[i] > len) return false;
            if (i > 0 && (s[i] < s[i - 1] || a[i] < b[i - 1])) return false;
            if (i + 1 < s.length && e[i] > s[i + 1]) e[i] = s[i + 1];
        }
        return true;
    }

    private static int[] alnum(String t) { // code points of the letters and digits, lower case
        int[] r = new int[t.length()];
        int n = 0;
        for (int i = 0; i < t.length(); ) {
            int cp = t.codePointAt(i);
            i += Character.charCount(cp);
            if (Character.isLetterOrDigit(cp)) r[n++] = Character.toLowerCase(cp);
        }
        return java.util.Arrays.copyOf(r, n);
    }

    /**
     * Attaches word timing from the service to the lines that have none: line `k` of the service (time lt[k] in seconds, text,
     * words w/s/e in seconds) goes to the Jellyfin line within 0.35 s that has the same letters and digits; else it is ignored.
     * Returns a new Lyrics (this one is not touched, it may be on screen), or null when the data is malformed or nothing matched.
     */
    Lyrics withWords(double[] lt, String[] lx, String[][] w, double[][] s, double[][] e) {
        int n = lt.length, total = 0;
        if (n == 0 || n > MAX_LINES || lx.length != n || w.length != n || s.length != n || e.length != n) return null;
        for (int k = 0; k < n; k++) {
            if (!(lt[k] >= 0 && lt[k] <= MAX_SEC) || (k > 0 && lt[k] < lt[k - 1])) return null;
            if (w[k] == null) continue;
            int m = w[k].length;
            total += m;
            if (m == 0 || m > MAX_WORDS || total > MAX_TOTAL || s[k] == null || e[k] == null || s[k].length != m || e[k].length != m) return null;
            for (int j = 0; j < m; j++) {
                if (w[k][j] == null || w[k][j].length() > 200) return null;
                if (!(s[k][j] >= 0 && e[k][j] >= s[k][j] && e[k][j] <= MAX_SEC) || (j > 0 && s[k][j] < s[k][j - 1])) return null;
            }
        }
        long[][] nws = ws.clone(), nwe = we.clone();
        int[][] ncs = cs.clone(), nce = ce.clone();
        boolean[] used = new boolean[start.length];
        boolean any = false;
        for (int k = 0; k < n; k++) {
            if (w[k] == null) continue;
            long tk = Math.round(lt[k] * 1e7);
            int[] want = alnum(lx[k]), got = null;
            int best = -1;
            for (int i = Math.max(0, lineAt(tk - TOL - 1)); i < start.length && start[i] <= tk + TOL; i++) {
                if (used[i] || ws[i] != null || Math.abs(start[i] - tk) > TOL) continue;
                if (!java.util.Arrays.equals(alnum(text[i]), want)) continue;
                if (best < 0 || Math.abs(start[i] - tk) < Math.abs(start[best] - tk)) best = i;
            }
            if (best < 0) continue;
            String t = text[best];
            int m = w[k].length, kept = 0;
            long[] ps = new long[m], pe = new long[m];
            int[] pa = new int[m], pb = new int[m];
            int pos = 0, prev = 0;
            for (int j = 0; j < m; j++) {
                int c = alnum(w[k][j]).length;
                if (c == 0) continue; // punctuation alone: no cue
                for (int left = c; left > 0 && pos < t.length(); ) { // walk over c letters/digits of the line
                    int cp = t.codePointAt(pos);
                    pos += Character.charCount(cp);
                    if (Character.isLetterOrDigit(cp)) left--;
                }
                ps[kept] = Math.round(s[k][j] * 1e7);
                pe[kept] = Math.round(e[k][j] * 1e7);
                pa[kept] = prev;
                pb[kept] = pos;
                prev = pos;
                kept++;
            }
            if (kept == 0) continue;
            pb[kept - 1] = t.length(); // trailing punctuation belongs to the last word
            long[] fs = java.util.Arrays.copyOf(ps, kept), fe = java.util.Arrays.copyOf(pe, kept);
            int[] fa = java.util.Arrays.copyOf(pa, kept), fb = java.util.Arrays.copyOf(pb, kept);
            if (!cuesOk(fs, fe, fa, fb, t.length())) continue;
            nws[best] = fs; nwe[best] = fe; ncs[best] = fa; nce[best] = fb;
            used[best] = true;
            any = true;
        }
        return any ? new Lyrics(start, text, nws, nwe, ncs, nce) : null;
    }

    /** Word-timing service answer {"lines":[{"t":sec,"text":"..","words":[{"w":"..","s":sec,"e":sec}]|null}]}; null when unusable. */
    Lyrics withWordsJson(String json) {
        try {
            org.json.JSONArray a = new org.json.JSONObject(json).getJSONArray("lines");
            int n = a.length();
            if (n == 0 || n > MAX_LINES) return null;
            double[] lt = new double[n];
            String[] lx = new String[n];
            String[][] w = new String[n][];
            double[][] s = new double[n][], e = new double[n][];
            for (int i = 0; i < n; i++) {
                org.json.JSONObject o = a.getJSONObject(i);
                lt[i] = o.getDouble("t");
                lx[i] = o.getString("text");
                org.json.JSONArray ww = o.optJSONArray("words");
                if (ww == null) continue;
                int m = ww.length();
                if (m > MAX_WORDS) return null;
                w[i] = new String[m];
                s[i] = new double[m];
                e[i] = new double[m];
                for (int j = 0; j < m; j++) {
                    org.json.JSONObject x = ww.getJSONObject(j);
                    w[i][j] = x.getString("w");
                    s[i][j] = x.getDouble("s");
                    e[i][j] = x.getDouble("e");
                }
            }
            return withWords(lt, lx, w, s, e);
        } catch (Exception x) {
            return null;
        }
    }

    /** <origin of statusUrl>/words/<id>, or null when the address or the id is not usable. */
    static String wordsUrl(String statusUrl, String id) {
        try {
            if (id == null || !id.matches("[A-Za-z0-9_-]{1,64}")) return null;
            java.net.URI u = new java.net.URI(statusUrl);
            if (u.getHost() == null || !("http".equals(u.getScheme()) || "https".equals(u.getScheme()))) return null;
            return u.getScheme() + "://" + u.getRawAuthority() + "/words/" + id;
        } catch (Exception e) {
            return null;
        }
    }

    /** GET without token, 4 s in all, at most 2 MB, no redirects. null = 404 or too big (remember it); IOException = try again later. */
    static String fetchWords(String statusUrl, String id) throws java.io.IOException {
        String url = wordsUrl(statusUrl, id);
        if (url == null) return null;
        long dead = System.nanoTime() + 4_000_000_000L;
        java.net.HttpURLConnection c = (java.net.HttpURLConnection) new java.net.URL(url).openConnection();
        try {
            c.setConnectTimeout(4000);
            c.setReadTimeout(4000);
            c.setInstanceFollowRedirects(false);
            int code = c.getResponseCode();
            if (code == 404) return null;
            if (code != 200) throw new java.io.IOException("HTTP " + code);
            if (c.getContentLengthLong() > MAX_BYTES) return null;
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            try (java.io.InputStream in = c.getInputStream()) {
                for (int r; (r = in.read(buf)) > 0; ) {
                    out.write(buf, 0, r);
                    if (out.size() > MAX_BYTES) return null;
                    if (System.nanoTime() > dead) throw new java.io.IOException("timeout");
                }
            }
            return out.toString("UTF-8");
        } finally {
            c.disconnect();
        }
    }

    /** Tolerant: lines without a start (unsynced lyrics) make the whole thing unusable, so it returns null. */
    static Lyrics fromJson(String json) {
        try {
            org.json.JSONArray a = new org.json.JSONObject(json).optJSONArray("Lyrics");
            if (a == null || a.length() == 0) return null;
            int n = a.length();
            long[] s = new long[n];
            String[] tx = new String[n];
            long[][] ws = new long[n][], we = new long[n][];
            int[][] cs = new int[n][], ce = new int[n][];
            for (int i = 0; i < n; i++) {
                org.json.JSONObject l = a.getJSONObject(i);
                if (!l.has("Start") || l.isNull("Start")) return null;
                s[i] = l.getLong("Start");
                tx[i] = l.optString("Text", "").trim();
                if (i > 0 && s[i] < s[i - 1]) return null; // not in order: not trustworthy
            }
            for (int i = 0; i < n; i++) {
                org.json.JSONArray c = a.getJSONObject(i).optJSONArray("Cues");
                if (c == null || c.length() == 0 || c.length() > MAX_WORDS) continue;
                String t = tx[i];
                int m = c.length();
                long[] cws = new long[m], cwe = new long[m];
                int[] cca = new int[m], ccb = new int[m];
                int prev = 0;
                for (int j = 0; j < m; j++) {
                    org.json.JSONObject o = c.getJSONObject(j);
                    cws[j] = o.optLong("Start", s[i]);
                    int end = o.optInt("EndPosition", 0);
                    if (end <= 0) end = j + 1 < m ? c.getJSONObject(j + 1).optInt("Position", t.length()) : t.length();
                    long next = j + 1 < m ? c.getJSONObject(j + 1).optLong("Start", cws[j]) : i + 1 < n ? s[i + 1] : cws[j] + 3000 * MS;
                    long en = o.optLong("End", 0);
                    cwe[j] = en > cws[j] ? en : Math.max(cws[j], next);
                    cca[j] = prev;
                    ccb[j] = end;
                    prev = end;
                }
                if (cuesOk(cws, cwe, cca, ccb, t.length())) { ws[i] = cws; we[i] = cwe; cs[i] = cca; ce[i] = ccb; }
            }
            return new Lyrics(s, tx, ws, we, cs, ce);
        } catch (Exception e) {
            return null;
        }
    }

    public static void main(String[] x) {
        // Jellyfin-style cues: "eins zwei" lit 5.0-6.0 s ("eins "), 6.0-7.0 s ("zwei")
        long[][] ws = {{5000 * MS, 6000 * MS}, null, null}, we = {{6000 * MS, 7000 * MS}, null, null};
        int[][] cs = {{0, 5}, null, null}, ce = {{5, 9}, null, null};
        Lyrics l = new Lyrics(new long[] {5000 * MS, 9000 * MS, 12000 * MS}, new String[] {"eins zwei", "drei", ""}, ws, we, cs, ce);
        assert l.lineAt(0) == -1 && l.lineAt(4999 * MS) == -1 && l.lineAt(5000 * MS) == 0;
        assert l.lineAt(8999 * MS) == 0 && l.lineAt(9000 * MS) == 1 && l.lineAt(99999 * MS) == 2;
        assert l.litPos(0, 4000 * MS, true) == 0;
        assert l.litPos(0, 5500 * MS, true) == 2.5f;        // half of the first word
        assert l.litPos(0, 5500 * MS, false) == 5;          // no sweep: whole word as it starts
        assert l.litPos(0, 6000 * MS, true) == 5;
        assert l.litPos(0, 6500 * MS, true) == 7;
        assert l.litPos(0, 8000 * MS, true) == 9;           // after the last word: all
        assert l.litPos(1, 9500 * MS, true) == 4;           // no cues: whole line
        assert l.hasCues() && l.litPos(7, 0, true) == 0;
        assert l.running(0, 5500 * MS) && l.running(0, 4950 * MS) && !l.running(0, 4000 * MS) && !l.running(0, 7000 * MS) && !l.running(1, 9500 * MS);

        // service words: gap between words keeps the earlier word lit, the later one dark
        Lyrics b = new Lyrics(new long[] {10_000 * MS, 20_000 * MS, 30_000 * MS}, new String[] {"Hello, World!", "Same", "x"},
                new long[3][], new long[3][], new int[3][], new int[3][]);
        double[] lt = {10.2, 20.0, 40.0};
        String[] lx = {"hello world", "Different", "x"};
        String[][] w = {{"Hello,", "World!"}, {"Different"}, {"x"}};
        double[][] s = {{10.3, 11.5}, {20.0}, {40.0}}, e = {{11.0, 12.0}, {21.0}, {41.0}};
        Lyrics r = b.withWords(lt, lx, w, s, e);
        assert r != null && r.ws[0] != null && r.ws[1] == null && r.ws[2] == null; // 2: text same but 10 s away; 1: other text
        assert r.start == b.start && b.ws[0] == null;                                  // original untouched
        assert r.cs[0][0] == 0 && r.ce[0][0] == 5 && r.cs[0][1] == 5 && r.ce[0][1] == 13; // "Hello" | ", World!"
        assert r.litPos(0, 10_100 * MS, true) == 0;
        assert r.litPos(0, 10_650 * MS, true) == 2.5f;
        assert r.litPos(0, 11_200 * MS, true) == 5;          // gap: first word stays lit
        assert r.litPos(0, 11_750 * MS, true) == 9;
        assert r.litPos(0, 13_000 * MS, true) == 13;
        assert r.litPos(0, 11_200 * MS, false) == 5 && r.litPos(0, 11_500 * MS, false) == 13;
        // tolerance 0.35 s
        assert b.withWords(new double[] {10.34}, new String[] {"hello world"}, new String[][] {{"hello", "world"}}, new double[][] {{10.4, 11}}, new double[][] {{10.9, 12}}) != null;
        assert b.withWords(new double[] {10.37}, new String[] {"hello world"}, new String[][] {{"hello", "world"}}, new double[][] {{10.4, 11}}, new double[][] {{10.9, 12}}) == null;
        // malformed: non-monotonic words, negative, e < s, huge counts, NaN, lines out of order
        String[][] hw = {{"hello", "world"}};
        String[] hx = {"hello world"};
        double[] h0 = {10};
        assert b.withWords(h0, hx, hw, new double[][] {{11, 10.5}}, new double[][] {{11.5, 12}}) == null;
        assert b.withWords(h0, hx, hw, new double[][] {{-1, 11}}, new double[][] {{1, 12}}) == null;
        assert b.withWords(h0, hx, hw, new double[][] {{11, 12}}, new double[][] {{10, 13}}) == null;
        assert b.withWords(h0, hx, hw, new double[][] {{Double.NaN, 12}}, new double[][] {{13, 14}}) == null;
        assert b.withWords(new double[] {20, 10}, new String[] {"a", "b"}, new String[][] {null, null}, new double[2][], new double[2][]) == null;
        String[] many = new String[MAX_WORDS + 1];
        java.util.Arrays.fill(many, "a");
        assert b.withWords(h0, hx, new String[][] {many}, new double[][] {new double[many.length]}, new double[][] {new double[many.length]}) == null;
        // overlapping windows are clipped, not rejected; punctuation-only words are dropped
        Lyrics o = b.withWords(h0, hx, new String[][] {{"hello", "-", "world"}}, new double[][] {{10, 10.5, 10.8}}, new double[][] {{11, 10.9, 12}});
        assert o != null && o.ws[0].length == 2 && o.we[0][0] == o.ws[0][1];
        assert wordsUrl("http://10.0.0.5:8095/status.json", "ab-12").equals("http://10.0.0.5:8095/words/ab-12");
        assert wordsUrl("http://10.0.0.5:8095/status.json", "../x") == null && wordsUrl("ftp://h/s", "a") == null && wordsUrl("", "a") == null;
        System.out.println("Lyrics OK");
    }
}
