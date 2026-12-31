package de.firefree.launcher;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/** Film and series genres as one short German list, for display only: the server's own names stay untouched (java -ea Genres). */
final class Genres {
    private static final String[][] NAMES = { // the shown name, then what servers call it
        {"Action"}, {"Abenteuer", "Adventure"}, {"Animation"}, {"Komödie", "Comedy"}, {"Krimi", "Crime"},
        {"Dokumentation", "Documentary", "Dokumentarfilm"}, {"Drama"}, {"Familie", "Family"}, {"Fantasy"}, {"Historie", "History"}, {"Horror"},
        {"Musik", "Music"}, {"Mystery"}, {"Romantik", "Romance", "Romanze", "Liebesfilm"}, {"Science-Fiction", "Sci-Fi", "Science Fiction"}, {"Thriller"},
        {"Krieg", "War", "Kriegsfilm", "War & Politics", "Krieg & Politik"}, {"Western"}, {"Kinder", "Kids", "Children"}, {"Reality"}, {"Anime"}, {"Sport", "Sports"},
    };

    /** The shown names of one server genre; empty = unknown. */
    private static List<String> known(String raw) {
        String g = raw.trim().toLowerCase(Locale.ROOT);
        if (g.equals("action & adventure")) return Arrays.asList("Action", "Abenteuer");
        if (g.equals("sci-fi & fantasy")) return Arrays.asList("Science-Fiction", "Fantasy");
        for (String[] n : NAMES) for (String s : n) if (s.toLowerCase(Locale.ROOT).equals(g)) return Arrays.asList(n[0]);
        return new ArrayList<>();
    }

    /** Each name once, unknown ones left out unless nothing else is there. */
    static List<String> show(Collection<String> raw) {
        Set<String> out = new LinkedHashSet<>();
        for (String r : raw) out.addAll(known(r));
        return new ArrayList<>(out.isEmpty() ? raw : out);
    }

    /** All server names behind a shown one (also behind a server name stored by an older version), "|" between them as the server wants it. */
    static String query(String name, Collection<String> raw) {
        List<String> want = show(Arrays.asList(name)), out = new ArrayList<>();
        for (String r : raw) if (r.equals(name) || known(r).stream().anyMatch(want::contains)) out.add(r);
        return out.isEmpty() ? name : String.join("|", out);
    }

    public static void main(String[] a) {
        List<String> lib = Arrays.asList("Abenteuer", "Adventure", "Action & Adventure", "Sci-Fi & Fantasy", "Science Fiction", "all-girls school", "War");
        assert show(lib).equals(Arrays.asList("Abenteuer", "Action", "Science-Fiction", "Fantasy", "Krieg")) : show(lib);
        assert show(Arrays.asList("all-girls school")).equals(Arrays.asList("all-girls school")) && show(new ArrayList<>()).isEmpty();
        assert query("Abenteuer", lib).equals("Abenteuer|Adventure|Action & Adventure") && query("Adventure", lib).equals(query("Abenteuer", lib));
        assert query("Krieg", lib).equals("War") && query("Horror", lib).equals("Horror") && query("all-girls school", lib).equals("all-girls school");
        assert show(Arrays.asList("Romanze", "Kriegsfilm", "War & Politics", "Krieg & Politik", "Anime", "Sports", "Harem")).equals(Arrays.asList("Romantik", "Krieg", "Anime", "Sport"));
        System.out.println("Genres OK");
    }
}
