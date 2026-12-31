package de.firefree.launcher;

import android.app.Activity;
import android.app.Application;
import android.app.Dialog;
import android.graphics.drawable.StateListDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.widget.AbsListView;
import android.widget.BaseAdapter;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;

/**
 * "Zuhause": the devices of the house beside whatever is on the screen (a film goes on). OK switches, left/right (on the phone − and +)
 * changes the value. Also asks "Welches Gerät?" when a sentence fits several. The launcher and the player have the same file.
 */
final class HomeSheet extends Dialog {
    private static final String RECENT = "homeRecent";
    private static HomeSheet open;

    private final Activity a;
    private final Jf jf;
    private final HomeNet net;
    private final HomeLogic.Ask ask; // null = the whole list
    private final List<String> only; // ids to choose from, with `ask`
    private final boolean touch;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final java.util.concurrent.ExecutorService io = java.util.concurrent.Executors.newSingleThreadExecutor();
    private final Map<HomeLogic.Dev, HomeLogic.Act> waiting = new HashMap<>(); // values that still move under the thumb
    private List<HomeLogic.Row> rows = new ArrayList<>();
    private final List<String> recent;
    private TextView title, sub;
    private ListView list;
    private HomeLogic.Dev sure;    // a delicate device: "wirklich?" is on the screen
    private HomeLogic.Act sureAct;
    private List<HomeLogic.Row> before; // the list behind the question
    private int beforeAt;
    private int orders;    // an answer older than the last order would jump back

    private HomeSheet(Activity a, Jf jf, HomeNet net, HomeLogic.Ask ask, List<HomeLogic.Dev> from, boolean touch) {
        super(a, android.R.style.Theme_Translucent_NoTitleBar);
        this.a = a;
        this.jf = jf;
        this.net = net;
        this.ask = ask;
        this.touch = touch;
        recent = new ArrayList<>(Arrays.asList(jf.prefs.getString(RECENT, "").split("\n")));
        List<String> ids = new ArrayList<>();
        if (from != null) for (HomeLogic.Dev d : from) { ids.add(d.id); rows.add(new HomeLogic.Row(null, d)); }
        only = ids;
    }

    static void open(Activity a, Jf jf, boolean touch) { show(new HomeSheet(a, jf, HomeNet.of(jf), null, null, touch)); }

    private static void show(HomeSheet s) {
        close();
        open = s;
        s.show();
    }

    static void close() { if (open != null) try { open.dismiss(); } catch (RuntimeException gone) {} }

    // ------------------------------------------------------------------ spoken

    /** Does what the sentence asks of a device. `otherwise`: it is not about one of the devices. Both callbacks on the main thread. */
    static void say(Activity a, Jf jf, String said, Runnable otherwise, Consumer<String> note) {
        HomeLogic.Ask q = HomeNet.on ? HomeLogic.ask(said) : null;
        if (q == null) { otherwise.run(); return; }
        HomeNet net = HomeNet.of(jf);
        Handler ui = new Handler(Looper.getMainLooper());
        new Thread(() -> {
            HomeNet.State s;
            try { s = net.load(); } catch (Exception e) { ui.post(otherwise); return; } // most likely a title after all
            List<HomeLogic.Dev> hit = HomeLogic.match(s.devs, q), can = new ArrayList<>();
            for (HomeLogic.Dev d : hit) if (HomeLogic.act(d, q) != null) can.add(d);
            if (hit.isEmpty()) { ui.post(otherwise); return; }
            if (can.isEmpty()) {
                HomeLogic.Dev d = hit.get(0);
                ui.post(() -> note.accept(hit.size() > 1 ? "Das geht mit diesen Geräten nicht" : d.erreichbar ? "Das geht mit „" + d.name + "“ nicht" : "„" + d.name + "“ ist nicht erreichbar"));
                return;
            }
            if (can.size() > 1 || !HomeLogic.may(can.get(0), false)) {
                ui.post(() -> { if (!a.isFinishing() && !a.isDestroyed()) show(new HomeSheet(a, jf, net, q, can, false)); });
                return;
            }
            HomeLogic.Dev d = can.get(0);
            HomeLogic.Act act = HomeLogic.act(d, q);
            String text;
            try { net.act(d, act, false); HomeLogic.apply(d, act); text = d.name + ": " + HomeLogic.value(d); remember(jf, d.id); } catch (Exception e) { text = HomeNet.text(e); }
            String t = text;
            ui.post(() -> note.accept(t));
        }, "ff-home-say").start();
    }

    private static void remember(Jf jf, String id) {
        List<String> l = HomeLogic.used(Arrays.asList(jf.prefs.getString(RECENT, "").split("\n")), id);
        jf.prefs.edit().putString(RECENT, TextUtils.join("\n", l)).apply();
    }

    // ------------------------------------------------------------------ the sheet

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        LinearLayout box = new LinearLayout(a);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setBackground(Look.box(0xFF161618, touch ? 0 : 14));
        int side = Look.u(touch ? 12 : 16);
        box.setPadding(side, Look.u(touch ? 40 : 20), side, 0);
        title = label(heading(), 20, 0xFFFFFFFF, true);
        title.setPadding(Look.u(12), 0, Look.u(12), Look.u(6));
        title.setMaxLines(2);
        box.addView(title);
        sub = label("", 13, 0xFF9A9AA4, false);
        sub.setPadding(Look.u(12), Look.u(4), Look.u(12), Look.u(10));
        sub.setMaxLines(2);
        box.addView(sub);
        list = new ListView(a);
        list.setDivider(null);
        list.setVerticalScrollBarEnabled(false);
        list.setClipToPadding(false);
        list.setPadding(0, 0, 0, Look.u(24));
        StateListDrawable sel = new StateListDrawable();
        sel.addState(new int[] {android.R.attr.state_pressed}, Look.box(0x33FFFFFF, 10));
        sel.addState(new int[] {}, Look.box(touch ? 0 : 0x26FFFFFF, 10));
        list.setSelector(sel);
        list.setAdapter(cards);
        list.setOnItemClickListener((p, v, i, id) -> press(rows.get(i).d));
        list.setOnKeyListener((v, k, e) -> {
            if (k != KeyEvent.KEYCODE_DPAD_LEFT && k != KeyEvent.KEYCODE_DPAD_RIGHT) return false;
            int i = list.getSelectedItemPosition();
            if (e.getAction() == KeyEvent.ACTION_DOWN && ask == null && sure == null && i >= 0 && i < rows.size() && rows.get(i).d != null) step(rows.get(i).d, k == KeyEvent.KEYCODE_DPAD_LEFT ? -1 : 1);
            return true;
        });
        box.addView(list, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(box);
        Window w = getWindow();
        w.getDecorView().setSystemUiVisibility(a.getWindow().getDecorView().getSystemUiVisibility());
        int m = touch ? 0 : Look.u(24);
        WindowManager.LayoutParams p = w.getAttributes();
        p.gravity = Gravity.END | Gravity.TOP;
        p.x = p.y = m;
        p.width = touch ? -1 : Look.u(400);
        p.height = touch ? -1 : a.getResources().getDisplayMetrics().heightPixels - 2 * m;
        p.windowAnimations = android.R.style.Animation_Dialog;
        w.setAttributes(p);
        a.getApplication().registerActivityLifecycleCallbacks(life);
        setOnDismissListener(x -> {
            ui.removeCallbacksAndMessages(null);
            for (Map.Entry<HomeLogic.Dev, HomeLogic.Act> e : new ArrayList<>(waiting.entrySet())) send(e.getKey(), e.getValue(), false); // the last value counts, also when it closes
            io.shutdown();
            a.getApplication().unregisterActivityLifecycleCallbacks(life);
            if (open == this) open = null;
        });
        quiet.run();
        if (ask == null) { note("Wird geladen …"); load.run(); }
        else if (rows.size() == 1) confirm(rows.get(0).d, HomeLogic.act(rows.get(0).d, ask));
    }

    private TextView label(String s, float size, int color, boolean bold) {
        TextView t = Look.text(a, s, size, color, bold ? Look.BOLD : Look.REGULAR);
        t.setEllipsize(TextUtils.TruncateAt.END);
        return t;
    }

    private String heading() { return ask == null ? "Zuhause" : "Welches Gerät?"; }

    private void note(String s) { sub.setText(s); sub.setVisibility(s.isEmpty() ? View.GONE : View.VISIBLE); }

    private void say(String s) {
        note(s);
        ui.removeCallbacks(quiet);
        ui.postDelayed(quiet, 5000);
    }
    private final Runnable quiet = () -> note("");

    /** Every ten seconds, and a moment after an order. */
    private final Runnable load = new Runnable() {
        @Override public void run() {
            ui.removeCallbacks(this);
            int n = orders;
            io.execute(() -> {
                HomeNet.State s = null;
                String bad = null;
                try { s = net.load(); if (!s.bereit) bad = s.an ? s.fehler : "Home Assistant ist in Fire Free ausgeschaltet."; } catch (Exception e) { bad = HomeNet.text(e); }
                HomeNet.State got = s;
                String no = bad;
                ui.post(() -> {
                    if (!isShowing()) return;
                    if (no != null) say(no);
                    else if (n == orders && waiting.isEmpty()) fill(got.devs);
                    ui.removeCallbacks(this);
                    ui.postDelayed(this, 10_000);
                });
            });
        }
    };

    private void fill(List<HomeLogic.Dev> devs) {
        if (sure != null) return; // nothing changes under the question
        int at = list.getSelectedItemPosition();
        boolean first = rows.isEmpty();
        HomeLogic.Dev had = at >= 0 && at < rows.size() ? rows.get(at).d : null;
        rows = HomeLogic.rows(devs, recent);
        cards.notifyDataSetChanged();
        if (first) { note(rows.isEmpty() ? "Es ist kein Gerät freigegeben." : ""); if (rows.isEmpty()) return; if (!touch) { list.requestFocus(); list.setSelection(1); } return; }
        if (had == null || at < rows.size() && rows.get(at).d != null && rows.get(at).d.id.equals(had.id)) return;
        for (int i = 0; i < rows.size(); i++) if (rows.get(i).d != null && rows.get(i).d.id.equals(had.id)) { list.setSelection(i); return; } // devices came or went: stay on the same one
    }

    private void press(HomeLogic.Dev d) {
        if (d == null) return;
        if (sure != null) {
            HomeLogic.Dev s = sure;
            HomeLogic.Act does = sureAct;
            boolean yes = d.id.equals("ja");
            back();
            if (yes) go(s, does, true); else if (ask != null) dismiss();
            return;
        }
        HomeLogic.Act act = ask != null ? HomeLogic.act(d, ask) : HomeLogic.press(d);
        if (act != null) go(d, act, false); else if (!d.erreichbar) say("„" + d.name + "“ ist nicht erreichbar.");
    }

    private void go(HomeLogic.Dev d, HomeLogic.Act act, boolean yes) {
        if (!HomeLogic.may(d, yes)) { confirm(d, act); return; }
        waiting.remove(d);
        apply(d, act);
        send(d, act, yes);
        if (ask != null) dismiss();
    }

    /** "Wirklich?" in place of the list, the focus on "Abbrechen": two quick presses of OK change nothing. */
    private void confirm(HomeLogic.Dev d, HomeLogic.Act act) {
        before = rows;
        beforeAt = list.getSelectedItemPosition();
        sure = d;
        sureAct = act;
        rows = new ArrayList<>();
        for (String[] s : new String[][] {{"nein", "Abbrechen"}, {"ja", "Ja, schalten"}}) {
            HomeLogic.Dev o = new HomeLogic.Dev();
            o.id = s[0];
            o.name = s[1];
            rows.add(new HomeLogic.Row(null, o));
        }
        title.setText("„" + d.name + "“ wirklich schalten?");
        cards.notifyDataSetChanged();
        list.requestFocus();
        list.setSelection(0);
    }

    private void back() {
        sure = null;
        rows = before;
        title.setText(heading());
        cards.notifyDataSetChanged();
        list.setSelection(Math.max(0, beforeAt));
    }

    @Override public void onBackPressed() { if (sure != null && ask == null) back(); else super.onBackPressed(); }

    private void step(HomeLogic.Dev d, int dir) {
        HomeLogic.Act act = HomeLogic.step(d, dir);
        if (act == null || sure != null) return;
        if (!HomeLogic.may(d, false)) { confirm(d, act); return; }
        apply(d, act);
        waiting.put(d, act);
        ui.removeCallbacks(rest);
        ui.postDelayed(rest, 350);
    }
    private final Runnable rest = () -> {
        Map<HomeLogic.Dev, HomeLogic.Act> now = new HashMap<>(waiting);
        waiting.clear();
        for (Map.Entry<HomeLogic.Dev, HomeLogic.Act> e : now.entrySet()) send(e.getKey(), e.getValue(), false);
    };

    private void apply(HomeLogic.Dev d, HomeLogic.Act act) {
        orders++;
        HomeLogic.apply(d, act);
        cards.notifyDataSetChanged();
    }

    private void send(HomeLogic.Dev d, HomeLogic.Act act, boolean yes) {
        remember(jf, d.id);
        io.execute(() -> {
            String bad = null;
            try { String t = net.act(d, act, yes); if (act.aktion.equals("gutenacht")) bad = t; } catch (Exception e) { bad = HomeNet.text(e); }
            String no = bad;
            ui.post(() -> {
                if (!isShowing()) { if (no != null && !a.isFinishing()) android.widget.Toast.makeText(a, no, android.widget.Toast.LENGTH_LONG).show(); return; }
                if (no != null) say(no);
                ui.removeCallbacks(load);
                ui.postDelayed(load, 1200); // the new state comes a moment later
            });
        });
    }

    // ------------------------------------------------------------------ lines: only the visible ones exist

    private static final class Line { TextView name, room, value; TextView[] by; HomeLogic.Dev d; }

    private final BaseAdapter cards = new BaseAdapter() {
        @Override public int getCount() { return rows.size(); }
        @Override public Object getItem(int i) { return rows.get(i); }
        @Override public long getItemId(int i) { return i; }
        @Override public int getViewTypeCount() { return 2; }
        @Override public int getItemViewType(int i) { return rows.get(i).d == null ? 0 : 1; }
        @Override public boolean areAllItemsEnabled() { return false; }
        @Override public boolean isEnabled(int i) { return rows.get(i).d != null; }

        @Override public View getView(int i, View old, ViewGroup parent) {
            HomeLogic.Row r = rows.get(i);
            if (r.d == null) {
                TextView h = old != null ? (TextView) old : label("", 13, 0xFF9A9AA4, true);
                h.setPadding(Look.u(12), Look.u(16), Look.u(12), Look.u(6));
                h.setText(r.head);
                return h;
            }
            LinearLayout v = old != null ? (LinearLayout) old : line();
            Line l = (Line) v.getTag();
            HomeLogic.Dev d = l.d = r.d;
            l.name.setText(d.name);
            l.name.setAlpha(d.erreichbar ? 1f : .5f);
            boolean room = !d.raum.isEmpty() && (ask != null || i <= HomeLogic.RECENT && "Zuletzt benutzt".equals(rows.get(0).head) || !HomeLogic.use(d)); // elsewhere it is the heading
            String is = d.art.equals("heizung") && !Double.isNaN(d.ist) ? "Jetzt " + HomeLogic.num(d.ist) + " °C" : "";
            l.room.setText(room && !is.isEmpty() ? d.raum + " · " + is : room ? d.raum : is);
            l.room.setVisibility(l.room.length() == 0 ? View.GONE : View.VISIBLE);
            boolean moves = ask == null && (HomeLogic.step(d, -1) != null || HomeLogic.step(d, 1) != null);
            l.value.setText(moves && !touch ? "‹  " + HomeLogic.value(d) + "  ›" : HomeLogic.value(d));
            l.value.setTextColor(d.erreichbar && d.an && HomeLogic.use(d) ? 0xFFFFFFFF : 0xFFB0B0B0);
            if (l.by != null) for (int k = 0; k < 2; k++) l.by[k].setVisibility(moves ? View.VISIBLE : View.GONE);
            v.setContentDescription(d.name + (d.raum.isEmpty() ? "" : ", " + d.raum) + ", " + HomeLogic.value(d));
            return v;
        }
    };

    private LinearLayout line() {
        LinearLayout v = new LinearLayout(a);
        v.setGravity(Gravity.CENTER_VERTICAL);
        v.setMinimumHeight(Look.u(52));
        v.setPadding(Look.u(12), Look.u(6), Look.u(12), Look.u(6));
        v.setLayoutParams(new AbsListView.LayoutParams(-1, -2));
        Line l = new Line();
        LinearLayout names = new LinearLayout(a);
        names.setOrientation(LinearLayout.VERTICAL);
        names.addView(l.name = label("", 15, 0xFFFFFFFF, false));
        names.addView(l.room = label("", 13, 0xFF9A9AA4, false));
        l.name.setSingleLine(true);
        l.room.setSingleLine(true);
        v.addView(names, new LinearLayout.LayoutParams(0, -2, 1));
        if (touch) { l.by = new TextView[2]; v.addView(l.by[0] = button("−", l, -1)); }
        v.addView(l.value = label("", 14, 0xFFB0B0B0, false));
        l.value.setSingleLine(true);
        l.value.setMaxWidth(Look.u(150));
        l.value.setPadding(Look.u(10), 0, Look.u(touch ? 10 : 0), 0);
        if (touch) v.addView(l.by[1] = button("+", l, 1));
        v.setTag(l);
        return v;
    }

    private TextView button(String s, Line l, int dir) {
        TextView b = label(s, 20, 0xFFFFFFFF, false);
        b.setGravity(Gravity.CENTER);
        b.setBackground(Look.box(0xFF3A3A3E, 22));
        b.setLayoutParams(new LinearLayout.LayoutParams(Look.u(44), Look.u(44)));
        b.setContentDescription(dir < 0 ? "Weniger" : "Mehr");
        b.setOnClickListener(x -> step(l.d, dir));
        b.setFocusable(false); // the line itself stays tappable
        return b;
    }

    /** Gone with the page it belongs to (Home, a film that begins). */
    private final Application.ActivityLifecycleCallbacks life = new Application.ActivityLifecycleCallbacks() {
        @Override public void onActivityStopped(Activity x) { if (x == a) dismiss(); }
        @Override public void onActivityCreated(Activity x, Bundle b) {}
        @Override public void onActivityStarted(Activity x) {}
        @Override public void onActivityResumed(Activity x) {}
        @Override public void onActivityPaused(Activity x) {}
        @Override public void onActivitySaveInstanceState(Activity x, Bundle b) {}
        @Override public void onActivityDestroyed(Activity x) { if (x == a) dismiss(); }
    };
}
