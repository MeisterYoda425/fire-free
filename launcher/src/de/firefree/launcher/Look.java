package de.firefree.launcher;

import android.content.Context;
import android.content.res.Configuration;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorFilter;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.TextUtils;
import android.text.style.ReplacementSpan;
import android.util.DisplayMetrics;
import android.util.TypedValue;
import android.view.View;
import android.view.animation.DecelerateInterpolator;
import android.widget.ImageView;
import android.widget.TextView;
import java.util.List;

/**
 * The player's look in one place (player Dim / Ui / Glass / Focus): the same numbers in the same unit. u(v) is the player's
 * Ui.dp(v): its screens are drawn for 906 dp and shown 1.06 times as large on a TV, so equal numbers come out equally large.
 */
final class Look {
    private Look() {}

    // ---- colours
    static final int BG = 0xFF000000, CARD = 0xFF1C1C1E, LINE = 0xFF2A2A2C, INK = 0xFFFFFFFF, INK2 = 0xFFB0B0B0, INK3 = 0xFF9A9AA4, META = 0xFFD0D0D6;
    static final int BODY = 0xE6FFFFFF, INK_TAB = 0xCCFFFFFF, RED = 0xFFFF5B50, TRACK = 0x40FFFFFF;
    static final int BAR_FILL = 0xB82A2A2E, SHEET_FILL = 0xF2242427, ROW_ON = 0x1AFFFFFF;
    // ---- sizes, all in u()
    static final int EDGE = 48, GAP = 16, BAR_TOP = 24, BAR = 48, CTRL = 36, CTA = 44, ICON = 18;
    static final int POSTER_W = 108, POSTER_H = 162, WIDE_W = 176, WIDE_H = 99, SQUARE = 150, R_CARD = 10, R_PANEL = 14, RING = 2;
    static final int ROW_TOP = 14, ROW_BOTTOM = 24; // air around the cards of a row: zoom and ring are never cut
    static final int HERO_TEXT_W = 432, HERO_BOTTOM = 31, LOGO_W = 360, LOGO_H = 110, LOGO_MIN = 56, PAGE_TOP = 84, PAGE_BODY = 136, PANEL_W = 240, DIALOG_W = 320, SET_W = 560;
    static final int T_PAGE = 30, T_HERO = 34, T_ROW = 20, T_BODY = 14, T_META = 13, T_CAPTION = 13;
    static final int NUDGE = 2, S0 = 4, S1 = 8, S1H = 12, S3 = 24; // spacing grid (with GAP 16 and EDGE 48)
    static final int T_LEAD = 16;
    static final float ZOOM = Geom.ZOOM;
    static final int ANCHOR = 130; // a focused row's title rests this far below the top
    static final int FOCUS_MS = 160, PAGE_MS = 200;
    static final DecelerateInterpolator EASE = new DecelerateInterpolator(1.6f);
    // ---- weights
    static final Typeface REGULAR = Typeface.create("sans-serif", Typeface.NORMAL), MEDIUM = Typeface.create("sans-serif-medium", Typeface.NORMAL),
            BOLD = Typeface.create("sans-serif", Typeface.BOLD);

    private static float unit = 2.12f;

    static int u(float v) { return Math.round(v * unit); }

    /** Runs every screen at the 960 dp the layout is designed for, whatever density the stick reports (213/240/320/640 dpi). */
    static Context scaled(Context base) {
        DisplayMetrics m = base.getResources().getDisplayMetrics();
        int dpi = TileArt.designDpi(m.widthPixels, m.heightPixels, m.densityDpi);
        unit = dpi / 160f * 1.06f;
        if (dpi == m.densityDpi) return base;
        Configuration c = new Configuration(base.getResources().getConfiguration());
        c.densityDpi = dpi;
        return base.createConfigurationContext(c);
    }

    static TextView text(Context c, CharSequence s, float size, int color, Typeface face) {
        TextView t = new TextView(c);
        t.setText(s);
        t.setTextSize(TypedValue.COMPLEX_UNIT_PX, u(size));
        t.setTextColor(color);
        t.setTypeface(face);
        t.setIncludeFontPadding(false);
        return t;
    }

    /** One line, cut with "…". */
    static TextView line(Context c, CharSequence s, float size, int color, Typeface face) {
        TextView t = text(c, s, size, color, face);
        t.setSingleLine(true);
        t.setEllipsize(TextUtils.TruncateAt.END);
        return t;
    }

    /** Gradient with dither: without it the TV shows its steps. */
    static GradientDrawable fade(GradientDrawable.Orientation o, int... colors) {
        GradientDrawable g = new GradientDrawable(o, colors);
        g.setDither(true);
        return g;
    }

    static GradientDrawable box(int color, float radius) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(color);
        g.setCornerRadius(u(radius));
        return g;
    }

    static Glass glass(float radius, int fill) {
        Glass g = new Glass(u(radius), fill);
        g.rim = true;
        return g;
    }

    static ImageView icon(Context c, int kind, float size, int color) {
        ImageView v = new ImageView(c);
        v.setImageDrawable(new Icon(kind, u(size), color));
        v.setScaleType(ImageView.ScaleType.CENTER);
        return v;
    }

    // ------------------------------------------------------------------ focus

    /** The 2 u white ring inside the bounds, as the view's foreground. */
    static final class Ring extends Drawable {
        private final Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF r = new RectF();
        private final float radius, w = u(RING);
        boolean on;

        Ring(float radius) {
            this.radius = u(radius);
            p.setStyle(Paint.Style.STROKE);
            p.setStrokeWidth(w);
            p.setColor(INK);
        }

        void on(boolean b) { if (on != b) { on = b; invalidateSelf(); } }

        @Override public void draw(Canvas c) {
            if (!on) return;
            r.set(getBounds());
            r.inset(w / 2, w / 2);
            c.drawRoundRect(r, radius, radius, p);
        }
        @Override public void setAlpha(int a) {}
        @Override public void setColorFilter(ColorFilter f) {}
        @Override public int getOpacity() { return PixelFormat.TRANSLUCENT; }
    }

    /** Focus look on or off: ring (when the view has one) and zoom. */
    static void lift(View v, boolean on, float scale) {
        if (v.getForeground() instanceof Ring) ((Ring) v.getForeground()).on(on);
        v.animate().scaleX(on ? scale : 1f).scaleY(on ? scale : 1f).setDuration(FOCUS_MS).setInterpolator(EASE).start();
    }

    /** Makes `v` focusable with the focus look; scale 1 = the ring alone (full-width rows). */
    static void focus(View v, float radius, float scale) {
        v.setFocusable(true);
        if (android.os.Build.VERSION.SDK_INT >= 26) v.setDefaultFocusHighlightEnabled(false);
        v.setForeground(new Ring(radius));
        v.setOnFocusChangeListener((x, has) -> lift(x, has, scale));
    }

    // ------------------------------------------------------------------ meta line

    /** The meta line without its last parts if it would be wider than `width`: an ellipsis draws the box of the age rating as "OBJ". */
    static CharSequence meta(List<String> parts, int width) {
        android.text.TextPaint p = new android.text.TextPaint(Paint.ANTI_ALIAS_FLAG);
        p.setTextSize(u(T_META));
        p.setTypeface(REGULAR);
        int n = parts.size();
        while (n > 1 && android.text.Layout.getDesiredWidth(meta(parts.subList(0, n)), p) > width) n--;
        return meta(parts.subList(0, n));
    }

    /** Parts joined with " · "; the age rating (it starts with \u0001) sits in an outlined box. */
    static CharSequence meta(List<String> parts) {
        SpannableStringBuilder b = new SpannableStringBuilder();
        for (String p : parts) {
            if (b.length() > 0) b.append(" · ");
            boolean boxed = p.startsWith("\u0001");
            int at = b.length();
            b.append(boxed ? p.substring(1) : p);
            if (boxed) b.setSpan(new BoxSpan(), at, b.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
        return b;
    }

    private static final class BoxSpan extends ReplacementSpan {
        private final float size = u(12), padX = u(4), padY = u(1), line = Math.max(1, u(1)), radius = u(3);

        private Paint font(Paint p) {
            Paint q = new Paint(p);
            q.setTextSize(size);
            q.setTypeface(MEDIUM);
            return q;
        }

        private float height(Paint q) { return (q.descent() - q.ascent()) * .82f + 2 * padY + 2 * line; }

        @Override public int getSize(Paint p, CharSequence t, int s, int e, Paint.FontMetricsInt fm) {
            Paint q = font(p);
            if (fm != null) { // room for the box in the line, else the line cuts its lower edge
                p.getFontMetricsInt(fm);
                float cy = (q.ascent() + q.descent()) / 2, h = height(q);
                fm.ascent = fm.top = Math.min(fm.ascent, (int) Math.floor(cy - h / 2) - 1);
                fm.descent = fm.bottom = Math.max(fm.descent, (int) Math.ceil(cy + h / 2) + 1);
            }
            return Math.round(q.measureText(t, s, e) + 2 * padX + 2 * line);
        }

        @Override public void draw(Canvas c, CharSequence t, int s, int e, float x, int top, int y, int bottom, Paint p) {
            Paint q = font(p);
            float cy = y + (q.ascent() + q.descent()) / 2, h = height(q), w = q.measureText(t, s, e) + 2 * padX + 2 * line;
            q.setColor(INK);
            c.drawText(t, s, e, x + line + padX, y, q);
            q.setStyle(Paint.Style.STROKE);
            q.setStrokeWidth(line);
            q.setColor(0xCCFFFFFF);
            c.drawRoundRect(x + line / 2, cy - h / 2, x + w - line / 2, cy + h / 2, radius, radius, q);
        }
    }

    // ------------------------------------------------------------------ colours

    static int mix(int a, int b, float f) {
        int o = 0;
        for (int s = 24; s >= 0; s -= 8) o |= Math.round(((a >> s) & 255) * (1 - f) + ((b >> s) & 255) * f) << s;
        return o;
    }

    /** Genre tile colour of a hue: darkened until white text reaches a contrast of 4.6. */
    static int tileColor(float hue) {
        float v = .66f;
        int c = Color.HSVToColor(new float[] {hue, .72f, v});
        while (v > .3f && 1.05 / (Color.luminance(c) + .05) < 4.6) { v -= .02f; c = Color.HSVToColor(new float[] {hue, .72f, v}); }
        return c;
    }

    // ------------------------------------------------------------------ icons

    /** Line icons in the player's drawing (IconView): 24-unit box, 1.5 u stroke. `filled` = the state is on. */
    static final class Icon extends Drawable {
        static final int PLAY = 0, TRAILER = 1, HEART = 2, CHECK = 3, INFO = 4, SEARCH = 5, CHEVRON = 6, PLUS = 7, HEADPHONES = 8, CALENDAR = 9, SUN = 10, CHAT = 11, RADIO = 12, MIC = 13, HOUSE = 14;
        private final Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Path path = new Path();
        private final int kind, px;
        private boolean filled;

        Icon(int kind, int px, int color) {
            this.kind = kind;
            this.px = px;
            p.setColor(color);
            p.setStrokeWidth(Math.max(u(1.5f) * 24f / px, 1.5f)); // large ones on tiles keep their weight
            p.setStrokeCap(Paint.Cap.ROUND);
            p.setStrokeJoin(Paint.Join.ROUND);
            switch (kind) {
                case PLAY:
                    path.moveTo(7, 4.5f); path.lineTo(20, 12); path.lineTo(7, 19.5f); path.close();
                    break;
                case TRAILER: // a screen with a play mark
                    path.addRoundRect(3, 5, 21, 19, 2.5f, 2.5f, Path.Direction.CW);
                    path.moveTo(10, 9); path.lineTo(15, 12); path.lineTo(10, 15); path.close();
                    break;
                case HEART:
                    path.moveTo(12, 20.5f);
                    path.cubicTo(6, 16, 2.5f, 12.5f, 2.5f, 8.5f);
                    path.cubicTo(2.5f, 5.5f, 4.8f, 3.5f, 7.5f, 3.5f);
                    path.cubicTo(9.5f, 3.5f, 11, 4.5f, 12, 6);
                    path.cubicTo(13, 4.5f, 14.5f, 3.5f, 16.5f, 3.5f);
                    path.cubicTo(19.2f, 3.5f, 21.5f, 5.5f, 21.5f, 8.5f);
                    path.cubicTo(21.5f, 12.5f, 18, 16, 12, 20.5f);
                    path.close();
                    break;
                case INFO:
                    path.addCircle(12, 12, 9, Path.Direction.CW);
                    path.moveTo(12, 16.5f); path.lineTo(12, 11.5f);
                    path.moveTo(12, 8); path.lineTo(12, 8.01f);
                    break;
                case HOUSE:
                    // a house with the tree of the Home Assistant logo
                    path.moveTo(12, 3); path.lineTo(20.5f, 11); path.lineTo(20.5f, 20.5f); path.lineTo(3.5f, 20.5f); path.lineTo(3.5f, 11); path.close();
                    path.moveTo(12, 20.5f); path.lineTo(12, 10); path.moveTo(12, 18.6f); path.lineTo(8.2f, 14.8f); path.moveTo(12, 16.4f); path.lineTo(15.8f, 12.6f);
                    path.addCircle(12, 9.6f, 0.8f, Path.Direction.CW); path.addCircle(8, 14.4f, 0.8f, Path.Direction.CW); path.addCircle(16, 12.4f, 0.8f, Path.Direction.CW);
                    break;
                case SEARCH:
                    path.addCircle(11, 11, 7, Path.Direction.CW);
                    path.moveTo(21, 21); path.lineTo(16.2f, 16.2f);
                    break;
                case PLUS:
                    path.moveTo(12, 5); path.lineTo(12, 19);
                    path.moveTo(5, 12); path.lineTo(19, 12);
                    break;
                case HEADPHONES:
                    path.moveTo(4, 15); path.lineTo(4, 12);
                    path.arcTo(4, 4, 20, 20, 180, 180, false);
                    path.lineTo(20, 15);
                    path.addRoundRect(3, 14, 7, 20.5f, 1.5f, 1.5f, Path.Direction.CW);
                    path.addRoundRect(17, 14, 21, 20.5f, 1.5f, 1.5f, Path.Direction.CW);
                    break;
                case CALENDAR:
                    path.addRoundRect(3.5f, 5, 20.5f, 20.5f, 2.5f, 2.5f, Path.Direction.CW);
                    path.moveTo(3.5f, 10); path.lineTo(20.5f, 10);
                    path.moveTo(8, 3); path.lineTo(8, 6.5f);
                    path.moveTo(16, 3); path.lineTo(16, 6.5f);
                    break;
                case SUN:
                    path.addCircle(12, 12, 4.2f, Path.Direction.CW);
                    for (int i = 0; i < 8; i++) {
                        double w = i * Math.PI / 4;
                        path.moveTo(12 + 7.2f * (float) Math.cos(w), 12 + 7.2f * (float) Math.sin(w));
                        path.lineTo(12 + 9.6f * (float) Math.cos(w), 12 + 9.6f * (float) Math.sin(w));
                    }
                    break;
                case CHAT:
                    path.moveTo(8, 17); path.lineTo(6, 21); path.lineTo(12, 17); path.lineTo(18, 17);
                    path.arcTo(15.5f, 12, 20.5f, 17, 90, -90, false);
                    path.lineTo(20.5f, 6.5f);
                    path.arcTo(15.5f, 4, 20.5f, 9, 0, -90, false);
                    path.lineTo(6, 4);
                    path.arcTo(3.5f, 4, 8.5f, 9, 270, -90, false);
                    path.lineTo(3.5f, 14.5f);
                    path.arcTo(3.5f, 12, 8.5f, 17, 180, -90, false);
                    path.close();
                    break;
                case RADIO: // a mast with waves
                    path.addCircle(12, 10, 1.6f, Path.Direction.CW);
                    path.moveTo(12, 12); path.lineTo(12, 21);
                    path.addArc(7.5f, 5.5f, 16.5f, 14.5f, 130, 100);
                    path.addArc(7.5f, 5.5f, 16.5f, 14.5f, -50, 100);
                    path.addArc(4, 2, 20, 18, 130, 100);
                    path.addArc(4, 2, 20, 18, -50, 100);
                    break;
                case MIC:
                    path.addRoundRect(9, 3, 15, 14, 3, 3, Path.Direction.CW);
                    path.addArc(5.5f, 5, 18.5f, 17.5f, 0, 180);
                    path.moveTo(12, 17.5f); path.lineTo(12, 21);
                    path.moveTo(8.5f, 21); path.lineTo(15.5f, 21);
                    break;
                case CHEVRON:
                    path.moveTo(9.5f, 5); path.lineTo(16.5f, 12); path.lineTo(9.5f, 19);
                    break;
                default:
                    path.moveTo(4.5f, 12.5f); path.lineTo(9.5f, 17.5f); path.lineTo(19.5f, 6.5f);
            }
        }

        void on(boolean b) { if (filled != b) { filled = b; invalidateSelf(); } }

        @Override public void draw(Canvas c) {
            c.save();
            c.translate(getBounds().left, getBounds().top);
            c.scale(px / 24f, px / 24f);
            p.setStyle(kind == PLAY ? Paint.Style.FILL : filled && kind == HEART ? Paint.Style.FILL_AND_STROKE : Paint.Style.STROKE);
            c.drawPath(path, p);
            c.restore();
        }

        @Override public int getIntrinsicWidth() { return px; }
        @Override public int getIntrinsicHeight() { return px; }
        @Override public void setAlpha(int a) { p.setAlpha(a); }
        @Override public void setColorFilter(ColorFilter f) { p.setColorFilter(f); }
        @Override public int getOpacity() { return PixelFormat.TRANSLUCENT; }
    }
}
