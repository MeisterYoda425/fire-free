package de.firefree.launcher;

/** Plain arithmetic for press timing and edge-safe placement (no Android; self-test: java -ea -cp ... de.firefree.launcher.Geom). */
final class Geom {
    private Geom() {}

    /** Milliseconds of a press dip (`ms` long, started at `downAt`) still to go at `now`; 0 = done or never started; never above `max`. */
    static long pressLeft(long downAt, long now, int ms, int max) {
        return downAt <= 0 ? 0 : Math.max(0, Math.min(max, ms - (now - downAt)));
    }

    /**
     * Where the card's info panel goes: right of the enlarged card, else left of it, never past `margin` from either screen
     * edge. `sl` = screen x of the enlarged card's left edge, `cw` its width. Returns {1 = left | 0 = right, width of the
     * panel}; the width shrinks to the room that is there when neither side has the full `info`.
     */
    static int[] unfoldSide(float sl, float cw, int info, float screenW, float margin) {
        float right = screenW - margin - (sl + cw), left = sl - margin;
        if (info <= right) return new int[] {0, info};
        if (info <= left) return new int[] {1, info};
        boolean l = left > right;
        return new int[] {l ? 1 : 0, Math.max(0, (int) Math.floor(l ? left : right))};
    }

    public static void main(String[] a) {
        assert pressLeft(0, 500, 110, 140) == 0;
        assert pressLeft(1000, 1030, 110, 140) == 80;
        assert pressLeft(1000, 1200, 110, 140) == 0;
        assert pressLeft(1000, 1000, 110, 140) == 110;
        assert pressLeft(1000, 1000, 110, 100) == 100; // never above max
        // 1920 x 1080 px = 960 x 540 dp: all in dp, margin 48
        float W = 960, m = 48;
        // app tile 128 dp wide at the left slot (56): the panel (154) fits on the right
        int[] s = unfoldSide(56 - 6.4f, 128 * 1.1f, 154, W, m);
        assert s[0] == 0 && s[1] == 154;
        // last app tile, right end of the row: 960 - 72 - 128 = 760 -> panel left of it
        s = unfoldSide(760 - 6.4f, 128 * 1.1f, 154, W, m);
        assert s[0] == 1 && s[1] == 154 && 753.6f - s[1] >= m;
        // old rule (viewport - 24 dp) let a panel end 20 dp from the edge: now 48 dp
        s = unfoldSide(600, 140.8f, 154, W, m); // right end 600 + 140.8 + 154 = 894.8 <= 912
        assert s[0] == 0;
        s = unfoldSide(640, 140.8f, 154, W, m); // 934.8 > 912 -> left
        assert s[0] == 1;
        // wide "now" bar (416 dp, panel 499 dp) at the left slot: neither side has room, the panel shrinks, never leaves the screen
        s = unfoldSide(56, 457.6f, 499, W, m);
        assert s[0] == 0 && 56 + 457.6f + s[1] <= W - m;
        // nothing fits at all
        s = unfoldSide(500, 400, 300, W, m);
        assert s[1] >= 0 && (s[0] == 1 ? 500 - s[1] >= m : 900 + s[1] <= W - m);
        System.out.println("Geom OK");
    }
}
