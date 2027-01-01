package de.firefree.launcher;

import android.app.Dialog;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.GradientDrawable;
import android.text.Editable;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

/** The player's on-screen keyboard (player TvKeyboard) instead of Amazon's. */
final class TvKeyboard {
    private static final String[] LETTERS = {"1234567890ß", "qwertzuiopü", "asdfghjklöä", "yxcvbnm,.-@"};
    private static final String[] SIGNS = {"1234567890°", "!?\"§$%&/()=", "+*#'~:;_<>|", "[]{}\\^`´€@…"};
    private static final String[] DIGITS = {"123", "456", "789", "0"};
    private static final int KEY_W = 56, KEY_H = 36, GAP = 4; // in Look.u, the player's keys

    private static TvKeyboard open;

    private final MainActivity act;
    private final EditText in;
    private final Dialog d;
    private final LinearLayout rows;
    private final TextView line;
    private final boolean digits;
    private boolean caps, signs;

    /** OK on `in` opens this keyboard. */
    static void bind(MainActivity a, EditText in) {
        in.setShowSoftInputOnFocus(false);
        in.setOnClickListener(v -> { close(); new TvKeyboard(a, in); });
    }

    static boolean shown() { return open != null; }

    static void close() {
        if (open == null) return;
        TvKeyboard k = open;
        open = null;
        k.d.dismiss();
    }

    private TvKeyboard(MainActivity a, EditText in) {
        this.act = a;
        this.in = in;
        digits = (in.getInputType() & InputType.TYPE_MASK_CLASS) == InputType.TYPE_CLASS_NUMBER;
        LinearLayout panel = new LinearLayout(a);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setGravity(Gravity.CENTER_HORIZONTAL);
        panel.setPadding(Look.u(Look.S1H), Look.u(Look.S1H), Look.u(Look.S1H), Look.u(Look.S1H));
        panel.setBackground(Look.glass(30, Look.SHEET_FILL)); // one frame, the keys inside have none
        line = Look.text(a, "", Look.T_ROW, a.INK, Look.MEDIUM);
        line.setSingleLine(true);
        line.setEllipsize(TextUtils.TruncateAt.START); // the end is where the typing happens
        line.setGravity(Gravity.CENTER);
        panel.addView(line, new LinearLayout.LayoutParams(Look.u((KEY_W + GAP) * (digits ? 5 : 11)), Look.u(34)));
        rows = new LinearLayout(a);
        rows.setOrientation(LinearLayout.VERTICAL);
        rows.setGravity(Gravity.CENTER_HORIZONTAL);
        panel.addView(rows, new LinearLayout.LayoutParams(-2, -2));
        d = new Dialog(a, android.R.style.Theme_DeviceDefault_NoActionBar) {
            @Override public boolean dispatchKeyEvent(KeyEvent e) {
                a.stillHere(); // the dialog's keys never reach the activity: no quiet screen while typing
                return super.dispatchKeyEvent(e);
            }
            @Override public boolean onKeyDown(int k, KeyEvent e) { // a real keyboard (or adb) types along
                if (k == KeyEvent.KEYCODE_DEL) { delete(); return true; }
                int c = e.getUnicodeChar();
                if (c >= ' ') { type(new String(Character.toChars(c))); return true; }
                return super.onKeyDown(k, e);
            }
        };
        d.requestWindowFeature(Window.FEATURE_NO_TITLE);
        d.setContentView(panel);
        Window w = d.getWindow();
        w.setBackgroundDrawable(new ColorDrawable(0)); // null would make the corners black
        w.setFormat(android.graphics.PixelFormat.TRANSLUCENT);
        w.setLayout(-2, -2);
        w.setGravity(Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        w.clearFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND);
        WindowManager.LayoutParams p = w.getAttributes();
        p.y = Look.u(20);
        w.setAttributes(p);
        in.setSelection(in.length());
        fill();
        show();
        d.setOnDismissListener(x -> { if (open == this) open = null; });
        line.setVisibility(View.GONE); // the field on the page shows the text already ...
        rows.post(() -> {
            int[] f = new int[2], k = new int[2];
            in.getLocationOnScreen(f);
            rows.getLocationOnScreen(k);
            if (f[1] + in.getHeight() > k[1]) line.setVisibility(View.VISIBLE); // ... unless the keys cover it
        });
        d.show();
        open = this;
        ((LinearLayout) rows.getChildAt(digits ? 0 : 1)).getChildAt(0).requestFocus();
    }

    private void fill() {
        rows.removeAllViews();
        for (String r : digits ? DIGITS : signs ? SIGNS : LETTERS) {
            LinearLayout l = row();
            for (int i = 0; i < r.length(); i++) {
                String c = r.substring(i, i + 1), k = caps && !c.equals("ß") ? c.toUpperCase(java.util.Locale.GERMAN) : c;
                key(l, k, 1, () -> { type(k); if (caps) { caps = false; refill(l); } });
            }
        }
        LinearLayout l = row();
        if (!digits) {
            key(l, caps ? "abc" : "ABC", 1.5f, () -> { caps = !caps; signs = false; again(0); });
            key(l, signs ? "abc" : "#+=", 1.5f, () -> { signs = !signs; caps = false; again(1); });
            key(l, "←", 1, () -> move(-1)).setContentDescription("Im Text nach links");
            key(l, "→", 1, () -> move(1)).setContentDescription("Im Text nach rechts");
            key(l, "Leerzeichen", 2, () -> type(" "));
        }
        key(l, "Löschen", digits ? 2.5f : 2, this::delete).setOnLongClickListener(v -> { in.setText(""); show(); return true; });
        key(l, "Fertig", digits ? 2.5f : 2, this::finish);
    }

    private void again(int focus) {
        fill();
        ((LinearLayout) rows.getChildAt(rows.getChildCount() - 1)).getChildAt(focus).requestFocus();
    }

    /** After one capital the small letters are back, the focus stays on its key. */
    private void refill(LinearLayout l) {
        int y = rows.indexOfChild(l), x = l.indexOfChild(l.getFocusedChild());
        fill();
        ((LinearLayout) rows.getChildAt(y)).getChildAt(Math.max(0, x)).requestFocus();
    }

    private LinearLayout row() {
        LinearLayout l = new LinearLayout(act);
        rows.addView(l, new LinearLayout.LayoutParams(-2, -2));
        return l;
    }

    private TextView key(LinearLayout l, String label, float units, Runnable r) {
        TextView t = Look.text(act, "", Look.T_BODY, act.INK, Look.MEDIUM);
        t.setText(label);
        t.setGravity(Gravity.CENTER);
        t.setFocusable(true);
        if (android.os.Build.VERSION.SDK_INT >= 26) t.setDefaultFocusHighlightEnabled(false);
        GradientDrawable on = Look.box(Look.INK, KEY_H / 2f);
        t.setOnFocusChangeListener((v, f) -> {
            t.setBackground(f ? on : null);
            t.setTextColor(f ? 0xFF000000 : act.INK);
        });
        t.setOnClickListener(v -> r.run());
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(Look.u(Math.round(units * KEY_W + (units - 1) * GAP)), Look.u(KEY_H));
        p.setMargins(Look.u(GAP / 2), Look.u(GAP / 2), Look.u(GAP / 2), Look.u(GAP / 2));
        l.addView(t, p);
        return t;
    }

    private int at() { return Math.max(0, Math.min(in.getSelectionEnd(), in.length())); }

    private void move(int by) {
        Editable t = in.getText();
        in.setSelection(by < 0 ? TextUtils.getOffsetBefore(t, at()) : TextUtils.getOffsetAfter(t, at()));
        show();
    }

    private void type(String s) {
        int i = at();
        in.getText().insert(i, s);
        in.setSelection(Math.min(i + s.length(), in.length())); // a length limit may have refused it
        show();
    }

    private void delete() {
        Editable t = in.getText();
        int i = at();
        if (i > 0) t.delete(TextUtils.getOffsetBefore(t, i), i);
        show();
    }

    private void show() {
        CharSequence t = in.getText();
        boolean none = t.length() == 0;
        String x = in.getTransformationMethod() instanceof android.text.method.PasswordTransformationMethod
                ? new String(new char[t.length()]).replace('\0', '•') : t.toString();
        android.text.SpannableString typed = new android.text.SpannableString(x.substring(0, at()) + "|" + x.substring(at()));
        typed.setSpan(new android.text.style.ForegroundColorSpan(Logo.ORANGE), at(), at() + 1, 0);
        line.setText(none ? in.getHint() : typed);
        line.setTextColor(none ? Look.INK3 : act.INK);
    }

    private void finish() {
        close();
        int action = in.getImeOptions() & EditorInfo.IME_MASK_ACTION;
        if (action > EditorInfo.IME_ACTION_NONE) in.onEditorAction(action);
    }
}
