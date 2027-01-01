package de.firefree.launcher;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** "Zuhause": order of the devices, what OK and left/right do, and spoken sentences. Pure (java -ea HomeLogic); the launcher and the player have the same file. */
final class HomeLogic {
    private HomeLogic() {}

    /** A device as GET /api/zuhause gives it; NaN = no such value. */
    static final class Dev implements Cloneable {
        String id = "", name = "", raum = "", art = "", zustand = "", klasse = ""; // klasse: Home Assistant's own word, "" = none
        boolean heikel, erreichbar = true, an;
        Set<String> akt = new HashSet<>();
        String einheit = "";
        double hell = Double.NaN, soll = Double.NaN, ist = Double.NaN, min = 5, max = 30, schritt = .5, pos = Double.NaN, wert = Double.NaN;

        int farbe; // of a lamp, 0 = none

        boolean can(String a) { return akt.contains(a); }
        Dev copy() { try { return (Dev) clone(); } catch (CloneNotSupportedException never) { throw new AssertionError(never); } }
    }

    /** One order for a device. */
    static final class Act {
        final String aktion;
        final double wert; // NaN = none
        final int farbe;   // 0 = none
        Act(String aktion, double wert) { this.aktion = aktion; this.wert = wert; farbe = 0; }
        Act(int farbe) { aktion = "farbe"; wert = Double.NaN; this.farbe = farbe; }
        @Override public String toString() { return aktion + (Double.isNaN(wert) ? "" : " " + num(wert)); }
    }

    static String num(double d) { return d == Math.rint(d) ? String.valueOf((long) d) : String.valueOf(Math.round(d * 10) / 10.0).replace('.', ','); }

    // ------------------------------------------------------------------ the list

    static final class Row {
        final String head; // a heading, or null for a device
        final Dev d;
        Row(String head, Dev d) { this.head = head; this.d = d; }
    }

    static final int RECENT = 5;

    /** Devices that can be switched first: the ones used last, then by room; below them what only shows something. */
    static List<Row> rows(List<Dev> all, List<String> recent) {
        List<Row> out = new ArrayList<>();
        List<Dev> use = new ArrayList<>(), see = new ArrayList<>(), last = new ArrayList<>();
        Dev night = null;
        List<Dev> gone = new ArrayList<>();
        for (Dev d : all) if (d.art.equals("nacht")) night = d; else (!d.erreichbar ? gone : use(d) ? use : see).add(d);
        use.sort((a, b) -> Boolean.compare(a.raum.isEmpty(), b.raum.isEmpty())); // stable: named rooms first
        if (use.size() > RECENT) for (String id : recent) for (Dev d : use) if (d.id.equals(id) && !d.heikel) last.add(d); // a garage door never waits under the first OK
        section(out, "Zuletzt benutzt", last);
        String room = null;
        for (Dev d : use) {
            if (!d.raum.equals(room)) out.add(new Row(d.raum.isEmpty() ? "Ohne Raum" : d.raum, null));
            room = d.raum;
            out.add(new Row(null, d));
        }
        if (night != null) section(out, "Für die Nacht", java.util.Collections.singletonList(night));
        section(out, "Sensoren", see);
        section(out, "Nicht erreichbar", gone);
        return out;
    }

    /** The house at a glance (quiet screen): what is open or needs a look first, then a mix of temperatures, power and the rest. {name, value} */
    static List<String[]> card(List<Dev> all, int max) {
        Map<Integer, Dev> by = new TreeMap<>();
        int[] n = new int[4];
        for (Dev d : all) {
            if (!d.art.equals("sensor") || !d.erreichbar || d.zustand.isEmpty()) continue;
            boolean yes = d.an && !d.zustand.matches("an|Bewegung|jemand da|anwesend|läuft"), number = !Double.isNaN(d.wert);
            if (!yes && !number) continue;
            int k = yes ? 0 : d.einheit.startsWith("°") ? 1 : d.einheit.matches("k?W") ? 2 : 3, i = n[k]++;
            by.put((k == 0 ? i : k == 1 ? 1000 + i * 10 : k == 2 ? 1015 + i * 20 : 1035 + i * 20) * 1000 + by.size(), d);
        }
        List<String[]> out = new ArrayList<>();
        for (Dev d : by.values()) if (out.size() < max) out.add(new String[] {label(d, by.values()), value(d)});
        return out;
    }

    private static final int LABEL = 24; // characters that fit beside the value

    /** The name, or when that is too long the room and what is measured. Two of the same in one room go by the device's first word. */
    private static String label(Dev d, java.util.Collection<Dev> all) {
        if (d.name.length() <= LABEL) return d.name;
        String what = measured(d), s = d.raum.isEmpty() ? null : d.raum + " · " + what;
        int same = 0, nth = 0;
        if (s != null) for (Dev o : all) if (o != d && o.raum.equals(d.raum) && measured(o).equals(what)) same++;
        if (s != null && same == 0) return s;
        String first = d.name.trim().split("\\s+")[0];
        same = 0;
        for (Dev o : all) {
            if (o.name.length() <= LABEL || !o.name.trim().split("\\s+")[0].equals(first) || !measured(o).equals(what)) continue;
            same++;
            if (o == d) nth = same;
        }
        return first + (same > 1 ? " " + nth : "") + " · " + what;
    }

    private static String measured(Dev d) {
        String n = d.name.toLowerCase(Locale.GERMAN), u = d.einheit;
        if (u.startsWith("°")) return "Temperatur";
        if (n.matches(".*(batter|akku).*")) return "Batterie";
        if (n.matches(".*(feucht|humid).*")) return "Feuchte";
        if (n.contains("fenster") || n.contains("window")) return "Fenster";
        if (n.matches(".*(tür|door).*")) return "Tür";
        if (u.matches("k?W")) return "Leistung";
        if (u.matches("k?Wh")) return "Verbrauch";
        if (u.equals("ppm")) return "CO₂";
        if (u.endsWith("g/m³")) return "Feinstaub";
        return d.name.substring(d.name.trim().lastIndexOf(' ') + 1).trim(); // the end of a name says what it is
    }

    /** Something to switch, also while it does not answer. */
    static boolean use(Dev d) { return !d.akt.isEmpty() || Arrays.asList("lampe", "schalter", "heizung", "rollladen", "schloss").contains(d.art); }

    private static void section(List<Row> out, String head, List<Dev> l) {
        if (l.isEmpty()) return;
        out.add(new Row(head, null));
        for (Dev d : l) out.add(new Row(null, d));
    }

    static List<String> used(List<String> recent, String id) {
        List<String> l = new ArrayList<>(recent);
        l.remove(id);
        l.add(0, id);
        return l.size() > RECENT ? new ArrayList<>(l.subList(0, RECENT)) : l;
    }

    /** States many devices report in English. */
    private static final String[] ENGLISH = {"good", "gut", "very good", "sehr gut", "excellent", "sehr gut", "fair", "mittel", "moderate", "mittel", "medium", "mittel", "poor", "schlecht", "bad", "schlecht",
            "very poor", "sehr schlecht", "low", "niedrig", "high", "hoch", "normal", "normal", "ok", "in Ordnung", "error", "Fehler", "on", "an", "off", "aus", "open", "offen", "closed", "geschlossen",
            "idle", "bereit", "ready", "bereit", "standby", "Standby", "running", "läuft", "paused", "angehalten", "finished", "fertig", "charging", "lädt", "discharging", "entlädt", "not charging", "lädt nicht",
            "full", "voll", "empty", "leer", "home", "zuhause", "not home", "abwesend", "away", "abwesend", "unknown", "unbekannt", "none", "keine", "true", "ja", "false", "nein", "connected", "verbunden",
            "disconnected", "getrennt", "above horizon", "über dem Horizont", "below horizon", "unter dem Horizont", "active", "aktiv", "inactive", "inaktiv"};

    private static final Pattern GATE = Pattern.compile("t(?:ü|ue)r|garage|\\btor\\b|(?:hof|einfahrts?)tor|schlo(?:ss|ß)|alarm|\\b(?:door|gate|lock)\\b");

    /** Opens the house although it is only a switch for Home Assistant (a garage door behind a relay). The service marks these too; this is the second lock. */
    static boolean risky(Dev d) {
        return d.art.equals("schloss") || d.art.equals("alarm") || d.art.matches("schalter|rollladen") && GATE.matcher((d.name + " " + d.id.replaceAll("[._]", " ") + " " + d.raum).toLowerCase(Locale.GERMAN)).find();
    }

    /** Whether the order may go out. `yes` = answered "Ja" to this very question. */
    static boolean may(Dev d, boolean yes) { return yes || !d.heikel && !risky(d); }

    /** What stands at the right of its line. */
    static String value(Dev d) {
        if (!d.erreichbar) return "Nicht erreichbar";
        if (!Double.isNaN(d.wert)) return (num(d.wert) + " " + d.einheit).trim();
        if (d.art.equals("lampe") && d.an && !Double.isNaN(d.hell)) return num(d.hell) + " %";
        if (d.art.equals("heizung") && !Double.isNaN(d.soll)) return num(d.soll) + " °C";
        if (d.art.equals("rollladen") && !Double.isNaN(d.pos)) return d.pos == 0 ? "Zu" : d.pos == 100 ? "Offen" : num(d.pos) + " % offen";
        String s = d.zustand;
        for (int i = 0; i < ENGLISH.length; i += 2) if (ENGLISH[i].equals(s.toLowerCase(Locale.ROOT).replace('_', ' '))) s = ENGLISH[i + 1];
        return s.isEmpty() ? "" : s.substring(0, 1).toUpperCase(Locale.GERMAN) + s.substring(1);
    }

    /** OK on a device; null = nothing to switch. */
    static Act press(Dev d) {
        if (d.can("gutenacht")) return new Act("gutenacht", Double.NaN);
        if (d.can("umschalten")) return new Act(!d.can("an") ? "umschalten" : d.an ? "aus" : "an", Double.NaN);
        boolean shut = Double.isNaN(d.pos) ? !d.an : d.pos == 0;
        if (shut && d.can("auf")) return new Act("auf", Double.NaN);
        if (d.can("zu")) return new Act("zu", Double.NaN);
        return d.can("abschliessen") ? new Act("abschliessen", Double.NaN) : null;
    }

    /** Left (-1) and right (1); null = nothing (more) to change. */
    static Act step(Dev d, int dir) { return step(d, dir, 10, d.schritt > 0 ? d.schritt : .5); }

    private static Act step(Dev d, int dir, int percent, double degrees) {
        if (d.can("helligkeit")) return to("helligkeit", d.an ? Double.isNaN(d.hell) ? 50 : d.hell : 0, dir * percent, d.an ? 1 : 0, 100);
        if (d.can("soll") && !Double.isNaN(d.soll)) return to("soll", d.soll, dir * degrees, d.min, d.max);
        if (d.can("position") && !Double.isNaN(d.pos)) return to("position", d.pos, dir * percent, 0, 100);
        String a = dir > 0 ? "auf" : "zu";
        return d.can(a) ? new Act(a, Double.NaN) : null;
    }

    private static Act to(String aktion, double from, double by, double min, double max) {
        double v = Math.max(min, Math.min(max, Math.round((from + by) * 10) / 10.0));
        return v == from ? null : new Act(aktion, v);
    }

    /** The device as it will be: shown at once, the service reports the new state a moment later. */
    static void apply(Dev d, Act a) {
        switch (a.aktion) {
            case "an": case "aus": d.an = a.aktion.equals("an"); d.zustand = a.aktion; break;
            case "umschalten": d.an = !d.an; d.zustand = d.an ? "an" : "aus"; break;
            case "helligkeit": d.an = true; d.hell = a.wert; break;
            case "farbe": d.an = true; d.farbe = a.farbe; break;
            case "soll": d.soll = a.wert; break;
            case "position": d.pos = a.wert; break;
            case "auf": if (!Double.isNaN(d.pos)) d.pos = 100; d.zustand = "öffnet"; d.an = true; break;
            case "zu": if (!Double.isNaN(d.pos)) d.pos = 0; d.zustand = "schließt"; d.an = false; break;
            default:
        }
    }

    // ------------------------------------------------------------------ spoken

    static final class Ask {
        final List<String> words; // of the device
        final String verb;        // an, aus, heller, dunkler, waermer, kaelter, auf, zu; "" = a number
        final double wert;
        final String unit;        // prozent, grad or ""
        Ask(List<String> words, String verb, double wert, String unit) { this.words = words; this.verb = verb; this.wert = wert; this.unit = unit; }
        @Override public String toString() { return String.join(" ", words) + "|" + verb + (Double.isNaN(wert) ? "" : num(wert) + unit); }
    }

    private static final Pattern BEFORE = Pattern.compile("^(?:alexa|bitte|mal|doch|jetzt|kannst du|koenntest du|mach|mache|schalt|schalte|stell|stelle|dreh|drehe|dimm|dimme|fahr|fahre|setz|setze) "),
            AFTER = Pattern.compile(" (?:bitte|danke|machen|schalten|stellen|drehen|dimmen|fahren|setzen)$"),
            ORDER = Pattern.compile("^(.+?) (?:(an|ein|aus|heller|dunkler|waermer|kaelter|hoch|runter|auf|zu)|(?:auf )?(\\S+?)(?: komma (\\S+))? (prozent|grad)|auf (\\S+))$");
    private static final Set<String> FILL = new HashSet<>(Arrays.asList("der die das den dem des im in am an vom von beim bei mein meine meinen alle mal bitte zum zur".split(" ")));

    /** A sentence about a device as a whole, or null. Whether there is such a device shows match(). */
    static Ask ask(String said) {
        if (said == null || said.length() > 120) return null;
        String s = plain(said);
        if ((" " + s + " ").matches(".* (?:nicht|nie|kein\\S*|und|oder|wenn) .*")) return null;
        for (Matcher m; (m = BEFORE.matcher(s)).find(); ) s = s.substring(m.end());
        for (Matcher m; (m = AFTER.matcher(s)).find(); ) s = s.substring(0, m.start());
        Matcher m = ORDER.matcher(s);
        if (!m.matches()) return null;
        List<String> words = new ArrayList<>();
        for (String w : m.group(1).split(" ")) if (!FILL.contains(w)) words.add(w);
        if (words.isEmpty()) return null;
        String v = m.group(2);
        if (v != null) return new Ask(words, v.equals("ein") ? "an" : v.equals("hoch") ? "auf" : v.equals("runter") ? "zu" : v, Double.NaN, "");
        double n = number(m.group(3) != null ? m.group(3) : m.group(6));
        if (m.group(4) != null) n += number(m.group(4)) / 10;
        return Double.isNaN(n) ? null : new Ask(words, "", n, m.group(5) == null ? "" : m.group(5));
    }

    private static String plain(String s) {
        return s.toLowerCase(Locale.GERMAN).replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss").replace("%", " prozent ").replace("°c", " grad ").replace("°", " grad ")
                .replaceAll("(\\d)[.,](\\d)", "$1#$2").replaceAll("[^a-z0-9#]+", " ").replace('#', '.').trim();
    }

    private static final String[] ONES = "null ein zwei drei vier fuenf sechs sieben acht neun zehn elf zwoelf dreizehn vierzehn fuenfzehn sechzehn siebzehn achtzehn neunzehn".split(" "),
            TENS = "zwanzig dreissig vierzig fuenfzig sechzig siebzig achtzig neunzig".split(" ");

    /** 0 to 100 as digits or as a German word, else NaN. */
    static double number(String s) {
        if (s.matches("\\d{1,3}(?:\\.\\d)?")) return Double.parseDouble(s);
        if (s.equals("eins")) return 1;
        if (s.equals("hundert") || s.equals("einhundert")) return 100;
        for (int i = 0; i < 100; i++) {
            String w = i < 20 ? ONES[i] : (i % 10 == 0 ? "" : ONES[i % 10] + "und") + TENS[i / 10 - 2];
            if (w.equals(s)) return i;
        }
        return Double.NaN;
    }

    private static String kind(String art) {
        switch (art) {
            case "lampe": return " licht lichter lampe lampen beleuchtung ";
            case "schalter": return " schalter steckdose steckdosen ";
            case "heizung": return " heizung heizungen thermostat temperatur ";
            case "rollladen": return " rollladen rolladen rolllaeden rollaeden rollo rollos jalousie jalousien ";
            default: return " ";
        }
    }

    /** The devices the words may mean: the one called exactly so, else all whose name, room or kind holds every word. */
    static List<Dev> match(List<Dev> all, Ask q) {
        List<Dev> exact = new ArrayList<>(), some = new ArrayList<>();
        String said = String.join("", q.words);
        for (Dev d : all) {
            if (!use(d) || d.art.equals("nacht")) continue;
            String n = plain(d.name), r = plain(d.raum), text = " " + n + " " + r + " " + kind(d.art), tight = n.replace(" ", "") + "|" + r.replace(" ", "");
            String nt = n.replace(" ", ""), rt = r.replace(" ", "");
            if (said.equals(nt) || said.equals(nt + rt) || said.equals(rt + nt)) exact.add(d);
            boolean ok = true;
            for (String w : q.words) ok &= text.contains(" " + w + " ") || w.length() > 3 && tight.contains(w);
            if (ok) some.add(d);
        }
        return exact.isEmpty() ? some : exact;
    }

    /** What the sentence means for this device; null = it cannot do that. */
    static Act act(Dev d, Ask q) {
        double no = Double.NaN;
        switch (q.verb) {
            case "an": case "aus": return d.can(q.verb) ? new Act(q.verb, no) : null;
            case "heller": case "dunkler": return d.can("helligkeit") ? step(d, q.verb.equals("heller") ? 1 : -1, 20, 1) : null;
            case "waermer": case "kaelter": return d.can("soll") ? step(d, q.verb.equals("waermer") ? 1 : -1, 20, 1) : null;
            case "auf": case "zu": return d.can(q.verb) ? new Act(q.verb, no) : d.can("position") ? new Act("position", q.verb.equals("auf") ? 100 : 0) : null;
            default:
        }
        if (d.can("soll") && !q.unit.equals("prozent")) return q.wert >= d.min && q.wert <= d.max ? new Act("soll", q.wert) : null;
        if (q.unit.equals("grad") || q.wert > 100 || q.wert != Math.rint(q.wert)) return null;
        if (d.can("helligkeit")) return q.wert == 0 ? new Act("aus", no) : new Act("helligkeit", q.wert);
        return d.can("position") ? new Act("position", q.wert) : null;
    }

    // ------------------------------------------------------------------ self-test

    private static Dev dev(String id, String name, String raum, String art, boolean an, String akt) {
        Dev d = new Dev();
        d.id = id; d.name = name; d.raum = raum; d.art = art; d.an = an; d.zustand = an ? "an" : "aus";
        if (!akt.isEmpty()) d.akt.addAll(Arrays.asList(akt.split(" ")));
        return d;
    }

    private static void eq(Object a, Object b) { if (!String.valueOf(a).equals(String.valueOf(b))) throw new AssertionError(a + " statt " + b); }

    private static String who(List<Dev> all, String said) {
        StringBuilder s = new StringBuilder();
        Ask q = ask(said);
        if (q != null) for (Dev d : match(all, q)) s.append(d.id).append(':').append(act(d, q)).append(' ');
        return s.toString().trim();
    }

    public static void main(String[] x) {
        Dev sofa = dev("sofa", "Sofa Lampe", "Wohnzimmer", "lampe", true, "an aus umschalten helligkeit"), decke = dev("decke", "Deckenlicht", "Wohnzimmer", "lampe", false, "an aus umschalten"),
                heiz = dev("heiz", "Heizkörper", "Bad", "heizung", true, "soll"), rollo = dev("rollo", "Fenster links", "Küche", "rollladen", true, "auf zu stopp position"),
                dose = dev("dose", "Kaffeemaschine", "Küche", "schalter", false, "an aus umschalten"), temp = dev("temp", "Temperatur", "Bad", "sensor", false, ""), tot = dev("tot", "Flur", "", "lampe", false, "");
        sofa.hell = 80; heiz.soll = 21; rollo.pos = 40; tot.erreichbar = false;
        List<Dev> all = Arrays.asList(heiz, temp, rollo, dose, sofa, decke, tot);

        StringBuilder s = new StringBuilder();
        for (Row r : rows(all, Arrays.asList("dose", "weg"))) s.append(r.head != null ? "[" + r.head + "]" : r.d.id + " ");
        eq(s, "[Bad]heiz [Küche]rollo dose [Wohnzimmer]sofa decke [Sensoren]temp [Nicht erreichbar]tot ");
        List<Dev> many = new ArrayList<>(all);
        many.add(dev("noch", "Lampe", "", "lampe", false, "an aus umschalten"));
        eq(rows(many, Arrays.asList("weg", "dose")).get(1).d.id, "dose");
        Dev tor = dev("switch.shelly", "Garagentor", "", "schalter", false, "an aus umschalten");
        many.add(0, tor);
        eq(may(tor, false) + " " + may(tor, true) + " " + may(dose, false) + " " + may(dev("x", "Licht Tür", "Garage", "lampe", false, ""), false) + " " + may(dev("switch.garage", "Relais", "", "schalter", false, ""), false), "false true true true false");
        tor.heikel = true; // as HomeNet sets it
        s = new StringBuilder();
        for (Row r : rows(many, Arrays.asList("switch.shelly", "dose"))) s.append(r.head != null ? "[" + r.head + "]" : r.d.id + " ");
        eq(s, "[Zuletzt benutzt]dose [Bad]heiz [Küche]rollo dose [Wohnzimmer]sofa decke [Ohne Raum]switch.shelly noch [Sensoren]temp [Nicht erreichbar]tot ");
        for (String t : new String[] {"alles aus", "alle Lichter aus", "Licht aus", "Lampen an", "Gute Nacht"}) if (who(many, t).contains("shelly")) throw new AssertionError(t);
        eq(who(many, "Garagentor an"), "switch.shelly:an"); // HomeSheet.say asks: may() is false
        many.remove(tor);
        Dev v = dev("v", "V", "", "sensor", false, "");
        v.zustand = "Good";
        eq(value(v), "Gut");
        v.wert = 6.5777; v.einheit = "°C";
        eq(value(v), "6,6 °C");
        v.wert = 90; v.einheit = "%";
        eq(value(v), "90 %");
        many.add(0, dev("gutenacht", "Gute Nacht", "", "nacht", false, "gutenacht"));
        List<Row> night = rows(many, new ArrayList<>());
        eq(night.get(night.size() - 5).d.id + night.get(night.size() - 4).head + press(many.get(0)), "gutenachtSensorengutenacht");
        eq(who(many, "Nacht an"), "");
        List<Dev> see = new ArrayList<>();
        for (String s1 : new String[] {"T1;20;°C", "T2;21;°C", "T3;22;°C", "Strom;300;W", "Feuchte;50;%", "Tür;;zu", "Fenster;;offen", "Flur;;Bewegung"}) {
            String[] p = s1.split(";");
            Dev d = dev(p[0], p[0], "", "sensor", p[2].equals("offen") || p[2].equals("Bewegung"), "");
            if (p[1].isEmpty()) d.zustand = p[2]; else { d.wert = Double.parseDouble(p[1]); d.einheit = p[2]; d.zustand = p[1] + " " + p[2]; }
            see.add(d);
        }
        StringBuilder c = new StringBuilder();
        for (String[] l : card(see, 6)) c.append(l[0]).append('=').append(l[1]).append(' ');
        eq(c, "Fenster=Offen T1=20 °C T2=21 °C Strom=300 W T3=22 °C Feuchte=50 % ");
        see.clear();
        for (String s1 : new String[] {"ALPSTUGA air quality monitor Temperature;Wohnzimmer", "Thermostat Schlafzimmer Temperatur;Schlafzimmer", "Fensterfühler hinten links Temperatur;Schlafzimmer", "Außenfühler an der Garage Temperatur;", "Außenfühler auf dem Balkon Temperatur;", "Bad;Bad"}) {
            Dev d = dev(s1, s1.substring(0, s1.indexOf(';')), s1.substring(s1.indexOf(';') + 1), "sensor", false, "");
            d.wert = 1; d.einheit = "°C"; d.zustand = "1";
            see.add(d);
        }
        c = new StringBuilder();
        for (String[] l : card(see, 9)) c.append(l[0]).append(';');
        eq(c, "Wohnzimmer · Temperatur;Thermostat · Temperatur;Fensterfühler · Temperatur;Außenfühler 1 · Temperatur;Außenfühler 2 · Temperatur;Bad;");
        eq(card(all, 2).size() + card(all, 4).size(), 0);
        eq(used(Arrays.asList("a", "b", "c", "d", "e"), "c"), "[c, a, b, d, e]");
        eq(used(Arrays.asList("a", "b", "c", "d", "e"), "f"), "[f, a, b, c, d]");

        eq(value(sofa) + value(decke) + value(heiz) + value(rollo) + value(tot), "80 %Aus21 °C40 % offenNicht erreichbar");
        eq(press(sofa) + " " + press(decke) + " " + press(heiz) + " " + press(rollo) + " " + press(tot) + " " + press(temp), "aus an null zu null null");
        eq(step(sofa, 1) + " " + step(sofa, -1) + " " + step(decke, 1) + " " + step(heiz, -1) + " " + step(rollo, 1), "helligkeit 90 helligkeit 70 null soll 20,5 position 50");
        Dev off = dev("off", "Aus", "", "lampe", false, "an aus umschalten helligkeit");
        eq(step(off, 1) + " " + step(off, -1), "helligkeit 10 null");
        apply(off, step(off, 1));
        eq(value(off) + step(off, -1), "10 %helligkeit 1");

        eq(ask("Mach bitte das Licht im Wohnzimmer an"), "licht wohnzimmer|an");
        eq(ask("Dimme die Sofalampe auf fünfzig Prozent."), "sofalampe|50prozent");
        eq(ask("Stelle die Heizung im Bad auf 21,5 °C"), "heizung bad|21,5grad");
        eq(ask("Heizung auf einundzwanzig Komma fünf Grad"), "heizung|21,5grad");
        eq(ask("Kannst du das Licht heller machen?"), "licht|heller");
        for (String t : new String[] {"Star Wars", "mach das Licht nicht an", "Licht an und Heizung aus", "an", "mach das aus", "Zurück in die Zukunft", "Blick auf Manhattan", null}) eq(ask(t), null);

        eq(who(all, "Sofalampe aus"), "sofa:aus");
        eq(who(all, "Schalte das Licht im Wohnzimmer aus"), "sofa:aus decke:aus");
        eq(who(all, "Licht im Wohnzimmer heller"), "sofa:helligkeit 100 decke:null");
        eq(who(all, "Heizung auf 22"), "heiz:soll 22");
        eq(who(all, "Heizung im Bad auf 50 Grad"), "heiz:null");
        eq(who(all, "Rollo in der Küche zu"), "rollo:zu");
        eq(who(all, "Kaffeemaschine an"), "dose:an");
        eq(who(all, "Flur an"), "tot:null");
        eq(who(all, "Sofa Lampe auf 0 Prozent"), "sofa:aus");
        eq(who(all, "Matrix an"), "");
        for (int i = 0; i <= 100; i++) eq(number("" + i), (double) i);
        eq(number("siebenundachtzig") + number("hundert"), 187.0);
        System.out.println("HomeLogic OK");
    }
}
