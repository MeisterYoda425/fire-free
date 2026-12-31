package de.firefree.launcher;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Handler;
import android.os.Looper;
import android.util.LruCache;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Arrays;
import java.util.Comparator;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Image loader: memory LRU + disk cache, RGB_565 decode (cards), 3 worker threads. */
final class Img {
    static final LruCache<String, Bitmap> MEM = new LruCache<String, Bitmap>(Trim.cap(Runtime.getRuntime().maxMemory())) {
        @Override protected int sizeOf(String k, Bitmap b) { return b.getByteCount(); }
    };
    // Background priority: decoding must never steal CPU from the UI thread's animations.
    static final ExecutorService POOL = Executors.newFixedThreadPool(3, r -> new Thread(() -> {
        android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_BACKGROUND);
        r.run();
    }));
    static final ExecutorService PREVIEW = Executors.newSingleThreadExecutor(r -> new Thread(r, "ff-preview")); // BlurHash previews never wait behind downloads
    static final Handler MAIN = new Handler(Looper.getMainLooper());
    static final int MAX_DISK_FILES = 400; // shortcut: count-based trim, enough for a home screen's worth of art

    static volatile boolean hidden; // nobody looks (Trim): nothing is cached in memory, nothing prefetched

    interface Done { void on(Bitmap b); }

    /**
     * Hero backdrop, the same as the player's: cropped to the content (no black bars), with a soft left fade for the text
     * column, a bottom fade into the black page and a light shade under the header, all baked into one bitmap.
     */
    static Bitmap heroScrim(Bitmap src, int w, int h) {
        Bitmap out = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888);
        android.graphics.Canvas c = new android.graphics.Canvas(out);
        android.graphics.Rect r = content(src);
        float s = Math.max(w / (float) r.width(), h / (float) r.height());
        float dw = r.width() * s, dh = r.height() * s;
        float top = (h - dh) * .28f; // a little above the middle: faces
        c.drawBitmap(src, r, new android.graphics.RectF((w - dw) / 2, top, (w + dw) / 2, top + dh),
                new android.graphics.Paint(android.graphics.Paint.FILTER_BITMAP_FLAG));
        // how bright is the picture where the text sits (left half, lower 60 %)? bright art gets a darker scrim
        int[] each = new int[192];
        long all = 0, end = 0; // end: where the line with year and genres ends, often far brighter than the edge
        for (int yy = 0; yy < 12; yy++) for (int xx = 0; xx < 16; xx++) {
            int p = out.getPixel(Math.min(w - 1, (int) (w * .56f * (xx + .5f) / 16f)), Math.min(h - 1, (int) (h * (.4f + .55f * (yy + .5f) / 12f))));
            int l = (((p >> 16) & 255) * 299 + ((p >> 8) & 255) * 587 + (p & 255) * 114) / 1000;
            all += l;
            each[yy * 16 + xx] = l;
            if (xx >= 8) end += l;
        }
        java.util.Arrays.sort(each);
        long top24 = 0; // the brightest eighth: a face or a lamp under the text in an otherwise dark picture
        for (int i = 168; i < 192; i++) top24 += each[i];
        float lum = Math.max(.7f * top24 / (24 * 255f), Math.max(all / (192 * 255f), end / (96 * 255f)));
        float t = Math.max(0f, Math.min(1f, (lum - .18f) / .30f)); // 0 = dark picture, 1 = strongest
        android.graphics.Paint g = new android.graphics.Paint();
        g.setDither(true);
        // left fade; on bright art it stays dark to the end of the text column and runs out slowly, without an edge
        g.setShader(new android.graphics.LinearGradient(0, 0, w, 0,
                new int[] {black(lerp(.55f, .90f, t)), black(lerp(.18f, .78f, t)), black(lerp(0f, .64f, t)), black(lerp(0f, .28f, t)), 0x00000000},
                new float[] {0f, lerp(.30f, .36f, t), .52f, .70f, .88f}, android.graphics.Shader.TileMode.CLAMP));
        c.drawRect(0, 0, w, h, g);
        // bottom fade into the black page
        g.setShader(new android.graphics.LinearGradient(0, h, 0, h * (1f - lerp(.32f, .40f, t)),
                new int[] {0xFF000000, black(lerp(.55f, .70f, t)), 0x00000000},
                new float[] {0f, .12f / lerp(.32f, .40f, t), 1f}, android.graphics.Shader.TileMode.CLAMP));
        c.drawRect(0, h * (1f - lerp(.32f, .40f, t)), w, h, g);
        float th = h * .16f;
        g.setShader(new android.graphics.LinearGradient(0, 0, 0, th, TOP_SHADE, null, android.graphics.Shader.TileMode.CLAMP));
        c.drawRect(0, 0, w, th, g);
        calm(out, c, .085f, .30f); // behind data rate, weather and clock
        calm(out, c, .697f, .44f); // behind the dots of the wheel
        return out;
    }

    /** Darkens softly over the full width around the height `y` (and on to the nearer edge), as far as small white things at the right need it; gone at `end`. Dark art keeps its look. */
    private static void calm(Bitmap out, android.graphics.Canvas c, float y, float end) {
        int w = out.getWidth(), h = out.getHeight();
        float light = 0;
        for (int xx = 0; xx < 8; xx++) { // the brightest of eight columns
            float sum = 0;
            for (int yy = 0; yy < 6; yy++) {
                int p = out.getPixel((int) (w * (.74f + .26f * (xx + .5f) / 8f)), (int) (h * (y - .03f + .01f * (yy + .5f))));
                sum += ((p >> 16) & 255) * .299f + ((p >> 8) & 255) * .587f + (p & 255) * .114f;
            }
            light = Math.max(light, sum / (6 * 255f));
        }
        float a = Geom.veil(light, .35f);
        if (a == 0f) return;
        android.graphics.Paint g = new android.graphics.Paint();
        g.setDither(true);
        g.setShader(new android.graphics.LinearGradient(0, h * y, 0, h * end, new int[] {black(a), black(a * .92f), black(a * .5f), black(a * .12f), 0x00000000},
                new float[] {0f, .2f, .55f, .85f, 1f}, android.graphics.Shader.TileMode.CLAMP));
        c.drawRect(0, end > y ? 0 : h * end, w, end > y ? h * end : h, g);
    }

    private static float lerp(float a, float b, float t) { return a + (b - a) * t; }
    private static int black(float a) { return ((int) (Math.max(0f, Math.min(1f, a)) * 255) << 24); }

    /** Top-bar shade: ~70 % black on the icons' centre line, gone by 160 dp; evenly spaced, eased stops. */
    static final int[] TOP_SHADE = {0x8C000000, 0x66000000, 0x3A000000, 0x14000000, 0x00000000};

    /**
     * The picture without black bars: edge rows/columns are cut while every sampled pixel in them is near black.
     * At most 12 % per side, so a dark scene is never mistaken for a bar.
     */
    static android.graphics.Rect content(Bitmap b) {
        int w = b.getWidth(), h = b.getHeight(), l = 0, t = 0, r = w, btm = h;
        while (t < h * .12f && dark(b, t, true)) t++;
        while (btm > h * .88f && dark(b, btm - 1, true)) btm--;
        while (l < w * .12f && dark(b, l, false)) l++;
        while (r > w * .88f && dark(b, r - 1, false)) r--;
        return new android.graphics.Rect(l, t, r, btm);
    }

    /** True if row (or column) `i` is black: 32 samples along it, none brighter than 18/255. */
    static boolean dark(Bitmap b, int i, boolean row) {
        int n = row ? b.getWidth() : b.getHeight();
        for (int k = 0; k < 32; k++) {
            int p = row ? b.getPixel(k * (n - 1) / 31, i) : b.getPixel(i, k * (n - 1) / 31);
            if (((p >> 16) & 255) > 18 || ((p >> 8) & 255) > 18 || (p & 255) > 18) return false;
        }
        return true;
    }

    /** Rounded card image: BlurHash preview at once, then the real image crossfades in. */
    static void into(RoundImage v, Jf.Pic pic) {
        String url = pic.url;
        v.setTag(url);
        v.hash = pic.hash;
        Bitmap hit = MEM.get(url);
        if (hit != null) { v.set(hit, false); return; }
        v.set(null, false);
        Bitmap blurHit = pic.hash == null ? null : BLURS.get(pic.hash);
        if (blurHit != null) v.set(blurHit, false);
        else if (pic.hash != null) PREVIEW.execute(() -> {
            Bitmap bl = blur(pic.hash);
            MAIN.post(() -> { if (bl != null && url.equals(v.getTag()) && v.cur == null) v.set(bl, false); });
        });
        get(v.getContext(), url, b -> {
            if (b != null && url.equals(v.getTag())) v.set(b, v.cur != null);
        });
    }

    /** Like into, but nothing is loaded until reload: the card shows its preview (if decoded before) or a dark tile. */
    static void later(RoundImage v, Jf.Pic pic) {
        v.setTag(pic.url);
        v.hash = pic.hash;
        Bitmap hit = MEM.get(pic.url);
        v.set(hit != null ? hit : pic.hash == null ? null : BLURS.get(pic.hash), false);
        v.released = hit == null;
    }

    /** Brings a released picture back (crossfade from the preview). Cheap when there is nothing to do. */
    static void reload(RoundImage v) {
        if (!v.released || v.loading || !(v.getTag() instanceof String)) return;
        String url = (String) v.getTag();
        Bitmap hit = MEM.get(url);
        if (hit != null) { v.set(hit, false); return; }
        v.loading = true;
        if (v.cur == null && v.hash != null) PREVIEW.execute(() -> {
            Bitmap bl = blur(v.hash);
            MAIN.post(() -> { if (bl != null && url.equals(v.getTag()) && v.cur == null) { v.set(bl, false); v.released = true; } });
        });
        get(v.getContext(), url, b -> {
            v.loading = false;
            if (!url.equals(v.getTag()) || !v.released) return;
            if (b != null) v.set(b, v.cur != null); else v.released = false; // no such picture: not asked for again on every scroll step
        });
    }

    /** Backdrop with heroScrim, downloaded and baked off the main thread, kept in the memory cache as "<url>|s"; nothing happens without a picture. */
    static void baked(Context c, Jf.Pic p, Done done) {
        String k = p.url + "|s";
        Bitmap hit = MEM.get(k);
        if (hit != null) { done.on(hit); return; }
        Context app = c.getApplicationContext();
        POOL.execute(() -> {
            Bitmap b = load(app, p.url, true);
            if (b == null) return;
            Bitmap out = heroScrim(b, 1280, 720);
            out.prepareToDraw();
            if (!hidden) MEM.put(k, out);
            MEM.remove(p.url); // the plain picture is on disk
            MAIN.post(() -> done.on(out));
        });
    }

    /** Loads into memory/disk cache only, so the next backdrop is ready before it is shown. */
    static void prefetch(Context c, String url) { if (!hidden) get(c, url, b -> {}); }

    // ---- BlurHash decoder (https://blurha.sh), 32x20 output, cached by hash.
    static final LruCache<String, Bitmap> BLURS = new LruCache<>(200);
    static final String B83 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz#$%*+,-.:;=?@[]^_{|}~";

    static Bitmap blur(String hash) {
        if (hash == null || hash.length() < 6) return null;
        Bitmap hit = BLURS.get(hash);
        if (hit != null) return hit;
        try {
            int size = b83(hash, 0, 1), ny = size / 9 + 1, nx = size % 9 + 1;
            if (hash.length() != 4 + 2 * nx * ny) return null;
            float maxAc = (b83(hash, 1, 2) + 1) / 166f;
            float[][] col = new float[nx * ny][];
            int dc = b83(hash, 2, 6);
            col[0] = new float[] {toLinear(dc >> 16), toLinear((dc >> 8) & 255), toLinear(dc & 255)};
            for (int i = 1; i < col.length; i++) {
                int v = b83(hash, 4 + i * 2, 6 + i * 2);
                col[i] = new float[] {signPow((v / 361 - 9) / 9f) * maxAc, signPow((v / 19 % 19 - 9) / 9f) * maxAc, signPow((v % 19 - 9) / 9f) * maxAc};
            }
            int w = 32, h = 20;
            int[] px = new int[w * h];
            for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) {
                float r = 0, g = 0, b = 0;
                for (int j = 0; j < ny; j++) for (int i = 0; i < nx; i++) {
                    float basis = (float) (Math.cos(Math.PI * x * i / w) * Math.cos(Math.PI * y * j / h));
                    float[] c = col[i + j * nx];
                    r += c[0] * basis; g += c[1] * basis; b += c[2] * basis;
                }
                px[x + y * w] = 0xFF000000 | (toSrgb(r) << 16) | (toSrgb(g) << 8) | toSrgb(b);
            }
            Bitmap out = Bitmap.createBitmap(px, w, h, Bitmap.Config.ARGB_8888);
            BLURS.put(hash, out);
            return out;
        } catch (Exception e) {
            return null;
        }
    }

    static int b83(String s, int from, int to) {
        int v = 0;
        for (int i = from; i < to; i++) v = v * 83 + B83.indexOf(s.charAt(i));
        return v;
    }

    static float toLinear(int c) { float x = c / 255f; return x <= .04045f ? x / 12.92f : (float) Math.pow((x + .055f) / 1.055f, 2.4f); }

    static int toSrgb(float v) {
        float x = Math.max(0f, Math.min(1f, v));
        return (int) (x <= .0031308f ? x * 12.92f * 255 + .5f : (1.055f * Math.pow(x, 1 / 2.4f) - .055f) * 255 + .5f);
    }

    static float signPow(float v) { return Math.copySign(v * v, v); }

    static void get(Context c, String url, Done done) {
        Bitmap hit = MEM.get(url);
        if (hit != null) { done.on(hit); return; }
        Context app = c.getApplicationContext();
        POOL.execute(() -> {
            Bitmap b = load(app, url, url.contains("/Images/Logo")); // logos need alpha
            if (b != null && !hidden) MEM.put(url, b);
            MAIN.post(() -> done.on(b));
        });
    }

    /** full: 32 bit; with 16 bit a dark full-screen picture shows steps. */
    /** To the GPU now, not with the first frame that shows it, in the middle of a glide. `full` ones are only baked into others. */
    private static Bitmap early(Bitmap b, boolean full) { if (b != null && !full) b.prepareToDraw(); return b; }

    static Bitmap load(Context c, String url, boolean full) {
        File dir = new File(c.getCacheDir(), "img");
        File f = new File(dir, sha1(url)); // a 32-bit hashCode could map two images to one file
        BitmapFactory.Options o = new BitmapFactory.Options();
        o.inPreferredConfig = full ? Bitmap.Config.ARGB_8888 : Bitmap.Config.RGB_565;
        if (f.exists()) {
            Bitmap b = BitmapFactory.decodeFile(f.getPath(), o);
            if (b != null) return early(b, full);
        }
        byte[] data = null;
        for (int go = 0; data == null && go < 2; go++) try { // a network error or a busy server: once more
            if (go > 0) Thread.sleep(700);
            HttpURLConnection con = (HttpURLConnection) new URL(url).openConnection();
            con.setConnectTimeout(4000);
            con.setReadTimeout(8000);
            int code = con.getResponseCode();
            if (code != 200) { con.disconnect(); if (code < 500) return null; continue; }
            try (InputStream in = con.getInputStream()) { data = Jf.readAll(in); }
        } catch (Exception ignored) {}
        if (data == null) return null;
        try { // a failure to store it must not lose the picture
            dir.mkdirs();
            File tmp = File.createTempFile("img", null, dir); // Java wants 3 letters or more; // a second thread (or a start after a power cut) must never read half a picture
            try {
                try (FileOutputStream out = new FileOutputStream(tmp)) { out.write(data); }
                tmp.renameTo(f);
            } finally { tmp.delete(); }
            trim(dir);
        } catch (Exception e) { // disk full, or files came and went while sorting: the next one tidies up
            android.util.Log.w("FireFree", "picture not stored: " + e.getClass().getSimpleName());
        }
        return early(BitmapFactory.decodeByteArray(data, 0, data.length, o), full);
    }

    static String sha1(String s) {
        try {
            StringBuilder b = new StringBuilder();
            for (byte x : java.security.MessageDigest.getInstance("SHA-1").digest(s.getBytes(java.nio.charset.StandardCharsets.UTF_8)))
                b.append(String.format("%02x", x));
            return b.toString();
        } catch (Exception e) {
            return Integer.toHexString(s.hashCode()) + "_" + s.length();
        }
    }

    static synchronized void trim(File dir) {
        File[] files = dir.listFiles();
        if (files == null || files.length <= MAX_DISK_FILES) return;
        Arrays.sort(files, Comparator.comparingLong(File::lastModified));
        for (int i = 0; i < files.length - MAX_DISK_FILES; i++) files[i].delete();
    }
}
