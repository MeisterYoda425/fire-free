package de.firefree.launcher;

import android.accessibilityservice.AccessibilityService;
import android.content.Context;
import android.graphics.PixelFormat;
import android.view.Gravity;
import android.view.WindowManager;
import android.widget.TextView;

/**
 * One short line above whatever is on the screen (a film, another app), top right. Drawn by the accessibility service, so it needs
 * no permission of its own. It never takes the focus or a key. Knows nothing about what it says.
 */
final class Notice {
    private final AccessibilityService service;
    private final WindowManager wm;
    private TextView view;
    private boolean loud;
    private final int drop;

    /** drop: how far below the usual place, so that two of them never lie on each other. */
    Notice(AccessibilityService s, int drop) {
        service = s;
        this.drop = drop;
        wm = (WindowManager) s.getSystemService(Context.WINDOW_SERVICE);
    }

    /** loud: large and white, for something that wants an answer. */
    void show(String text, boolean loud) {
        if (view != null && this.loud == loud) { if (!text.contentEquals(view.getText())) view.setText(text); return; }
        hide();
        Context c = Look.scaled(service); // also sets the unit: the service may run without the activity
        TextView v = Look.line(c, text, loud ? Look.T_ROW : Look.T_META, loud ? 0xFF000000 : Look.INK, Look.MEDIUM);
        v.setFontFeatureSettings("tnum");
        v.setMaxWidth(Look.u(Look.SET_W));
        v.setBackground(Look.box(loud ? 0xFFFFFFFF : Look.SHEET_FILL, Look.R_PANEL));
        int x = Look.u(loud ? 22 : 12), y = Look.u(loud ? 14 : 7);
        v.setPadding(x, y, x, y);
        WindowManager.LayoutParams p = new WindowManager.LayoutParams(-2, -2, WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE, PixelFormat.TRANSLUCENT);
        p.gravity = Gravity.TOP | Gravity.END;
        p.x = Look.u(Look.EDGE);
        p.y = Look.u(Look.BAR_TOP + Look.BAR + 8 + drop); // under the launcher's own bar
        p.setTitle("Fire Free");
        try { wm.addView(v, p); } catch (RuntimeException e) { android.util.Log.w("FireFree", "notice: " + e); return; } // the service is just being unbound
        view = v;
        this.loud = loud;
    }

    /** A picture above the line, while it shows. */
    void picture(android.graphics.Bitmap b) {
        if (view == null || b == null) return;
        android.graphics.drawable.BitmapDrawable d = new android.graphics.drawable.BitmapDrawable(service.getResources(), b);
        int w = Look.u(300);
        d.setBounds(0, 0, w, Math.min(w, Math.round(w * (float) b.getHeight() / b.getWidth())));
        view.setCompoundDrawablePadding(Look.u(10));
        view.setCompoundDrawables(null, d, null, null);
    }

    void hide() {
        if (view == null) return;
        try { wm.removeViewImmediate(view); } catch (RuntimeException gone) {} // Fire OS took the window with the binding
        view = null;
    }
}
