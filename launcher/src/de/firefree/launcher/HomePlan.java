package de.firefree.launcher;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.ToDoubleFunction;

/** "Zuhause" as a page: what stands where, and what happens to a value while its order is on the way. Pure (java -ea HomePlan); the launcher and the player have the same file. */
final class HomePlan {
    private HomePlan() {}

    static final int TITLE = 0, PILL = 1, PANEL = 2, LAMP = 3, HEAT = 4, BELL = 5, ROW = 6, CAM = 7, HEAD = 8;
    static String verb(HomeLogic.Act a) {
        switch (a.aktion) {
            case "abschliessen": return "abschließen";
            case "zu": return "schließen";
            case "auf": return "öffnen";
            case "starten": return "starten";
            case "aus": return "ausschalten";
            case "an": return "einschalten";
            default: return "schalten";
        }
    }

    /** The colours to choose from; the lamp takes the nearest it can. */
    static final int[] COLORS = {0xFFFF5A4A, 0xFFFF9A3C, 0xFFFFD08A, 0xFF5FD38A, 0xFF3FC7D6, 0xFF3FA7FF, 0xFF7A5CFF, 0xFFE65CC8};

    /** Lamps report the colour a little rounded. */
    static boolean same(int a, int b) { return a != 0 && Math.abs((a >> 16 & 255) - (b >> 16 & 255)) + Math.abs((a >> 8 & 255) - (b >> 8 & 255)) + Math.abs((a & 255) - (b & 255)) < 48; }

    static final float PILL_H = 36, LAMP_W = 83, LAMP_H = 94, HEAD_H = 40, PAD = 16, GAP = 16, HEAT_H = 70, ROW_H = 31, BELL_H = 96;

    /** A camera this user may see. */
    static final class Cam {
        String id = "", name = "", raum = "";
        boolean erreichbar = true;
    }

    /** One thing on the page, in units. */
    static final class Spot {
        int kind;
        String key = "", text = "";
        HomeLogic.Dev d;
        Cam c;
        float x, y, w, h;
        boolean focus() { return kind != TITLE && kind != PANEL && kind != HEAD; }
    }

    static final class Page {
        final List<Spot> spots = new ArrayList<>();
        float w, h;
        private Spot add(int kind, String key, String text, float x, float y, float w, float h) {
            Spot s = new Spot();
            s.kind = kind; s.key = key; s.text = text; s.x = x; s.y = y; s.w = w; s.h = h;
            spots.add(s);
            return s;
        }
    }

    // ------------------------------------------------------------------ order

    static boolean lamp(HomeLogic.Dev d) { return d.art.equals("lampe"); }
    static boolean heat(HomeLogic.Dev d) { return d.art.equals("heizung"); }

    /** Open, unlocked or running: stands white and at the top. */
    static boolean loud(HomeLogic.Dev d) {
        if (!d.erreichbar) return false;
        if (d.art.equals("rollladen")) return HomeLogic.risky(d) && (Double.isNaN(d.pos) ? d.an || d.zustand.matches("offen|öffnet") : d.pos > 0);
        if (d.art.equals("schloss")) return d.zustand.matches("(?i)entriegelt|offen|unlocked|open|jammed|klemmt");
        if (d.art.equals("schalter")) return d.an;
        return d.art.equals("sensor") && d.an && !d.zustand.matches("an|Bewegung|jemand da|anwesend|läuft");
    }

    /**
     * The order on the page: the own room first, then as the service sends them, without a room last. `known` = the ids as they stand
     * already: while the page is open nothing changes its place, new ones come last.
     */
    static List<HomeLogic.Dev> sorted(List<HomeLogic.Dev> all, String room, List<String> known) {
        List<HomeLogic.Dev> l = new ArrayList<>(all);
        List<String> rooms = new ArrayList<>();
        for (HomeLogic.Dev d : all) if (!d.raum.isEmpty() && !rooms.contains(d.raum)) rooms.add(d.raum);
        Map<String, Integer> at = new HashMap<>();
        for (String s : known) at.putIfAbsent(s, at.size());
        java.util.function.ToIntFunction<HomeLogic.Dev> rank = d -> {
            if (lamp(d) || heat(d)) return d.raum.isEmpty() ? 9999 : d.raum.equals(room) ? -1 : rooms.indexOf(d.raum);
            return !d.erreichbar ? 3 : loud(d) ? 0 : HomeLogic.press(d) != null ? 1 : 2;
        };
        l.sort((a, b) -> {
            int x = at.getOrDefault(a.id, 99999), y = at.getOrDefault(b.id, 99999);
            return x != y ? Integer.compare(x, y) : Integer.compare(rank.applyAsInt(a), rank.applyAsInt(b));
        });
        return l;
    }

    /** The room this device stands in: chosen, else the one of the lamp used last, else the first with a lamp. */
    static String room(String chosen, List<HomeLogic.Dev> all, List<String> recent) {
        List<String> r = rooms(all);
        if (r.contains(chosen)) return chosen;
        for (String id : recent) for (HomeLogic.Dev d : all) if (d.id.equals(id) && r.contains(d.raum)) return d.raum;
        return r.isEmpty() ? "" : r.get(0);
    }

    /** Rooms with a lamp. */
    static List<String> rooms(List<HomeLogic.Dev> all) {
        List<String> r = new ArrayList<>();
        for (HomeLogic.Dev d : all) if (lamp(d) && !d.raum.isEmpty() && !r.contains(d.raum)) r.add(d.raum);
        return r;
    }

    // ------------------------------------------------------------------ the page on the TV

    /** `wide`: of the screen; `edge`: free at both sides; `bell`: the door bell rang and there is something to show of it; `width` measures the words of a pill. */
    static Page tv(List<HomeLogic.Dev> devs, List<HomeLogic.Dev> scenes, List<Cam> cams, boolean bell, float wide, float edge, ToDoubleFunction<String> width) {
        Page p = new Page();
        List<HomeLogic.Dev> lamps = new ArrayList<>(), heats = new ArrayList<>(), rest = new ArrayList<>(), pills = new ArrayList<>(scenes);
        share(devs, bell, lamps, heats, rest, pills);
        float in = wide - 2 * edge, y = 84;
        p.w = wide;
        p.add(TITLE, "", "Zuhause", edge, 36, in, 36);
        if (!pills.isEmpty()) y = pills(p, pills, edge, y, in, PILL_H, width) + GAP;

        boolean side = !lamps.isEmpty() || !heats.isEmpty() || bell;
        boolean house = side && (bell || !rest.isEmpty());
        float hw = house ? lamps.isEmpty() && heats.isEmpty() ? 381 : 232 : 0, tw = heats.isEmpty() ? 0 : lamps.isEmpty() ? in - (house ? hw + GAP : 0) : 180;
        float lw = in - (house ? hw + GAP : 0) - (heats.isEmpty() ? 0 : tw + GAP);
        int per = Math.max(1, (int) ((lw - 2 * PAD) / LAMP_W)), cols = lamps.isEmpty() ? 2 : 1;
        float high = 0;
        if (!lamps.isEmpty()) high = HEAD_H + (lamps.size() + per - 1) / per * LAMP_H + 8;
        if (!heats.isEmpty()) high = Math.max(high, HEAD_H + (heats.size() + cols - 1) / cols * HEAT_H + 8);
        float most = Math.max(high, HEAD_H + 3 * LAMP_H + 8), top = HEAD_H + (bell ? BELL_H + 8 : 0);
        int fit = house ? Math.min(rest.size(), Math.max(0, (int) ((most - top - 8) / ROW_H))) : 0;
        if (house) high = Math.max(high, top + fit * ROW_H + 8);

        float x = edge;
        if (!lamps.isEmpty()) {
            p.add(PANEL, "licht", "Licht", x, y, lw, high);
            float cell = (lw - 2 * PAD) / per;
            for (int i = 0; i < lamps.size(); i++) p.add(LAMP, lamps.get(i).id, lamps.get(i).raum, x + PAD + i % per * cell, y + HEAD_H + i / per * LAMP_H, cell, LAMP_H).d = lamps.get(i);
            x += lw + GAP;
        }
        if (!heats.isEmpty()) {
            p.add(PANEL, "heizung", "Heizung", x, y, tw, high);
            float cell = tw / cols;
            for (int i = 0; i < heats.size(); i++) p.add(HEAT, heats.get(i).id, "", x + 6 + i % cols * cell, y + HEAD_H - 4 + i / cols * HEAT_H, cell - 12, HEAT_H - 4).d = heats.get(i);
            x += tw + GAP;
        }
        if (house) {
            p.add(PANEL, "haus", "Haus", x, y, hw, high);
            if (bell) p.add(BELL, "klingel", "", x + PAD, y + HEAD_H, hw - 2 * PAD, BELL_H);
            for (int i = 0; i < fit; i++) p.add(ROW, rest.get(i).id, "", x + 6, y + top + i * ROW_H, hw - 12, ROW_H).d = rest.get(i);
        }
        if (side) y += high + GAP;

        if (!cams.isEmpty()) {
            int n = cams.size() < 3 ? 2 : 3;
            float w = (in - 2 * PAD - (n - 1) * GAP) / n, h = w * 9 / 16, all = HEAD_H + (cams.size() + n - 1) / n * (h + GAP);
            p.add(PANEL, "kameras", cams.size() == 1 ? "Kamera" : "Kameras", edge, y, cams.size() == 1 ? w + 2 * PAD : in, all);
            for (int i = 0; i < cams.size(); i++) p.add(CAM, cams.get(i).id, "", edge + PAD + i % n * (w + GAP), y + HEAD_H + i / n * (h + GAP), w, h).c = cams.get(i);
            y += all + GAP;
        }
        List<HomeLogic.Dev> more = rest.subList(fit, rest.size());
        if (!more.isEmpty()) {
            int n = 3, lines = (more.size() + n - 1) / n;
            float w = (in - 12) / n;
            p.add(PANEL, "mehr", side ? "Mehr" : "Haus", edge, y, in, HEAD_H + lines * ROW_H + 8);
            for (int i = 0; i < more.size(); i++) p.add(ROW, more.get(i).id, "", edge + 6 + i / lines * w, y + HEAD_H + i % lines * ROW_H, w, ROW_H).d = more.get(i); // down the column, as one reads a list
            y += HEAD_H + lines * ROW_H + 8 + GAP;
        }
        p.h = y - GAP + edge;
        return p;
    }

    // ------------------------------------------------------------------ the page on the phone

    static final float SIDE = 20, TAP = 48, FINGER = 44;

    /** One below the other, as wide as the screen gives: scenes, cameras, lamps, heating, house. `top`: free for the clock and the way back. */
    static Page phone(List<HomeLogic.Dev> devs, List<HomeLogic.Dev> scenes, List<Cam> cams, boolean bell, float wide, float top, float bottom, ToDoubleFunction<String> width) {
        Page p = new Page();
        List<HomeLogic.Dev> lamps = new ArrayList<>(), heats = new ArrayList<>(), rest = new ArrayList<>(), pills = new ArrayList<>(scenes);
        share(devs, bell, lamps, heats, rest, pills);
        float in = wide - 2 * SIDE, y = top;
        p.w = wide;
        p.add(TITLE, "", "Zuhause", SIDE, y, in, 34);
        y += 34 + 16;
        if (!pills.isEmpty()) y = pills(p, pills, SIDE, y, in, FINGER, width) + 24;
        if (!cams.isEmpty()) {
            int n = Math.min(cams.size(), Math.max(1, (int) (in / 170)));
            float w = (in - (n - 1) * 12) / n, h = w * 9 / 16;
            y = head(p, cams.size() == 1 ? "Kamera" : "Kameras", y, in);
            for (int i = 0; i < cams.size(); i++) p.add(CAM, cams.get(i).id, "", SIDE + i % n * (w + 12), y + i / n * (h + 12), w, h).c = cams.get(i);
            y += (cams.size() + n - 1) / n * (h + 12) + 12;
        }
        if (!lamps.isEmpty()) {
            int n = Math.max(1, (int) ((in + 8) / LAMP_W));
            float w = (in + 8) / n;
            y = head(p, "Licht", y, in);
            for (int i = 0; i < lamps.size(); i++) p.add(LAMP, lamps.get(i).id, lamps.get(i).raum, SIDE - 4 + i % n * w, y + i / n * (LAMP_H + 4), w, LAMP_H).d = lamps.get(i);
            y += (lamps.size() + n - 1) / n * (LAMP_H + 4) + 16;
        }
        if (!heats.isEmpty()) {
            int n = Math.max(1, (int) (in / 160));
            float w = (in + 20) / n;
            y = head(p, "Heizung", y, in);
            for (int i = 0; i < heats.size(); i++) p.add(HEAT, heats.get(i).id, "", SIDE - 10 + i % n * w, y + i / n * HEAT_H, w, HEAT_H - 4).d = heats.get(i);
            y += (heats.size() + n - 1) / n * HEAT_H + 16;
        }
        if (bell || !rest.isEmpty()) {
            int n = Math.max(1, (int) (in / 320)), lines = (rest.size() + n - 1) / n;
            float w = (in + 20) / n, b = Math.min(in, 400);
            y = head(p, "Haus", y, in);
            if (bell) { p.add(BELL, "klingel", "", SIDE, y, b, b * 9 / 16); y += b * 9 / 16 + 8; }
            for (int i = 0; i < rest.size(); i++) p.add(ROW, rest.get(i).id, "", SIDE - 10 + i / lines * w, y + i % lines * TAP, w, TAP).d = rest.get(i);
            y += lines * TAP;
        }
        p.h = y + bottom + 16;
        return p;
    }

    private static float head(Page p, String s, float y, float in) { p.add(HEAD, s, s, SIDE, y, in, 24); return y + 24 + 12; }

    private static void share(List<HomeLogic.Dev> devs, boolean bell, List<HomeLogic.Dev> lamps, List<HomeLogic.Dev> heats, List<HomeLogic.Dev> rest, List<HomeLogic.Dev> pills) {
        for (HomeLogic.Dev d : devs) {
            if (d.art.equals("nacht")) pills.add(d);
            else if (!(d.art.equals("klingel") || d.klasse.equals("doorbell")) || !bell && !d.zustand.isEmpty()) (lamp(d) ? lamps : heat(d) ? heats : rest).add(d);
        }
    }

    // ------------------------------------------------------------------ a finger on the dial

    /** Where on the dial (0 to 1) a finger is, from its middle; NaN = not on the ring, or in the gap below. */
    static double part(float x, float y, float rad, boolean held) {
        double r = Math.hypot(x, y), a = (Math.toDegrees(Math.atan2(y, x)) - 135 + 720) % 360;
        if (held ? r < rad * .3 : r < rad - 34 || r > rad + 30) return Double.NaN; // once it has the ring it may wander
        return a <= 270 ? a / 270 : a < 315 ? held ? 1 : Double.NaN : held ? 0 : Double.NaN;
    }

    /** What the place on the dial means for this device; null = it stands there already. */
    static HomeLogic.Act turn(HomeLogic.Dev d, double part) {
        if (Double.isNaN(part)) return null;
        if (heat(d)) {
            double s = d.schritt > 0 ? d.schritt : .5, v = Math.max(d.min, Math.min(d.max, Math.round((d.min + part * (d.max - d.min)) / s) * s));
            v = Math.round(v * 10) / 10.0;
            return !d.can("soll") || !(d.max > d.min) || v == d.soll ? null : new HomeLogic.Act("soll", v);
        }
        boolean pos = d.can("position");
        double v = pos ? Math.round(part * 20) * 5 : Math.max(1, Math.round(part * 100));
        return pos ? v == d.pos ? null : new HomeLogic.Act("position", v) : !d.can("helligkeit") || d.an && v == d.hell ? null : new HomeLogic.Act("helligkeit", v);
    }

    /** Pills beside each other, in as many lines as they need. Gives the end of the last line. */
    private static float pills(Page p, List<HomeLogic.Dev> l, float x0, float y, float in, float high, ToDoubleFunction<String> width) {
        float x = x0;
        for (HomeLogic.Dev d : l) {
            float w = Math.min(in, Math.min(220, (float) width.applyAsDouble(d.name) + (icon(d) ? 56 : 32)));
            if (x > x0 && x + w > x0 + in) { x = x0; y += high + 8; }
            p.add(PILL, d.id, d.name, x, y, w, high).d = d;
            x += w + 8;
        }
        return y + high;
    }

    static boolean icon(HomeLogic.Dev d) { return d.art.equals("nacht"); }

    // ------------------------------------------------------------------ the strip over a film

    static final int MOST = 5;
    static final String ROOM = "raum:", ALL = "alles";

    /** Lamps of one room and beside them the scenes. `ask`: which room it is has to be asked first. */
    static Page strip(List<HomeLogic.Dev> devs, List<HomeLogic.Dev> scenes, String room, boolean ask, ToDoubleFunction<String> width) {
        Page p = new Page();
        if (ask) {
            p.add(TITLE, "", "In welchem Raum steht dieses Gerät?", PAD, 14, 400, 24);
            List<HomeLogic.Dev> l = new ArrayList<>();
            for (String r : rooms(devs)) l.add(own(ROOM + r, r));
            p.w = 432;
            p.h = pills(p, l, PAD, 52, 400, PILL_H, width) + PAD;
            return p;
        }
        List<HomeLogic.Dev> lamps = new ArrayList<>(), side = new ArrayList<>();
        for (HomeLogic.Dev d : devs) if (lamp(d) && d.raum.equals(room)) lamps.add(d);
        for (HomeLogic.Dev d : scenes) if (side.size() < 3 && (d.raum.isEmpty() || d.raum.equals(room))) side.add(d);
        for (HomeLogic.Dev d : devs) if (d.art.equals("nacht")) side.add(d);
        if (rooms(devs).size() > 1) side.add(own(ROOM, room));
        side.add(own(ALL, "Alles"));
        int n = Math.min(MOST, lamps.size()), cols = side.size() > 3 ? 2 : 1, lines = (side.size() + cols - 1) / cols;
        float h = Math.max(n == 0 ? 0 : LAMP_H, lines * (PILL_H + 8) - 8), pw = 128, x = PAD;
        for (int i = 0; i < n; i++, x += LAMP_W) p.add(LAMP, lamps.get(i).id, "", x, PAD + (h - LAMP_H) / 2, LAMP_W, LAMP_H).d = lamps.get(i);
        if (n > 0) x += 12;
        for (int i = 0; i < side.size(); i++) p.add(PILL, side.get(i).id, side.get(i).name, x + i / lines * (pw + 8), PAD + i % lines * (PILL_H + 8), pw, PILL_H).d = side.get(i);
        p.w = x + cols * (pw + 8) - 8 + PAD;
        p.h = h + 2 * PAD;
        return p;
    }

    private static HomeLogic.Dev own(String id, String name) {
        HomeLogic.Dev d = new HomeLogic.Dev();
        d.id = id;
        d.name = name;
        return d;
    }

    // ------------------------------------------------------------------ orders on their way

    /** The page shows a new value at once. This remembers what was sure before, until the service has answered. Main thread only. */
    static final class Orders {
        private final Map<String, HomeLogic.Dev> was = new HashMap<>(), shows = new HashMap<>();
        private final Map<String, Integer> nr = new HashMap<>();
        private int last;

        /** Changes `d` at once; the number goes with the order. */
        int give(HomeLogic.Dev d, HomeLogic.Act a) {
            was.putIfAbsent(d.id, d.copy());
            HomeLogic.apply(d, a);
            shows.put(d.id, d.copy());
            nr.put(d.id, ++last);
            return last;
        }

        boolean newest(String id, int n) { return nr.getOrDefault(id, 0) == n; }

        /** Arrived; from now on the value of the service counts. */
        void done(String id, int n) { if (newest(id, n)) forget(id); }

        /** Refused: the value before, or null while a newer order for it is on the way. */
        HomeLogic.Dev failed(String id, int n) {
            if (!newest(id, n)) return null;
            HomeLogic.Dev d = was.get(id);
            forget(id);
            return d;
        }

        private void forget(String id) { was.remove(id); shows.remove(id); nr.remove(id); }

        boolean open() { return !nr.isEmpty(); }

        /** A new list from the service: what is still on its way keeps the value the user chose. */
        List<HomeLogic.Dev> merge(List<HomeLogic.Dev> fresh) {
            List<HomeLogic.Dev> l = new ArrayList<>();
            for (HomeLogic.Dev d : fresh) l.add(shows.containsKey(d.id) ? shows.get(d.id).copy() : d);
            return l;
        }
    }

    // ------------------------------------------------------------------ self-test

    private static void eq(Object a, Object b) { if (!String.valueOf(a).equals(String.valueOf(b))) throw new AssertionError(a + " != " + b); }

    private static HomeLogic.Dev dev(String id, String art, String raum, String... akt) {
        HomeLogic.Dev d = own(id, id);
        d.art = art;
        d.raum = raum;
        d.akt = new HashSet<>(Arrays.asList(akt));
        return d;
    }

    /** Nothing lies on anything else, nothing leaves the page, everything is there once. */
    private static void fits(Page p, int things) {
        Set<String> seen = new HashSet<>();
        for (Spot a : p.spots) {
            assert a.x >= 0 && a.y >= 0 && a.x + a.w <= p.w + .1f && a.y + a.h <= p.h + .1f : a.key;
            if (!a.focus()) continue;
            assert seen.add(a.key) : a.key;
            for (Spot b : p.spots) if (b != a && b.focus()) assert a.x + a.w <= b.x + .1f || b.x + b.w <= a.x + .1f || a.y + a.h <= b.y + .1f || b.y + b.h <= a.y + .1f : a.key + " on " + b.key;
        }
        eq(seen.size(), things);
    }

    public static void main(String[] x) {
        ToDoubleFunction<String> wide = s -> s.length() * 7;
        for (int lamps : new int[] {0, 1, 12, 31}) for (int heats : new int[] {0, 1, 4, 9}) for (int rest : new int[] {0, 1, 7, 40}) for (int cams : new int[] {0, 1, 2, 3, 7}) for (int b = 0; b < 2; b++) {
            List<HomeLogic.Dev> l = new ArrayList<>(), s = new ArrayList<>();
            List<Cam> c = new ArrayList<>();
            for (int i = 0; i < lamps; i++) l.add(dev("l" + i, "lampe", "R" + i % 3));
            for (int i = 0; i < heats; i++) l.add(dev("h" + i, "heizung", ""));
            for (int i = 0; i < rest; i++) l.add(dev("s" + i, "sensor", ""));
            for (int i = 0; i < cams; i++) { Cam k = new Cam(); k.id = "c" + i; c.add(k); }
            for (int i = 0; i < 9; i++) s.add(dev("Szene mit langem Namen " + i, "szene", ""));
            fits(tv(l, s, c, b == 1, 905, 48, wide), lamps + heats + rest + cams + b + 9);
            for (int w : new int[] {320, 360, 412, 900}) {
                Page p = phone(l, s, c, b == 1, w, 90, 24, wide);
                fits(p, lamps + heats + rest + cams + b + 9);
                for (Spot q : p.spots) assert !q.focus() || q.w >= FINGER && q.h >= FINGER : q.kind + " too small for a finger";
            }
        }
        HomeLogic.Dev a = dev("a", "lampe", "Küche", "an", "aus", "umschalten", "helligkeit", "farbe"), b = dev("b", "lampe", "Bad"), n = dev("n", "lampe", ""), f = dev("f", "sensor", ""), g = dev("g", "sensor", "");
        f.an = true; f.zustand = "offen"; f.wert = Double.NaN;
        List<HomeLogic.Dev> all = Arrays.asList(n, a, g, b, f);
        eq(ids(sorted(all, "Bad", new ArrayList<>())), "[b, a, f, g, n]");
        eq(ids(sorted(all, "Bad", Arrays.asList("g", "n", "a"))), "[g, n, a, b, f]");
        eq(room("", all, Arrays.asList("x", "b")) + room("Küche", all, Arrays.asList("b")) + room("weg", all, new ArrayList<>()), "BadKücheKüche");
        fits(strip(all, new ArrayList<>(), "Bad", false, wide), 3);
        fits(strip(all, new ArrayList<>(), "Bad", true, wide), 2);

        eq(part(0, -100, 100, false), .5);                   // straight up
        eq(part(-71, 71, 100, false) < .01, true);
        eq(part(0, 100, 100, false) + " " + part(20, 0, 100, false), "NaN NaN"); // the gap, the middle: the page and the sheet get it
        eq(part(5, 100, 100, true) + " " + part(-5, 100, 100, true), "1.0 0.0");  // once held it stops at the ends
        HomeLogic.Dev t = dev("t", "heizung", "", "soll");
        t.soll = 21; t.min = 5; t.max = 30; t.schritt = .5;
        eq(turn(t, .5) + " " + turn(t, 0) + " " + turn(t, 1) + " " + turn(t, .64), "soll 17,5 soll 5 soll 30 null");
        t.max = Double.NaN;
        eq(turn(t, .2), null);
        eq(turn(a, 0) + " " + turn(a, .333) + " " + turn(a, Double.NaN), "helligkeit 1 helligkeit 33 null");

        Orders o = new Orders();
        a.hell = 40; a.an = true;
        int one = o.give(a, new HomeLogic.Act("helligkeit", 50)), two = o.give(a, new HomeLogic.Act("helligkeit", 60));
        HomeLogic.Dev old = a.copy();
        old.hell = 40;
        eq(o.merge(Arrays.asList(old)).get(0).hell, 60.0); // an older answer does not jump back
        eq(o.failed("a", one), null);                      // a newer one is on the way
        eq(o.failed("a", two).hell, 40.0);
        assert !o.open();
        one = o.give(a, new HomeLogic.Act(COLORS[0]));
        eq(a.farbe, COLORS[0]);
        o.done("a", one);
        eq(o.merge(Arrays.asList(old)).get(0).hell, 40.0);
        for (int c : COLORS) for (int e : COLORS) eq(same(c, e), c == e);
        assert same(0xFF44ACFF, COLORS[5]) && !same(0, COLORS[0]);
        System.out.println("HomePlan OK");
    }

    private static String ids(List<HomeLogic.Dev> l) {
        List<String> r = new ArrayList<>();
        for (HomeLogic.Dev d : l) r.add(d.id);
        return r.toString();
    }
}
