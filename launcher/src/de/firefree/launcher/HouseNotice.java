package de.firefree.launcher;

import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import java.util.ArrayDeque;

/** What happens in the house, for some seconds at the top right over films and apps; subtitles are far below. The door bell goes first, with the camera's picture. */
final class HouseNotice {
    private static final int SHOW_MS = 7000, RING_MS = 20_000, MOST = 3;

    private final Handler h = new Handler(Looper.getMainLooper());
    private final ArrayDeque<HomeNet.News> wait = new ArrayDeque<>();
    private final Notice notice;
    private final HomeNews news;
    private final Jf jf;
    private HomeNet.News now;

    HouseNotice(HomeService s) {
        notice = new Notice(s, 56); // below the kitchen timer
        jf = new Jf(s);
        PowerManager pm = (PowerManager) s.getSystemService(android.content.Context.POWER_SERVICE);
        news = new HomeNews(jf, pm::isInteractive, n -> h.post(() -> add(n)));
    }

    private void add(HomeNet.News n) {
        if (!n.ring) {
            while (wait.size() >= MOST) wait.poll(); // only the newest are worth reading
            wait.add(n);
            if (now == null) next.run();
            return;
        }
        wait.addFirst(n);
        h.removeCallbacks(next);
        next.run();
    }

    private final Runnable next = this::next;

    private void next() {
        notice.hide();
        HomeNet.News n = now = wait.poll();
        if (n == null) return;
        notice.show(n.text, n.ring);
        h.postDelayed(next, n.ring ? RING_MS : SHOW_MS);
        if (n.bild) new Thread(() -> {
            android.graphics.Bitmap b = HomeNews.picture(jf, n.nr, 640);
            h.post(() -> { if (now == n) notice.picture(b); });
        }, "ff-home-pic").start();
    }

    void close() {
        news.close();
        h.removeCallbacksAndMessages(null);
        wait.clear();
        now = null;
        notice.hide();
    }
}
