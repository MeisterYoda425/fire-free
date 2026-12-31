package de.firefree.launcher;

import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Supplier;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The part of our own service that speaks to Home Assistant (/api/zuhause). No app knows Home Assistant itself. The launcher and the player have the same file. */
final class HomeNet {
    static final String SEEN = "homeSeen";
    static volatile boolean on; // there are devices for this user: only then anything of it is shown
    private static String asked = "";
    private static long until;

    final String at;
    private final Supplier<String> auth;
    private static volatile String ours = ""; // the address that answered as our service
    private static volatile Object lamp; // the newest colour: older ones on their way are dropped
    private static final java.util.concurrent.ExecutorService LAMP = java.util.concurrent.Executors.newSingleThreadExecutor(r -> { Thread t = new Thread(r, "ff-home-light"); t.setDaemon(true); return t; });

    HomeNet(String at, Supplier<String> auth) { this.at = at; this.auth = auth; }

    static HomeNet of(Jf jf) { return new HomeNet(at(Jf.base), jf::auth); }

    /** Our service: beside the media server, behind the same reverse proxy when that is https (as TasteLogic.service in the player). */
    static String at(String base) {
        try {
            java.net.URI b = new java.net.URI(base);
            if (b.getHost() == null) return "";
            return "https".equalsIgnoreCase(b.getScheme()) ? "https://" + b.getHost() + (b.getPort() < 0 ? "" : ":" + b.getPort()) + "/firefree" : "http://" + b.getHost() + ":8095";
        } catch (java.net.URISyntaxException e) { return ""; }
    }

    /** Refused with a reason; the message can be shown. */
    static final class Refused extends IOException {
        final int code;
        Refused(int code, String text) { super(text); this.code = code; }
    }

    static final class State {
        boolean an, bereit, musiklicht;
        String fehler = "";
        final List<HomeLogic.Dev> devs = new ArrayList<>();
    }

    /** One short sentence for the user. */
    static String text(Exception e) { return e instanceof Refused ? e.getMessage() : "Der Dienst von Fire Free antwortet nicht."; }

    State load() throws IOException {
        try {
            JSONObject o = new JSONObject(new String(call("/api/zuhause", null, 8000, 2_000_000), "UTF-8"));
            State s = new State();
            s.an = o.optBoolean("an");
            s.bereit = o.optBoolean("bereit");
            s.fehler = o.optString("fehler");
            s.musiklicht = o.optBoolean("musiklicht");
            int night = o.optInt("gutenacht");
            if (night > 0) {
                HomeLogic.Dev d = new HomeLogic.Dev();
                d.id = "gutenacht";
                d.art = "nacht";
                d.name = "Gute Nacht";
                d.zustand = night == 1 ? "1 Gerät aus" : night + " Geräte aus";
                d.akt.add("gutenacht");
                s.devs.add(d);
            }
            JSONArray l = o.optJSONArray("geraete");
            for (int i = 0; l != null && i < l.length(); i++) {
                JSONObject g = l.optJSONObject(i);
                if (g == null || g.optString("id").isEmpty()) continue;
                HomeLogic.Dev d = new HomeLogic.Dev();
                d.id = g.optString("id");
                d.name = g.optString("name", d.id);
                d.raum = g.optString("raum");
                d.art = g.optString("art");
                d.zustand = g.optString("zustand");
                d.heikel = g.optBoolean("heikel");
                d.erreichbar = g.optBoolean("erreichbar", true);
                d.an = g.optBoolean("an");
                JSONArray a = g.optJSONArray("aktionen");
                for (int k = 0; a != null && k < a.length(); k++) d.akt.add(a.optString(k));
                d.hell = g.optDouble("helligkeit");
                d.soll = g.optDouble("soll");
                d.ist = g.optDouble("ist");
                d.pos = g.optDouble("position");
                d.wert = g.optDouble("wert");
                d.einheit = g.optString("einheit");
                d.min = g.optDouble("soll_min", 5);
                d.max = g.optDouble("soll_max", 30);
                d.schritt = g.optDouble("schritt", .5);
                d.heikel |= HomeLogic.risky(d);
                s.devs.add(d);
            }
            return s;
        } catch (JSONException e) { throw new IOException("no JSON"); }
    }

    /** The only way to switch something. Gives what the service says about it. `yes`: the user answered the question that delicate devices need. */
    String act(HomeLogic.Dev d, HomeLogic.Act a, boolean yes) throws IOException {
        if (!HomeLogic.may(d, yes)) throw new Refused(0, "„" + d.name + "“ schaltet nur nach einer Rückfrage.");
        try {
            if (a.aktion.equals("gutenacht")) return new JSONObject(new String(call("/api/zuhause/gutenacht", "{}", 30_000, 65_536), "UTF-8")).optString("text");
            JSONObject o = new JSONObject().put("id", d.id).put("aktion", a.aktion);
            if (a.wert == Math.rint(a.wert)) o.put("wert", (int) a.wert); else if (!Double.isNaN(a.wert)) o.put("wert", a.wert);
            return new JSONObject(new String(call("/api/zuhause/geraet", o.toString(), 15_000, 65_536), "UTF-8")).optString("text");
        } catch (JSONException e) { throw new IOException("no JSON"); }
    }

    /** The sign-in goes only to our service: asked without it first, it answers in its own words. */
    byte[] call(String path, String body, int readMs, int most) throws IOException {
        if (at.isEmpty()) throw new IOException("no address");
        if (!ours.equals(at)) {
            try { http("/api/da", null, null, 4000, 4096); throw new IOException("not our service"); }
            catch (Refused e) { if (e.code != 401 || !e.getMessage().contains("Anmeldung n")) throw new IOException("not our service"); }
            ours = at;
        }
        return http(path, body, auth.get(), readMs, most);
    }

    private byte[] http(String path, String body, String sign, int readMs, int most) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(at + path).openConnection();
        try {
            c.setConnectTimeout(3000);
            c.setReadTimeout(readMs);
            c.setInstanceFollowRedirects(false);
            c.setRequestProperty("User-Agent", "MusicLibraryNotes/1.0");
            if (sign != null) c.setRequestProperty("Authorization", sign);
            if (body != null) {
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                c.getOutputStream().write(body.getBytes("UTF-8"));
            }
            int code = c.getResponseCode();
            java.io.InputStream in = code == 200 ? c.getInputStream() : c.getErrorStream();
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            if (in != null) for (int r; (r = in.read(buf)) > 0; ) {
                out.write(buf, 0, r);
                if (out.size() > most) throw new IOException("too big");
            }
            if (code == 200) return out.toByteArray();
            String t = out.toString("UTF-8");
            try { t = new JSONObject(t).optString("text", t); } catch (JSONException plain) {}
            throw new Refused(code, code != 401 && t.length() > 0 && t.length() < 200 && !t.contains("<") ? t : code == 401 && sign == null ? t : "Das hat nicht geklappt (" + code + ").");
        } finally { c.disconnect(); }
    }

    /** Something that happened in the house. */
    static final class News {
        long nr;
        boolean ring, bild;
        String text = "";
    }

    static final class Newer { long stand; final List<News> list = new ArrayList<>(); }

    /** What is new since `stand`; -1 = only where it stands now. */
    Newer news(long since) throws IOException {
        try {
            JSONObject o = new JSONObject(new String(call("/api/zuhause/meldungen" + (since < 0 ? "" : "?seit=" + since), null, 8000, 262_144), "UTF-8"));
            Newer r = new Newer();
            r.stand = o.optLong("stand");
            JSONArray l = o.optJSONArray("meldungen");
            for (int i = 0; since >= 0 && l != null && i < l.length(); i++) {
                JSONObject m = l.optJSONObject(i);
                if (m == null) continue;
                News n = new News();
                n.nr = m.optLong("nr");
                n.ring = "klingel".equals(m.optString("art"));
                n.bild = m.optBoolean("bild");
                n.text = n.ring ? "Es klingelt: " + m.optString("name") : m.optString("name") + ": " + m.optString("text");
                r.list.add(n);
            }
            return r;
        } catch (JSONException e) { throw new IOException("no JSON"); }
    }

    byte[] picture(long nr) throws IOException { return call("/api/zuhause/bild?nr=" + nr, null, 15_000, 4 << 20); }

    /** The sleep timer ran out: the devices chosen for it go off. Call it before pausing, a pause turns the film light up. */
    static void night(Jf jf) {
        check(jf, () -> {});
        if (!on) return;
        Thread t = new Thread(() -> { try { of(jf).act(new HomeLogic.Dev(), new HomeLogic.Act("gutenacht", Double.NaN), false); } catch (IOException quiet) {} }, "ff-home"); // nobody is looking
        t.setDaemon(true);
        t.start();
    }

    /** A song began: the lamps take the colour of its cover, when the service wants that from this device. null = the music is over. */
    static void light(Jf jf, Integer rgb) {
        check(jf, () -> {});
        if (!on) return;
        Object me = lamp = new Object();
        LAMP.execute(() -> {
            try {
                HomeNet n = of(jf);
                if (me != lamp || !n.load().musiklicht || me != lamp) return;
                n.call("/api/zuhause/musiklicht", rgb == null ? "{\"farben\":[]}" : String.format("{\"farben\":[\"#%06x\"]}", rgb & 0xFFFFFF), 15_000, 65_536);
            } catch (IOException quiet) {} // the next song tries again
        });
    }

    /** Asks at most once a minute whether there is something to show. `changed` runs on a background thread when that is different now. */
    static synchronized void check(Jf jf, Runnable changed) {
        long now = System.currentTimeMillis();
        String who = Jf.base + "|" + jf.user();
        if (!who.equals(asked)) { on = who.equals(jf.prefs.getString(SEEN, "")); if (on) changed.run(); } // as last time, until the answer is in
        else if (now < until && until - now <= 60_000) return;
        asked = who;
        until = now + 60_000;
        if (!jf.connected()) { on = false; return; }
        Thread t = new Thread(() -> {
            boolean was = on, is = was;
            try {
                State s = of(jf).load();
                is = s.an && (!s.devs.isEmpty() || !s.bereit && was);
            } catch (Exception e) {
                if (!(e instanceof Refused) || ((Refused) e).code != 403 && ((Refused) e).code != 404) return; // only out of reach: as before
                is = false; // not for this user, or an older service without this part
            }
            if (!who.equals(Jf.base + "|" + jf.user())) return;
            on = is;
            jf.prefs.edit().putString(SEEN, is ? who : "").apply();
            if (is != was) changed.run();
        }, "ff-home");
        t.setDaemon(true);
        t.start();
    }
}
