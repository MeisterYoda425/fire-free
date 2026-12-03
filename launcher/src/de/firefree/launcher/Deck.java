package de.firefree.launcher;

import java.util.ArrayList;
import java.util.List;
import java.util.Random;

/**
 * Endless shuffle without early repeats: every item once per round; after a round the next one is mixed again but
 * does not start with anything played in the last `gap` places. Back/forward through what was played.
 * No Android imports (java -ea Deck).
 */
final class Deck {
    private final Random rnd;
    private final List<String> ids = new ArrayList<>();
    private final List<String> bag = new ArrayList<>();
    private final List<String> played = new ArrayList<>();
    private int pos = -1; // index in `played` of the current item

    Deck(List<String> all, Random r) {
        rnd = r;
        ids.addAll(all);
    }

    int size() { return ids.size(); }

    String current() { return pos >= 0 ? played.get(pos) : null; }

    String next() {
        if (ids.isEmpty()) return null;
        if (pos + 1 < played.size()) return played.get(++pos);
        if (bag.isEmpty()) refill();
        played.add(bag.remove(bag.size() - 1));
        if (played.size() > 200) { played.remove(0); }
        pos = played.size() - 1;
        return played.get(pos);
    }

    /** The one played before; stays on the first when there is none. */
    String previous() {
        if (pos > 0) pos--;
        return current();
    }

    private void refill() {
        java.util.Collections.shuffle(bag, rnd);
        bag.addAll(ids);
        java.util.Collections.shuffle(bag, rnd);
        // drawn from the end: whatever played in the last `gap` places goes to the front, so it comes up last
        int gap = Math.min(ids.size() - 1, Math.max(1, ids.size() / 4));
        List<String> recent = played.subList(Math.max(0, played.size() - gap), played.size());
        List<String> late = new ArrayList<>();
        for (String id : bag) if (recent.contains(id)) late.add(id);
        bag.removeAll(late);
        bag.addAll(0, late);
    }

    public static void main(String[] x) {
        List<String> all = new ArrayList<>();
        for (int i = 0; i < 40; i++) all.add("m" + i);
        Deck d = new Deck(all, new Random(7));
        List<String> seq = new ArrayList<>();
        for (int i = 0; i < 400; i++) seq.add(d.next());
        for (int i = 0; i < 400; i += 40) assert new java.util.HashSet<>(seq.subList(i, i + 40)).size() == 40 : "round " + i;
        int gap = 10;
        for (int i = gap; i < seq.size(); i++) assert !seq.subList(i - gap, i).contains(seq.get(i)) : "early repeat at " + i;
        String a = d.current(), b = d.previous(), c = d.previous();
        assert b.equals(seq.get(398)) && c.equals(seq.get(397)) && !a.equals(b);
        assert d.next().equals(b) && d.next().equals(a); // forward through history, not a new draw
        Deck one = new Deck(java.util.Arrays.asList("only"), new Random(1));
        assert one.next().equals("only") && one.next().equals("only");
        assert new Deck(new ArrayList<>(), new Random(1)).next() == null;
        System.out.println("Deck OK");
    }
}
