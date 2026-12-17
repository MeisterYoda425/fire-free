package de.firefree.launcher;

/** Pure decisions for the "Home-Taste wieder verbinden" card (Fire OS switches the HomeService off after every update). */
final class HomeFix {
    private HomeFix() {}

    static final long SNOOZE_MS = 24 * 3600_000L;

    /** "pkg/.Cls" and "pkg/pkg.Cls" are the same component; settings may hold either. */
    static String norm(String token, String pkg) {
        String t = token.trim();
        int s = t.indexOf('/');
        if (s > 0 && s + 1 < t.length() && t.charAt(s + 1) == '.') t = t.substring(0, s + 1) + t.substring(0, s) + t.substring(s + 1);
        return t;
    }

    /** True when `enabled` (ENABLED_ACCESSIBILITY_SERVICES, colon separated, may be null) lists pkg/cls and accessibility is on. */
    static boolean serviceOn(String enabled, int accessibilityOn, String pkg, String cls) {
        if (accessibilityOn != 1 || enabled == null) return false;
        String me = pkg + "/" + cls;
        for (String t : enabled.split(":")) if (!t.trim().isEmpty() && norm(t, pkg).equals(me)) return true;
        return false;
    }

    /** First run with this feature (seen 0) counts as changed: the user has just updated. */
    static boolean versionChanged(long seen, long now) { return seen != now; }

    /** Show the card unless the user said "Später" within a day; right after an update that is ignored. */
    static boolean show(boolean serviceOn, boolean changed, long laterAt, long now) {
        if (serviceOn) return false;
        return changed || laterAt <= 0 || now - laterAt >= SNOOZE_MS || now < laterAt;
    }
}

final class HomeFixCheck {
    public static void main(String[] a) {
        String p = "de.firefree.launcher", c = "de.firefree.launcher.HomeService";
        assert HomeFix.serviceOn("de.firefree.launcher/.HomeService", 1, p, c);
        assert HomeFix.serviceOn("x.y/.Z:de.firefree.launcher/de.firefree.launcher.HomeService", 1, p, c);
        assert !HomeFix.serviceOn("de.firefree.launcher/.HomeService", 0, p, c);
        assert !HomeFix.serviceOn(null, 1, p, c);
        assert !HomeFix.serviceOn("", 1, p, c);
        assert !HomeFix.serviceOn("x.y/.Z:de.firefree.launcher/.Other", 1, p, c);
        assert !HomeFix.serviceOn("de.firefree.launcher.x/.HomeService", 1, p, c);
        assert HomeFix.versionChanged(0, 3) && HomeFix.versionChanged(2, 3) && !HomeFix.versionChanged(3, 3);
        long d = HomeFix.SNOOZE_MS;
        assert !HomeFix.show(true, true, 0, 100);
        assert HomeFix.show(false, false, 0, 100);
        assert !HomeFix.show(false, false, 100, 100 + d - 1);
        assert HomeFix.show(false, false, 100, 100 + d);
        assert HomeFix.show(false, true, 100, 101);
        assert HomeFix.show(false, false, 500, 100); // clock went backwards: do not stay snoozed
    }
}
