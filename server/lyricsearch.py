"""Lyrics search over the sidecar .lrc files ("Songtext finden"): in-memory index, no dependencies.

    GET /lyrics/search?q=...&limit=20  ->  [{"artist","title","album","file","snippet","score"}]   (served by trailers.py, open + read-only like /words)

Self-test: python3 lyricsearch.py
"""
import os
import re
import threading
import time
import unicodedata

MAX_FILE = 256 * 1024
MAX_FILES = 100_000
_TS = re.compile(r"\[\d+:\d+(?:[.:]\d+)?\]|<\d+:\d+(?:[.:]\d+)?>")
_META = re.compile(r"^\[([A-Za-z]+):(.*)\]\s*$")
_SPLIT = re.compile(r"[^\w'’]+", re.UNICODE)


def fold(w):
    """lower case, accents off, only letters/digits (same as the app's AudioLogic.fold)."""
    n = unicodedata.normalize("NFD", w).lower()
    return "".join(c for c in n if c.isalnum() and unicodedata.category(c) != "Mn")


def words(text):
    return [f for f in (fold(w) for w in _SPLIT.split(text)) if f]


def dist(a, b, cap=2):
    """Damerau-Levenshtein (optimal string alignment); cap+1 when it is larger than cap."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            c = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + c)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return min(prev[-1], cap + 1)


def parse_lrc(text):
    """-> (meta dict ar/ti/al, [plain lines without time stamps])."""
    meta, lines = {}, []
    for raw in text.splitlines():
        raw = raw.strip()
        m = _META.match(raw)
        if m and not _TS.fullmatch(raw):
            meta[m.group(1).lower()] = m.group(2).strip()
            continue
        s = _TS.sub("", raw).strip()
        if s:
            lines.append(s)
    return meta, lines


class Index:
    def __init__(self):
        self.songs = []  # (artist, title, album, file stem, [lines])
        self.post = {}   # folded word -> set of song numbers
        self.built = 0.0

    def add(self, stem, text):
        meta, lines = parse_lrc(text)
        if not lines:
            return
        n = len(self.songs)
        self.songs.append((meta.get("ar", ""), meta.get("ti", "") or stem, meta.get("al", ""), stem, lines))
        for ln in lines:
            for w in words(ln):
                self.post.setdefault(w, set()).add(n)

    def expand(self, q):
        """query word -> {indexed word: quality 3 exact / 2 prefix / 1 typo}. Typos only for words of 5+ letters (2 edits from 9)."""
        out = {}
        cap = 2 if len(q) >= 9 else 1
        for v in self.post:
            if v == q:
                out[v] = 3
            elif len(q) >= 3 and v.startswith(q):
                out[v] = 2
            elif len(q) >= 5 and dist(v, q, cap) <= cap:
                out[v] = 1
        return out

    def search(self, query, limit=20):
        qw = words(query)[:8]
        if not qw:
            return []
        ex = [self.expand(q) for q in qw]
        cand = None
        for e in ex:
            ids = set()
            for v in e:
                ids |= self.post[v]
            cand = ids if cand is None else cand & ids
            if not cand:
                return []
        phrase = " ".join(qw)
        res = []
        for n in cand:
            artist, title, album, stem, lines = self.songs[n]
            best, snip = -1, ""
            for ln in lines:
                lw = words(ln)
                got = sum(1 for e in ex if any(w in e for w in lw))
                if not got:
                    continue
                q = sum(max((e[w] for w in lw if w in e), default=0) for e in ex)
                s = got * 10 + q + (50 if got == len(qw) and phrase in " ".join(lw) else 0) + (30 if got == len(qw) else 0)
                if s > best:
                    best, snip = s, ln
            res.append({"artist": artist, "title": title, "album": album, "file": stem, "snippet": snip[:200], "score": best})
        res.sort(key=lambda r: (-r["score"], r["title"].lower()))
        return res[:max(1, min(limit, 50))]


def build(roots):
    ix = Index()
    count = 0
    for root in roots:
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".")]  # .fft-work etc.
            for f in files:
                if not f.lower().endswith(".lrc"):
                    continue
                count += 1
                if count > MAX_FILES:
                    break
                try:
                    with open(os.path.join(d, f), "rb") as fh:
                        ix.add(os.path.splitext(f)[0], fh.read(MAX_FILE).decode("utf-8", "replace"))
                except OSError:
                    pass
    ix.built = time.time()
    return ix


_CUR = [Index()]
_LOCK = threading.Lock()


def refresh(roots):
    """Rebuilds in the background (one at a time); the old index serves until the new one is ready."""
    if not _LOCK.acquire(blocking=False):
        return
    def run():
        try:
            _CUR[0] = build(roots)
        except Exception:
            pass
        finally:
            _LOCK.release()
    threading.Thread(target=run, name="lyricsearch", daemon=True).start()


def search(query, limit=20):
    return _CUR[0].search(query, limit)


if __name__ == "__main__":
    import tempfile
    assert dist("linkn", "linkin") == 1 and dist("teh", "the") == 1 and dist("abc", "xyz") == 3
    assert fold("Beyoncé's") == "beyonces" and words("Don't Stop—Me now") == ["dont", "stop", "me", "now"]
    meta, ls = parse_lrc("[ar:Queen]\n[ti:Don't Stop Me Now]\n[00:01.00]Tonight I'm gonna have myself\n[00:05.50]<00:05.50>a real good time\n[length:3:30]\n")
    assert meta["ar"] == "Queen" and ls == ["Tonight I'm gonna have myself", "a real good time"]
    tmp = tempfile.mkdtemp()
    os.makedirs(tmp + "/Alb")
    os.makedirs(tmp + "/.fft-work")
    open(tmp + "/Alb/Song A.lrc", "w", encoding="utf-8").write("[ar:Queen]\n[ti:Don't Stop Me Now]\n[00:01.00]Tonight I'm gonna have myself\n[00:05.50]a real good time\n")
    open(tmp + "/Alb/Song B.lrc", "w", encoding="utf-8").write("[00:01.00]Hello darkness my old friend\n[00:04.00]I've come to talk with you again\n")
    open(tmp + "/.fft-work/Hidden.lrc", "w").write("[00:01.00]darkness hidden\n")
    ix = build([tmp])
    assert len(ix.songs) == 2
    r = ix.search("gonna have myself")
    assert len(r) == 1 and r[0]["title"] == "Don't Stop Me Now" and r[0]["snippet"].startswith("Tonight")
    assert ix.search("hello darknes")[0]["file"] == "Song B"          # prefix
    assert ix.search("hello darkenss")[0]["file"] == "Song B"          # typo (5+ letters)
    assert ix.search("freind")[0]["file"] == "Song B"                 # transposition
    assert ix.search("good tme") == [] and ix.search("zzzzzz") == [] and ix.search("") == []   # short words are not fuzzy
    assert [x["file"] for x in ix.search("darkness old friend talk")] == ["Song B"]
    print("lyricsearch OK")
