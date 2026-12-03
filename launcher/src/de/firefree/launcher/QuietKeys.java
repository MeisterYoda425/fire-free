package de.firefree.launcher;

/**
 * Key decisions of the quiet screen (Ruhemodus), no Android: which card is selected, when a key leaves, when the
 * "press Back again" hint is due. The activity only carries out the returned action. Selftest: java -ea QuietKeys.
 * Card indices: 0 weather, 1 now/next, 2 new, 3 server.
 */
final class QuietKeys {
    enum Key { UP, DOWN, LEFT, RIGHT, OK, BACK, OTHER }
    /** FOCUS: show focus on `focus` (opens nothing). ACTIVATE: open the focused card. CLEAR_HINT: focus gone, hint shown. HINT: hint shown. */
    enum Act { NONE, LEAVE, FOCUS, ACTIVATE, CLEAR_HINT, HINT }
    static final int CARDS = 0, CLOCK = 1, MUSIC = 2; // mode: cards shown / clock only / music stage (leaves on any key, as before)
    static final long HINT_MS = 3000, FADE_MS = 15_000;
    private static final int[] FIRST = {1, 2, 3, 0}; // first card = top of the right column

    int focus = -1;
    private long hintUntil;

    void reset() { focus = -1; hintUntil = 0; }

    boolean hinting(long now) { return now < hintUntil; }

    /** Focus fades after FADE_MS without any key (lastInput = time of the last key); true when it just went away. */
    boolean fade(long now, long lastInput) {
        if (focus < 0 || now - lastInput < FADE_MS) return false;
        focus = -1;
        return true;
    }

    /** rect[i] = {left, top, right, bottom} on screen, vis[i] = card visible. */
    Act key(Key k, boolean repeat, long now, int mode, int[][] rect, boolean[] vis) {
        if (mode == MUSIC) return Act.LEAVE;
        if (k == Key.BACK) {
            if (repeat) return Act.NONE;
            if (hinting(now)) { reset(); return Act.LEAVE; }
            hintUntil = now + HINT_MS;
            if (mode == CARDS && focus >= 0) { focus = -1; return Act.CLEAR_HINT; }
            return Act.HINT;
        }
        if (mode == CLOCK || k == Key.OTHER) return Act.LEAVE;
        int first = -1;
        for (int i : FIRST) if (vis[i]) { first = i; break; }
        if (first < 0) return Act.LEAVE; // no card to select: as before, the key just leaves
        hintUntil = 0;
        if (focus < 0 || !vis[focus]) { focus = first; return Act.FOCUS; }
        if (k == Key.OK) return repeat ? Act.NONE : Act.ACTIVATE;
        int n = pick(rect, vis, focus, k);
        if (n < 0 || n == focus) return Act.NONE;
        focus = n;
        return Act.FOCUS;
    }

    /** Nearest visible card in the direction of the arrow: distance along it plus twice the offset across it (a card far off to the side does not count); -1 = none. */
    static int pick(int[][] r, boolean[] vis, int cur, Key k) {
        int cx = (r[cur][0] + r[cur][2]) / 2, cy = (r[cur][1] + r[cur][3]) / 2, best = -1;
        long bc = Long.MAX_VALUE;
        for (int i = 0; i < r.length; i++) {
            if (i == cur || !vis[i]) continue;
            int dx = (r[i][0] + r[i][2]) / 2 - cx, dy = (r[i][1] + r[i][3]) / 2 - cy;
            int along = k == Key.RIGHT ? dx : k == Key.LEFT ? -dx : k == Key.DOWN ? dy : -dy;
            int across = (k == Key.LEFT || k == Key.RIGHT) ? Math.abs(dy) : Math.abs(dx);
            if (along <= 0 || across > 2 * along) continue; // only roughly in that direction
            long c = along + 2L * across;
            if (c < bc) { bc = c; best = i; }
        }
        return best;
    }

    public static void main(String[] x) {
        // weather left, now/new/server stacked right
        int[][] r = {{80, 600, 380, 680}, {1500, 200, 1800, 360}, {1500, 380, 1800, 560}, {1500, 580, 1800, 720}};
        boolean[] all = {true, true, true, true};
        long t = 1000;
        QuietKeys q = new QuietKeys();
        // cards: first arrow focuses the first card and opens nothing, OK as well
        assert q.key(Key.DOWN, false, t, CARDS, r, all) == Act.FOCUS && q.focus == 1;
        q.reset();
        assert q.key(Key.OK, false, t, CARDS, r, all) == Act.FOCUS && q.focus == 1;
        assert q.key(Key.DOWN, false, t, CARDS, r, all) == Act.FOCUS && q.focus == 2;
        assert q.key(Key.DOWN, false, t, CARDS, r, all) == Act.FOCUS && q.focus == 3;
        assert q.key(Key.DOWN, false, t, CARDS, r, all) == Act.NONE && q.focus == 3;
        assert q.key(Key.LEFT, false, t, CARDS, r, all) == Act.FOCUS && q.focus == 0;
        assert q.key(Key.UP, false, t, CARDS, r, all) == Act.NONE && q.focus == 0;
        assert q.key(Key.RIGHT, false, t, CARDS, r, all) == Act.FOCUS && q.focus == 3; // nearest across the gap: the card level with it
        assert q.key(Key.OK, false, t, CARDS, r, all) == Act.ACTIVATE && q.focus == 3;
        assert q.key(Key.OK, true, t, CARDS, r, all) == Act.NONE;
        assert q.key(Key.OTHER, false, t, CARDS, r, all) == Act.LEAVE;
        // hidden cards are skipped; only the weather card: it is first
        boolean[] wx = {true, false, false, false};
        q.reset();
        assert q.key(Key.RIGHT, false, t, CARDS, r, wx) == Act.FOCUS && q.focus == 0;
        assert q.key(Key.RIGHT, false, t, CARDS, r, wx) == Act.NONE;
        // no card at all: arrows and OK leave, as before
        assert q.key(Key.RIGHT, false, t, CARDS, r, new boolean[4]) == Act.LEAVE;
        // a focused card disappearing: focus moves to the first visible one instead of pointing at nothing
        q.reset();
        q.focus = 2;
        assert q.key(Key.UP, false, t, CARDS, r, new boolean[] {true, true, false, true}) == Act.FOCUS && q.focus == 1;
        // Back: with focus -> clear + hint, again within 3 s -> leave
        q.reset();
        q.key(Key.OK, false, t, CARDS, r, all);
        assert q.key(Key.BACK, false, t, CARDS, r, all) == Act.CLEAR_HINT && q.focus < 0 && q.hinting(t + 100);
        assert q.key(Key.BACK, false, t + 2900, CARDS, r, all) == Act.LEAVE;
        // Back without focus -> hint, again late -> hint again, then leave
        q.reset();
        assert q.key(Key.BACK, false, t, CARDS, r, all) == Act.HINT;
        assert q.key(Key.BACK, false, t + 3100, CARDS, r, all) == Act.HINT;
        assert q.key(Key.BACK, false, t + 3200, CARDS, r, all) == Act.LEAVE;
        // an arrow after the hint cancels it: Back clears the focus again instead of leaving
        q.reset();
        q.key(Key.BACK, false, t, CARDS, r, all);
        assert q.key(Key.DOWN, false, t + 500, CARDS, r, all) == Act.FOCUS && !q.hinting(t + 600);
        assert q.key(Key.BACK, false, t + 700, CARDS, r, all) == Act.CLEAR_HINT;
        assert q.key(Key.BACK, true, t + 800, CARDS, r, all) == Act.NONE; // key repeat never counts
        // clock only: arrows and OK leave, Back needs two presses
        q.reset();
        assert q.key(Key.OK, false, t, CLOCK, r, all) == Act.LEAVE;
        assert q.key(Key.LEFT, false, t, CLOCK, r, all) == Act.LEAVE;
        assert q.key(Key.BACK, false, t, CLOCK, r, all) == Act.HINT;
        assert q.key(Key.BACK, false, t + 1000, CLOCK, r, all) == Act.LEAVE;
        // music stage: any key leaves, Back too
        q.reset();
        assert q.key(Key.BACK, false, t, MUSIC, r, all) == Act.LEAVE;
        assert q.key(Key.DOWN, false, t, MUSIC, r, all) == Act.LEAVE;
        // focus fades after 15 s without a key, not before
        q.reset();
        q.key(Key.OK, false, t, CARDS, r, all);
        assert !q.fade(t + 14_999, t) && q.focus == 1;
        assert q.fade(t + 15_000, t) && q.focus < 0;
        assert !q.fade(t + 20_000, t);
        System.out.println("QuietKeys OK");
    }
}
