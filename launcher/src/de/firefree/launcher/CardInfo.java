package de.firefree.launcher;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONObject;

/** What the unfolded card tells: only facts the server gave, a missing one drops out. First line = title ("" = none). */
final class CardInfo {
    String title = "";
    final List<String> lines = new ArrayList<>();
    float progress = -1; // 0..1 = bar, below 0 = none

    /** short facts in one line */
    private void facts(String... f) {
        StringBuilder b = new StringBuilder();
        for (String s : f) if (s != null && !s.isEmpty()) b.append(b.length() > 0 ? " · " : "").append(s);
        if (b.length() > 0) lines.add(b.toString());
    }

    /**
     * o = the full item; kids = an album's tracks or null.
     */
    static CardInfo of(JSONObject o, JSONArray kids) {
        CardInfo c = new CardInfo();
        String type = o.optString("Type"), name = o.optString("Name");
        JSONObject ud = o.optJSONObject("UserData");
        if (ud == null) ud = new JSONObject();
        long run = o.optLong("RunTimeTicks");
        int year = o.optInt("ProductionYear");
        String y = year > 0 ? String.valueOf(year) : "", genres = first(o.optJSONArray("Genres"), 2);
        String artist = o.optString("AlbumArtist", "");
        if (artist.isEmpty() || "Audio".equals(type) || "MusicVideo".equals(type)) { String a = first(o.optJSONArray("Artists"), 2); if (!a.isEmpty()) artist = a; }
        c.title = name;
        switch (type) {
            case "Movie": case "Series": case "Episode": {
                boolean ep = "Episode".equals(type);
                if (ep) { c.title = o.optString("SeriesName", name); c.lines.add(name); }
                long pos = ud.optLong("PlaybackPositionTicks");
                boolean begun = pos > 0 && run > pos;
                String r = stars(o.optDouble("CommunityRating", 0)), len = "Series".equals(type) ? "" : dur(run), fsk = fsk(o.optString("OfficialRating", ""));
                c.facts(r, y, len, fsk);
                List<String> g = new ArrayList<>();
                JSONArray raw = o.optJSONArray("Genres");
                for (int i = 0; raw != null && i < raw.length(); i++) g.add(raw.optString(i));
                g = Genres.show(g);
                c.facts(String.join(", ", g.subList(0, Math.min(2, g.size()))));
                int open = ud.optInt("UnplayedItemCount"), all = o.optInt("RecursiveItemCount");
                if ("Series".equals(type)) c.facts(open > 0 ? open == 1 ? "1 Folge offen" : open + (all > open ? " von " + all : "") + " Folgen offen" : all > 0 ? all + " Folgen, alle gesehen" : "", ended(o.optString("Status", "")));
                String dir = people(o.optJSONArray("People"), "Director", 1), cast = people(o.optJSONArray("People"), "Actor", 3);
                if (!dir.isEmpty()) c.lines.add("Regie: " + dir);
                if (!cast.isEmpty()) c.lines.add("Mit " + cast);
                if (begun) { c.lines.add("noch " + dur(run - pos)); c.progress = pos / (float) run; }
                break;
            }
            case "MusicAlbum": {
                int n = kids == null ? 0 : kids.length();
                long sum = 0;
                for (int i = 0; i < n; i++) sum += kids.optJSONObject(i).optLong("RunTimeTicks");
                c.facts(artist, y);
                c.facts(n == 1 ? "1 Titel" : n > 1 ? n + " Titel" : "", dur(sum > 0 ? sum : run));
                if (!genres.isEmpty()) c.lines.add(genres);
                for (int i = 0; i < Math.min(n, 3); i++) c.lines.add((i + 1) + "  " + kids.optJSONObject(i).optString("Name"));
                break;
            }
            case "Audio": {
                c.facts(artist);
                c.facts(o.optString("Album", ""), y);
                int plays = ud.optInt("PlayCount");
                c.facts(clock(run), plays > 0 ? plays + "× gehört" : "");
                if (!genres.isEmpty()) c.lines.add(genres);
                break;
            }
            case "Playlist": {
                int n = o.optInt("ChildCount");
                c.facts(n == 1 ? "1 Titel" : n > 1 ? n + " Titel" : "", dur(o.optLong("CumulativeRunTimeTicks", run)));
                break;
            }
            case "MusicVideo":
                c.facts(artist);
                c.facts(y, clock(run));
                if (!genres.isEmpty()) c.lines.add(genres);
                break;
            default:
                c.facts(y, dur(run));
                if (!genres.isEmpty()) c.lines.add(genres);
        }
        return c;
    }

    /** A wide card already shows title, time left and progress itself: they are not said twice. */
    void underCaption() {
        title = "";
        if (progress >= 0) lines.remove(lines.size() - 1); // the time left is always the last line
        progress = -1;
    }

    boolean worth() { return lines.size() > 0; }

    static String first(JSONArray a, int n) {
        StringBuilder b = new StringBuilder();
        for (int i = 0; a != null && i < a.length() && i < n; i++) b.append(i > 0 ? ", " : "").append(a.optString(i));
        return b.toString();
    }

    static String people(JSONArray a, String type, int n) {
        StringBuilder b = new StringBuilder();
        for (int i = 0, k = 0; a != null && i < a.length() && k < n; i++) {
            JSONObject p = a.optJSONObject(i);
            if (p == null || !type.equals(p.optString("Type"))) continue;
            b.append(k++ > 0 ? ", " : "").append(p.optString("Name"));
        }
        return b.toString();
    }

    static String stars(double v) { return v > 0 ? "★ " + String.format(Locale.GERMANY, "%.1f", v) : ""; }

    static String ended(String status) { return "Ended".equals(status) ? "abgeschlossen" : "Continuing".equals(status) ? "läuft noch" : ""; }

    /** "DE-16", "DE/16", "FSK-16", "FSK 16" -> "FSK 16"; any other system is neither converted nor shown. */
    static String fsk(String r) {
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("(?i)(?:de|fsk)[-/ ](0|6|12|16|18)").matcher(r.trim());
        return m.matches() ? "FSK " + m.group(1) : "";
    }

    static String dur(long ticks) {
        long min = ticks / 600_000_000L; // like the hero
        return min <= 0 ? "" : min < 60 ? min + " Min." : min / 60 + " Std." + (min % 60 > 0 ? " " + min % 60 + " Min." : "");
    }

    /** m:ss for songs */
    static String clock(long ticks) {
        long s = ticks / 10_000_000;
        return s <= 0 ? "" : s / 60 + ":" + String.format(Locale.GERMANY, "%02d", s % 60);
    }

    public static void main(String[] a) {
        assert fsk("DE-16").equals("FSK 16") && fsk("FSK-12").equals("FSK 12") && fsk("DE/12").equals("FSK 12") && fsk("fsk 0").equals("FSK 0") && fsk("PG-13").isEmpty() && fsk("12+").isEmpty() && fsk("DE-13").isEmpty() && fsk("").isEmpty();
        assert dur(0).isEmpty() && dur(600_000_000L).equals("1 Min.") && dur(120 * 600_000_000L).equals("2 Std.") && dur(111 * 600_000_000L).equals("1 Std. 51 Min.");
        assert clock(2_450_000_000L).equals("4:05") && clock(0).isEmpty() && stars(7.94).equals("★ 7,9") && stars(0).isEmpty();
        CardInfo c = new CardInfo();
        c.title = "Film";
        c.lines.add("2020");
        c.lines.add("noch 5 Min.");
        c.progress = .5f;
        c.underCaption();
        assert c.title.isEmpty() && c.progress < 0 && c.lines.size() == 1 && c.lines.get(0).equals("2020");
        c.underCaption(); // nothing begun: no line is lost
        assert c.lines.size() == 1;
        System.out.println("CardInfo OK");
    }
}
