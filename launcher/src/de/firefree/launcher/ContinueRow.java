package de.firefree.launcher;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;

/**
 * "Weiterschauen" = started items (Resume) + the next episode of each series (NextUp) in one row, like the player's
 * PhoneNextUp: one entry per series and the newer one wins (a half-watched episode left behind loses to the next-up of a
 * series watched further since; same date: the half-watched one), newest first, unknown dates last. Pure (self-test below).
 */
final class ContinueRow {
    private ContinueRow() {}

    /** Inputs in server order, resume entries first; dates are ISO times ("" = unknown). Returns the indices to show, in order. */
    static List<Integer> pick(String[] ids, String[] series, String[] dates, boolean[] resume, int limit) {
        Map<String, Integer> best = new HashMap<>();
        List<Integer> order = new ArrayList<>();
        HashSet<String> seen = new HashSet<>();
        for (int i = 0; i < ids.length; i++) {
            if (ids[i] == null || !seen.add(ids[i])) continue;
            String k = series[i] != null && !series[i].isEmpty() ? "s:" + series[i] : "i:" + ids[i];
            Integer old = best.get(k);
            if (old == null) { best.put(k, i); order.add(i); continue; }
            int cmp = key(dates[i]).compareTo(key(dates[old]));
            if (cmp > 0 || cmp == 0 && resume[i] && !resume[old]) { best.put(k, i); order.set(order.indexOf(old), i); }
        }
        order.sort((x, y) -> key(dates[y]).compareTo(key(dates[x]))); // stable: equal dates keep the server order
        return order.size() > limit ? new ArrayList<>(order.subList(0, limit)) : order;
    }

    /** Seconds precision is enough to order "last watched"; Jellyfin's fraction has varying length. */
    private static String key(String iso) { return iso == null || iso.length() < 19 ? "" : iso.substring(0, 19); }
}

final class ContinueRowCheck {
    public static void main(String[] a) {
        String[] ids = {"m1", "v1", "e1", "n1", "v9", "n3", "m1"};
        String[] ser = {null, "V", "A", "A", "V", "C", null};
        String[] dat = {"2026-12-09T08:00:00Z", "2026-12-10T15:51:00.1Z", "2026-12-09T09:00:00Z", "2026-12-09T09:00:00.5Z", "2026-12-16T21:00:00Z", "", ""};
        boolean[] res = {true, true, true, false, false, false, false};
        // v9: next-up of V beats the older half-watched v1; e1 beats n1 on the same second; m1 once; n3 undated last
        assert ContinueRow.pick(ids, ser, dat, res, 16).toString().equals("[4, 2, 0, 5]") : ContinueRow.pick(ids, ser, dat, res, 16);
        assert ContinueRow.pick(ids, ser, dat, res, 2).size() == 2;
        assert ContinueRow.pick(new String[0], new String[0], new String[0], new boolean[0], 16).isEmpty();
        System.out.println("ContinueRow: OK");
    }
}
