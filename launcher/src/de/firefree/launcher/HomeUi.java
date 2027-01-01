package de.firefree.launcher;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.Intent;
import android.graphics.drawable.Drawable;
import android.view.View;

/** What HomePage needs of this app. The player has its own. */
final class HomeUi {
    private HomeUi() {}

    static int u(float v) { return Look.u(v); }
    static float unit() { return Look.u(1000) / 1000f; }
    static HomeDraw draw() { return new HomeDraw(unit(), Look.REGULAR, Look.MEDIUM, Look.BOLD); }
    static Drawable box(int color, float radius) { return Look.box(color, radius); }
    static void glideY(View v, int to) { Glide.y(v, to); }
    static int endY(View v) { return Glide.endY(v); }
    /** The page opens or closes; here MainActivity stops trailer and music itself. */
    static void cover(boolean on) {}
    static boolean metered(Activity a) { return false; }              // this and the next two: only a phone
    static Drawable fade() { return null; }
    static View back(Activity a, Runnable go) { return new View(a); }

    /** The live picture runs in the player, which has the decoder for it. false = no player, or one that does not know it yet. */
    static boolean live(Activity a, String camera) {
        try {
            a.startActivity(new Intent("de.firefree.player.KAMERA").setPackage(MediaApp.FIREFREE).putExtra("kamera", camera)
                    .putExtra("auth", PendingIntent.getBroadcast(a, 0, new Intent("de.firefree.launcher.AUTH").setPackage(a.getPackageName()), PendingIntent.FLAG_IMMUTABLE))); // proves the sender
            return true;
        } catch (RuntimeException none) { return false; }
    }
}
