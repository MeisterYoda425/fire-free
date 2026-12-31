package de.firefree.launcher;

import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;

/** Order of the search results: how well the name fits what was typed, then the kind (java -ea Best). */
final class Best {
    static final int EXACT = 0, STARTS = 1, WORD = 2, INSIDE = 3, NONE = 4;
    private static final List<String> KINDS = Arrays.asList("MusicArtist", "Movie", "Series", "MusicAlbum", "Audio", "Playlist", "Episode");

    static int kind(String type) { int i = KINDS.indexOf(type); return i < 0 ? KINDS.size() : i; }

    /** The better one of with and without a leading article: "the" still finds "The Matrix". */
    static int rank(String name, String term) {
        String n = plain(name), t = plain(term);
        return Math.min(fit(n, t), fit(bare(n), bare(t)));
    }

    private static int fit(String n, String t) {
        if (t.isEmpty()) return NONE;
        return n.equals(t) ? EXACT : n.startsWith(t) ? STARTS : n.contains(" " + t) ? WORD : n.contains(t) ? INSIDE : NONE;
    }

    private static String plain(String s) {
        String p = Normalizer.normalize(s.toLowerCase(Locale.ROOT), Normalizer.Form.NFD).replaceAll("\\p{M}+", "").replace("ß", "ss");
        return p.replaceAll("[^\\p{L}\\p{N}]+", " ").trim();
    }

    private static String bare(String s) { return s.replaceFirst("^(the|der|die|das) ", ""); }

    /** Kinds of hits in the order of their rows; songs follow as a list. */
    static final String[] TILES = {"Movie", "Series", "MusicArtist", "MusicAlbum", "Playlist", "Episode"};
    static final String[] HEADS = {"Filme", "Serien", "Künstler", "Alben", "Playlists", "Folgen"};

    /**
     * Which row each kind goes to: the first one with enough room left, so few hits of several kinds share a row; what is wider than the page
     * gets a row of its own that scrolls. The first row starts with the best hit (its width, 0 = none), which is never left alone.
     */
    static int[] rows(int best, int[] widths, int gap, int room) {
        int[] out = new int[widths.length];
        List<Integer> used = new ArrayList<>();
        used.add(best);
        for (int i = 0; i < widths.length; i++) {
            int r = 0;
            while (r < used.size() && used.get(r) > 0 && used.get(r) + gap + widths[i] > room && !(i == 0 && best > 0)) r++;
            if (r == used.size()) used.add(0);
            used.set(r, used.get(r) + (used.get(r) > 0 ? gap : 0) + widths[i]);
            out[i] = r;
        }
        return out;
    }

    public static void main(String[] a) {
        assert rank("Sade", "sade") == EXACT && rank("Der Kreuzzug", "sade") == NONE && rank("Sadé", "SADE ") == EXACT;
        assert rank("The Matrix", "matrix") == EXACT && rank("Matrix Reloaded", "the matrix") == STARTS && rank("The Matrix", "the") == STARTS;
        assert rank("Die", "die") == EXACT && rank("Best of Sade", "sade") == WORD && rank("Crusader", "sade") == INSIDE;
        assert rank("Spider-Man", "spider man") == EXACT && rank("Egal", "!") == NONE;
        assert kind("MusicArtist") < kind("Movie") && kind("Playlist") < kind("Episode") && kind("Episode") < kind("Person");
        assert Arrays.equals(rows(368, new int[] {108, 150}, 16, 810), new int[] {0, 0}); // Stargate and one album beside Sade
        assert Arrays.equals(rows(368, new int[] {1500, 316, 150, 108}, 16, 810), new int[] {0, 1, 1, 1});
        assert Arrays.equals(rows(0, new int[] {1500, 316, 1200, 150}, 16, 810), new int[] {0, 1, 2, 1});
        assert Arrays.equals(rows(368, new int[] {300, 316, 108}, 16, 810), new int[] {0, 1, 0}) && rows(0, new int[0], 16, 810).length == 0;
        System.out.println("Best OK");
    }
}
