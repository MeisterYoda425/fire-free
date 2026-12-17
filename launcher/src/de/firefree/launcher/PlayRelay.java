package de.firefree.launcher;

import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import java.util.Locale;

/**
 * The Fire Free Player (other signing key) cannot start its own screen from the background on Android 10+; the home app can.
 * The player sends an explicit broadcast with a PendingIntent of its own; the system fills in that PendingIntent's creator package, so it
 * proves who sent this (another app cannot forge it). Only a plain item id and a start position are accepted, then the player's public
 * OPEN intent (extras id, play, startTicks) is started. Never carries or logs a token.
 */
public final class PlayRelay extends BroadcastReceiver {
    static final String ACTION = "de.firefree.launcher.PLAY", PLAYER = "de.firefree.player", OPEN = "de.firefree.player.OPEN";

    @Override public void onReceive(Context c, Intent i) {
        try {
            if (i == null || !ACTION.equals(i.getAction())) return;
            PendingIntent auth = i.getParcelableExtra("auth");
            if (auth == null || !PLAYER.equals(auth.getCreatorPackage())) return;
            String id = PlayRelayCheck.id(i.getStringExtra("id"));
            if (id == null) return;
            c.startActivity(new Intent(OPEN).setPackage(PLAYER).putExtra("id", id).putExtra("play", true)
                    .putExtra("startTicks", PlayRelayCheck.ticks(i.getLongExtra("startTicks", 0))).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        } catch (Exception ignored) { /* a foreign or damaged broadcast is dropped */ }
    }


}

/** Second class in this file (a nested one would drag the Android base class into the plain-JVM test). */
final class PlayRelayCheck {
        static final long MAX_TICKS = 3L * 24 * 3600 * 10_000_000L;

        static String id(String s) {
            if (s == null || s.length() != 32) return null;
            s = s.toLowerCase(Locale.ROOT);
            for (int i = 0; i < 32; i++) if (Character.digit(s.charAt(i), 16) < 0 || s.charAt(i) > 'f') return null;
            return s;
        }

        static long ticks(long t) { return Math.max(0, Math.min(MAX_TICKS, t)); }

        public static void main(String[] a) {
            assert "0123456789abcdef0123456789abcdef".equals(id("0123456789ABCDEF0123456789abcdef"));
            assert id(null) == null && id("") == null && id("01234567-89ab-cdef-0123-456789abcdef") == null
                    && id("0123456789abcdef0123456789abcdeg") == null && id("../../0123456789abcdef0123456789a") == null;
            assert ticks(-1) == 0 && ticks(5) == 5 && ticks(Long.MAX_VALUE) == MAX_TICKS;
            System.out.println("PlayRelay: OK");
        }
    }
