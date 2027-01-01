package de.firefree.launcher;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;

/** Listens for what happens in the house (door bell, chosen devices) while somebody is there. The launcher and the player have the same file. */
final class HomeNews {
    private volatile boolean closed;
    private final Jf jf;

    /** `show` runs on a background thread. */
    HomeNews(Jf jf, BooleanSupplier awake, Consumer<HomeNet.News> show) {
        this.jf = jf;
        Thread t = new Thread(() -> listen(awake, show), "ff-home-news");
        t.setDaemon(true);
        t.start();
    }

    void close() { closed = true; }

    private void listen(BooleanSupplier awake, Consumer<HomeNet.News> show) {
        HomeNet net = null;
        long stand = -1, asked = 0, heard = 0;
        int bad = 0;
        while (!closed) {
            try { Thread.sleep(4000L << bad); } catch (InterruptedException e) { return; }
            long now = System.currentTimeMillis();
            if (Math.abs(now - heard) > 60_000) stand = -1; // was away: old news are none
            if (closed || !awake.getAsBoolean()) continue;
            if (!HomeNet.on) {
                if (Math.abs(now - asked) > 600_000) { asked = now; HomeNet.check(jf, () -> {}); }
                continue;
            }
            try {
                HomeNet to = HomeNet.of(jf);
                if (net == null || !net.at.equals(to.at)) { net = to; stand = -1; }
                HomeNet.Newer r = net.news(stand);
                stand = r.stand;
                heard = now;
                bad = 0;
                for (HomeNet.News n : r.list) if (!closed) show.accept(n);
            } catch (Exception e) {
                if (e instanceof HomeNet.Refused && ((HomeNet.Refused) e).code == 403) HomeNet.on = false; // no longer for this user
                bad = Math.min(3, bad + 1);
            }
        }
    }

    /** The picture of the camera, about `width` px wide, or null. Not on the main thread. */
    static Bitmap picture(Jf jf, long nr, int width) {
        try {
            return decode(HomeNet.of(jf).picture(nr), width);
        } catch (Exception | OutOfMemoryError none) { return null; }
    }

    static Bitmap decode(byte[] b, int width) {
        BitmapFactory.Options o = new BitmapFactory.Options();
        o.inJustDecodeBounds = true;
        BitmapFactory.decodeByteArray(b, 0, b.length, o);
        o.inJustDecodeBounds = false;
        for (o.inSampleSize = 1; o.outWidth / (o.inSampleSize * 2) >= width; ) o.inSampleSize *= 2;
        return BitmapFactory.decodeByteArray(b, 0, b.length, o);
    }
}
