package de.firefree.launcher;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.PushbackInputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.GregorianCalendar;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TimeZone;

/**
 * Reads the coming events out of an iCalendar file (RFC 5545), line by line, so a big file never lies in memory. Pure (self-test below).
 * java.time would need Android 8, the launcher runs from 7.1: days are counted from 1970 here (day), wall-clock time is a day plus seconds.
 * shortcut: no RDATE, BYWEEKNO, BYYEARDAY or rules below one day; add them when a real calendar needs them.
 */
final class Ical {
    private Ical() {}

    static final long MAX_BYTES = 10L << 20, HORIZON = 31;
    static final int MAX_LINE = 16 << 10, MAX_PERIODS = 40_000; // a daily rule since 1917
    static final String[] WD = {"Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"};
    private static final List<String> BY = Arrays.asList("MO", "TU", "WE", "TH", "FR", "SA", "SU");

    static final class Event {
        long start, end; // real time; a whole day begins and ends at midnight of the device
        boolean allDay;
        String title;
        private String uid;
        private long day; // the date in the event's own zone
        private boolean series;
    }

    // ---------------------------------------------------------------- days

    /** Days since 1970-01-01 of a date (proleptic Gregorian). */
    static long day(int y, int m, int d) {
        y -= m <= 2 ? 1 : 0;
        long era = Math.floorDiv(y, 400);
        long yoe = y - era * 400, doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
        return era * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719468;
    }

    /** {year, month, day} of such a count. */
    static int[] date(long z) {
        z += 719468;
        long era = Math.floorDiv(z, 146097L), doe = z - era * 146097, yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
        long doy = doe - (365 * yoe + yoe / 4 - yoe / 100), mp = (5 * doy + 2) / 153;
        int m = (int) (mp < 10 ? mp + 3 : mp - 9);
        return new int[] {(int) (yoe + era * 400 + (m <= 2 ? 1 : 0)), m, (int) (doy - (153 * mp + 2) / 5 + 1)};
    }

    /** 0 = Monday. */
    static int weekday(long day) { return (int) Math.floorMod(day + 3, 7L); }

    private static int monthLen(int y, int m) { return (int) (day(m == 12 ? y + 1 : y, m == 12 ? 1 : m + 1, 1) - day(y, m, 1)); }

    private static long real(long day, int sec, TimeZone z) {
        int[] d = date(day);
        GregorianCalendar c = new GregorianCalendar(z);
        c.clear();
        c.set(d[0], d[1] - 1, d[2], sec / 3600, sec / 60 % 60, sec % 60);
        return c.getTimeInMillis();
    }

    static long today(long now, TimeZone z) { return Math.floorDiv(now + z.getOffset(now), 86400_000L); }

    // ---------------------------------------------------------------- lines and values

    /** The next logical line, null at the end. Folds are taken out of the bytes: they may cut an umlaut in two. */
    private static String line(PushbackInputStream in, long[] read) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        boolean any = false;
        for (int c; (c = in.read()) >= 0; ) {
            any = true;
            if (++read[0] > MAX_BYTES) throw new IOException("too big");
            if (c == '\r') continue;
            if (c != '\n') { if (b.size() < MAX_LINE) b.write(c); continue; } // the rest of a huge line (an attachment) is of no use
            int n = in.read();
            if (n == ' ' || n == '\t') continue;
            if (n >= 0) in.unread(n);
            break;
        }
        return any ? new String(b.toByteArray(), StandardCharsets.UTF_8) : null;
    }

    private static final class Prop { String name, value; final Map<String, String> par = new HashMap<>(); }

    /** NAME;PAR=x;PAR="y:z":value */
    private static Prop prop(String s) {
        int colon = -1;
        List<Integer> cut = new ArrayList<>();
        boolean q = false;
        for (int i = 0; i < s.length() && colon < 0; i++) {
            char c = s.charAt(i);
            if (c == '"') q = !q; else if (!q && c == ':') colon = i; else if (!q && c == ';') cut.add(i);
        }
        if (colon < 0) return null;
        cut.add(colon);
        Prop p = new Prop();
        p.name = s.substring(0, cut.get(0)).toUpperCase(java.util.Locale.ROOT);
        p.value = s.substring(colon + 1);
        for (int i = 0; i + 1 < cut.size(); i++) {
            String x = s.substring(cut.get(i) + 1, cut.get(i + 1));
            int e = x.indexOf('=');
            if (e > 0) p.par.put(x.substring(0, e).toUpperCase(java.util.Locale.ROOT), x.substring(e + 1).replace("\"", ""));
        }
        return p;
    }

    /** The zone of a name; Java answers GMT for one it does not know (Outlook's "W. Europe Standard Time"): then it is the device's own. */
    private static TimeZone zone(String id, TimeZone dev) {
        for (String s = id; s != null; s = s.indexOf('/') >= 0 ? s.substring(s.indexOf('/') + 1) : null) { // "/some.org/Europe/Berlin"
            if (s.equals("UTC") || s.equals("GMT") || s.equals("Etc/UTC")) return TimeZone.getTimeZone("UTC");
            TimeZone z = TimeZone.getTimeZone(s);
            if (!z.getID().equals("GMT")) return z;
        }
        return dev;
    }

    private static final class When { long day, ms; int sec; boolean date; TimeZone z; }

    private static When when(String v, String tzid, TimeZone dev) {
        v = v.trim();
        When w = new When();
        w.day = day(Integer.parseInt(v.substring(0, 4)), Integer.parseInt(v.substring(4, 6)), Integer.parseInt(v.substring(6, 8)));
        w.date = v.length() < 15;
        w.z = w.date ? dev : v.endsWith("Z") ? TimeZone.getTimeZone("UTC") : zone(tzid, dev);
        if (!w.date) w.sec = Integer.parseInt(v.substring(9, 11)) * 3600 + Integer.parseInt(v.substring(11, 13)) * 60 + Integer.parseInt(v.substring(13, 15));
        w.ms = real(w.day, w.sec, w.z);
        return w;
    }

    /** P1DT2H30M, P2W in seconds. */
    private static long duration(String v) {
        long sum = 0, n = 0;
        for (char c : v.toCharArray()) {
            if (c >= '0' && c <= '9') { n = Math.min(n * 10 + c - '0', 100_000_000); continue; }
            sum += n * (c == 'W' ? 604800 : c == 'D' ? 86400 : c == 'H' ? 3600 : c == 'M' ? 60 : c == 'S' ? 1 : 0);
            n = 0;
        }
        return v.startsWith("-") ? 0 : sum;
    }

    private static String unescape(String s) {
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\' && i + 1 < s.length()) { c = s.charAt(++i); if (c == 'n' || c == 'N') c = ' '; }
            b.append(c);
        }
        return b.toString().trim();
    }

    // ---------------------------------------------------------------- reading

    /** Everything that is not over yet and begins within the next HORIZON days, by time. */
    static List<Event> read(InputStream raw, long now, TimeZone dev) throws IOException {
        PushbackInputStream in = new PushbackInputStream(new BufferedInputStream(raw));
        long[] read = {0};
        List<Event> out = new ArrayList<>();
        Set<String> moved = new HashSet<>(); // single dates of a series that have an entry of their own
        List<Prop> ev = null;
        int inner = 0; // inside an alarm: its DURATION and the like are not the event's
        boolean calendar = false;
        for (String s; (s = line(in, read)) != null; ) {
            if (s.isEmpty()) continue;
            String up = s.length() < 40 ? s.trim().toUpperCase(java.util.Locale.ROOT) : "";
            if (up.equals("BEGIN:VCALENDAR") || up.endsWith("BEGIN:VCALENDAR")) calendar = true; // may follow a byte order mark
            else if (up.equals("BEGIN:VEVENT")) { ev = new ArrayList<>(); inner = 0; }
            else if (ev == null) continue;
            else if (up.startsWith("BEGIN:")) inner++;
            else if (up.startsWith("END:") && inner > 0) inner--;
            else if (up.equals("END:VEVENT")) {
                try { event(ev, now, dev, out, moved); } catch (RuntimeException broken) {} // one unreadable event must not cost the others
                ev = null;
            } else if (inner == 0) { Prop p = prop(s); if (p != null && ev.size() < 500) ev.add(p); }
        }
        if (!calendar) throw new IOException("no calendar");
        out.removeIf(e -> e.series && (moved.contains(e.uid + "|" + e.start) || moved.contains(e.uid + "|d" + e.day)));
        Collections.sort(out, (a, b) -> a.start != b.start ? Long.compare(a.start, b.start) : Boolean.compare(b.allDay, a.allDay));
        return out;
    }

    private static void event(List<Prop> props, long now, TimeZone dev, List<Event> out, Set<String> moved) {
        Map<String, Prop> m = new HashMap<>();
        Set<Long> exMs = new HashSet<>(), exDay = new HashSet<>();
        for (Prop p : props) {
            if (p.name.equals("EXDATE")) for (String v : p.value.split(",")) {
                When w = when(v, p.par.get("TZID"), dev);
                if (w.date) exDay.add(w.day); else exMs.add(w.ms);
            } else if (!m.containsKey(p.name)) m.put(p.name, p);
        }
        String uid = m.containsKey("UID") ? m.get("UID").value : "";
        Prop rid = m.get("RECURRENCE-ID"), st = m.get("DTSTART"), en = m.get("DTEND"), du = m.get("DURATION"), rule = m.get("RRULE"), sum = m.get("SUMMARY");
        if (rid != null) { When w = when(rid.value, rid.par.get("TZID"), dev); moved.add(uid + "|" + (w.date ? "d" + w.day : w.ms)); }
        if (st == null || m.containsKey("STATUS") && m.get("STATUS").value.trim().equalsIgnoreCase("CANCELLED")) return;
        When s = when(st.value, st.par.get("TZID"), dev);
        long len = 0; // days, or milliseconds
        if (en != null) { When e = when(en.value, en.par.get("TZID"), dev); len = s.date ? e.day - s.day : e.ms - s.ms; }
        else if (du != null) len = s.date ? duration(du.value) / 86400 : duration(du.value) * 1000;
        len = Math.max(s.date ? 1 : 0, len); // the end of a whole-day event is the first day after it
        String title = sum == null || sum.value.trim().isEmpty() ? "Termin" : unescape(sum.value);
        List<Long> days = new ArrayList<>();
        if (rule == null || rid != null) days.add(s.day);
        else repeat(rule.value, s, now - (s.date ? len * 86400_000L : len) - 2 * 86400_000L, today(now, dev) + HORIZON, dev, days);
        for (long d : days) {
            Event e = new Event();
            e.start = real(d, s.sec, s.z);
            e.end = s.date ? real(d + len, 0, dev) : e.start + len;
            if (e.end < now || e.end == now && len > 0 || today(e.start, dev) > today(now, dev) + HORIZON || exDay.contains(d) || exMs.contains(e.start)) continue;
            e.allDay = s.date;
            e.title = title;
            e.uid = uid;
            e.day = d;
            e.series = rule != null && rid == null;
            out.add(e);
        }
    }

    // ---------------------------------------------------------------- repetition

    /** Adds the days (in the event's own zone) on which the rule falls, from `from` (real time) to `last`. The count runs from the very first one. */
    private static void repeat(String rule, When s, long from, long last, TimeZone dev, List<Long> out) {
        Map<String, String> r = new HashMap<>();
        for (String x : rule.toUpperCase(java.util.Locale.ROOT).split(";")) { int e = x.indexOf('='); if (e > 0) r.put(x.substring(0, e).trim(), x.substring(e + 1).trim()); }
        String freq = r.getOrDefault("FREQ", "");
        int f = Arrays.asList("DAILY", "WEEKLY", "MONTHLY", "YEARLY").indexOf(freq);
        if (f < 0) { out.add(s.day); return; }
        int every = Math.max(1, num(r.get("INTERVAL"), 1)), count = num(r.get("COUNT"), Integer.MAX_VALUE);
        When until = r.containsKey("UNTIL") ? when(r.get("UNTIL"), null, s.z) : null;
        int wkst = Math.max(0, BY.indexOf(r.getOrDefault("WKST", "MO")));
        int[] months = nums(r.get("BYMONTH")), mdays = nums(r.get("BYMONTHDAY")), pos = nums(r.get("BYSETPOS"));
        String[] by = r.containsKey("BYDAY") ? r.get("BYDAY").split(",") : new String[0];
        int[] first = date(s.day);
        int n = 0;
        for (int k = 0; k < MAX_PERIODS; k++) {
            long step = (long) k * every, begin;
            List<Long> c = new ArrayList<>();
            if (f == 0) {
                begin = s.day + step;
                if (begin <= last && ofDays(begin, by) && ofMonth(begin, months) && ofMonthDays(begin, mdays)) c.add(begin);
            } else if (f == 1) {
                begin = s.day - Math.floorMod(weekday(s.day) - wkst, 7) + 7 * step;
                for (int i = 0; i < 7 && begin <= last; i++) {
                    long d = begin + i;
                    if ((by.length == 0 ? weekday(d) == weekday(s.day) : ofDays(d, by)) && ofMonth(d, months)) c.add(d);
                }
            } else {
                long mon = f == 2 ? first[0] * 12L + first[1] - 1 + step : (first[0] + step) * 12L;
                if (mon > 9999 * 12) return;
                int y = (int) (mon / 12), m0 = (int) (mon % 12) + 1;
                begin = day(y, m0, 1);
                if (begin <= last) {
                    if (f == 2) { if (ofMonth(begin, months)) month(y, m0, first[2], by, mdays, c); }
                    else for (int m : months.length > 0 ? months : new int[] {first[1]}) if (m >= 1 && m <= 12) month(y, m, first[2], by, mdays, c);
                }
            }
            if (begin > last) return; // also ends a rule that never falls on any day
            Collections.sort(c);
            if (pos.length > 0) {
                List<Long> pick = new ArrayList<>();
                for (int p : pos) { int i = p > 0 ? p - 1 : c.size() + p; if (i >= 0 && i < c.size() && !pick.contains(c.get(i))) pick.add(c.get(i)); }
                Collections.sort(pick);
                c = pick;
            }
            for (long d : c) {
                if (d < s.day) continue;
                if (++n > count || d > last) return;
                if (until != null && (until.date ? d > until.day : real(d, s.sec, s.z) > until.ms)) return;
                if (d * 86400_000L >= from) out.add(d); // roughly; event() looks closely
            }
        }
    }

    /** The days of one month: BYMONTHDAY, BYDAY (2TU, -1FR, or every one), both together, or the day of the first event if the month has it. */
    private static void month(int y, int m, int own, String[] by, int[] mdays, List<Long> out) {
        int len = monthLen(y, m);
        long one = day(y, m, 1);
        for (int d = 1; d <= len; d++) {
            long x = one + d - 1;
            boolean ok = by.length == 0 && mdays.length == 0 ? d == own : ofMonthDays(x, mdays);
            if (ok && by.length > 0) {
                ok = false;
                for (String b : by) {
                    b = b.trim();
                    if (b.length() < 2 || BY.indexOf(b.substring(b.length() - 2)) != weekday(x)) continue;
                    int nth = num(b.substring(0, b.length() - 2), 0);
                    ok |= nth == 0 || nth == (d - 1) / 7 + 1 || nth == -((len - d) / 7 + 1);
                }
            }
            if (ok) out.add(x);
        }
    }

    private static boolean ofDays(long d, String[] by) {
        for (String b : by) if (b.trim().endsWith(BY.get(weekday(d)))) return true;
        return by.length == 0;
    }

    private static boolean ofMonth(long d, int[] months) {
        for (int m : months) if (m == date(d)[1]) return true;
        return months.length == 0;
    }

    private static boolean ofMonthDays(long d, int[] mdays) {
        if (mdays.length == 0) return true;
        int[] x = date(d);
        for (int m : mdays) if (m == x[2] || m < 0 && monthLen(x[0], x[1]) + m + 1 == x[2]) return true;
        return false;
    }

    private static int num(String s, int def) {
        try { return s == null || s.isEmpty() ? def : Integer.parseInt(s.startsWith("+") ? s.substring(1) : s); } catch (NumberFormatException e) { return def; }
    }

    private static int[] nums(String s) {
        if (s == null) return new int[0];
        String[] p = s.split(",");
        int[] out = new int[p.length];
        for (int i = 0; i < p.length; i++) out[i] = num(p[i].trim(), 0);
        return out;
    }

    // ---------------------------------------------------------------- showing

    /** "15:00 Zahnarzt", "Heute: Biotonne", "Morgen: Papiertonne", "Do 9:30: Friseur", "Bis Fr: Urlaub", "12.1.: Restmüll"; what is over is left out. */
    static List<String> lines(List<Event> events, long now, TimeZone z, int max) {
        List<String> out = new ArrayList<>();
        long today = today(now, z);
        for (Event e : events) {
            if (out.size() == max) break;
            if (e.end < now || e.end == now && e.end > e.start) continue;
            long d = today(e.start, z), lastDay = today(Math.max(e.start, e.end - 1), z);
            int sec = (int) (Math.floorMod(e.start + z.getOffset(e.start), 86400_000L) / 1000);
            String at = e.allDay ? "" : sec / 3600 + ":" + (sec / 60 % 60 < 10 ? "0" : "") + sec / 60 % 60;
            if (d < today) out.add((lastDay > today ? "Bis " + name(lastDay, today) : "Heute") + ": " + e.title);
            else if (d == today && !e.allDay) out.add(at + " " + e.title);
            else out.add((d == today ? "Heute" : name(d, today)) + (e.allDay ? "" : " " + at) + ": " + e.title);
        }
        return out;
    }

    private static String name(long d, long today) {
        int[] x = date(d);
        return d == today + 1 ? "Morgen" : d < today + 7 ? WD[weekday(d)] : x[2] + "." + x[1] + ".";
    }

    /** What the user typed as an address that may be asked: https only (webcal:// is the same thing), or null. */
    static String url(String typed) {
        String s = typed.trim();
        if (s.regionMatches(true, 0, "webcal://", 0, 9)) s = "https://" + s.substring(9);
        else if (s.regionMatches(true, 0, "webcals://", 0, 10)) s = "https://" + s.substring(10);
        try {
            java.net.URL u = new java.net.URL(s);
            return u.getProtocol().equalsIgnoreCase("https") && !u.getHost().isEmpty() && s.indexOf(' ') < 0 ? s : null;
        } catch (java.net.MalformedURLException e) { return null; }
    }
}

final class IcalCheck {
    static final TimeZone B = TimeZone.getTimeZone("Europe/Berlin");

    static long at(int y, int m, int d, int h, int min) {
        GregorianCalendar c = new GregorianCalendar(B);
        c.clear();
        c.set(y, m - 1, d, h, min);
        return c.getTimeInMillis();
    }

    static List<Ical.Event> read(long now, String... events) {
        StringBuilder s = new StringBuilder("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\nBEGIN:STANDARD\r\nDTSTART:19701025T030000\r\nRRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n");
        for (String e : events) s.append("BEGIN:VEVENT\r\n").append(e.replace("\n", "\r\n")).append("\r\nEND:VEVENT\r\n");
        return raw(now, s.append("END:VCALENDAR\r\n").toString().getBytes(StandardCharsets.UTF_8));
    }

    static List<Ical.Event> raw(long now, byte[] b) {
        try { return Ical.read(new java.io.ByteArrayInputStream(b), now, B); } catch (IOException e) { throw new AssertionError(e); }
    }

    /** The dates on which the events begin: "28.12. 4.1." */
    static String days(long now, String... events) {
        StringBuilder s = new StringBuilder();
        for (Ical.Event e : read(now, events)) { int[] d = Ical.date(Ical.today(e.start, B)); s.append(s.length() > 0 ? " " : "").append(d[2]).append('.').append(d[1]).append('.'); }
        return s.toString();
    }

    static void eq(Object a, Object b) { if (!a.equals(b)) throw new AssertionError(a + " statt " + b); }

    public static void main(String[] a) throws IOException {
        for (long d = -200_000; d < 200_000; d += 13) { int[] x = Ical.date(d); eq(Ical.day(x[0], x[1], x[2]), d); }
        eq(Ical.weekday(Ical.day(2026, 12, 28)), 0);
        eq(Ical.weekday(0), 3);
        long now = at(2026, 12, 28, 14, 0); // a Monday
        // showing
        List<Ical.Event> l = read(now, "DTSTART;VALUE=DATE:20261229\nDTEND;VALUE=DATE:20261230\nSUMMARY:Papiertonne", "DTSTART;TZID=Europe/Berlin:20261228T150000\nDTEND;TZID=Europe/Berlin:20261228T160000\nSUMMARY:Zahnarzt",
                "DTSTART;VALUE=DATE:20261228\nSUMMARY:Biotonne", "DTSTART;VALUE=DATE:20261226\nDTEND;VALUE=DATE:20270102\nSUMMARY:Urlaub", "DTSTART:20261231T083000Z\nDURATION:PT30M\nSUMMARY:Friseur\\, kurz",
                "DTSTART;VALUE=DATE:20270112\nSUMMARY:Restmüll", "DTSTART:20261228T100000Z\nDTEND:20261228T110000Z\nSUMMARY:Vorbei", "DTSTART;VALUE=DATE:20270301\nSUMMARY:Zu weit weg");
        eq(Ical.lines(l, now, B, 9), Arrays.asList("Bis Fr: Urlaub", "Heute: Biotonne", "15:00 Zahnarzt", "Morgen: Papiertonne", "Do 9:30: Friseur, kurz", "12.1.: Restmüll"));
        eq(Ical.lines(l, at(2026, 12, 28, 16, 0), B, 3), Arrays.asList("Bis Fr: Urlaub", "Heute: Biotonne", "Morgen: Papiertonne"));
        eq(Ical.lines(l, at(2027, 1, 1, 9, 0), B, 1), Arrays.asList("Heute: Urlaub"));
        // folded in the middle of a word and of an umlaut, a quoted parameter with a colon, an alarm with times of its own
        byte[] u = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;X=\"a:b;c\";TZID=\"Europe/Berlin\":20261228T180000\r\nBEGIN:VALARM\r\nDURATION:P9D\r\nSUMMARY:Alarm\r\nTRIGGER:-PT5M\r\nEND:VALARM\r\nSUMMARY:Mü\r\n llabfuhr\r\nEND:VEVENT\r\nEND:VCALENDAR".getBytes(StandardCharsets.UTF_8);
        ByteArrayOutputStream cut = new ByteArrayOutputStream();
        for (byte x : u) { cut.write(x); if (x == (byte) 0xC3) cut.write("\r\n ".getBytes()); }
        l = raw(now, cut.toByteArray());
        eq(Ical.lines(l, now, B, 3), Arrays.asList("18:00 Müllabfuhr"));
        eq(l.get(0).end, l.get(0).start);
        // zones: another one, Outlook's name, a long path, floating
        for (String z : new String[] {";TZID=America/New_York:20261228T120000", ";TZID=W. Europe Standard Time:20261228T180000", ";TZID=/x.org/v1/Europe/Berlin:20261228T180000", ":20261228T180000", ":20261228T170000Z"})
            eq(read(now, "DTSTART" + z).get(0).start, at(2026, 12, 28, 18, 0));
        // repetition
        String day = "DTSTART;VALUE=DATE:", r = "\nRRULE:FREQ=";
        eq(days(now, day + "20261222" + r + "DAILY;INTERVAL=3;COUNT=5"), "28.12. 31.12. 3.1.");
        eq(days(now, day + "20261222" + r + "DAILY;INTERVAL=3;COUNT=5\nEXDATE;VALUE=DATE:20261225,20261231"), "28.12. 3.1."); // an exception still counts
        eq(days(now, day + "20200106" + r + "WEEKLY;INTERVAL=2;UNTIL=20270115"), "28.12. 11.1."); // started years ago
        eq(days(now, day + "20261215" + r + "WEEKLY;INTERVAL=2;BYDAY=TU,FR;UNTIL=20270115"), "29.12. 1.1. 12.1. 15.1.");
        eq(days(now, day + "20261227" + r + "WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST=MO"), "5.1. 10.1. 19.1."); // the RFC's week start example, moved
        eq(days(now, day + "20261227" + r + "WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST=SU"), "29.12. 10.1. 12.1.");
        eq(days(now, day + "20261031" + r + "MONTHLY"), "31.12."); // November has no 31st; 31 January is beyond the 31 days
        eq(days(now, day + "20260113" + r + "MONTHLY;BYDAY=2TU"), "12.1.");
        eq(days(now, day + "20260130" + r + "MONTHLY;BYDAY=-1TH"), "31.12. 28.1.");
        eq(days(now, day + "20260131" + r + "MONTHLY;BYMONTHDAY=-1,15"), "31.12. 15.1.");
        eq(days(now, day + "20260101" + r + "MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1"), "31.12.");
        eq(days(now, day + "19800105" + r + "YEARLY"), "5.1.");
        eq(days(at(2027, 2, 20, 9, 0), day + "20240229" + r + "YEARLY"), ""); // no 29 February in 2027
        eq(days(at(2028, 2, 20, 9, 0), day + "20240229" + r + "YEARLY"), "29.2.");
        eq(days(now, day + "20200101" + r + "YEARLY;BYMONTH=1;BYDAY=1MO"), "4.1.");
        eq(days(now, day + "20261201" + r + "YEARLY;BYMONTH=2;BYMONTHDAY=30") + days(now, day + "20261201" + r + "DAILY;INTERVAL=0;COUNT=2"), ""); // never; nonsense interval
        // 9:00 stays 9:00 when the clocks change (28 March 2027), and UNTIL in UTC includes the last one
        l = read(at(2027, 3, 26, 12, 0), "DTSTART;TZID=Europe/Berlin:20270320T090000\nDTEND;TZID=Europe/Berlin:20270320T100000" + r + "DAILY;UNTIL=20270329T070000Z\nEXDATE;TZID=Europe/Berlin:20270327T090000");
        eq(l.size(), 2);
        eq(l.get(0).start, at(2027, 3, 28, 9, 0));
        eq(l.get(1).start, at(2027, 3, 29, 9, 0));
        // one date of a series moved, one cancelled
        l = read(now, "UID:x\nDTSTART;TZID=Europe/Berlin:20261229T100000" + r + "DAILY;COUNT=3\nSUMMARY:Kurs", "UID:x\nRECURRENCE-ID;TZID=Europe/Berlin:20261230T100000\nDTSTART;TZID=Europe/Berlin:20261230T170000\nSUMMARY:Kurs", "UID:x\nRECURRENCE-ID:20261231T090000Z\nSTATUS:CANCELLED\nDTSTART:20261231T090000Z");
        eq(Ical.lines(l, now, B, 9), Arrays.asList("Morgen 10:00: Kurs", "Mi 17:00: Kurs"));
        // broken things
        eq(days(now, "DTSTART:morgen", day + "20261229"), "29.12.");
        try { Ical.read(new java.io.ByteArrayInputStream("<html>".getBytes()), now, B); throw new AssertionError("html"); } catch (IOException ok) {}
        try {
            Ical.read(new InputStream() { @Override public int read() { return 'x'; } }, now, B);
            throw new AssertionError("endless");
        } catch (IOException ok) { eq(ok.getMessage(), "too big"); }
        eq(Ical.url(" webcal://example.org/a.ics?k=1 "), "https://example.org/a.ics?k=1");
        for (String bad : new String[] {"", "http://example.org/a.ics", "example.org", "file:///etc/hosts", "https://"}) if (Ical.url(bad) != null) throw new AssertionError(bad);
        System.out.println("Ical: OK");
    }
}
