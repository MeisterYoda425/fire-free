package de.firefree.launcher;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.view.View;
import java.util.Locale;

/** Large simple line/area symbol of a genre (24-unit grid), drawn semi-transparent in a tile corner. */
final class GenreIcon extends View {
    private final int kind;
    private final Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path path = new Path();
    private final RectF r = new RectF();

    GenreIcon(Context c, String genre, int color) {
        super(c);
        kind = kindOf(genre);
        p.setColor(color);
        p.setStrokeCap(Paint.Cap.ROUND);
        p.setStrokeJoin(Paint.Join.ROUND);
    }

    static int kindOf(String genre) {
        String g = genre == null ? "" : genre.toLowerCase(Locale.ROOT);
        if (g.contains("action") || g.contains("abenteuer") || g.contains("adventure")) return 1;
        if (g.contains("comed") || g.contains("komö")) return 2;
        if (g.contains("drama")) return 3;
        if (g.contains("horror")) return 4;
        if (g.contains("sci") || g.contains("science")) return 5;
        if (g.contains("anime")) return 6;
        if (g.contains("animation") || g.contains("zeichentrick") || g.contains("trick")) return 7;
        if (g.contains("crime") || g.contains("krimi")) return 8;
        if (g.contains("doku") || g.contains("document")) return 9;
        if (g.contains("famil") || g.contains("kinder") || g.contains("children")) return 10;
        if (g.contains("fantasy")) return 11;
        if (g.contains("romanc") || g.contains("romant") || g.contains("liebe")) return 12;
        if (g.contains("thriller") || g.contains("mystery") || g.contains("suspense")) return 13;
        if (g.contains("music") || g.contains("musik")) return 14;
        return 0;
    }

    @Override
    protected void onDraw(Canvas c) {
        float s = Math.min(getWidth(), getHeight()) / 24f;
        c.save();
        c.scale(s, s);
        p.setStyle(Paint.Style.STROKE);
        p.setStrokeWidth(1.5f);
        path.reset();
        switch (kind) {
            case 1: // bolt (area)
                p.setStyle(Paint.Style.FILL);
                path.moveTo(13, 2); path.lineTo(4, 14); path.lineTo(11, 14); path.lineTo(10, 22); path.lineTo(20, 10); path.lineTo(13, 10); path.close();
                c.drawPath(path, p);
                break;
            case 2:
            case 3: // smiley / sad face
                c.drawCircle(12, 12, 9, p);
                p.setStyle(Paint.Style.FILL);
                c.drawCircle(9, 10, 1.1f, p);
                c.drawCircle(15, 10, 1.1f, p);
                p.setStyle(Paint.Style.STROKE);
                if (kind == 2) { r.set(7, 7, 17, 17); c.drawArc(r, 25, 130, false, p); }
                else { r.set(7, 14, 17, 24); c.drawArc(r, 205, 130, false, p); }
                break;
            case 4: // ghost
                path.moveTo(5, 21); path.lineTo(5, 11);
                r.set(5, 3, 19, 17);
                path.arcTo(r, 180, 180);
                path.lineTo(19, 21); path.lineTo(16, 18.5f); path.lineTo(12, 21); path.lineTo(8, 18.5f); path.close();
                c.drawPath(path, p);
                p.setStyle(Paint.Style.FILL);
                c.drawCircle(9.5f, 11, 1.2f, p);
                c.drawCircle(14.5f, 11, 1.2f, p);
                break;
            case 5: // planet with ring
                c.drawCircle(12, 12, 5, p);
                c.save();
                c.rotate(-22, 12, 12);
                r.set(1.5f, 8.5f, 22.5f, 15.5f);
                c.drawOval(r, p);
                c.restore();
                break;
            case 6: // sparkle (area)
                p.setStyle(Paint.Style.FILL);
                path.moveTo(12, 2); path.lineTo(14.2f, 9.8f); path.lineTo(22, 12); path.lineTo(14.2f, 14.2f); path.lineTo(12, 22); path.lineTo(9.8f, 14.2f); path.lineTo(2, 12); path.lineTo(9.8f, 9.8f); path.close();
                c.drawPath(path, p);
                break;
            case 7: // film strip
                r.set(4, 4, 20, 20);
                c.drawRoundRect(r, 2, 2, p);
                c.drawLine(8, 4, 8, 20, p);
                c.drawLine(16, 4, 16, 20, p);
                c.drawLine(4, 9, 8, 9, p); c.drawLine(4, 15, 8, 15, p); c.drawLine(16, 9, 20, 9, p); c.drawLine(16, 15, 20, 15, p);
                break;
            case 8: // magnifier
                c.drawCircle(10, 10, 6.5f, p);
                c.drawLine(15, 15, 21, 21, p);
                break;
            case 9: // globe
                c.drawCircle(12, 12, 9, p);
                r.set(7.5f, 3, 16.5f, 21);
                c.drawOval(r, p);
                c.drawLine(3, 12, 21, 12, p);
                break;
            case 10: // house
                path.moveTo(3, 11); path.lineTo(12, 3); path.lineTo(21, 11);
                path.moveTo(6, 9); path.lineTo(6, 21); path.lineTo(18, 21); path.lineTo(18, 9);
                path.moveTo(10, 21); path.lineTo(10, 14); path.lineTo(14, 14); path.lineTo(14, 21);
                c.drawPath(path, p);
                break;
            case 11: // wand and star
                c.drawLine(4, 20, 14, 10, p);
                p.setStyle(Paint.Style.FILL);
                path.moveTo(17.5f, 2.5f); path.lineTo(18.8f, 6.2f); path.lineTo(22.5f, 7.5f); path.lineTo(18.8f, 8.8f); path.lineTo(17.5f, 12.5f); path.lineTo(16.2f, 8.8f); path.lineTo(12.5f, 7.5f); path.lineTo(16.2f, 6.2f); path.close();
                c.drawPath(path, p);
                break;
            case 12: // heart (area)
                p.setStyle(Paint.Style.FILL);
                path.moveTo(12, 21);
                path.cubicTo(5, 16, 2, 12.5f, 2, 8.5f);
                path.cubicTo(2, 5.5f, 4.5f, 3, 7.5f, 3);
                path.cubicTo(9.5f, 3, 11, 4, 12, 5.5f);
                path.cubicTo(13, 4, 14.5f, 3, 16.5f, 3);
                path.cubicTo(19.5f, 3, 22, 5.5f, 22, 8.5f);
                path.cubicTo(22, 12.5f, 19, 16, 12, 21);
                path.close();
                c.drawPath(path, p);
                break;
            case 13: // eye
                path.moveTo(1.5f, 12); path.quadTo(12, 1, 22.5f, 12); path.quadTo(12, 23, 1.5f, 12); path.close();
                c.drawPath(path, p);
                c.drawCircle(12, 12, 3.2f, p);
                break;
            case 14: // note
                p.setStyle(Paint.Style.FILL);
                c.drawCircle(7.5f, 18, 3.2f, p);
                c.drawCircle(17.5f, 15.5f, 3.2f, p);
                p.setStyle(Paint.Style.STROKE);
                path.moveTo(10.7f, 18); path.lineTo(10.7f, 5); path.lineTo(20.7f, 3); path.lineTo(20.7f, 15.5f);
                c.drawPath(path, p);
                break;
            default: // clapper / play
                r.set(3, 5, 21, 19);
                c.drawRoundRect(r, 2.5f, 2.5f, p);
                p.setStyle(Paint.Style.FILL);
                path.moveTo(10, 9); path.lineTo(15.5f, 12); path.lineTo(10, 15); path.close();
                c.drawPath(path, p);
        }
        c.restore();
    }
}
