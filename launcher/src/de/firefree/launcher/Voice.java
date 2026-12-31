package de.firefree.launcher;

import java.util.Arrays;
import java.util.List;

/** The voice key goes to Fire Free: which window is Amazon's results page, who gets the words, which text on the page they are. Pure (self-test below). */
final class Voice {
    private Voice() {}

    static final String ALEXA = "com.amazon.vizzini", OWN = "de.firefree.launcher", PAGE_CLASS = "com.amazon.tv.launcher.deeplink.activity.DirectiveSearchResultsActivity";
    static final int LEAVE = 0, LAUNCHER = 1, PLAYER = 2;
    static final long READ_MS = 6000, ALL_MS = 6500, COVER_MS = 7000; // waiting for the words after the newest window (seen: 1.7 s), in all; the cover never stays longer
    static final long LATE_MS = 5000; // a page this soon after one is the same answer

    /** Amazon's page with the results. */
    static boolean page(String pkg, String cls) { return pkg.equals(HomeService.AMAZON_HOME) && cls.startsWith(PAGE_CLASS); }

    /** Windows that lie over an app without being one: what was in front stays in front. */
    static boolean passing(String pkg, String cls) {
        return pkg.equals(HomeService.AMAZON_HOME) && cls.startsWith("com.amazon.tv.launcher.deeplink.") // its way to the results page
                || pkg.equals(ALEXA) || pkg.equals("com.amazon.tv.ime") || pkg.equals("android") || pkg.equals("com.android.systemui");
    }

    /** front "" = unknown. amazon: the user is on the way into Amazon's own settings. */
    static int target(boolean on, String front, boolean playerListens, boolean amazon) {
        return !on || amazon ? LEAVE : front.equals(OWN) ? LAUNCHER : front.equals(MediaApp.FIREFREE) && playerListens ? PLAYER : LEAVE;
    }

    /** The same answer coming in once more (or a page without words right after one): only to be closed. New words are a new wish. */
    static boolean late(long sinceLast, String text, String last) { return sinceLast < LATE_MS && (text.isEmpty() || text.equals(last)); }

    private static final String WORDS = HomeService.AMAZON_HOME + ":id/search_text";

    /** Is it time to stop waiting for the words? first/last: when the first and the newest window of the page came (Alexa opens it anew for a second press). */
    static boolean over(long now, long first, long last) { return now - last > READ_MS || now - first > ALL_MS; }

    /** What was said, or "" while the page does not show it yet. page: {class, text, id}. Only the one field for it counts: tiles and headings are titles. */
    static String pick(List<String[]> page) {
        for (String[] n : page) if (n[2].equals(WORDS) && !clean(n[1]).isEmpty()) return clean(n[1]);
        return "";
    }

    /** One line without the quotation marks and dots around it, at most 200 characters. */
    private static String clean(String s) {
        String c = s.replaceAll("\\s+", " ").replaceAll("^[\\s\"'\u201e\u201c\u201d\u00ab\u00bb]+|[\\s\"'\u201e\u201c\u201d\u00ab\u00bb.!?\u2026]+$", "");
        return c.length() > 200 ? "" : c;
    }

    /** For the search: "Suche nach Matrix" means Matrix. */
    static String wish(String said) {
        String w = said.replaceFirst("(?iu)^(?:alexa,? )?(?:(?:suche?|finde)(?: mir)?(?: nach)?|zeige?(?: mir)?) ", "");
        return w.isEmpty() ? said : w;
    }
}

final class VoiceCheck {
    static void eq(Object a, Object b) { if (!a.equals(b)) throw new AssertionError(a + " statt " + b); }

    /** "id=text" per node */
    static List<String[]> page(String... t) {
        String[][] out = new String[t.length][];
        for (int i = 0; i < t.length; i++) out[i] = new String[] {"android.widget.TextView", t[i].substring(t[i].indexOf('=') + 1), t[i].substring(0, t[i].indexOf('='))};
        return Arrays.asList(out);
    }

    public static void main(String[] a) {
        String amazon = "com.amazon.tv.launcher";
        eq(Voice.page(amazon, "com.amazon.tv.launcher.deeplink.activity.DirectiveSearchResultsActivityDI"), true);
        eq(Voice.page(amazon, "com.amazon.tv.launcher.ui.HomeActivity_vNext"), false);
        eq(Voice.page("com.netflix.ninja", "com.amazon.tv.launcher.deeplink.activity.DirectiveSearchResultsActivityDI"), false);
        // who gets it
        eq(Voice.target(true, Voice.OWN, false, false), Voice.LAUNCHER);
        eq(Voice.target(true, "de.firefree.player", true, false), Voice.PLAYER);
        eq(Voice.target(true, "de.firefree.player", false, false), Voice.LEAVE); // the player does not take words yet
        for (String f : new String[] {"", "com.netflix.ninja", "com.amazon.venezia", amazon}) eq(Voice.target(true, f, true, false), Voice.LEAVE);
        eq(Voice.target(false, Voice.OWN, true, false), Voice.LEAVE);
        eq(Voice.target(true, Voice.OWN, true, true), Voice.LEAVE);
        assert Voice.passing("com.amazon.tv.ime", "") && Voice.passing(amazon, "com.amazon.tv.launcher.deeplink.X") && !Voice.passing("com.netflix.ninja", "") && !Voice.passing(amazon, "com.amazon.tv.launcher.ui.X");
        assert Voice.late(1000, "Matrix", "Matrix") && Voice.late(1000, "", "Matrix") && !Voice.late(1000, "Der Pate", "Matrix") && !Voice.late(6000, "Matrix", "Matrix");
        // which text: as seen on the TV, first empty shells, then the words among tiles and headings
        String id = amazon + ":id/";
        eq(Voice.pick(page()), "");
        eq(Voice.pick(page("null=", id + "search_text=", "TileTestTag=")), "");
        eq(Voice.pick(page("null=", id + "header_label=Ergebnisse f\u00fcr dich", "TileTestTag=Matrix", id + "search_text= ")), "");
        eq(Voice.pick(page(id + "header_label=Filme", "TileTestTag=Der Pate", id + "search_text=\u201ezur\u00fcck in  die Zukunft\u201c")), "zur\u00fcck in die Zukunft");
        eq(Voice.pick(page(id + "search_text=musik")), "musik");
        // how long: the measured evening (page at 0, again at 2753 ms, words at 4472 ms), then the limits
        assert !Voice.over(4472, 0, 2753) && !Voice.over(5900, 0, 0) && Voice.over(6100, 0, 0) && Voice.over(6600, 0, 5000) && Voice.ALL_MS < Voice.COVER_MS;
        eq(Voice.wish("Suche nach Matrix"), "Matrix");
        eq(Voice.wish("Alexa, zeig mir Der Pate"), "Der Pate");
        eq(Voice.wish("Suchet"), "Suchet");
        eq(Voice.wish("Zur\u00fcck in die Zukunft"), "Zur\u00fcck in die Zukunft");
        System.out.println("Voice: OK");
    }
}
