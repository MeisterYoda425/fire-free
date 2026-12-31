package de.firefree.launcher;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Time-of-day home: which phase it is and the order of the movable rows. Pure logic (runs on the JVM: java -ea TimeOfDay). */
final class TimeOfDay {
    static final int DAY = 0, MORNING = 1, EVENING = 2, NIGHT = 3;
    /** The rows below "Jetzt läuft" in their normal order. */
    static final List<String> BASE = Arrays.asList("ff", "eve", "fav", "latest", "upcoming", "suggest", "sets", "musicRecent", "musicTop", "music");
    private static final List<String> MUSIC = Arrays.asList("musicRecent", "musicTop", "music");
    private static final List<String> FILMS = Arrays.asList("latest", "suggest", "sets", "upcoming", "fav");

    static int phase(int hour) {
        if (hour >= 5 && hour < 11) return MORNING;
        if (hour >= 17 && hour < 23) return EVENING;
        if (hour >= 23 || hour < 5) return NIGHT;
        return DAY;
    }

    static List<String> order(int phase) {
        List<String> out = new ArrayList<>();
        List<String> first = phase == MORNING ? MUSIC : phase == EVENING ? FILMS : new ArrayList<String>();
        out.addAll(first);
        for (String k : BASE) if (!first.contains(k)) out.add(k);
        return out;
    }

    public static void main(String[] a) {
        assert phase(4) == NIGHT && phase(5) == MORNING && phase(10) == MORNING && phase(11) == DAY;
        assert phase(16) == DAY && phase(17) == EVENING && phase(22) == EVENING && phase(23) == NIGHT && phase(0) == NIGHT;
        assert order(DAY).equals(BASE) && order(NIGHT).equals(BASE);
        assert order(MORNING).subList(0, 3).equals(MUSIC) && order(MORNING).size() == BASE.size();
        assert order(EVENING).subList(0, 5).equals(FILMS) && order(EVENING).size() == BASE.size();
        System.out.println("TimeOfDay OK");
    }
}
