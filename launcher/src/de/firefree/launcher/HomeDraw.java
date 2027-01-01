package de.firefree.launcher;

import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.Typeface;
import java.util.Locale;

/** Paints the things of "Zuhause": rings, bars, lines, pictures. Knows only the canvas. The launcher and the player have the same file. */
final class HomeDraw {
    static final int PANEL = 0xFF141416, CARD = 0xFF1C1C1E, LINE = 0xFF2A2A2C, INK = 0xFFFFFFFF, INK2 = 0xFFB0B0B0, INK3 = 0xFF9A9AA4, TRACK = 0x40FFFFFF, WARM = 0xFFFFF1D6;
    private static final int LEFT = -1, MID = 0, RIGHT = 1;

    private final float k; // px of a unit
    int ground = PANEL; // what lies behind a picture
    private final Typeface regular, medium, bold;
    private final Paint p = new Paint(Paint.ANTI_ALIAS_FLAG), pic = new Paint(Paint.FILTER_BITMAP_FLAG);
    private final RectF r = new RectF(), o = new RectF();
    private final Rect cut = new Rect();
    private final Path path = new Path();

    HomeDraw(float unit, Typeface regular, Typeface medium, Typeface bold) { k = unit; this.regular = regular; this.medium = medium; this.bold = bold; }

    float width(String s) { font(13, medium); return p.measureText(s) / k; }

    /**
     * One thing of the page at 0,0. `part`: how full the ring of a lamp is, 0 to 1 (it glides). `note`: stands for some seconds in
     * place of the small line. `when`: of the door bell.
     */
    void spot(Canvas c, HomePlan.Spot s, boolean focus, float part, String note, Bitmap b, String name, String when) {
        switch (s.kind) {
            case HomePlan.TITLE: text(c, s.text, 0, s.h / 2, s.w, s.h < 30 ? 14 : s.h < 36 ? 28 : 30, INK, bold, LEFT); break;
            case HomePlan.HEAD: text(c, s.text, 0, s.h / 2, s.w, 18, INK, bold, LEFT); break;
            case HomePlan.PANEL: box(c, s.w, s.h, 14, PANEL); text(c, s.text, 16, 23, s.w - 32, 16, INK, bold, LEFT); break;
            case HomePlan.PILL: pill(c, s, note); break;
            case HomePlan.LAMP: lamp(c, s, focus, part, note); return;
            case HomePlan.HEAT: heat(c, s, note); break;
            case HomePlan.ROW: row(c, s, note); break;
            default: picture(c, s, b, name, when);
        }
        if (focus) ring(c, s.w, s.h, s.kind == HomePlan.PILL ? s.h / 2 : 10);
    }

    private void lamp(Canvas c, HomePlan.Spot s, boolean focus, float part, String note) {
        HomeLogic.Dev d = s.d;
        float x = s.w / 2, y = 32;
        gauge(c, x, y, 23.5f, 5.5f, 270, 360, part, d.farbe != 0 ? d.farbe : WARM);
        if (!d.erreichbar) icon(c, "warnung", x, y, 16, INK3);
        else text(c, !d.an ? "Aus" : Double.isNaN(d.hell) ? "An" : HomeLogic.num(d.hell), x, y, 40, 14, INK, medium, MID);
        text(c, d.name, x, 71, s.w - 6, 13, d.erreichbar ? INK : INK3, medium, MID);
        text(c, note != null ? note : s.text, x, 86, s.w - 4, 12, note != null ? INK : INK3, regular, MID);
        if (focus) { line(2, INK); c.drawCircle(x * k, y * k, 30.5f * k, p); }
    }

    private void heat(Canvas c, HomePlan.Spot s, String note) {
        HomeLogic.Dev d = s.d;
        boolean is = !Double.isNaN(d.ist), to = !Double.isNaN(d.soll);
        String big = !d.erreichbar ? "" : is ? HomeLogic.num(d.ist) + "°" : to ? HomeLogic.num(d.soll) + "°" : "";
        float w = text(c, big, s.w - 10, 15, 80, 17, INK, medium, RIGHT);
        text(c, d.raum.isEmpty() ? d.name : d.raum, 10, 15, s.w - 28 - w, 14, d.erreichbar ? INK : INK3, medium, LEFT);
        text(c, note != null ? note : !d.erreichbar ? "Nicht erreichbar" : !d.an ? "Aus" : to ? "Soll " + HomeLogic.num(d.soll) + "°" : HomeLogic.value(d), 10, 33, s.w - 20, 13, note != null ? INK : INK3, regular, LEFT);
        bar(c, 10, 49, s.w - 20, 4, TRACK);
        if (!d.erreichbar || d.max <= d.min) return;
        if (is) bar(c, 10, 49, (s.w - 20) * part(d.ist, d), 4, 0xFFD0D0D6);
        if (to && d.an) bar(c, 10 + (s.w - 20) * part(d.soll, d) - 1.5f, 45, 3, 12, INK);
    }

    private static float part(double v, HomeLogic.Dev d) { return (float) Math.max(0, Math.min(1, (v - d.min) / (d.max - d.min))); }

    private void row(Canvas c, HomePlan.Spot s, String note) {
        HomeLogic.Dev d = s.d;
        boolean loud = HomePlan.loud(d);
        int ink = loud || note != null ? INK : d.erreichbar ? INK2 : INK3;
        float y = s.h / 2, w = text(c, note != null ? note : HomeLogic.value(d), s.w - 10, y, (s.w - 40) * .55f, 13, ink, loud ? medium : regular, RIGHT);
        icon(c, sign(d), 18, y, 16, ink);
        text(c, d.name, 34, y, s.w - 34 - 10 - w - 8, 13, ink, loud ? medium : regular, LEFT);
    }

    private void pill(Canvas c, HomePlan.Spot s, String note) {
        box(c, s.w, s.h, s.h / 2, CARD);
        r.set(k / 2, k / 2, s.w * k - k / 2, s.h * k - k / 2);
        line(1, LINE);
        c.drawRoundRect(r, r.height() / 2, r.height() / 2, p);
        boolean moon = HomePlan.icon(s.d) && note == null;
        if (moon) icon(c, "mond", 24, s.h / 2, 16, INK);
        text(c, note != null ? note : s.text, moon ? 40 : s.w / 2, s.h / 2, s.w - (moon ? 52 : 20), 13, INK, medium, moon ? LEFT : MID);
    }

    private void picture(Canvas c, HomePlan.Spot s, Bitmap b, String name, String when) {
        boolean on = s.c == null || s.c.erreichbar;
        box(c, s.w, s.h, 10, CARD);
        if (b != null && on) {
            image(c, b, s.w * k, s.h * k, true);
            p.setStyle(Paint.Style.FILL);
            p.setColor(0xFF000000);
            p.setShader(new LinearGradient(0, (s.h - 60) * k, 0, s.h * k, 0x00000000, 0xD0000000, Shader.TileMode.CLAMP));
            c.drawRect(0, (s.h - 60) * k, s.w * k, s.h * k, p);
            p.setShader(null);
            path.reset(); // round corners by painting the panel over them: a clip has rough edges
            path.setFillType(Path.FillType.EVEN_ODD);
            r.set(-1, -1, s.w * k + 1, s.h * k + 1);
            path.addRect(r, Path.Direction.CW);
            r.set(0, 0, s.w * k, s.h * k);
            path.addRoundRect(r, 10 * k, 10 * k, Path.Direction.CW);
            p.setColor(ground);
            c.drawPath(path, p);
        } else icon(c, s.c == null ? "klingel" : on ? "kamera" : "warnung", s.w / 2, s.h / 2 - 8, 22, INK3);
        text(c, name, 10, s.h - (when != null ? 30 : 15), s.w - 20, 13, on ? INK : INK3, medium, LEFT);
        if (when != null) text(c, when, 10, s.h - 14, s.w - 20, 12, INK2, regular, LEFT);
        else if (!on) text(c, "Nicht erreichbar", s.w / 2, s.h / 2 + 14, s.w - 20, 12, INK3, regular, MID);
    }

    /** `fill`: cut to the shape, else all of it with black beside. */
    void image(Canvas c, Bitmap b, float w, float h, boolean fill) {
        float a = w / b.getWidth(), e = h / b.getHeight(), z = fill ? Math.max(a, e) : Math.min(a, e);
        int bw = Math.min(b.getWidth(), Math.round(w / z)), bh = Math.min(b.getHeight(), Math.round(h / z));
        cut.set((b.getWidth() - bw) / 2, (b.getHeight() - bh) / 2, (b.getWidth() + bw) / 2, (b.getHeight() + bh) / 2);
        o.set((w - bw * z) / 2, (h - bh * z) / 2, (w + bw * z) / 2, (h + bh * z) / 2);
        c.drawBitmap(b, cut, o, pic);
    }

    /** The large dial: the wanted value in the middle, for a heating with what it is now. */
    void dial(Canvas c, HomeLogic.Dev d, float w, boolean focus) {
        float m = w / 2, rad = m - 12;
        boolean heat = HomePlan.heat(d);
        double v = heat ? d.soll : d.can("position") ? d.pos : d.an ? d.hell : 0;
        float part = heat ? part(v, d) : Double.isNaN(v) ? d.an ? 1 : 0 : (float) v / 100;
        gauge(c, m, m, rad, 13, 135, 270, part, HomePlan.lamp(d) ? d.farbe != 0 ? d.farbe : WARM : INK);
        if (heat && !Double.isNaN(d.ist)) {
            double at = Math.toRadians(135 + 270 * part(d.ist, d));
            line(2.5f, INK2);
            float in = (rad - 20) * k, out = (rad - 11) * k, x = (float) Math.cos(at), y = (float) Math.sin(at);
            c.drawLine(m * k + x * in, m * k + y * in, m * k + x * out, m * k + y * out, p);
        }
        String big = heat ? HomeLogic.num(v) + "°" : HomePlan.lamp(d) && !d.an ? "Aus" : Double.isNaN(v) ? "An" : HomeLogic.num(v) + " %";
        text(c, big, m, m, w - 60, 40, INK, bold, MID);
        if (heat && !Double.isNaN(d.ist)) text(c, "Jetzt " + HomeLogic.num(d.ist) + "°", m, m + 32, w - 60, 14, INK2, regular, MID);
        if (focus) { line(2, INK); c.drawCircle(m * k, m * k, (m - 2) * k, p); }
    }

    /** - and + beside the dial, for a finger. */
    void sign(Canvas c, boolean plus, float w) {
        box(c, w, w, w / 2, 0xFF3A3A3E);
        line(2, INK);
        c.drawLine((w / 2 - 8) * k, w / 2 * k, (w / 2 + 8) * k, w / 2 * k, p);
        if (plus) c.drawLine(w / 2 * k, (w / 2 - 8) * k, w / 2 * k, (w / 2 + 8) * k, p);
    }

    /** What one takes hold of to pull the sheet down. */
    void grip(Canvas c, float w) { bar(c, w / 2 - 18, 10, 36, 4, 0x55FFFFFF); }

    /** A colour to choose. */
    void color(Canvas c, float w, int rgb, boolean focus, boolean now) {
        p.setStyle(Paint.Style.FILL);
        p.setColor(rgb);
        c.drawCircle(w / 2 * k, w / 2 * k, (now ? w / 2 - 8 : w / 2 - 5) * k, p);
        if (now) { line(2, rgb); c.drawCircle(w / 2 * k, w / 2 * k, (w / 2 - 4.5f) * k, p); }
        if (focus) { line(2, INK); c.drawCircle(w / 2 * k, w / 2 * k, (w / 2 - 1) * k, p); }
    }

    // ------------------------------------------------------------------ parts

    private void gauge(Canvas c, float x, float y, float rad, float thick, float from, float all, float part, int color) {
        r.set((x - rad) * k, (y - rad) * k, (x + rad) * k, (y + rad) * k);
        line(thick, TRACK);
        c.drawArc(r, from, all, false, p);
        if (part <= 0) return;
        line(thick, color);
        c.drawArc(r, from, all * Math.min(1, part), false, p);
    }

    private void ring(Canvas c, float w, float h, float rad) {
        r.set(k, k, (w - 1) * k, (h - 1) * k);
        line(2, INK);
        c.drawRoundRect(r, rad * k, rad * k, p);
    }

    private void line(float w, int color) { p.setStyle(Paint.Style.STROKE); p.setStrokeWidth(w * k); p.setColor(color); }

    private void box(Canvas c, float w, float h, float rad, int color) { fill(0, 0, w, h, color); c.drawRoundRect(r, rad * k, rad * k, p); }

    private void bar(Canvas c, float x, float y, float w, float h, int color) { fill(x, y, w, h, color); c.drawRoundRect(r, Math.min(w, h) / 2 * k, Math.min(w, h) / 2 * k, p); }

    private void fill(float x, float y, float w, float h, int color) { p.setStyle(Paint.Style.FILL); p.setColor(color); r.set(x * k, y * k, (x + w) * k, (y + h) * k); }

    private void font(float size, Typeface f) { p.setTextSize(size * k); p.setTypeface(f); }

    /** One line around `y`, cut with "…". Gives its width. */
    private float text(Canvas c, String s, float x, float y, float most, float size, int color, Typeface f, int side) {
        if (s == null || s.isEmpty() || most <= 0) return 0;
        font(size, f);
        p.setStyle(Paint.Style.FILL);
        p.setColor(color);
        float w = p.measureText(s);
        if (w > most * k) {
            int cut = s.lastIndexOf(' '), a = 0, b = s.length();
            String end = cut > 0 && b - cut <= 4 ? "…" + s.substring(cut) : "…"; // "Deckenleuchte über dem Tisch 2": the number tells them apart
            while (a < b) { int m = (a + b + 1) / 2; if (p.measureText(s.substring(0, m).trim() + end) <= most * k) a = m; else b = m - 1; }
            if (a > 0 && Character.isHighSurrogate(s.charAt(a - 1))) a--;
            s = s.substring(0, a).trim() + end;
            w = p.measureText(s);
        }
        c.drawText(s, side == LEFT ? x * k : side == MID ? x * k - w / 2 : x * k - w, y * k + size * k * .355f, p); // .355: half the height of a capital
        return w / k;
    }

    void head(Canvas c, String s, float x, float y, float most, float size) { text(c, s, x, y, most, size, INK, bold, LEFT); }
    void title(Canvas c, String s, float x, float y, float most, float size) { text(c, s, x, y, most, size, INK, bold, MID); }
    void small(Canvas c, String s, float x, float y, float most) { text(c, s, x, y, most, 14, INK2, regular, MID); }
    void right(Canvas c, String s, float x, float y, float most) { text(c, s, x, y, most, 13, INK3, regular, RIGHT); }

    /** "wirklich ...?" on its card. */
    void question(Canvas c, HomeLogic.Dev d, String does, String is, float w) {
        icon(c, sign(d), w / 2, 32, 24, INK);
        title(c, d.name, w / 2, 64, w - 40, 17);
        title(c, "wirklich " + does + "?", w / 2, 85, w - 40, 17);
        small(c, is.isEmpty() ? "" : "Gerade: " + is, w / 2, 107, w - 40);
    }

    /** Which sign stands before a line. */
    static String sign(HomeLogic.Dev d) {
        String n = d.name.toLowerCase(Locale.GERMAN), u = d.einheit;
        if (!d.erreichbar) return "warnung";
        if (d.art.equals("schloss")) return "schloss";
        if (d.art.equals("alarm")) return "schild";
        if (d.art.equals("klingel") || d.klasse.equals("doorbell") || n.contains("klingel")) return "klingel";
        if (d.art.equals("szene")) return "haus";
        if (d.klasse.matches("garage_door|garage|gate") || d.art.matches("rollladen|schalter") && HomeLogic.risky(d)) return "garage";
        if (d.art.equals("rollladen")) return "rollladen";
        if (d.art.equals("schalter")) return "stecker";
        if (d.klasse.matches("window|door|opening") || n.contains("fenster") || n.contains("tür")) return "fenster";
        if (d.klasse.matches("humidity|moisture") || n.contains("feucht")) return "tropfen";
        if (u.startsWith("°")) return "thermometer";
        if (u.matches("k?Wh?|V|A")) return "blitz";
        return "punkt";
    }

    /** Lines on a field of 24 x 24: "x,y x,y ..." with "|" between the strokes, "o x,y,r" is a circle. */
    private static String shape(String what) {
        switch (what) {
            case "garage": return "3,21 3,9 12,3 21,9 21,21|7,21 7,12 17,12 17,21|7,16.5 17,16.5";
            case "fenster": return "4,3 20,3 20,21 4,21 4,3|12,3 12,21|4,12 20,12";
            case "schloss": return "5,11 19,11 19,21 5,21 5,11|8,11 8,7 9.2,4.2 12,3 14.8,4.2 16,7 16,11";
            case "schild": return "12,3 20,6 20,12 17.5,17.5 12,21 6.5,17.5 4,12 4,6 12,3";
            case "tropfen": return "12,3 16.5,9 18,14 16.2,18.6 12,20.5 7.8,18.6 6,14 7.5,9 12,3";
            case "thermometer": return "10,14 10,5 12,3 14,5 14,14|o 12,17.5,3.5";
            case "blitz": return "13,3 5,14 12,14 11,21 19,10 12,10 13,3";
            case "stecker": return "9,3 9,8|15,3 15,8|6,8 18,8 18,12 15.5,16 8.5,16 6,12 6,8|12,16 12,21";
            case "rollladen": return "3,3 21,3|5,3 5,21|19,3 19,21|5,8 19,8|5,13 19,13";
            case "klingel": return "6,17 6,10 8,5.6 12,4 16,5.6 18,10 18,17|4,17 20,17|10.5,20.5 13.5,20.5";
            case "kamera": return "3,7 15,7 15,17 3,17 3,7|15,11 21,8 21,16 15,13";
            case "warnung": return "12,4 22,20 2,20 12,4|12,10 12,14.5|12,17 12,17.4";
            case "mond": return "20,14.5 15.5,15.2 11.2,13 9,8.6 9.6,4 5.6,7.2 4,11.8 5.6,16.8 9.8,19.8 14.8,19.6 18.6,17.2 20,14.5";
            case "haus": return "3,11 12,3 21,11|5.5,9.5 5.5,21 10,21 10,14.5 14,14.5 14,21 18.5,21 18.5,9.5";
            default: return "o 12,12,3";
        }
    }

    void icon(Canvas c, String what, float x, float y, float size, int color) {
        float z = size / 24 * k, x0 = (x - size / 2) * k, y0 = (y - size / 2) * k;
        line(size / 12, color);
        p.setStrokeCap(Paint.Cap.ROUND);
        p.setStrokeJoin(Paint.Join.ROUND);
        for (String s : shape(what).split("\\|")) {
            path.reset();
            boolean first = true;
            for (String at : s.replace("o ", "").split(" ")) {
                String[] n = at.split(",");
                float a = x0 + Float.parseFloat(n[0]) * z, b = y0 + Float.parseFloat(n[1]) * z;
                if (n.length == 3) c.drawCircle(a, b, Float.parseFloat(n[2]) * z, p);
                else if (first) path.moveTo(a, b); else path.lineTo(a, b);
                first = false;
            }
            c.drawPath(path, p);
        }
        p.setStrokeCap(Paint.Cap.BUTT);
        p.setStrokeJoin(Paint.Join.MITER);
    }
}
