package de.firefree.launcher;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Typeface;
import android.view.View;

/** Wordmark "fire free" (heavy, tight tracking) with the orange play arrow as superscript. Same design as brand/player-logo.py. */
final class Logo extends View {
    static final int ORANGE = 0xFFFF6A2B, WHITE = 0xFFF0F0F2;
    static final String TEXT = "fire free";
    private final Paint text = new Paint(Paint.ANTI_ALIAS_FLAG), arrow = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path tri = new Path();
    private final float textW, ascent;

    /** sizeDp = cap height-ish font size in dp (header ~22, login ~56). */
    Logo(Context c, float sizeDp) {
        super(c);
        text.setColor(WHITE);
        text.setTypeface(Typeface.create("sans-serif-black", Typeface.NORMAL));
        text.setTextSize(Look.u(sizeDp));
        text.setLetterSpacing(-0.04f);
        arrow.setColor(ORANGE);
        arrow.setStyle(Paint.Style.FILL_AND_STROKE);
        arrow.setStrokeJoin(Paint.Join.ROUND);
        arrow.setStrokeWidth(text.getTextSize() * 0.035f);
        textW = text.measureText(TEXT);
        ascent = -text.ascent();
        setContentDescription("Fire Free");
    }

    private float arrowH() { return text.getTextSize() * 0.26f; }

    @Override
    protected void onMeasure(int w, int h) {
        float s = text.getTextSize();
        setMeasuredDimension((int) Math.ceil(textW + s * 0.05f + arrowH() * 0.92f + arrow.getStrokeWidth()),
                (int) Math.ceil(ascent + text.descent() * 0.4f));
    }

    @Override
    protected void onDraw(Canvas c) {
        float s = text.getTextSize(), h = arrowH(), x = textW + s * 0.05f, y = ascent - s * 0.72f; // arrow top sits at x-height-ish of the "f" ascender
        c.drawText(TEXT, 0, ascent, text);
        tri.rewind();
        tri.moveTo(x, y);
        tri.lineTo(x + h * 0.92f, y + h / 2);
        tri.lineTo(x, y + h);
        tri.close();
        c.drawPath(tri, arrow);
    }
}
