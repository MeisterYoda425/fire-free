package de.firefree.launcher;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Jahresrückblick: pure aggregation of what Jellyfin knows (last play date + lifetime play count per item).
 * Only items whose LAST play fell into the year are counted; "ca." minutes = runtime x play count of those items.
 * No Android, no JSON: the JVM self-test runs with `java -ea`.
 */
final class YearReview {
    static final class Play {
        String type, id, name, album, albumId, artist, series;
        int lastYear, count;
        long runMin;
        List<String> genres = new ArrayList<>();
        Play(String type, String name, int lastYear, int count, long runMin) { this.type = type; this.name = name; this.lastYear = lastYear; this.count = count; this.runMin = runMin; }
    }

    /** One calm full-screen card: small kicker, big headline, up to 5 lines below. */
    static final class Card {
        final String kicker, head;
        final List<String> lines = new ArrayList<>();
        Card(String kicker, String head, String... l) { this.kicker = kicker; this.head = head; for (String s : l) if (s != null && !s.isEmpty()) lines.add(s); }
    }

    /** Cards in order: opening, up to 5 with data, closing (at most 7). Empty list = nothing played in that year. */
    static List<Card> build(List<Play> all, int year) {
        List<Play> p = new ArrayList<>();
        for (Play x : all) if (x.lastYear == year && x.count > 0) p.add(x);
        List<Card> data = new ArrayList<>();
        String when = "zuletzt in " + year + " gespielt";

        Map<String, long[]> albums = new HashMap<>(), artists = new HashMap<>();
        Map<String, String> albumArtist = new HashMap<>();
        long musicMin = 0;
        int films = 0, eps = 0;
        long filmMin = 0, epMin = 0;
        Play longest = null;
        Map<String, Integer> series = new HashMap<>(), genres = new HashMap<>();
        for (Play x : p) {
            if ("Audio".equals(x.type)) {
                musicMin += x.runMin * x.count;
                String al = x.album == null || x.album.isEmpty() ? null : x.album + "\u0001" + (x.artist == null ? "" : x.artist);
                if (al != null) { albums.computeIfAbsent(al, k -> new long[1])[0] += x.count; }
                if (x.artist != null && !x.artist.isEmpty()) artists.computeIfAbsent(x.artist, k -> new long[1])[0] += x.count;
            } else if ("Movie".equals(x.type)) {
                films++;
                filmMin += x.runMin * x.count;
                if (x.runMin > 0 && (longest == null || x.runMin > longest.runMin)) longest = x;
                for (String g : Genres.show(x.genres)) { String n = g.trim(); if (!n.isEmpty()) genres.merge(n, 1, Integer::sum); }
            } else if ("Episode".equals(x.type)) {
                eps++;
                epMin += x.runMin * x.count;
                if (x.series != null && !x.series.isEmpty()) series.merge(x.series, 1, Integer::sum);
            }
        }
        List<String> topAlb = top(albums, 5);
        if (!topAlb.isEmpty()) {
            List<String> l = new ArrayList<>();
            for (String k : topAlb) { String[] a = k.split("\u0001", -1); l.add(a.length > 1 && !a[1].isEmpty() ? a[0] + " · " + a[1] : a[0]); }
            data.add(new Card("Meistgehörte Alben", l.get(0), l.subList(1, l.size()).toArray(new String[0])));
        }
        List<String> topArt = top(artists, 5);
        if (!topArt.isEmpty()) data.add(new Card("Meistgehörte Künstler", topArt.get(0), topArt.subList(1, topArt.size()).toArray(new String[0])));
        if (films > 0) data.add(new Card("Filme", films + (films == 1 ? " Film" : " Filme"), "ca. " + hours(filmMin) + " Laufzeit", when));
        if (eps > 0) {
            String ts = null; int best = 0;
            for (Map.Entry<String, Integer> e : series.entrySet()) if (e.getValue() > best || e.getValue() == best && e.getKey().compareTo(ts) < 0) { best = e.getValue(); ts = e.getKey(); }
            data.add(new Card("Serien", eps + (eps == 1 ? " Folge" : " Folgen"), ts == null ? null : "am meisten: " + ts, "ca. " + hours(epMin) + " Laufzeit"));
        }
        if (longest != null && films > 1) data.add(new Card("Längster Film", longest.name, hours(longest.runMin)));
        String g = null; int gb = 0;
        for (Map.Entry<String, Integer> e : genres.entrySet()) if (e.getValue() > gb || e.getValue() == gb && e.getKey().compareTo(g) < 0) { gb = e.getValue(); g = e.getKey(); }
        if (g != null && films > 2) data.add(new Card("Dein Genre", g, gb + (gb == 1 ? " Film" : " Filme")));
        if (data.isEmpty()) return new ArrayList<>();
        if (data.size() > 5) data.removeIf(k -> k.kicker.equals("Längster Film")); // 7 cards at most: opening + 5 + closing
        while (data.size() > 5) data.remove(data.size() - 1);
        List<Card> out = new ArrayList<>();
        out.add(new Card("Dein Jahr", String.valueOf(year), "Jahresrückblick"));
        out.addAll(data);
        out.add(new Card("Noch etwas", "So wird gezählt",
                "Jellyfin kennt nur das letzte Abspielen und die Zahl der Wiedergaben.",
                "Gezählt sind Titel, die " + when + " wurden.",
                musicMin > 0 ? "Musik: ca. " + hours(musicMin) + " (Laufzeit mal Wiedergaben)." : "Zeiten (ca.) = Laufzeit mal Wiedergaben."));
        return out;
    }

    /** Keys by descending count, ties by name. */
    static List<String> top(Map<String, long[]> m, int n) {
        List<Map.Entry<String, long[]>> l = new ArrayList<>(m.entrySet());
        l.sort((a, b) -> a.getValue()[0] != b.getValue()[0] ? Long.compare(b.getValue()[0], a.getValue()[0]) : a.getKey().compareTo(b.getKey()));
        List<String> out = new ArrayList<>();
        for (int i = 0; i < l.size() && i < n; i++) out.add(l.get(i).getKey());
        return out;
    }

    static String hours(long min) {
        if (min < 60) return min + " Min.";
        long h = min / 60;
        return h < 10 ? String.format(Locale.GERMANY, "%.1f Std.", min / 60.0) : h + " Std.";
    }

    // ---- self-test: java -ea -cp <dir> de.firefree.launcher.YearReview
    static Play a(String name, String album, String artist, int year, int count) {
        Play p = new Play("Audio", name, year, count, 4);
        p.album = album; p.artist = artist;
        return p;
    }

    public static void main(String[] x) {
        List<Play> l = new ArrayList<>();
        for (int i = 0; i < 3; i++) l.add(a("t" + i, "Alpha", "A", 2026, 5));
        l.add(a("u", "Beta", "B", 2026, 20));
        l.add(a("old", "Old", "Z", 2025, 99));
        Play f1 = new Play("Movie", "Kurz", 2026, 1, 90), f2 = new Play("Movie", "Lang", 2026, 2, 170), f3 = new Play("Movie", "Mitte", 2026, 1, 110);
        f1.genres.add("Action"); f2.genres.add("Action"); f3.genres.add("Drama");
        l.add(f1); l.add(f2); l.add(f3);
        Play e = new Play("Episode", "Pilot", 2026, 1, 45); e.series = "Show";
        l.add(e);
        List<Card> c = build(l, 2026);
        assert c.size() >= 5 && c.size() <= 7 : c.size();
        assert c.get(0).head.equals("2026");
        assert c.get(1).head.startsWith("Beta") && c.get(1).lines.get(0).startsWith("Alpha") : c.get(1).head + c.get(1).lines;
        assert c.get(2).head.equals("B") : "artist with most plays (20 vs 15)";
        boolean longest = false, genre = false;
        for (Card k : c) { longest |= k.kicker.equals("Längster Film"); genre |= k.kicker.equals("Dein Genre") && k.head.equals("Action"); }
        assert !longest && genre : "six data cards: the longest-film card yields";
        assert c.get(3).lines.get(0).startsWith("ca. ") : "minutes are labelled ca.";
        // films: 90*1 + 170*2 + 110*1 = 540 min
        assert c.get(3).lines.get(0).equals("ca. 9,0 Std. Laufzeit") : c.get(3).lines.get(0);
        assert build(l, 2030).isEmpty() : "no data, no cards";
        assert build(new ArrayList<>(), 2026).isEmpty();
        assert hours(45).equals("45 Min.") && hours(90).equals("1,5 Std.") && hours(900).equals("15 Std.");
        System.out.println("YearReview OK");
    }
}
