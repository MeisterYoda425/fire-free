"""
Wächter: merkt sich, wie viele Einträge jede Jellyfin-Bibliothek hat, und schlägt Alarm, wenn plötzlich viele fehlen
(z. B. eine `.ignore` im Bibliotheksordner, ein fehlender oder unlesbarer Ordner). Prüft außerdem, ob jede umgewandelte Datei
noch so lang ist wie ihr Original in `<Bibliothek>/.originale`. Nur lesen: der Wächter repariert nichts.

Aufruf: watchdog.run(log, api, state_path, duration_of) bei jedem Durchlauf und einmal pro Stunde.
notices(state_path) liefert die roten Hinweise für die Status-Seite, accept(state_path, name) übernimmt einen neuen Stand.
"""
import os
import threading
import time

import ffconfig  # next to this file
import mediafix  # next to this file

DROP_PCT, DROP_MIN = 0.10, 5  # alarm: more than 10 % AND at least 5 items fewer (or down to 0)
STABLE_DAYS = 7  # a lower count that stays the same this long becomes the new normal
BASE_DAYS = 7  # slow loss: the count is also compared with the one from this long ago (a few % a day never trips DROP_PCT)
CONV_SECONDS, CONV_PCT = 2.0, 0.005  # a converted file may differ from its original by max(2 s, 0.5 %)
PROBES_PER_PASS = 150  # new duration probes per pass (the rest follows next hour)
REMIND = 24 * 3600  # repeat the log line of a standing alarm once a day
LOCK = threading.Lock()  # one pass at a time (hourly thread and the normal pass may meet)
NOTICES = []  # what the status page shows (rebuilt after every pass); [{'art','id','text'}]


def load(path, load_json):
    """State from disk; whatever has the wrong type (hand-edited, half-written, older version) is dropped, not trusted."""
    d = load_json(path, {})
    if not isinstance(d, dict):
        d = {}
    for k, v in (("libs", {}), ("conv", {}), ("dur", {})):
        if not isinstance(d.get(k), dict):
            d[k] = v
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
    d["libs"] = {k: v for k, v in d["libs"].items() if isinstance(v, dict) and num(v.get("good"))}
    for v in d["libs"].values():
        a = v.get("alarm")
        if a is not None and not (isinstance(a, dict) and num(a.get("count")) and num(a.get("since"))):
            v["alarm"] = None
        if "base" in v and not (isinstance(v["base"], dict) and num(v["base"].get("n")) and num(v["base"].get("t"))):
            del v["base"]
    d["conv"] = {k: v for k, v in d["conv"].items() if isinstance(v, dict) and all(x in v for x in ("original", "neu", "alt"))}
    d["dur"] = {k: v for k, v in d["dur"].items() if isinstance(v, (list, tuple)) and len(v) == 2 and num(v[0])}
    return d


def is_drop(good, now):
    return bool(good) and (now == 0 or (good - now >= DROP_MIN and (good - now) / good > DROP_PCT))


def conv_tolerance(orig_seconds):
    return max(CONV_SECONDS, CONV_PCT * (orig_seconds or 0))


def causes(locations):
    """Probable reasons why a library looks empty, from the library's folders (German, short)."""
    out = []
    for loc in locations:
        if ffconfig.POLICY[0] is not None and ffconfig.POLICY[0].why(loc, False):
            continue  # not one of the chosen folders: never looked into
        name = os.path.basename(loc.rstrip("/")) or loc
        if not os.path.isdir(loc):
            out.append(f"Ordner {name} fehlt (Laufwerk nicht eingehängt?)")
            continue
        if not os.access(loc, os.R_OK | os.X_OK):
            out.append(f"Ordner {name} ist nicht lesbar (Rechte)")
        elif os.path.exists(os.path.join(loc, ".ignore")):
            out.append(f"{name}: .ignore im Bibliotheksordner (Jellyfin blendet alles aus)")
        else:
            try:
                if not any(True for _ in os.scandir(loc)):
                    out.append(f"Ordner {name} ist leer")
            except OSError:
                out.append(f"Ordner {name} ist nicht lesbar")
    return out or ["keine Ursache im Ordner gefunden (Jellyfin-Scan, Datenbank?)"]


def check_counts(state, libs, scanning, now, log, why=causes):
    """libs: [(name, item count, [folders])]. Updates state['libs'] in place; returns nothing. Pure apart from `why`/`log`."""
    if scanning:  # numbers wobble during a scan: neither alarm nor accept
        return
    for name, n, locs in libs:
        s = state["libs"].setdefault(name, {"good": n, "alarm": None})
        a = s.get("alarm")
        base = s.get("base")
        if not isinstance(base, dict):
            base = s["base"] = {"n": n, "t": now}
        if not is_drop(s["good"], n) and now - base["t"] >= BASE_DAYS * 86400:
            if is_drop(base["n"], n):  # steady slow loss: small steps never trip the check against the last count
                s["good"] = base["n"]
            else:
                s["base"] = {"n": n, "t": now}
        if not is_drop(s["good"], n):
            s["good"], s["alarm"] = n, None
            if a:
                s["base"] = {"n": n, "t": now}
                log(f"✓ Wächter: {name} hat wieder {n} Einträge")
            continue
        if not a or a["count"] != n:  # new alarm, or the count moved again: stability starts over
            a = s["alarm"] = {"count": n, "since": now, "logged": None}
        if now - a["since"] >= STABLE_DAYS * 86400:
            log(f"Wächter: {name} blieb {STABLE_DAYS} Tage bei {n} Einträgen (vorher {s['good']}), neuer Stand angenommen")
            s["good"], s["alarm"], s["base"] = n, None, {"n": n, "t": now}
            continue
        a["ursachen"] = why(locs)
        if a["logged"] is None or now - a["logged"] >= REMIND:
            a["logged"] = now
            log(f"✗ Wächter: {name} hat nur noch {n} statt {s['good']} Einträge · mögliche Ursache: " + "; ".join(a["ursachen"]))


def check_conversions(state, files, originals_of, duration_of, log, budget=PROBES_PER_PASS):
    """files: library files (paths). originals_of(path) -> stored originals. duration_of(path) -> seconds | None.
    Durations are cached by path + mtime in state['dur']; at most `budget` new probes per call."""
    dur, probes = state["dur"], [0]

    def get(p):
        try:
            m = os.path.getmtime(p)
        except OSError:
            return None
        c = dur.get(p)
        if c and c[0] == m:
            return c[1]
        if probes[0] >= budget:
            return None
        probes[0] += 1
        d = dur[p] = [m, duration_of(p)]
        return d[1]

    bad, seen = {}, set()
    for f in files:
        for o in originals_of(f):
            seen.update((f, o))
            a, b = get(f), get(o)
            if a and b and abs(a - b) > conv_tolerance(b):
                bad[f] = {"original": os.path.basename(o), "neu": round(a), "alt": round(b)}
                break
    for f in list(state["conv"]):
        if f not in bad and f in seen:
            del state["conv"][f]  # fixed (or both files probed again and now match)
    for f, v in bad.items():
        if f not in state["conv"]:
            log(f"✗ Wächter: {os.path.basename(f)} ist {mediafix.hm(v['neu'])} lang, das Original {mediafix.hm(v['alt'])} · Umwandlung prüfen")
        state["conv"][f] = v
    for f in list(state["conv"]):
        if not os.path.exists(f):
            del state["conv"][f]
    for p in list(dur):
        if p not in seen and not os.path.exists(p):
            del dur[p]
    return probes[0]


def scanning(api):
    """True while Jellyfin runs a library scan."""
    try:
        return any(t.get("Key") == "RefreshLibrary" and t.get("State") == "Running" for t in api("/ScheduledTasks"))
    except Exception:
        return False


def run(log, api, state_path, load_json, save_json, duration_of):
    """One pass. Never raises: the Wächter must not stop the service."""
    if not LOCK.acquire(blocking=False):
        return
    try:
        state = load(state_path, load_json)
        now = time.time()
        try:
            libs = []
            for v in api("/Library/VirtualFolders"):
                if not v.get("ItemId") or not v.get("Name"):
                    continue
                n = api(f"/Items?ParentId={v['ItemId']}&Recursive=true&IsFolder=false&Limit=0&EnableImages=false")["TotalRecordCount"]
                libs.append((v["Name"], int(n), v.get("Locations") or []))
            check_counts(state, libs, scanning(api), now, log)
        except Exception as e:
            log(f"✗ Wächter: Zählung nicht möglich: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}")
        try:
            files = [p for p in mediafix.find_files() if os.path.isdir(os.path.join(mediafix.lib_of(p), ".originale"))]
            check_conversions(state, files, lambda p: mediafix.sibling_originals(p, backup=False), duration_of, log)
        except Exception as e:
            log(f"✗ Wächter: Längenprüfung nicht möglich: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}")
        save_json(state_path, state)
        NOTICES[:] = notices(state)
    except Exception as e:
        try:
            log(f"✗ Wächter: abgebrochen: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}")
        except Exception:
            pass
    finally:
        LOCK.release()


def notices(d):
    """Red notices for the top of the status page: [{'art','text','id'}]. No paths, only names."""
    out = []
    try:
        for name, s in d["libs"].items():
            a = s.get("alarm")
            if a:
                out.append({"art": "zaehlung", "id": name,
                            "text": f"{name}: nur noch {a['count']} statt {s['good']} Einträge. Mögliche Ursache: " + "; ".join(a.get("ursachen") or [])})
        for f, v in d["conv"].items():
            out.append({"art": "laenge", "id": None,
                        "text": f"{os.path.basename(f)}: {mediafix.hm(v['neu'])} lang, das Original ({v['original']}) {mediafix.hm(v['alt'])}"})
    except Exception:
        pass
    return out[:30]


def accept(state_path, load_json, save_json, name):
    """Button 'neuen Stand annehmen': the lower count becomes the normal one. True if there was such an alarm."""
    with LOCK:
        d = load(state_path, load_json)
        s = d["libs"].get(name)
        if not s or not s.get("alarm"):
            return False
        s["good"], s["alarm"] = s["alarm"]["count"], None
        s["base"] = {"n": s["good"], "t": time.time()}
        save_json(state_path, d)
        NOTICES[:] = notices(d)
        return True


def self_check():
    assert is_drop(100, 89) and not is_drop(100, 90) and not is_drop(100, 91) and not is_drop(30, 27) and is_drop(3, 0) and not is_drop(0, 0)
    assert not is_drop(40, 36) and is_drop(40, 35) and not is_drop(100, 150)  # >10 % and >=5 fewer
    assert conv_tolerance(100) == 2.0 and conv_tolerance(6000) == 30.0
    logs, st, DAY = [], {"libs": {}, "conv": {}, "dur": {}}, 86400
    chk = lambda libs, now, scan=False: check_counts(st, libs, scan, now, logs.append, why=lambda l: ["Ursache"])
    chk([("Filme", 500, [])], 0)  # first sight: that is the normal
    chk([("Filme", 520, [])], 10)
    assert st["libs"]["Filme"]["good"] == 520 and not logs
    chk([("Filme", 0, [])], 20, scan=True)  # running scan: ignored
    assert st["libs"]["Filme"]["alarm"] is None and not logs
    chk([("Filme", 0, [])], 30)
    assert st["libs"]["Filme"]["alarm"]["count"] == 0 and len(logs) == 1 and logs[0].startswith("✗ Wächter: Filme hat nur noch 0 statt 520")
    chk([("Filme", 0, [])], 3600)  # same alarm an hour later: no second line
    assert len(logs) == 1 and st["libs"]["Filme"]["good"] == 520
    chk([("Filme", 0, [])], 30 + 6 * DAY)
    assert st["libs"]["Filme"]["alarm"] and len(logs) == 2  # daily reminder
    chk([("Filme", 2, [])], 30 + 6 * DAY + 10)  # the count moved: stability starts over
    assert st["libs"]["Filme"]["alarm"]["count"] == 2 and st["libs"]["Filme"]["good"] == 520
    chk([("Filme", 2, [])], 30 + 6 * DAY + 10 + 7 * DAY + 1)  # stable for 7 days: accepted
    assert st["libs"]["Filme"]["good"] == 2 and st["libs"]["Filme"]["alarm"] is None and "angenommen" in logs[-1]
    chk([("Serien", 100, [])], 1)
    chk([("Serien", 80, [])], 2)
    assert st["libs"]["Serien"]["alarm"]
    chk([("Serien", 99, [])], 3)  # recovered by itself
    assert st["libs"]["Serien"]["alarm"] is None and logs[-1].startswith("✓ Wächter: Serien hat wieder 99")
    # steady slow loss: -4 % a day never trips the 10 % check, the 7-day baseline does (once, at day 7)
    logs.clear()
    st3 = {"libs": {}, "conv": {}, "dur": {}}
    chk = lambda libs, now, scan=False: check_counts(st3, libs, scan, now, logs.append, why=lambda l: ["Ursache"])
    for day in range(0, 8):
        chk([("Musik", 1000 - 40 * day, [])], 100 * DAY + day * DAY)
        assert (day < 7) == (not logs), (day, logs)
    assert "nur noch 720 statt 1000" in logs[0] and st3["libs"]["Musik"]["alarm"]
    chk([("Musik", 720, [])], 100 * DAY + 7 * DAY + 3600)
    assert len(logs) == 1
    logs.clear()
    chk([("Band", 1000, [])], 200 * DAY)  # a loss under 10 % in a week is no alarm; the baseline moves on
    chk([("Band", 950, [])], 207 * DAY)
    assert not logs and st3["libs"]["Band"]["base"]["n"] == 950
    chk = lambda libs, now, scan=False: check_counts(st, libs, scan, now, logs.append, why=lambda l: ["Ursache"])
    # accept(): button
    import json, tempfile
    td = tempfile.mkdtemp()
    sp = os.path.join(td, "w.json")
    ld = lambda p, d: json.load(open(p)) if os.path.exists(p) else d
    sv = lambda p, o: json.dump(o, open(p, "w"))
    # state with wrong types heals instead of raising
    for bad in ([1, 2], {"libs": [], "conv": 5, "dur": "x"}, {"libs": {"A": 7, "B": {"good": "x"}, "C": {"good": 5, "alarm": 3, "base": []}},
                "conv": {"f": 1}, "dur": {"p": 3, "q": [1.0, 2.0]}}):
        sv(os.path.join(td, "b.json"), bad)
        h = load(os.path.join(td, "b.json"), ld)
        assert set(h) >= {"libs", "conv", "dur"} and all(isinstance(h[k], dict) for k in ("libs", "conv", "dur"))
        check_counts(h, [("C", 5, [])], False, 1, logs.append)
        assert h["libs"]["C"]["alarm"] is None and "base" in h["libs"]["C"] and list(h["dur"]) in ([], ["q"])
    chk([("Serien", 60, [])], 4)
    sv(sp, st)
    assert [x["art"] for x in notices(st)] == ["zaehlung"] and "nur noch 60 statt 99" in notices(st)[0]["text"]
    assert not accept(sp, ld, sv, "Unbekannt") and accept(sp, ld, sv, "Serien") and not NOTICES and ld(sp, {})["libs"]["Serien"]["good"] == 60
    # causes: a root .ignore, a missing folder, an empty folder
    lib = os.path.join(td, "Musikvideos")
    os.makedirs(lib)
    assert "leer" in causes([lib])[0]
    open(os.path.join(lib, ".ignore"), "w").close()
    assert ".ignore" in causes([lib])[0] and "fehlt" in causes([os.path.join(td, "weg")])[0]
    # conversions: 49:44 vs 1:40:59 is an alarm, equal within tolerance is not; cached by mtime
    a, b, c = (os.path.join(td, x) for x in ("a.mkv", "b.m2ts", "c.mkv"))
    for f in (a, b, c):
        open(f, "w").close()
    durs = {a: 2984.0, b: 6059.0, c: 6000.0}
    calls = []
    def dur_of(p):
        calls.append(p)
        return durs[p]
    st2, orig = {"libs": {}, "conv": {}, "dur": {}}, lambda f: [b] if f == a else ([c] if f == b else [])
    logs.clear()
    assert check_conversions(st2, [a], orig, dur_of, logs.append) == 2 and list(st2["conv"]) == [a] and "Umwandlung prüfen" in logs[0]
    check_conversions(st2, [a], orig, dur_of, logs.append)
    assert len(calls) == 2 and len(logs) == 1  # cache hit, no second alarm line
    durs[a] = 6058.0  # file repaired (mtime changes in reality)
    os.utime(a, (1, 1))
    check_conversions(st2, [a], orig, dur_of, logs.append)
    assert not st2["conv"]
    assert check_conversions({"libs": {}, "conv": {}, "dur": {}}, [a, b], orig, dur_of, logs.append, budget=1) == 1  # budget caps probes


if __name__ == "__main__":
    self_check()
    print("ok")
