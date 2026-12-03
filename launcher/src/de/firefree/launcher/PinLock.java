package de.firefree.launcher;

import java.security.MessageDigest;
import java.security.SecureRandom;
import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.PBEKeySpec;

/**
 * PIN check with a per-install salt (PBKDF2), a wait after too many wrong tries, and migration of the old unsalted SHA-1.
 * Pure logic: storage and clock are injected, so the self-test runs on a plain JVM.
 * Wait: counted on the monotonic clock (SystemClock.elapsedRealtime), which only restarts at boot. A reboot therefore
 * starts the full wait again from boot instead of trusting the wall clock the user could change.
 */
final class PinLock {
    interface Store { String get(String k); void put(String k, String v); void remove(String k); }
    interface Clock { long elapsed(); long boot(); } // ms monotonic since boot; boot counter (changes at every restart)

    static final int TRIES = 5;
    static final long WAIT_MS = 60_000;
    static final int ITER = 20_000;

    final Store st;
    final Clock clock;


    interface Legacy { String sha1(String s); }
    final Legacy old;

    PinLock(Store s, Clock c, Legacy l) { st = s; clock = c; old = l; }

    boolean has() { return st.get("pin") != null; }

    void set(String pin) {
        byte[] salt = new byte[16];
        new SecureRandom().nextBytes(salt);
        st.put("pin", "v2$" + ITER + "$" + hex(salt) + "$" + hex(kdf(pin, salt, ITER)));
        reset();
    }

    void clear() { st.remove("pin"); reset(); }

    /** Seconds still to wait (0 = free to try). */
    int waitSeconds() {
        long until = lng("lockUntil"), now = clock.elapsed();
        if (until == 0) return 0;
        if (lng("lockBoot") != clock.boot() || now < lng("lockAt")) { // device restarted since: the wait runs from boot
            until = WAIT_MS;
            st.put("lockUntil", String.valueOf(until));
            st.put("lockBoot", String.valueOf(clock.boot()));
            st.put("lockAt", "0");
        }
        long left = until - now;
        if (left <= 0) { st.remove("lockUntil"); st.remove("lockBoot"); st.remove("lockAt"); return 0; }
        return (int) ((left + 999) / 1000);
    }

    /** True if the PIN is right. Wrong tries are counted; the 5th starts the wait. Throws nothing; call waitSeconds() first. */
    boolean check(String pin) {
        if (waitSeconds() > 0) return false;
        String s = st.get("pin");
        boolean ok = false;
        if (s != null && s.startsWith("v2$")) {
            String[] p = s.split("[$]");
            int it = Integer.parseInt(p[1]);
            ok = MessageDigest.isEqual(hex(kdf(pin, unhex(p[2]), it)).getBytes(), p[3].getBytes());
        } else if (s != null) {
            ok = MessageDigest.isEqual(old.sha1("ff|" + pin).getBytes(), s.getBytes());
            if (ok) set(pin); // migrate on the next correct entry
        }
        if (ok) { reset(); return true; }
        int n = (int) lng("fails") + 1;
        if (n >= TRIES) {
            st.put("fails", "0");
            long now = clock.elapsed();
            st.put("lockUntil", String.valueOf(now + WAIT_MS));
            st.put("lockBoot", String.valueOf(clock.boot()));
            st.put("lockAt", String.valueOf(now));
        } else st.put("fails", String.valueOf(n));
        return false;
    }

    void reset() { st.remove("fails"); st.remove("lockUntil"); st.remove("lockBoot"); st.remove("lockAt"); }

    long lng(String k) { try { String v = st.get(k); return v == null ? 0 : Long.parseLong(v); } catch (Exception e) { return 0; } }

    static byte[] kdf(String pin, byte[] salt, int iter) {
        try {
            return SecretKeyFactory.getInstance("PBKDF2WithHmacSHA1").generateSecret(new PBEKeySpec(pin.toCharArray(), salt, iter, 160)).getEncoded();
        } catch (Exception e) { throw new IllegalStateException(e); }
    }

    static String hex(byte[] b) { StringBuilder s = new StringBuilder(); for (byte x : b) s.append(String.format("%02x", x)); return s.toString(); }
    static byte[] unhex(String h) { byte[] b = new byte[h.length() / 2]; for (int i = 0; i < b.length; i++) b[i] = (byte) Integer.parseInt(h.substring(2 * i, 2 * i + 2), 16); return b; }

    // ---- self-test: java -ea -cp <dir> de.firefree.launcher.PinLock
    public static void main(String[] a) throws Exception {
        java.util.Map<String, String> m = new java.util.HashMap<>();
        long[] t = {1000}, boot = {7};
        Store s = new Store() {
            public String get(String k) { return m.get(k); }
            public void put(String k, String v) { m.put(k, v); }
            public void remove(String k) { m.remove(k); }
        };
        Legacy sha = x -> { try { return hex(MessageDigest.getInstance("SHA-1").digest(x.getBytes("UTF-8"))); } catch (Exception e) { throw new RuntimeException(e); } };
        PinLock p = new PinLock(s, new Clock() { public long elapsed() { return t[0]; } public long boot() { return boot[0]; } }, sha);
        p.set("1234");
        assert m.get("pin").startsWith("v2$") && p.check("1234");
        String salt1 = m.get("pin").split("[$]")[2];
        p.set("1234");
        assert !salt1.equals(m.get("pin").split("[$]")[2]) : "salt per set";
        for (int i = 0; i < 4; i++) { assert !p.check("0000"); assert p.waitSeconds() == 0; }
        assert !p.check("0000"); // 5th wrong
        assert p.waitSeconds() == 60;
        assert !p.check("1234") : "right PIN refused while waiting";
        t[0] += 30_000; assert p.waitSeconds() == 30;
        // restart in the middle of the wait (monotonic clock back to small): full wait again from boot
        t[0] = 5_000; boot[0] = 8; assert p.waitSeconds() == 55 : p.waitSeconds();
        t[0] = 70_000; assert p.waitSeconds() == 0 && p.check("1234");
        assert m.get("fails") == null;
        // legacy migration
        m.clear();
        m.put("pin", sha.sha1("ff|4711"));
        assert !p.check("0000") && m.get("pin").length() == 40;
        assert p.check("4711") && m.get("pin").startsWith("v2$");
        assert p.check("4711");
        // wait is not left behind by clear
        for (int i = 0; i < 5; i++) p.check("1");
        p.clear(); assert p.waitSeconds() == 0 && !p.has();
        System.out.println("PinLock OK");
    }
}
