package de.firefree.launcher;

/** When to give memory back (the Fire TV has ~1.7 GB; Moonfin/Jellyfin get killed while the hidden launcher holds pictures). No Android imports: java -ea Trim. */
final class Trim {
    static final int NONE = 0, SOFT = 1, FULL = 2;
    static final long CAP_MAX = 24L << 20;
    static final long HIDE_DELAY_MS = 3000; // quick returns (Home, back out of an app) stay instant

    /** Picture cache size: a sixth of the heap limit, never above 24 MB. */
    static int cap(long maxMemory) { return (int) Math.max(4L << 20, Math.min(maxMemory / 6, CAP_MAX)); }

    /** onTrimMemory level (ComponentCallbacks2) and whether the activity is started (visible): FULL = free every big thing, SOFT = only the cache. */
    static int decide(int level, boolean started) {
        if (level >= 20 && !started) return FULL; // UI_HIDDEN, BACKGROUND, MODERATE, COMPLETE
        if (level >= 10) return SOFT;             // RUNNING_LOW, RUNNING_CRITICAL (and UI_HIDDEN while still visible)
        return NONE;
    }

    public static void main(String[] a) {
        assert cap(256L << 20) == 24 << 20;
        assert cap(64L << 20) == (int) ((64L << 20) / 6) && cap(1L << 30) == 24 << 20 && cap(1L << 20) == 4 << 20;
        assert decide(5, false) == NONE && decide(10, true) == SOFT && decide(15, false) == SOFT && decide(15, true) == SOFT;
        assert decide(20, false) == FULL && decide(80, false) == FULL && decide(20, true) == SOFT && decide(80, true) == SOFT;
        System.out.println("Trim OK");
    }
}
