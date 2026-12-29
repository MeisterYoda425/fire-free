"""Finds the scene for a quote: text subtitles (srt, ass, vtt; inside the video or next to it) in a full-text database.

run() reads one source after the other and only what is new or changed; search() answers GET /api/zitat. Both work on words
without accents, umlauts and punctuation. Nothing of the subtitles and no title ever goes to the log.

Self-test: python3 quotes.py"""
import contextlib
import html
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time

import lyricsearch
import mediafix

VERSION = 1  # of the tables: another one means reading everything again
EXTS = (".srt", ".ass", ".ssa", ".vtt")
LANGS = {"de": "de", "deu": "de", "ger": "de", "german": "de", "deutsch": "de", "en": "en", "eng": "en", "english": "en", "englisch": "en",
         "ja": "ja", "jpn": "ja", "jp": "ja", "japanese": "ja", "japanisch": "ja"}
TEXT_CODECS = {"subrip": "srt", "srt": "srt", "ass": "ass", "ssa": "ass", "webvtt": "srt", "mov_text": "srt", "text": "srt"}
TRACK = re.compile(r"^\s*Stream #0:(\d+)(?:\[0x[0-9a-f]+\])?(?:\((\w+)\))?: Subtitle: (\w+)", re.M)
TIMES = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
ASS_TIME = re.compile(r"\s*(\d+):(\d{1,2}):(\d{2})[.:](\d{1,3})\s*")
CJK = re.compile(r"([\u3040-\u30ff\u3400-\u9fff])")
MAX_TEXT, MAX_CUES = 10 << 20, 20000
STEP, SPAN = 4, 6  # a row holds 6 lines and the next one starts 4 further: a quote may run over up to 3 lines
ROWS, SECONDS = 500, 4  # per question


def words(text):
    """Searchable words: 'Für' = 'Fuer' = 'Fur'; Japanese has no spaces, so every character counts as a word."""
    out = []
    for w in lyricsearch.words(text.replace("ß", "ss").replace("ẞ", "SS")):
        w = re.sub("([aou])e", r"\1", w)
        out += CJK.sub(r" \1 ", w).split()
    return out


def seconds(h, m, s, part):
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(part) / 10 ** len(part)


def plain(text):
    return " ".join(html.unescape(re.sub(r"<[^>]*>|\{[^}]*\}", "", text)).split())


def parse(text):
    """srt, vtt or ass -> [[from, to, line]] in order, without drawings and the doubled layers of ass."""
    out = []
    if re.search(r"^\[Events\]", text, re.M | re.I):
        at = {"start": 1, "end": 2, "text": 9}
        for line in text[re.search(r"^\[Events\]", text, re.M | re.I).start():].splitlines():
            kind, _, rest = line.partition(":")
            if kind.strip().lower() == "format":
                names = [n.strip().lower() for n in rest.split(",")]
                if all(k in names for k in at):
                    at = {k: names.index(k) for k in at}
            elif kind.strip().lower() == "dialogue":
                f = rest.split(",", at["text"])
                a, b = (ASS_TIME.fullmatch(f[at[k]]) if len(f) > at["text"] else None for k in ("start", "end"))
                if a and b and not re.search(r"\\p[1-9]", f[at["text"]]):
                    out.append([seconds(*a.groups()), seconds(*b.groups()), plain(re.sub(r"\\[Nnh]", " ", f[at["text"]]))])
    else:
        cue = None
        for line in text.splitlines():
            m = TIMES.search(line)
            if m:
                cue = [seconds(*m.groups()[:4]), seconds(*m.groups()[4:]), ""]
                out.append(cue)
            elif not line.strip():
                cue = None
            elif cue:
                cue[2] += " " + line
        for c in out:
            c[2] = plain(c[2])
    out.sort(key=lambda c: c[0])
    seen, lines = {}, []
    for a, b, t in out:
        if t and words(t) and a - seen.get(t, -9) > 1:
            lines.append([round(a, 1), round(b, 1), t[:500]])
        seen[t] = a
    return lines[:MAX_CUES]


def decode(data, lang):
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    for enc in ("utf-8-sig",) + (("cp932",) if lang == "ja" else ()):
        with contextlib.suppress(UnicodeDecodeError):
            return data.decode(enc)
    return data.decode("cp1252", "replace")


def beside(video, names):
    """{file name: language} of the subtitle files that belong to a video ('Film.de.forced.srt'); other languages are left out."""
    stem, out = os.path.splitext(os.path.basename(video))[0].lower(), {}
    for n in names:
        base, ext = os.path.splitext(n)
        if ext.lower() in EXTS and (base.lower() == stem or base.lower().startswith(stem + ".")):
            tags = [t for t in base.lower()[len(stem):].split(".") if t]
            lang = next((LANGS[t.split("-")[0]] for t in tags if t.split("-")[0] in LANGS), "")
            if lang or not any(re.fullmatch(r"[a-z]{2,3}(-[a-z]+)?", t) and t not in ("sdh", "cc", "hi") for t in tags):
                out[n] = lang
    return out


class Failed(Exception):
    pass


def run_ffmpeg(exe, args, stop, timeout=3 * 3600):
    """Lowest priority for processor and disk. True = done, False = stopped on the way; Failed = this file does not work."""
    cmd = mediafix.lowest()
    p = subprocess.Popen(cmd + [exe, "-hide_banner", "-nostdin", "-v", "error", "-y"] + args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    mediafix.READERS.add(p)  # so it ends with the service
    try:
        end = time.time() + timeout
        while True:
            try:
                p.wait(2)
                break
            except subprocess.TimeoutExpired:
                if stop():
                    return False
                if time.time() > end:
                    raise Failed from None
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        mediafix.READERS.discard(p)
    if p.returncode:  # also when killed: a file that crashes ffmpeg must not be tried over and over
        raise Failed
    return True


def embedded(exe, video, stop):
    """[(track, language, lines)] of all text tracks, read in one go; None = stopped."""
    r = subprocess.run([exe, "-hide_banner", "-nostdin", "-i", video], capture_output=True, text=True, errors="replace", timeout=300)
    tracks = []
    for nr, lang, codec in TRACK.findall(r.stderr):
        known = LANGS.get(lang.lower(), "" if lang.lower() in ("", "und") else None)
        if codec in TEXT_CODECS and known is not None:
            tracks.append((nr, known, TEXT_CODECS[codec]))
    if not tracks:
        if "Input #0" not in r.stderr:
            raise Failed
        return []
    with tempfile.TemporaryDirectory(prefix="ffzitat-") as d:
        args = ["-i", video]
        for nr, _, kind in tracks:
            args += ["-map", f"0:{nr}", "-c:s", "copy" if kind == "ass" else "srt", "-f", kind, os.path.join(d, nr)]
        if not run_ffmpeg(exe, args, stop):
            return None
        out = []
        for nr, lang, _ in tracks:
            with open(os.path.join(d, nr), "rb") as f:
                out.append((nr, lang, parse(decode(f.read(MAX_TEXT), lang))))
        return out


class Quotes:
    def __init__(self, path, log):
        self.path, self.log = path, log
        self.read, self.total, self.failed = 0, 0, {}  # failed: {(video, source): sig}, tried again after the daily restart
        self.slots = threading.BoundedSemaphore(2)

    # ---- database
    def open(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            have = db.execute("PRAGMA user_version").fetchone()[0]
            if have != VERSION:
                if have:
                    raise sqlite3.DatabaseError("old tables")
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(f"""BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS titel(nr INTEGER PRIMARY KEY, id TEXT, pfad TEXT UNIQUE);
                    CREATE INDEX IF NOT EXISTS titel_id ON titel(id);
                    CREATE TABLE IF NOT EXISTS quelle(titel INTEGER, name TEXT, sig TEXT, PRIMARY KEY(titel, name));
                    CREATE TABLE IF NOT EXISTS stelle(nr INTEGER PRIMARY KEY, titel INTEGER, quelle TEXT, sprache TEXT, zeilen TEXT);
                    CREATE INDEX IF NOT EXISTS stelle_quelle ON stelle(titel, quelle);
                    CREATE VIRTUAL TABLE IF NOT EXISTS wort USING fts5(worte, content='', tokenize='unicode61 remove_diacritics 0');
                    CREATE VIRTUAL TABLE IF NOT EXISTS zahl USING fts5vocab(wort, 'row');
                    PRAGMA user_version={VERSION}; COMMIT;""")
            db.execute("PRAGMA synchronous=NORMAL")
            return db
        except BaseException:
            db.close()
            raise

    def fresh(self):
        """Opens for writing. Everything in it can be read again, so a broken or old file simply starts over."""
        try:
            return self.open()
        except sqlite3.OperationalError:  # locked, disk full: not the file's fault
            raise
        except sqlite3.DatabaseError:
            self.log("Zitate: Suchdatenbank wird neu angelegt")
            for end in ("", "-wal", "-shm"):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.path + end)
            return self.open()

    @staticmethod
    def index(rows):
        return " ".join(w for r in rows for w in words(r[2]))

    def forget(self, db, title, name):
        for nr, rows in db.execute("SELECT nr, zeilen FROM stelle WHERE titel=? AND quelle=?", (title, name)).fetchall():
            db.execute("INSERT INTO wort(wort, rowid, worte) VALUES('delete', ?, ?)", (nr, self.index(json.loads(rows))))  # this kind of table wants the old words back
            db.execute("DELETE FROM stelle WHERE nr=?", (nr,))
        db.execute("DELETE FROM quelle WHERE titel=? AND name=?", (title, name))

    def store(self, db, title, name, sig, tracks):
        db.execute("BEGIN IMMEDIATE")
        try:
            self.forget(db, title, name)
            for lang, lines in tracks:
                for i in range(0, max(1, len(lines) - (SPAN - STEP)) if lines else 0, STEP):
                    rows = lines[i:i + SPAN]
                    nr = db.execute("INSERT INTO stelle(titel, quelle, sprache, zeilen) VALUES(?,?,?,?)", (title, name, lang, json.dumps(rows, ensure_ascii=False))).lastrowid
                    db.execute("INSERT INTO wort(rowid, worte) VALUES(?,?)", (nr, self.index(rows)))
            db.execute("INSERT INTO quelle VALUES(?,?,?)", (title, name, sig))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise

    # ---- reading
    def run(self, items, exe, busy, wait):
        """One round over [(Jellyfin id, path)]. busy() = somebody watches (or it is switched off): waits; wait(s) -> True = give up."""
        db = self.fresh()
        try:
            self.round(db, items, exe, busy, wait)
        finally:
            db.close()

    def round(self, db, items, exe, busy, wait):
        folders, todo, known = {}, [], {p: (nr, i) for nr, i, p in db.execute("SELECT nr, id, pfad FROM titel")}
        sigs = {}
        for t, n, s in db.execute("SELECT titel, name, sig FROM quelle"):
            sigs.setdefault(t, {})[n] = s
        there, new, read = set(), 0, 0
        for iid, path in items:
            folder = os.path.dirname(path)
            try:
                if folder not in folders:
                    folders[folder] = os.listdir(folder)
                st = os.stat(path)
                want = {"": (f"{st.st_size}-{st.st_mtime_ns}", None, st.st_mtime)}
                for n, lang in beside(path, folders[folder]).items():
                    s = os.stat(os.path.join(folder, n))
                    want[n] = (f"{s.st_size}-{s.st_mtime_ns}", lang, s.st_mtime)
            except OSError:  # gone, or a folder the service may not touch
                continue
            there.add(path)
            if path not in known:
                known[path] = (db.execute("INSERT INTO titel(id, pfad) VALUES(?,?)", (iid, path)).lastrowid, iid)
            elif known[path][1] != iid:
                db.execute("UPDATE titel SET id=? WHERE nr=?", (iid, known[path][0]))
            title = known[path][0]
            for n in sigs.get(title, {}):
                if n not in want:  # the subtitle file was deleted
                    db.execute("BEGIN IMMEDIATE")
                    self.forget(db, title, n)
                    db.execute("COMMIT")
            open_ = [(n != "", path, title, n, sig, lang) for n, (sig, lang, changed) in want.items()
                     if sigs.get(title, {}).get(n) != sig and self.failed.get((path, n)) != sig and time.time() - changed > mediafix.MIN_AGE]
            todo += open_
            read += not any(not x[0] for x in open_)
        self.read, self.total = read, len(there)
        if items:
            for path, (nr, _) in known.items():
                if path not in there and not os.path.exists(path) and os.path.isdir(os.path.dirname(os.path.dirname(path))):  # not: the whole disk is missing
                    db.execute("BEGIN IMMEDIATE")
                    for n in sigs.get(nr, {}):
                        self.forget(db, nr, n)
                    db.execute("DELETE FROM titel WHERE nr=?", (nr,))
                    db.execute("COMMIT")
        for side, path, title, name, sig, lang in sorted(todo, key=lambda x: not x[0]):  # files next to the video first: quick and often enough
            while busy():
                if wait(30):
                    return
            try:
                if side:
                    with open(os.path.join(os.path.dirname(path), name), "rb") as f:
                        tracks = [(lang, parse(decode(f.read(MAX_TEXT), lang)))]
                else:
                    while (got := embedded(exe, path, busy)) is None:  # somebody started to watch: from the beginning, afterwards
                        while True:
                            if wait(30):
                                return
                            if not busy():
                                break
                    tracks = [(lang, lines) for _, lang, lines in got]
                self.store(db, title, name, sig, tracks)
                new += 1
            except (Failed, OSError, subprocess.SubprocessError):
                self.failed[(path, name)] = sig
            if not side:
                self.read += 1
                if wait(3):
                    return
        if new:
            self.log(f"✓ Zitate: Untertitel aus {new} Quellen eingelesen")

    # ---- searching
    def near(self, db, w, last):
        """What a word the database does not know may have meant: [(term, is a beginning)]."""
        if CJK.match(w):
            return []
        out = [(w, True)] if last and len(w) > 2 and db.execute("SELECT 1 FROM zahl WHERE term>=? AND term<? LIMIT 1", (w, w + "\uffff")).fetchone() else []
        if len(w) > 3:
            cap, start = 1 if len(w) < 7 else 2, w[:2]
            near = [(lyricsearch.dist(w, t, cap), -n, t) for t, n in db.execute("SELECT term, cnt FROM zahl WHERE term>=? AND term<? AND abs(length(term)-?)<=? LIMIT 5000",
                                                                                (start, start + "\uffff", len(w), cap))]
            out += [(t, False) for d, _, t in sorted(near)[:3] if d <= cap]
        return out

    def search(self, q, ids, limit):
        """Hits among the titles `ids`, best first."""
        ask = words(q)[:30]
        if not ask or not os.path.exists(self.path):
            return []
        db = self.open()
        try:
            end = time.monotonic() + SECONDS
            db.set_progress_handler(lambda: time.monotonic() > end, 20000)  # an answer that takes longer helps nobody
            means, count = {}, {}
            for w in dict.fromkeys(ask):
                row = db.execute("SELECT cnt FROM zahl WHERE term=?", (w,)).fetchone()
                means[w], count[w] = ([(w, False)], row[0]) if row else (self.near(db, w, w == ask[-1]), 0)
            term = lambda w: "(" + " OR ".join(f'"{t}"' + "*" * p for t, p in means[w]) + ")"  # noqa: E731
            use = sorted((w for w in means if means[w]), key=lambda w: count[w])[:8]  # the rare ones say the most
            if not use or len(use) < len(means) / 2:
                return []
            tries = [" ".join(f'"{w}"' for w in ask).replace(" ", " + ")] if all(count.values()) and len(ask) > 1 else []
            tries.append(" AND ".join(map(term, use)))
            for gone in (1, 2):
                if len(use) >= 2 * gone + 1:
                    tries.append(" OR ".join("(" + " AND ".join(map(term, c)) + ")" for c in itertools.combinations(use, len(use) - gone)))
            allowed, rows, best = json.dumps(sorted(ids)), {}, []
            for i, match in enumerate(tries):
                try:
                    for nr, iid, lang, lines in db.execute("""SELECT s.nr, t.id, s.sprache, s.zeilen FROM wort JOIN stelle s ON s.nr=wort.rowid JOIN titel t ON t.nr=s.titel
                            WHERE wort MATCH ? AND t.id IN (SELECT value FROM json_each(?)) LIMIT ?""", (match, allowed, ROWS)):
                        if nr not in rows:
                            rows[nr] = True
                            hit = self.place(ask, means, json.loads(lines))
                            if hit and hit[0] >= 0.6:
                                best.append((hit[0], iid, lang) + hit[1:])
                except sqlite3.OperationalError:  # out of time: what was found so far
                    break
                if i and len({b[1] for b in best}) >= limit or (i == len(tries) - 2 and best):
                    break  # leaving out two words only when nothing better was there
            best.sort(key=lambda b: (-b[0], b[1], b[3]))
            out, taken = [], {}
            for good, iid, lang, a, b, text in best:
                had = taken.setdefault(iid, [])
                if len(had) < 3 and all(abs(a - x) > 15 for x in had):  # the same moment in another track or row
                    had.append(a)
                    out.append({"id": iid, "stelle": a, "bis": b, "sprache": lang, "text": text if len(text) <= 160 else text[:159] + "…", "guete": round(good, 2)})
                    if len(out) == limit:
                        break
            return out
        finally:
            db.close()

    @staticmethod
    def place(ask, means, lines):
        """(goodness, from, to, text) of the lines in a row that hold the quote best; order counts, up to 3 lines."""
        same = lambda w, t: any(t.startswith(m) if p else t == m for m, p in means[w])  # noqa: E731
        split, best = [words(r[2]) for r in lines], None
        for i in range(len(lines)):
            for j in range(i + 1, min(i + 3, len(lines)) + 1):
                have = [w for part in split[i:j] for w in part]
                prev = [0] * (len(have) + 1)
                for w in ask:  # longest common sequence
                    cur = [0]
                    for k, t in enumerate(have):
                        cur.append(prev[k] + 1 if same(w, t) else max(prev[k + 1], cur[k]))
                    prev = cur
                good = prev[-1] / len(ask) - 0.001 * (len(have) - prev[-1]) - 0.01 * (j - i - 1)  # the shortest piece that holds it
                if best is None or good > best[0]:
                    best = (good, i, j, prev[-1] / len(ask))
        good, i, j, share = best
        return share, lines[i][0], lines[j - 1][1], " ".join(r[2] for r in lines[i:j])

    def answer(self, q, limit, ids):
        if not self.slots.acquire(timeout=2):
            return 503, {"text": "Die Suche ist gerade beschäftigt."}
        try:
            return 200, {"treffer": self.search(q, ids, limit), "gelesen": min(self.read, self.total), "gesamt": self.total}
        except sqlite3.Error:
            return 503, {"text": "Die Suche ist gerade nicht bereit."}
        finally:
            self.slots.release()

    def view(self):
        """For the help text of the switch."""
        if not self.total:
            return ""
        size = os.path.getsize(self.path) / 1e6 if os.path.exists(self.path) else 0
        return f" Eingelesen: {min(self.read, self.total)} von {self.total} Titeln, {size:.0f} MB."


def self_check():
    assert words("Für Grüße, geht's?") == words("fuer GRUESSE gehts") == ["fur", "grusse", "gehts"] and words("青い傘") == ["青", "い", "傘"]
    srt = "1\n00:00:01,000 --> 00:00:03,500\n<i>Der blaue</i> Regenschirm\nsteht im Keller.\n\n2\n00:00:04,000 --> 00:00:05,000\n&amp;\n\n3\n00:01:00,250 --> 00:01:02,000\nNiemand gießt die Tulpen.\n"
    assert parse(srt) == [[1.0, 3.5, "Der blaue Regenschirm steht im Keller."], [60.2, 62.0, "Niemand gießt die Tulpen."]], parse(srt)
    assert parse("WEBVTT\n\nNOTE nichts\n\n00:07.000 --> 00:08.000 align:start\nHallo Mond\n") == [[7.0, 8.0, "Hallo Mond"]]
    ass = ("[Script Info]\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:09.00,0:00:10.50,S,,0,0,0,,{\\an8}Zwei, drei\\NEnten\n"
           "Dialogue: 1,0:00:09.00,0:00:10.50,S,,0,0,0,,Zwei, drei\\NEnten\nDialogue: 0,0:00:11.00,0:00:12.00,S,,0,0,0,,{\\p1}m 0 0 l 5 5\nComment: 0,0:00:13.00,0:00:14.00,S,,0,0,0,,weg\n")
    assert parse(ass) == [[9.0, 10.5, "Zwei, drei Enten"]], parse(ass)
    assert decode("Tür".encode("cp1252"), "de") == decode("Tür".encode("utf-16"), "") == "Tür" and decode("傘".encode("cp932"), "ja") == "傘"
    assert beside("/x/Film A.mkv", ["Film A.de.srt", "Film A.forced.eng.ASS", "Film A.srt", "Film A.fr.srt", "Film AB.srt", "Film A.nfo", "Film A.en-US.vtt"]) == {
        "Film A.de.srt": "de", "Film A.forced.eng.ASS": "en", "Film A.srt": "", "Film A.en-US.vtt": "en"}
    assert TRACK.findall("  Stream #0:3(ger): Subtitle: subrip (srt) (default)\n  Stream #0:4[0x5](eng): Subtitle: hdmv_pgs_subtitle\n  Stream #0:5: Subtitle: ass (ssa)\n") == [("3", "ger", "subrip"), ("4", "eng", "hdmv_pgs_subtitle"), ("5", "", "ass")]
    keep, mediafix.MIN_AGE = mediafix.MIN_AGE, -9
    d, logs = tempfile.mkdtemp(prefix="ffzit-"), []
    real = globals()["embedded"]
    try:
        cue = lambda n, t: f"{n}\n00:{n:02d}:00,000 --> 00:{n:02d}:03,000\n{t}\n\n"  # noqa: E731
        made = [f"Zeile {w} ohne Belang" for w in ("eins", "zwo", "drei", "vier", "fünf", "sechs", "sieben")]
        files = {"A/A.mkv": b"a", "A/A.de.srt": "".join(cue(i, t) for i, t in enumerate(made[:5] + ["Der blaue Regenschirm steht", "noch immer im Keller, Käthe."] + made[5:], 1)).encode(),
                 "B/B.mkv": b"bb", "B/B.en.srt": cue(3, "My umbrella ate the sandwich.").encode(), "C/C.mkv": b"ccc"}
        for n, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, n)), exist_ok=True)
            with open(os.path.join(d, n), "wb") as f:
                f.write(data)
        p = lambda n: os.path.join(d, *n.split("/"))  # noqa: E731
        calls, answer = [], [None]

        def inside(exe, video, stop):
            calls.append(os.path.basename(video))
            if answer[0]:
                raise answer[0]
            return [("2", "ja", [[5.0, 7.0, "青い傘は地下室にある"]])] if video.endswith("C.mkv") else []
        globals()["embedded"] = inside
        Q = Quotes(os.path.join(d, "zitate.db"), logs.append)
        items = [("a", p("A/A.mkv")), ("b", p("B/B.mkv")), ("c", p("C/C.mkv")), ("weg", p("D/D.mkv"))]
        go = lambda: Q.run(items, "ffmpeg", lambda: False, lambda s: False)  # noqa: E731
        find = lambda q, ids=("a", "b", "c"), limit=20: Q.search(q, set(ids), limit)  # noqa: E731
        assert find("Regenschirm") == []  # nothing read yet
        go()
        assert calls == ["A.mkv", "B.mkv", "C.mkv"] and (Q.read, Q.total) == (3, 3) and len(logs) == 1 and "5 Quellen" in logs[0], (calls, logs)
        go()
        assert len(calls) == 3 and len(logs) == 1, "Unverändertes wird nicht noch einmal gelesen"
        h = find("der blaue regenschirm steht noch immer im keller")
        assert len(h) == 1 and h[0] == {"id": "a", "stelle": 360.0, "bis": 423.0, "sprache": "de", "text": "Der blaue Regenschirm steht noch immer im Keller, Käthe.", "guete": 1.0}, h
        for q in ("blauer Regenschirm steht immer im Keller", "Regenschirm, KELLER ... Kaethe!", "der blaue Regnschirm steht", "blaue Regensch", "der blaue Regenschirm liegt noch im Keller", "noch immer im Keller Kathe"):
            assert [x["id"] for x in find(q)] == ["a"], q
        assert find("umbrella ate the sandwich")[0]["stelle"] == 180.0 and find("傘は地下室")[0]["id"] == "c" and find("傘は地下室")[0]["sprache"] == "ja"
        assert find("völlig anderer Satz") == [] and find('" OR (*') == [] and find("Zeile NEAR AND NOT") == [] and find("!!!") == []
        assert find("der blaue Regenschirm", ("b", "c")) == [] and find("der blaue Regenschirm", ()) == [], "nur was der Benutzer sehen darf"
        assert len(find("Zeile ohne Belang")) <= 3 and Q.answer("Zeile ohne Belang", 1, {"a"})[1]["gelesen"] == 3 and len(find("Zeile ohne Belang", limit=1)) == 1
        os.remove(p("B/B.en.srt"))  # deleted, changed, moved to another id
        with open(p("A/A.de.srt"), "w", encoding="utf-8") as f:
            f.write(cue(9, "Der rote Regenschirm steht im Garten."))
        items[2] = ("c2", items[2][1])
        go()
        assert find("umbrella sandwich") == [] and find("blaue Regenschirm Keller") == [] and find("rote Regenschirm Garten")[0]["stelle"] == 540.0 and find("傘は地下室", ("c2",)) and not find("傘は地下室")
        shutil.rmtree(p("C"))
        go()
        assert find("傘は地下室", ("c2",)) == [] and Q.total == 2
        with open(p("B/B.mkv"), "wb") as f:  # broken: tried once, then not again until the restart
            f.write(b"neu")
        answer[0], n = Failed(), len(calls)
        go(), go()
        assert len(calls) == n + 1 and (Q.read, Q.total) == (2, 2)
        waits = []  # somebody watches: nothing is read, and the end of the service is noticed
        with open(p("A/A.de.srt"), "w", encoding="utf-8") as f:
            f.write(cue(1, "Ganz neuer Text."))
        Q.run(items, "ffmpeg", lambda: True, lambda s: waits.append(s) or len(waits) > 2)
        assert len(waits) == 3 and find("ganz neuer Text") == []
        with sqlite3.connect(Q.path) as db:
            db.execute("INSERT INTO wort(wort) VALUES('integrity-check')")
        db.close()
        for end in ("-wal", "-shm"):
            with contextlib.suppress(FileNotFoundError):
                os.remove(Q.path + end)
        with open(Q.path, "wb") as f:
            f.write(b"kaputt" * 1000)
        assert Q.answer("ganz neuer Text", 5, {"a"})[0] == 503
        go()
        assert find("ganz neuer Text")[0]["id"] == "a"  # starts over by itself
        assert not any(t in " ".join(logs) for t in ("Regenschirm", "A.mkv", "B.mkv", d))
        globals()["embedded"] = real
        exe = shutil.which("ffmpeg")
        if exe:  # a real file with a text track, a foreign one and a picture-less sound track
            with open(p("A/e.srt"), "w", encoding="utf-8") as f:
                f.write(srt)
            subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=d=70", "-i", p("A/e.srt"), "-i", p("A/e.srt"), "-i", p("A/e.srt"), "-map", "0", "-map", "1", "-map", "2", "-map", "3",
                            "-c:a", "aac", "-c:s:0", "srt", "-c:s:1", "ass", "-c:s:2", "srt", "-metadata:s:s:0", "language=ger", "-metadata:s:s:1", "language=jpn", "-metadata:s:s:2", "language=fre", p("A/e.mkv")], check=True, timeout=60)
            got = embedded(exe, p("A/e.mkv"), lambda: False)
            assert [(x[0], x[1]) for x in got] == [("1", "de"), ("2", "ja")] and got[0][2][-1][2] == got[1][2][-1][2] == "Niemand gießt die Tulpen.", got
            try:
                embedded(exe, p("A/A.de.srt") + "x", lambda: False)
                raise AssertionError("Datei fehlt")
            except Failed:
                pass
    finally:
        globals()["embedded"], mediafix.MIN_AGE = real, keep
        shutil.rmtree(d, ignore_errors=True)
    print("quotes: ok")


if __name__ == "__main__":
    self_check()
