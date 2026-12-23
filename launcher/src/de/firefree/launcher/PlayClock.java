package de.firefree.launcher;

/**
 * Position of the track that plays elsewhere: taken from a poll, then extrapolated locally. Every poll re-syncs it:
 * a new track, a pause/resume or a seek jumps at once, ordinary jitter is ignored so the lyrics do not stutter.
 * No Android imports (java -ea PlayClock).
 */
final class PlayClock {
    static final long MS = 10_000L;
    static final long JITTER = 600 * MS; // smaller differences between poll and our own count are noise

    String track = "";
    boolean paused, has;
    private long base, at;
    private long lastReported = -1, shown = -1;
    private static final long BACK = 3000 * MS; // the other player was still loading: wait for it instead of stepping back

    /** ageMs: how old the reported position already is (it only changes with the player's own check-ins). */
    void sync(String id, long ticks, boolean isPaused, long nowMs, long ageMs) {
        long fresh = isPaused ? ticks : ticks + Math.max(0, ageMs) * MS;
        boolean other = !has || !id.equals(track);
        boolean stale = !other && !isPaused && !paused && ticks == lastReported; // same report as before: no news, keep counting
        lastReported = ticks;
        if (other || isPaused != paused || isPaused) {
            shown = -1;
            track = id;
            has = true;
            paused = isPaused;
            base = fresh;
            at = nowMs;
            return;
        }
        if (stale) return;
        long diff = fresh - ticks(nowMs);
        if (Math.abs(diff) > JITTER) { base = fresh; at = nowMs; }
    }

    void clear() { has = false; track = ""; lastReported = shown = -1; }

    long ticks(long nowMs) {
        long v = paused ? base : base + Math.max(0, nowMs - at) * MS;
        return shown = v < shown && shown - v < BACK ? shown : v;
    }

    public static void main(String[] x) {
        PlayClock c = new PlayClock();
        c.sync("a", 100 * MS, false, 1000, 0);
        assert c.ticks(3000) == 2100 * MS;                       // extrapolates
        c.sync("a", 2200 * MS, false, 3000, 0);                   // 100 ms off: noise, kept
        assert c.ticks(3000) == 2100 * MS;
        c.sync("a", 60_000 * MS, false, 8000, 0);                 // seek: jumps
        assert c.ticks(8000) == 60_000 * MS;
        c.sync("a", 60_000 * MS, false, 13000, 0);                // identical report: stale, keeps counting
        assert c.ticks(13000) == 65_000 * MS;
        c.sync("a", 70_000 * MS, true, 14000, 0);                 // pause
        assert c.ticks(20000) == 70_000 * MS;
        c.sync("a", 70_000 * MS, false, 21000, 0);                // resume
        assert c.ticks(22000) == 71_000 * MS;
        c.sync("b", 500 * MS, false, 23000, 2000);                // new track, report was 2 s old
        assert c.ticks(23000) == 2500 * MS && c.track.equals("b");
        c.sync("b", 40_000 * MS, true, 24000, 0);                 // seek while paused
        assert c.ticks(30000) == 40_000 * MS;
        c.sync("d", 0, false, 31000, 0);
        assert c.ticks(33000) == 2000 * MS;
        c.sync("d", 1000 * MS, false, 33000, 0);                  // it had loaded for a second: waits, no step back
        assert c.ticks(33000) == 2000 * MS && c.ticks(33500) == 2000 * MS && c.ticks(35000) == 3000 * MS;
        c.clear();
        assert !c.has;
        System.out.println("PlayClock OK");
    }
}
