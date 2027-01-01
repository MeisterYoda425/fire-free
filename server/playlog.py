"""
Listening/watching log: what ran when and for how long, per Jellyfin user, from GET /Sessions.

SQLite (crash-safe by itself) in the service's data folder. Nothing is recorded for a user until the administrator ticks them on the status page (table "users", empty at first).

All state is in the open rows, so a restart of the service
(execv after a pass) goes on in the same row instead of counting a second play.
shortcut: a title skipped within one poll (5 s) is not seen; shorten EVERY if that matters.
"""
import contextlib
import datetime
import os
import sqlite3
import tempfile
import threading

EVERY = 5  # s between two looks at the sessions
GRACE = 20  # s: the next title counts as "followed directly" (a skip is possible)
GONE = 60  # s without the session playing anything: the play is over
RESUME = 1800  # s: the same title in the same session still goes on in its row (service restart)
KINDS = ("Audio", "Movie", "Episode", "MusicVideo", "AudioBook")
PATH = [None]  # database file, set by start()
LOCK = threading.Lock()  # a poll and a change of the chosen users never overlap
LAST = [0.0, 0.0]  # last answer from Jellyfin; no row is closed for being absent before the second time

SCHEMA = """CREATE TABLE IF NOT EXISTS plays(id INTEGER PRIMARY KEY, user TEXT, session TEXT, item TEXT, kind TEXT, name TEXT, artist TEXT,
start INTEGER, heard REAL, runtime REAL, pos REAL, max_pos REAL, seen REAL, changed REAL, skipped INTEGER DEFAULT 0, open INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS plays_user ON plays(user, start);
CREATE INDEX IF NOT EXISTS plays_open ON plays(open);
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY)"""


@contextlib.contextmanager
def db():
    """One connection per use, committed and closed (`with connect()` alone does not close)."""
    con = sqlite3.connect(PATH[0], timeout=10)
    try:
        con.row_factory = sqlite3.Row
        with con:
            yield con
    finally:
        con.close()


def start(path):
    PATH[0] = path
    LAST[:] = [0.0, 0.0]
    with db() as con:
        con.executescript(SCHEMA)


def chosen():
    """The users whose plays are recorded."""
    if not PATH[0]:
        return set()
    with db() as con:
        return {r[0] for r in con.execute("SELECT id FROM users")}


def choose(user, on):
    with LOCK, db() as con:
        if on:
            con.execute("INSERT OR IGNORE INTO users(id) VALUES(?)", (user,))
        else:
            con.execute("DELETE FROM users WHERE id=?", (user,))
            con.execute("UPDATE plays SET open=0 WHERE user=? AND open=1", (user,))


def delete(user):
    """Removes a history; False (nothing removed) while the user is still being recorded."""
    with LOCK, db() as con:
        if con.execute("SELECT 1 FROM users WHERE id=?", (user,)).fetchone():
            return False
        con.execute("DELETE FROM plays WHERE user=?", (user,))
    return True


def counts():
    """{user id: stored plays}"""
    with db() as con:
        return {r[0]: r[1] for r in con.execute("SELECT user, count(*) FROM plays GROUP BY user")}


def poll(sessions, now):
    """One look at GET /Sessions. Call only with an answer that arrived: no answer means unknown, not "stopped"."""
    with LOCK, db() as con:
        allowed = {r[0] for r in con.execute("SELECT id FROM users")}
        if now - LAST[0] > GRACE:  # Jellyfin (or this service) was away: players need a moment to report again
            LAST[1] = now + GONE
        LAST[0] = now
        rows = {(r["session"], r["user"]): r for r in con.execute("SELECT * FROM plays WHERE open=1 ORDER BY id")}
        for s in sessions or []:
            it, st, key = s.get("NowPlayingItem") or {}, s.get("PlayState") or {}, (s.get("Id"), s.get("UserId"))
            if not it.get("Id") or it.get("Type") not in KINDS or not all(key) or key[1] not in allowed:
                continue
            pos, run = (st.get("PositionTicks") or 0) / 1e7, (it.get("RunTimeTicks") or 0) / 1e7
            r = rows.pop(key, None)
            again = r is not None and run > 0 and r["pos"] > 0.8 * run and pos < 0.2 * run  # repeat: from near the end to near the start
            if r is not None and r["item"] == it["Id"] and not again and now - r["seen"] <= RESUME:
                step, heard, changed = pos - r["pos"], r["heard"], r["changed"]
                if step > 0:  # a jump forward counts at most the time that passed
                    heard += min(step, now - changed)
                if step or st.get("IsPaused"):  # clients report the position every few seconds: keep the older time until it moves
                    changed = now
                con.execute("UPDATE plays SET heard=?, pos=?, max_pos=max(max_pos,?), seen=?, changed=? WHERE id=?", (heard, pos, pos, now, changed, r["id"]))
                continue
            if r is not None:
                close(con, r, followed=r["item"] != it["Id"] and now - r["seen"] <= GRACE)
            artist = it.get("SeriesName") or ", ".join(it.get("Artists") or []) or it.get("AlbumArtist") or ""
            first = min(pos, EVERY)  # first sight: a resumed film starts far in, those minutes were not watched now
            con.execute("INSERT INTO plays(user,session,item,kind,name,artist,start,heard,runtime,pos,max_pos,seen,changed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (key[1], key[0], it["Id"], it["Type"], it.get("Name") or "", artist, int(now - first), first, run, pos, pos, now, now))
        for r in rows.values():
            if now - r["seen"] > GONE and now >= LAST[1]:
                close(con, r, followed=False)


def close(con, r, followed):
    """Skipped = something else followed directly and less than half was heard (stopping alone is not a skip)."""
    run = r["runtime"]
    skipped = followed and run > 0 and r["max_pos"] < 0.5 * run and r["heard"] < min(0.5 * run, 300)
    con.execute("UPDATE plays SET open=0, skipped=? WHERE id=?", (int(skipped), r["id"]))


def loop(sessions, stop, log, clock):
    bad = ""
    while not stop.wait(EVERY):
        try:
            if not chosen():  # nobody ticked: Jellyfin is not even asked
                continue
            poll(sessions(), clock())
            bad = ""
        except Exception as e:  # Jellyfin restarts now and then; say it once
            if type(e).__name__ != bad:
                bad = type(e).__name__
                log(f"Hörprotokoll: Sitzungen nicht lesbar ({bad})")


# ---------- evaluations: always for one user ----------

def _ts(d):
    return datetime.datetime(d.year, d.month, d.day).timestamp()  # local midnight


def _top(where, args, limit, order="sekunden"):
    sql = ("SELECT item id, kind art, name, artist kuenstler, CAST(sum(heard) AS INTEGER) sekunden, sum(skipped=0) gehoert, sum(skipped) uebersprungen,"
           " max(start) zuletzt FROM plays WHERE " + where + f" GROUP BY item ORDER BY {order} DESC, zuletzt DESC LIMIT ?")
    with db() as con:
        return [dict(r) for r in con.execute(sql, (*args, limit))]


def _filter(user, since=0, until=1 << 62, kind=None):
    return "user=? AND start>=? AND start<?" + (" AND kind=?" if kind else ""), (user, since, until, *([kind] if kind else []))


def meist(user, now, tage=30, art=None, limit=50):
    return {"tage": tage, "titel": _top(*_filter(user, now - tage * 86400, kind=art), limit)}


def uebersprungen(user, now, tage=90, limit=50):
    where, args = _filter(user, now - tage * 86400)
    rows = _top(where, args, 100000, "uebersprungen")
    return {"tage": tage, "titel": [r for r in rows if r["uebersprungen"] >= 2 and r["uebersprungen"] >= r["gehoert"]][:limit]}


def tageszeit(user, now, tage=90, limit=10):
    out = {}
    for name, hours in (("morgens", range(5, 11)), ("mittags", range(11, 17)), ("abends", range(17, 22)), ("nachts", (22, 23, 0, 1, 2, 3, 4))):
        where, args = _filter(user, now - tage * 86400)
        where += f" AND CAST(strftime('%H', start, 'unixepoch', 'localtime') AS INTEGER) IN ({','.join(map(str, hours))})"
        with db() as con:
            seconds = con.execute("SELECT CAST(total(heard) AS INTEGER) FROM plays WHERE " + where, args).fetchone()[0]
        out[name] = {"sekunden": seconds, "titel": _top(where, args, limit)}
    return {"tage": tage, "zeiten": out}


def vor_einem_jahr(user, today, limit=50):
    day = today.replace(year=today.year - 1, day=28 if (today.month, today.day) == (2, 29) else today.day)
    return {"datum": day.isoformat(), "titel": _top(*_filter(user, _ts(day), _ts(day + datetime.timedelta(1))), limit)}


def liste(user, vor=0, art=None, limit=100):
    """The single plays, newest first; `vor`: only those before this number (the last one of the page before)."""
    where, args = _filter(user, kind=art)
    with db() as con:
        return {"titel": [dict(r) for r in con.execute(
            "SELECT id nr, item id, kind art, name, artist kuenstler, start wann, CAST(heard AS INTEGER) sekunden, skipped uebersprungen FROM plays WHERE " + where
            + (" AND id<?" if vor else "") + " ORDER BY plays.id DESC LIMIT ?", (*args, *([vor] if vor else []), limit))]}


def _sums(where, args):
    """Seconds, plays and skips per kind, seconds per day."""
    with db() as con:
        return {"arten": {r[0]: {"sekunden": int(r[1]), "wiedergaben": r[2], "uebersprungen": r[3]}
                          for r in con.execute("SELECT kind, total(heard), count(*), total(skipped) FROM plays WHERE " + where + " GROUP BY kind", args)},
                "tage": {r[0]: int(r[1]) for r in con.execute("SELECT date(start,'unixepoch','localtime'), total(heard) FROM plays WHERE " + where + " GROUP BY 1 ORDER BY 1", args)}}


def gesamt(user):
    """Since the log was switched on."""
    return _sums(*_filter(user))


def monat(user, month):
    """month "YYYY-MM"; ValueError when it is none."""
    first = datetime.datetime.strptime(month, "%Y-%m").date()
    nxt = (first + datetime.timedelta(32)).replace(day=1)
    where, args = _filter(user, _ts(first), _ts(nxt))
    with db() as con:
        kuenstler = [{"name": r[0], "sekunden": int(r[1])} for r in con.execute(
            "SELECT artist, total(heard) FROM plays WHERE " + where + " AND kind='Audio' AND artist<>'' GROUP BY artist ORDER BY 2 DESC LIMIT 10", args)]
    return {"monat": month, **_sums(where, args), "kuenstler": kuenstler, "titel": _top(where, args, 10)}


def self_check():
    old = PATH[0]
    now = datetime.datetime(2026, 3, 10, 20, 0).timestamp()

    def s(item, pos, paused=False, user="u", run=200):
        return {"Id": "d", "UserId": user, "PlayState": {"PositionTicks": int(pos * 1e7), "IsPaused": paused},
                "NowPlayingItem": {"Id": item, "Type": "Audio", "Name": item.upper(), "Artists": ["K"], "RunTimeTicks": int(run * 1e7)}}

    def rows():
        with db() as con:
            return [(r["item"], round(r["heard"]), r["skipped"], r["open"]) for r in con.execute("SELECT * FROM plays ORDER BY id")]

    def idle(a, b):  # empty answers, as often as the real loop asks
        for x in range(int(a), int(b) + 1, EVERY):
            poll([], x)

    with tempfile.TemporaryDirectory() as tmp:
        try:
            start(os.path.join(tmp, "p.db"))
            poll([s("a", 1)], now - 100)
            assert chosen() == set() and rows() == []  # nobody is recorded until chosen
            choose("u", True)
            choose("other", True)
            t = now
            for pos in range(0, 31, 5):
                poll([s("a", pos)], t + pos)
            poll([s("a", 30, True)], t + 300)  # paused
            poll([s("a", 30, True)], t + 600)
            poll([s("a", 35)], t + 605)
            assert rows() == [("a", 35, 0, 1)], rows()
            start(PATH[0])  # restart of the service: same row, nothing twice
            poll([s("a", 95)], t + 665)
            assert rows() == [("a", 95, 0, 1)], rows()
            poll([s("a", 190)], t + 670)  # jump forward: only the 5 s that passed
            poll([s("a", 2)], t + 675)  # repeat: a new play, the first is no skip
            poll([s("b", 1)], t + 680)  # "a" left after 2 s: skipped
            poll([s("b", 5)], t + 684)
            poll([], t + 700)
            assert rows()[-1][3] == 1  # one empty listing does not end it
            idle(t + 705, t + 800)
            assert rows() == [("a", 100, 0, 0), ("a", 2, 1, 0), ("b", 5, 0, 0)], rows()  # stopping "b" is no skip
            for k in (900, 1000):
                poll([s("a", 1)], t + k)
                poll([s("c", 1)], t + k + 5)
                idle(t + k + 10, t + k + 80)
            poll([s("x", 3, user="other")], t + 2000)
            assert [x["id"] for x in meist("u", t + 3000)["titel"]] == ["a", "b", "c"] and meist("other", t + 3000)["titel"][0]["id"] == "x"
            assert meist("u", t + 3000, art="Movie")["titel"] == [] and meist("nobody", t + 3000)["titel"] == []
            assert [(x["id"], x["uebersprungen"]) for x in uebersprungen("u", t + 3000)["titel"]] == [("a", 3)]
            l = liste("u", limit=3)["titel"]
            assert [x["id"] for x in l] == ["c", "a", "c"] and l[0]["nr"] > l[1]["nr"] and l[1]["uebersprungen"] == 1 and abs(l[0]["wann"] - t - 1005) < 2, l
            assert [x["id"] for x in liste("u", l[-1]["nr"])["titel"]] == ["a", "b", "a", "a"] and liste("u", 1)["titel"] == []
            assert liste("u", art="Movie")["titel"] == liste("nobody")["titel"] == [] and [x["id"] for x in liste("other")["titel"]] == ["x"]
            z = tageszeit("u", t + 3000)["zeiten"]
            assert z["abends"]["sekunden"] > 100 and z["morgens"]["titel"] == []
            m = monat("u", "2026-03")
            assert m["arten"]["Audio"]["uebersprungen"] == 3 and m["kuenstler"][0]["name"] == "K" and list(m["tage"]) == ["2026-03-10"]
            g = gesamt("u")
            assert (g["arten"], g["tage"]) == (m["arten"], m["tage"]) and gesamt("nobody") == {"arten": {}, "tage": {}} and g["tage"] != gesamt("other")["tage"]
            assert vor_einem_jahr("u", datetime.date(2027, 3, 10))["titel"][0]["id"] == "a"
            assert vor_einem_jahr("u", datetime.date(2028, 2, 29))["datum"] == "2027-02-28"
            n = len(rows())
            poll([s("o", 1)], t + 4000)
            poll([], t + 4300)  # Jellyfin was down: the first answers do not know the session yet
            poll([], t + 4305)
            poll([s("o", 40)], t + 4310)
            assert len(rows()) == n + 1 and rows()[-1][3] == 1, rows()[n:]  # still one play
            assert delete("u") is False
            choose("u", False)
            poll([s("o", 45)], t + 4315)
            poll([s("new", 1)], t + 4320)
            assert len(rows()) == n + 1 and rows()[-1][3] == 0 and rows()[-1][1] < 45  # nothing more for this user
            assert delete("u") is True and set(counts()) == {"other"}
        finally:
            PATH[0] = old


if __name__ == "__main__":
    self_check()
    print("playlog ok")
