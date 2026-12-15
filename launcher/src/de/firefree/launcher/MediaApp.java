package de.firefree.launcher;

import java.util.ArrayList;
import java.util.List;
import java.util.function.Predicate;

/** Which Jellyfin app titles open in (setting "Medien-App"; empty = automatic). No Android imports: java -ea MediaApp. */
final class MediaApp {
    static final String FIREFREE = "de.firefree.player", MOONFIN = "org.moonfin.androidtv", JELLYFIN = "org.jellyfin.androidtv", WHOLPHIN = "com.github.damontecres.wholphin";
    /** In order of preference: the own Fire Free player first. The first four can open a single title (MainActivity.titleIntent); the rest are just started. */
    static final String[] KNOWN = {FIREFREE, MOONFIN, JELLYFIN, WHOLPHIN, "dev.jdtech.jellyfin", "com.fredrikburmester.streamyfin", "org.jellyfin.mobile"};

    static List<String> candidates(Predicate<String> installed) {
        List<String> out = new ArrayList<>();
        for (String p : KNOWN) if (installed.test(p)) out.add(p);
        return out;
    }

    /** The chosen app while it is installed, else the first known one, else null. */
    static String pick(String chosen, Predicate<String> installed) {
        List<String> c = candidates(installed);
        return c.contains(chosen) ? chosen : c.isEmpty() ? null : c.get(0);
    }

    /** OK on the setting: automatic, then every installed app, then automatic again. A vanished choice counts as automatic. */
    static String next(String chosen, Predicate<String> installed) {
        List<String> c = candidates(installed);
        int i = c.indexOf(chosen) + 1; // automatic or gone: 0
        return i < c.size() ? c.get(i) : "";
    }

    public static void main(String[] a) {
        Predicate<String> none = p -> false, jf = JELLYFIN::equals, both = p -> p.equals(JELLYFIN) || p.equals(MOONFIN);
        assert pick("", none) == null && pick(MOONFIN, none) == null && next("", none).isEmpty();
        assert pick("", jf).equals(JELLYFIN) && pick(MOONFIN, jf).equals(JELLYFIN) && pick("", both).equals(MOONFIN) && pick(JELLYFIN, both).equals(JELLYFIN);
        assert pick("com.other", both).equals(MOONFIN) : "only known apps";
        assert next("", both).equals(MOONFIN) && next(MOONFIN, both).equals(JELLYFIN) && next(JELLYFIN, both).isEmpty() && next(WHOLPHIN, jf).equals(JELLYFIN);
        Predicate<String> ff = p -> p.equals(FIREFREE) || p.equals(MOONFIN);
        assert pick("", ff).equals(FIREFREE) && pick(MOONFIN, ff).equals(MOONFIN) : "own player first, an explicit choice stays";
        System.out.println("MediaApp OK");
    }
}
