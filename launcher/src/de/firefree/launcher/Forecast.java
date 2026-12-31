package de.firefree.launcher;

import java.util.ArrayList;
import java.util.List;

/**
 * What the stored forecast says right now. Pure (self-test below). Times are Open-Meteo's local ISO times, which sort as text.
 * hours: "2026-12-28T17:00|code|mm|percent" separated by blanks (mm and percent belong to the hour BEFORE that time);
 * days: "2026-12-28|code|max|min".
 */
final class Forecast {
    private Forecast() {}

    /** "Regen ab 17 Uhr" while it is still dry and gets wet within 12 hours, else "". now = "2026-12-28T14:25", code = the weather now. */
    static String rain(String hours, String now, int code) {
        if (wet(code)) return "";
        String from = null; // the hour that begins before the entry we look at
        int seen = 0;
        for (String h : hours.split(" ")) {
            String[] f = h.split("\\|");
            if (f.length != 4) continue;
            if (f[0].compareTo(now) > 0) {
                if (++seen > 12) return "";
                if (Float.parseFloat(f[2]) >= .1f && Float.parseFloat(f[3]) >= 50) {
                    int c = (int) Float.parseFloat(f[1]);
                    String what = c >= 95 ? "Gewitter" : c >= 71 && c <= 77 || c == 85 || c == 86 ? "Schnee" : "Regen";
                    return seen == 1 || from == null ? "Gleich " + what : what + " ab " + Integer.parseInt(from.substring(11, 13)) + " Uhr";
                }
            }
            from = f[0];
        }
        return "";
    }

    static boolean wet(int code) { return code >= 51; }

    /** The next three days after `today` ("2026-12-28"): {"Di", code, "8°", "6°"}. By date: the stored forecast may be from yesterday. */
    static List<String[]> days(String days, String today) {
        List<String[]> out = new ArrayList<>();
        for (String d : days.split(" ")) {
            String[] f = d.split("\\|");
            if (f.length != 4 || f[0].compareTo(today) <= 0 || out.size() == 3) continue;
            long n = Ical.day(Integer.parseInt(f[0].substring(0, 4)), Integer.parseInt(f[0].substring(5, 7)), Integer.parseInt(f[0].substring(8, 10)));
            out.add(new String[] {Ical.WD[Ical.weekday(n)], f[1], f[2], f[3]});
        }
        return out;
    }
}

final class ForecastCheck {
    public static void main(String[] a) {
        String h = "2026-12-28T14:00|3|0.0|10 2026-12-28T15:00|3|0.0|20 2026-12-28T16:00|3|0.4|30 2026-12-28T17:00|3|0.0|60 2026-12-28T18:00|61|0.7|80 2026-12-28T19:00|61|1|90";
        assert Forecast.rain(h, "2026-12-28T14:25", 3).equals("Regen ab 17 Uhr") : Forecast.rain(h, "2026-12-28T14:25", 3); // the 18:00 sum fell from 17 on
        assert Forecast.rain(h, "2026-12-28T17:05", 3).equals("Gleich Regen") && Forecast.rain(h, "2026-12-28T17:05", 61).isEmpty();
        assert Forecast.rain(h, "2026-12-29T14:25", 3).isEmpty() && Forecast.rain("", "2026-12-28T14:25", 3).isEmpty();
        assert Forecast.rain("2026-12-28T23:00|3|0|0 2026-12-29T00:00|3|0|0 2026-12-29T01:00|73|1|70", "2026-12-28T22:10", 3).equals("Schnee ab 0 Uhr");
        assert Forecast.rain(h.replace("|61|", "|95|"), "2026-12-28T14:25", 3).equals("Gewitter ab 17 Uhr");
        StringBuilder far = new StringBuilder();
        for (int i = 1; i <= 13; i++) far.append("2026-12-28T").append(i < 10 ? "0" : "").append(i).append(i == 13 ? ":00|61|2|90 " : ":00|3|0|0 ");
        assert Forecast.rain(far.toString(), "2026-12-28T00:30", 3).isEmpty() : "more than 12 hours away";
        assert !Forecast.rain(far.toString(), "2026-12-28T01:00", 3).isEmpty();
        String d = "2026-12-28|80|9°|4° 2026-12-29|61|8°|6° 2026-12-30|3|9°|7° 2026-12-31|71|1°|-3°";
        List<String[]> l = Forecast.days(d, "2026-12-28");
        assert l.size() == 3 && l.get(0)[0].equals("Di") && l.get(2)[0].equals("Do") && l.get(2)[3].equals("-3°");
        assert Forecast.days(d, "2026-12-29").size() == 2 && Forecast.days("", "2026-12-29").isEmpty();
        System.out.println("Forecast: OK");
    }
}
