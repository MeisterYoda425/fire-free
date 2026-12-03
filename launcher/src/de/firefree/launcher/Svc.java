package de.firefree.launcher;

import android.content.SharedPreferences;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URL;

/**
 * Where the optional Fire Free server service lives (status card, word lyrics, own updates): the build-time address when set, else
 * port 8095 of the Jellyfin machine when that is in the home network and answers like the service. No token is ever sent.
 */
final class Svc {
    static volatile String url = Local.STATUS_URL; // status.json address, "" = none

    /** Off the UI thread. Remembered per Jellyfin address, so it also works while the service is down. */
    static boolean find(SharedPreferences p, String server) {
        String old = url, own = p.getString("svcManual", "");
        if (!own.isEmpty()) { url = own; return !old.equals(own); } // typed in by hand: always wins
        if (!Local.STATUS_URL.isEmpty()) { url = Local.STATUS_URL; return !old.equals(url); }
        String c = candidate(server);
        String known = p.getString("svcUrl", "");
        if (c.isEmpty()) { url = ""; return !old.isEmpty(); }
        if (known.equals(c)) { url = c; return !old.equals(c); }
        if (!answers(c)) { url = ""; return !old.isEmpty(); }
        p.edit().putString("svcUrl", c).apply();
        url = c;
        return !old.equals(c);
    }

    /** What was typed ("nas", "192.168.1.5:8095", "https://x/y") as a status address, "" when unusable. */
    static String typed(String in) {
        String t = in.trim();
        if (t.isEmpty()) return "";
        if (!t.matches("(?i)https?://.*")) t = "http://" + t;
        t = t.replaceAll("/+$", "");
        if (t.endsWith("/status.json")) t = t.substring(0, t.length() - 12);
        try {
            URI u = new URI(t);
            if (u.getHost() == null || u.getUserInfo() != null || u.getQuery() != null || u.getFragment() != null) return "";
            if (u.getPort() < 0 && "http".equalsIgnoreCase(u.getScheme())) t = u.getScheme() + "://" + u.getHost() + ":8095" + (u.getPath() == null ? "" : u.getPath());
            return t + "/status.json";
        } catch (Exception e) { return ""; }
    }

    static String host() { return url.replaceAll("^https?://", "").replaceAll("/status[.]json$", ""); }

    static String candidate(String server) {
        try {
            String h = new URI(server).getHost();
            return h != null && home(h) ? "http://" + h + ":8095/status.json" : "";
        } catch (Exception e) { return ""; }
    }

    /** Only addresses of the home network: plain http must not go out into the internet. */
    static boolean home(String h) {
        h = h.toLowerCase();
        if (h.endsWith(".local") || h.endsWith(".lan") || h.endsWith(".home.arpa") || h.endsWith(".fritz.box")) return true;
        if (!h.matches("[0-9]{1,3}([.][0-9]{1,3}){3}")) return !h.contains(".") && !h.contains(":") && !h.isEmpty();
        String[] o = h.split("[.]");
        int a = Integer.parseInt(o[0]), b = Integer.parseInt(o[1]);
        return a == 10 || a == 192 && b == 168 || a == 172 && b >= 16 && b <= 31;
    }

    static boolean answers(String u) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(u).openConnection();
            c.setInstanceFollowRedirects(false);
            c.setConnectTimeout(3000);
            c.setReadTimeout(4000);
            if (c.getResponseCode() != 200) return false;
            ByteArrayOutputStream o = new ByteArrayOutputStream();
            byte[] b = new byte[8192];
            try (InputStream in = c.getInputStream()) {
                for (int n; o.size() < 200_000 && (n = in.read(b)) > 0; ) o.write(b, 0, n);
            }
            return o.toString("UTF-8").contains("\"stufen\"");
        } catch (Exception e) { return false; }
        finally { if (c != null) c.disconnect(); }
    }

    public static void main(String[] a) {
        assert candidate("http://192.168.1.5:8096").equals("http://192.168.1.5:8095/status.json");
        assert candidate("http://nas:8096/jellyfin").equals("http://nas:8095/status.json") && !candidate("http://nas.local").isEmpty();
        assert candidate("https://jellyfin.example.org").isEmpty() && candidate("http://8.8.8.8:8096").isEmpty() && candidate("http://172.32.0.1").isEmpty() && candidate("").isEmpty();
        assert !candidate("http://172.20.0.9:9003").isEmpty() && !candidate("http://10.0.0.1").isEmpty();
        assert typed("nas").equals("http://nas:8095/status.json") && typed(" 192.168.1.5:9000/ ").equals("http://192.168.1.5:9000/status.json");
        assert typed("https://x.example.org/ff").equals("https://x.example.org/ff/status.json") && typed("http://nas:8095/status.json").equals("http://nas:8095/status.json");
        assert typed("").isEmpty() && typed("http://u:p@nas").isEmpty() && typed("a b").isEmpty();
        System.out.println("Svc OK");
    }
}
