package de.firefree.launcher;

import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.List;
import java.util.Random;

/**
 * "Filmabend": maps a mood to Jellyfin genres (German and English names, any spelling), checks the length and picks three films,
 * unwatched ones the caller passes in, recently suggested ones last. No Android imports (java -ea Mood).
 */
final class Mood {
    static final String[] MOODS = {"Spannend", "Lustig", "Ruhig", "Sci-Fi", "Grusel", "Egal"};
    static final String[] TIMES = {"90 Min", "2 Std", "Egal"};
    static final int ANY_MOOD = 5, ANY_TIME = 2;
    private static final long[] MAX_MIN = {100, 130, Long.MAX_VALUE};
    private static final String[][] WORDS = {
        {"thriller", "spannung", "suspense", "krimi", "crime", "mystery", "action"},
        {"komodie", "komoedie", "comedy", "lustig", "humor"},
        {"drama", "romanze", "romance", "liebe", "love", "familie", "family", "dokumentar", "documentary", "musik", "music", "biograf", "biograph", "history", "geschichte"},
        {"scifi", "science", "zukunft"},
        {"horror", "grusel"},
    };
    private static final String[] NOT_CALM = {"thriller", "horror", "grusel", "action", "krieg", "war"};

    static final class Film {
        final String id;
        final List<String> genres;
        final long minutes; // 0 = unknown
        Film(String id, List<String> genres, long minutes) { this.id = id; this.genres = genres; this.minutes = minutes; }
    }

    static final class Result {
        final List<Film> films;
        final String note; // one quiet line when a wish had to be relaxed, else ""
        Result(List<Film> films, String note) { this.films = films; this.note = note; }
    }

    static String norm(String s) {
        return s.toLowerCase(java.util.Locale.ROOT).replace("ä", "a").replace("ö", "o").replace("ü", "u").replace("ß", "ss").replaceAll("[^a-z0-9]", "");
    }

    static boolean hasAny(Collection<String> genres, String... words) {
        for (String g : genres) { String n = norm(g); for (String w : words) if (n.contains(w)) return true; }
        return false;
    }

    static boolean moodFits(int mood, Collection<String> genres) {
        if (mood < 0 || mood >= ANY_MOOD) return true;
        if (!hasAny(genres, WORDS[mood])) return false;
        return mood != 2 || !hasAny(genres, NOT_CALM);
    }

    /** Unknown running time passes: better a film of unknown length than none. */
    static boolean timeFits(int time, long minutes) {
        return time < 0 || time >= ANY_TIME || minutes <= 0 || minutes <= MAX_MIN[time];
    }

    static List<Film> filter(List<Film> all, int mood, int time) {
        List<Film> out = new ArrayList<>();
        for (Film f : all) if (moodFits(mood, f.genres) && timeFits(time, f.minutes)) out.add(f);
        return out;
    }

    /** `recent`: ids suggested lately, oldest first. Nothing found: relax the mood first, then the length. */
    static Result pick(List<Film> all, int mood, int time, List<String> recent, int n, Random rnd) {
        List<Film> hit = filter(all, mood, time);
        String note = "";
        if (hit.isEmpty() && mood != ANY_MOOD) {
            hit = filter(all, ANY_MOOD, time);
            note = time == ANY_TIME ? "Nichts in dieser Stimmung, darum alles." : "Nichts in dieser Stimmung, darum alle Stimmungen.";
        }
        if (hit.isEmpty() && time != ANY_TIME) {
            hit = filter(all, ANY_MOOD, ANY_TIME);
            note = mood == ANY_MOOD ? "Nichts in dieser Länge, darum jede Länge." : "Nichts Passendes, darum alles Ungesehene.";
        }
        List<Film> fresh = new ArrayList<>(), old = new ArrayList<>();
        for (Film f : hit) (recent.contains(f.id) ? old : fresh).add(f);
        Collections.shuffle(fresh, rnd);
        Collections.sort(old, (a, b) -> Integer.compare(recent.indexOf(a.id), recent.indexOf(b.id))); // suggested longest ago first
        fresh.addAll(old);
        return new Result(new ArrayList<>(fresh.subList(0, Math.min(n, fresh.size()))), note);
    }

    private static Film f(String id, long min, String... g) { return new Film(id, java.util.Arrays.asList(g), min); }

    public static void main(String[] x) {
        assert moodFits(0, java.util.Arrays.asList("Thriller")) && moodFits(0, java.util.Arrays.asList("Krimi"));
        assert moodFits(1, java.util.Arrays.asList("Komödie")) && moodFits(1, java.util.Arrays.asList("Comedy")) && moodFits(1, java.util.Arrays.asList("Komoedie"));
        assert moodFits(3, java.util.Arrays.asList("Science Fiction")) && moodFits(3, java.util.Arrays.asList("Science-Fiction")) && moodFits(3, java.util.Arrays.asList("Sci-Fi & Fantasy"));
        assert moodFits(4, java.util.Arrays.asList("Horror")) && moodFits(4, java.util.Arrays.asList("Grusel")) && !moodFits(4, java.util.Arrays.asList("Comedy"));
        assert moodFits(2, java.util.Arrays.asList("Drama")) && !moodFits(2, java.util.Arrays.asList("Drama", "Thriller"));
        assert moodFits(5, new ArrayList<>()) && !moodFits(1, new ArrayList<>());
        assert timeFits(0, 95) && !timeFits(0, 120) && timeFits(1, 125) && !timeFits(1, 150) && timeFits(2, 300) && timeFits(0, 0);
        List<Film> all = new ArrayList<>();
        for (int i = 0; i < 6; i++) all.add(f("c" + i, 95, "Comedy"));
        all.add(f("h1", 110, "Horror"));
        all.add(f("s1", 150, "Sci-Fi"));
        Random r = new Random(3);
        Result a = pick(all, 1, 0, new ArrayList<>(), 3, r);
        assert a.films.size() == 3 && a.note.isEmpty();
        List<String> recent = new ArrayList<>(java.util.Arrays.asList("c0", "c1", "c2", "c3"));
        Result b = pick(all, 1, 0, recent, 3, r); // only c4, c5 are fresh: the oldest suggested one follows
        assert b.films.get(0).id.startsWith("c") && !recent.contains(b.films.get(0).id) && !recent.contains(b.films.get(1).id) && b.films.get(2).id.equals("c0");
        Result c = pick(all, 3, 0, new ArrayList<>(), 3, r); // sci-fi is 150 min: no short one -> relax the mood (hit: all short films)
        assert !c.note.isEmpty() && c.films.size() == 3 && c.note.contains("Stimmung");
        Result d = pick(all, 3, 2, new ArrayList<>(), 3, r);
        assert d.films.size() == 1 && d.films.get(0).id.equals("s1") && d.note.isEmpty();
        List<Film> longOnly = new ArrayList<>();
        longOnly.add(f("l", 200, "Drama"));
        Result e = pick(longOnly, 4, 0, new ArrayList<>(), 3, r); // mood and length both fail
        assert e.films.size() == 1 && e.note.contains("Ungesehene");
        assert pick(new ArrayList<>(), 5, 2, new ArrayList<>(), 3, r).films.isEmpty();
        System.out.println("Mood OK");
    }
}
