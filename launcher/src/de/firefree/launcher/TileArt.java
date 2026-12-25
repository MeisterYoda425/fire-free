package de.firefree.launcher;

/**
 * Pure arithmetic for sizes, decided from the real screen (no Android; self-test:
 * java -ea -cp ... de.firefree.launcher.TileArt). Fire TV sticks differ in density (213/320 dpi at 720p/1080p) and some
 * report a dp width far from the 960 dp the layout is designed for.
 */
final class TileArt {
    private TileArt() {}

    static final int DESIGN_DP = 960; // 1080p at 320 dpi, the reference the layout was drawn for
    static final int[] BUCKETS = {160, 213, 240, 320, 480, 640}; // mdpi .. xxxhdpi

    /** Density to run with: the device's own when its dp width is within 8 % of 960 dp (or absurd), else the one that gives 960 dp. */
    static int designDpi(int widthPx, int heightPx, int dpi) {
        int w = Math.max(widthPx, heightPx);
        if (w <= 0 || dpi <= 0) return dpi;
        double dpw = w * 160.0 / dpi;
        if (dpw < 400 || dpw > 4000 || Math.abs(dpw / DESIGN_DP - 1) <= .08) return dpi;
        return (int) Math.round(w * 160.0 / DESIGN_DP);
    }

    static int bucket(double dpi) {
        for (int b : BUCKETS) if (b >= dpi) return b;
        return BUCKETS[BUCKETS.length - 1];
    }

    /** Density to request for a 320 dp wide TV banner so it has at least 1.33x the tile's pixels (sharp, but no 4x decode on a small stick). */
    static int bannerDpi(int tileWpx) { return bucket(tileWpx * .75); }

    /** Banner aspect close enough to 16:9 to fill the tile (crops at most ~15 %); anything else is shown whole on a backing colour. */
    static boolean fillsTile(int bw, int bh) {
        double r = bw / (double) bh;
        return r >= 1.5 && r <= 2.1;
    }

    /** {l, t, r, b} of the banner in a w x h tile: fills (crop) when its aspect is near 16:9, else fits whole. Never stretches. */
    static int[] bannerRect(int bw, int bh, int w, int h) {
        double s = fillsTile(bw, bh) ? Math.max(w / (double) bw, h / (double) bh) : Math.min(w / (double) bw, h / (double) bh);
        int dw = (int) Math.round(bw * s), dh = (int) Math.round(bh * s);
        return new int[] {(w - dw) / 2, (h - dh) / 2, (w - dw) / 2 + dw, (h - dh) / 2 + dh};
    }

    /**
     * A banner that would look worse than the icon tile: wrong aspect, tiny, mostly transparent , nearly empty, or on a light flat plate. `clear` = share of transparent pixels, `content` = share of opaque pixels that differ from the edge colour,
     * `lightFlat` = the edge is one light colour. `nativeW` = real bitmap width in px (0 = vector/unknown).
     */
    static boolean badBanner(int bw, int bh, int nativeW, double clear, double content, boolean lightFlat) {
        if (bw <= 0 || bh <= 0 || !fillsTile(bw, bh)) return true;
        if (nativeW > 0 && nativeW < 120) return true;
        if (clear > .5 || content < .04) return true;
        return lightFlat; // a white plate glares beside the dark tiles
    }

    /** The brightest grey around a banner's edge if it stands on dark or middle grey (also a gradient), else 0. */
    static int greyEdge(int[] edge) {
        int n = 0, r = 0, g = 0, b = 0;
        for (int p : edge) {
            int pr = p >> 16 & 255, pg = p >> 8 & 255, pb = p & 255, lo = Math.min(pr, Math.min(pg, pb)), hi = Math.max(pr, Math.max(pg, pb));
            if (hi - lo > 40 || hi > 140) continue;
            n++;
            r = Math.max(r, pr); g = Math.max(g, pg); b = Math.max(b, pb);
        }
        return n > edge.length * .95 ? r << 16 | g << 8 | b : 0;
    }

    /** Takes that grey out of a pixel: grey turns black, white stays white. */
    static int onBlack(int p, int grey) {
        int out = p & 0xFF000000;
        for (int s = 0; s <= 16; s += 8) {
            int f = grey >> s & 255;
            out |= Math.max(0, ((p >> s & 255) - f) * 255 / (255 - f)) << s;
        }
        return out;
    }

    /** How far a symbol of this brightness goes towards white to be seen on black (0 = stays). */
    static float lift(int bright) { return bright >= 150 ? 0 : (170f - bright) / (255 - bright); }

    /** A pixel of an icon made for white paper, for a dark tile. take: the white itself is taken out (as clear as it was white). Dark grey becomes white. */
    static int offWhite(int p, boolean take) {
        int a = p >>> 24, r = p >> 16 & 255, g = p >> 8 & 255, b = p & 255, lo = Math.min(r, Math.min(g, b)), hi = Math.max(r, Math.max(g, b));
        if (take && lo > 0) {
            int k = 255 - lo; // p = colour * k + white * (1 - k)
            if (k < 8) return 0;
            r = (r - lo) * 255 / k; g = (g - lo) * 255 / k; b = (b - lo) * 255 / k;
            a = a * k / 255;
            hi = (hi - lo) * 255 / k;
            lo = 0;
        }
        return hi - lo < 60 && hi < 130 ? a << 24 | 0xFFFFFF : a << 24 | r << 16 | g << 8 | b;
    }

    /** {l, t, r, b} of an sw x sh image fitted whole (aspect kept) into a box x box square centred in a w x h tile. */
    static int[] fitRect(int sw, int sh, int box, int w, int h) {
        if (sw <= 0 || sh <= 0) { sw = 1; sh = 1; }
        double s = box / (double) Math.max(sw, sh);
        int dw = (int) Math.round(sw * s), dh = (int) Math.round(sh * s);
        return new int[] {(w - dw) / 2, (h - dh) / 2, (w - dw) / 2 + dw, (h - dh) / 2 + dh};
    }

    public static void main(String[] a) {
        // 720p @213 dpi (1.33), 1080p @320 (2.0), 4K @640 (4.0) and a 1080p stick on 240 dpi: all land on one tile size in dp
        int[][] screens = {{1280, 720, 213}, {1920, 1080, 320}, {3840, 2160, 640}, {1920, 1080, 240}, {1920, 1080, 160}, {3840, 2160, 320}};
        for (int[] s : screens) {
            int dpi = designDpi(s[0], s[1], s[2]);
            float dens = dpi / 160f;
            assert Math.abs(s[0] / dens - 960) < 12 : s[0] / dens;
        }
        assert designDpi(1920, 1080, 320) == 320; // the reference stays untouched
        assert designDpi(1280, 720, 240) == 213 : designDpi(1280, 720, 240); // 853 dp -> 960 dp
        assert designDpi(1920, 1080, 280) == 320 && designDpi(1920, 1080, 340) == 340; // within 8 %: keep
        assert designDpi(0, 0, 320) == 320 && designDpi(800, 480, 0) == 0;
        // decode densities
        assert bannerDpi(288) == 240 : bannerDpi(288); // 1080p tile
        assert bannerDpi(192) == 160 && bannerDpi(576) == 480 && bannerDpi(5000) == 640;
        // aspect: 16:9 and 2:1 fill, square / 4:3 / 3:1 stay whole
        assert fillsTile(320, 180) && fillsTile(400, 200) && !fillsTile(256, 256) && !fillsTile(320, 240) && !fillsTile(600, 200);
        assert greyEdge(new int[] {0xFF555B66, 0xFF50555F}) == 0x555B66 && greyEdge(new int[] {0xFF000040, 0xFF202020}) == 0 && greyEdge(new int[] {0xFFF07020, 0xFFF07020}) == 0;
        assert onBlack(0xFF555B66, 0x555B66) == 0xFF000000 && onBlack(0xFFFFFFFF, 0x555B66) == 0xFFFFFFFF;
        assert lift(229) == 0 && Math.abs(lift(0) - 2 / 3f) < .01;
        assert offWhite(0xFFFFFFFF, true) == 0 && offWhite(0xFF101010, true) >>> 24 > 230 && (offWhite(0xFF101010, true) & 0xFFFFFF) == 0xFFFFFF;
        assert offWhite(0xFFFF0000, true) == 0xFFFF0000 && offWhite(0xFFFF8080, true) == 0x7FFF0000 && offWhite(0, true) >>> 24 == 0;
        int[] r = bannerRect(320, 180, 288, 162);
        assert r[0] == 0 && r[1] == 0 && r[2] == 288 && r[3] == 162;
        r = bannerRect(400, 200, 288, 162); // 2:1 cropped at the sides, vertical fill
        assert r[1] == 0 && r[3] == 162 && r[0] < 0 && r[2] > 288;
        r = bannerRect(256, 256, 288, 162); // square stays whole, centred, equal sides
        assert r[3] - r[1] == 162 && r[2] - r[0] == 162 && r[0] == 63;
        r = bannerRect(600, 200, 288, 162); // 3:1 whole: full width, bars top and bottom
        assert r[0] == 0 && r[2] == 288 && r[1] > 0;
        // bad banners fall back to the icon tile; a real 16:9 banner is kept
        assert !badBanner(320, 180, 320, 0, .6, false);
        assert !badBanner(320, 180, 0, .1, .5, false); // vector, mostly transparent corners only
        assert badBanner(256, 256, 256, 0, .6, false) && badBanner(600, 200, 600, 0, .6, false); // aspect
        assert badBanner(96, 54, 96, 0, .6, false); // tiny
        assert badBanner(320, 180, 320, .7, .6, false); // mostly transparent
        assert badBanner(320, 180, 320, 0, .02, false); // empty
        assert badBanner(320, 180, 320, 0, .15, true); // small logo on a white plate
        assert !badBanner(320, 180, 320, 0, .15, false); // same on a dark/colour plate: designed banner, keep
        r = fitRect(200, 100, 100, 288, 162); // wide icon: 100 x 50, not squeezed into a square
        assert r[2] - r[0] == 100 && r[3] - r[1] == 50 && r[0] == 94 && r[1] == 56;
        r = fitRect(0, 0, 100, 288, 162);
        assert r[2] - r[0] == 100;
        System.out.println("TileArt OK");
    }
}
