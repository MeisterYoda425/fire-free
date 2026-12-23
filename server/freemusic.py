"""Free music from the Internet Archive: concert recordings the artists released (etree) and albums under Creative
Commons (netlabels), in the best format there is. Only what may be passed on for free is ever offered or loaded; load() checks it again."""
import hashlib
import json
import os
import queue
import re
import shutil
import threading
import time
import urllib.parse
import urllib.request

BASE = "https://archive.org"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,120}")
SPARE = 20 * 10**9  # bytes that stay free on the disk
JOBS = queue.Queue()
STATE = {}  # identifier -> {"titel", "text"}, shown on the page
LOCK = threading.Lock()
KINDS = (("FLAC", "flac"), ("WAV", "wav"), ("AIFF", "aif aiff"), ("M4A", "m4a"), ("Opus", "opus"), ("OGG", "ogg"), ("MP3", "mp3"), ("AAC", "aac"), ("WMA", "wma"))  # best first


def _open(url):
    r = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "fire-free"}), timeout=60)
    host = urllib.parse.urlparse(r.geturl()).hostname or ""
    if host != "archive.org" and not host.endswith(".archive.org"):
        r.close()
        raise OSError("fremder Server")
    return r


def _json(url):
    with _open(url) as r:
        return json.loads(r.read(20 * 10**6))


def _list(v):
    return v if isinstance(v, list) else [v] if v else []


def free(meta):
    """May everybody keep a copy? Concerts in the Live Music Archive that are not stream-only, or a Creative Commons licence."""
    c = [str(x).lower() for x in _list(meta.get("collection"))]
    if "stream_only" in c or str(meta.get("access-restricted-item", "")).lower() == "true":
        return False
    return "etree" in c or ("netlabels" in c and "creativecommons.org/" in str(meta.get("licenseurl", "")))


def kind(i):
    """Name of the best format an answer lists ("VBR MP3", "Ogg Vorbis", "24bit Flac" ...), "" without music."""
    have = " ".join(map(str, _list(i.get("format")))).lower()
    return next((k for k, _ in KINDS if k.lower() in have or k == "WAV" and "wave" in have or k == "M4A" and "apple lossless" in have), "")


def search(q, get=_json):
    words = " ".join(re.findall(r"\w+", q)[:8])  # no operators from outside
    words = re.sub(r"\b(AND|OR|NOT|TO)\b", lambda m: m[0].lower(), words)
    if not words:
        return []
    query = f'({words}) AND collection:(etree OR netlabels) AND NOT collection:stream_only'
    fields = ("identifier", "title", "creator", "year", "licenseurl", "collection", "item_size", "format")
    d = get(BASE + "/advancedsearch.php?" + urllib.parse.urlencode(
        [("q", query), ("rows", 40), ("output", "json"), ("sort[]", "downloads desc")] + [("fl[]", f) for f in fields]))
    return [{"id": i["identifier"], "titel": str(i.get("title", ""))[:200], "von": ", ".join(map(str, _list(i.get("creator"))))[:120],
             "jahr": str(i.get("year", "")), "mb": int(i.get("item_size") or 0) // 10**6, "art": "Konzert" if "etree" in _list(i.get("collection")) else "Album", "format": kind(i)}
            for i in d["response"]["docs"] if ID.fullmatch(i.get("identifier", "")) and free(i) and kind(i)]


def tracks(m):
    """The songs of an item in order, once each, in the best format; the 16-bit set when 24 bit is there too."""
    for _, ends in KINDS:
        l = [f for f in m.get("files", []) if ext(f) in ends.split()]
        if l:
            small = [f for f in l if not f.get("format", "").lower().startswith(("24", "64kbps"))]
            return sorted(small or l, key=lambda f: f["name"])[:150]
    return []


def ext(f):
    return f.get("name", "").rpartition(".")[2].lower()


def name(s, spare="Unbekannt"):
    return re.sub(r'[\x00-\x1f\s<>:"/\\|?*]+', " ", str(s)).strip(" .")[:110].strip(" .") or spare


def load(ident, root, get=_json, opener=_open, owner=None):
    """Loads one item into `root`/artist/title; returns the number of songs. A half file never gets its final name."""
    m = get(BASE + "/metadata/" + ident)
    meta, files = m.get("metadata", {}), tracks(m)
    if not free(meta) or not files:
        raise OSError("nicht frei verfügbar")
    if shutil.disk_usage(root).free - sum(int(f.get("size") or 0) for f in files) < SPARE:
        raise OSError("zu wenig Speicherplatz")
    artist, album = name((_list(meta.get("creator")) or [""])[0]), name(meta.get("title"), ident)
    folder = os.path.join(root, artist, album)
    os.makedirs(folder, exist_ok=True)
    for n, f in enumerate(files, 1):
        title = name(f.get("title") or os.path.splitext(os.path.basename(f["name"]))[0], f"Titel {n}")
        out = os.path.join(folder, f"{n:02d} - {title}.{ext(f)}")
        if os.path.exists(out):
            continue
        with LOCK:
            STATE[ident] = {"titel": album, "text": f"lädt {n} von {len(files)}"}
        h = hashlib.md5()
        try:
            with opener(f"{BASE}/download/{ident}/{urllib.parse.quote(f['name'])}") as r, open(out + ".part", "wb") as w:
                while b := r.read(1 << 20):
                    h.update(b)
                    w.write(b)
            if f.get("md5") and h.hexdigest() != f["md5"]:
                raise OSError("Datei kam beschädigt an")
            try:  # tags go into a copy that must still open afterwards: some Ogg files break when they are changed
                import mutagen
                shutil.copyfile(out + ".part", out + ".tags.part")
                t = mutagen.File(out + ".tags.part", easy=True)
                if t.tags is None:
                    t.add_tags()
                t.update({"title": title, "artist": artist, "album": album, "tracknumber": str(n)})
                if meta.get("year") or meta.get("date"):
                    t["date"] = str(meta.get("year") or meta.get("date"))[:10]
                t.save()
                if abs(mutagen.File(out + ".tags.part").info.length - mutagen.File(out + ".part").info.length) < 1:
                    os.replace(out + ".tags.part", out + ".part")
            except Exception:  # without tags the song still plays; file and folder names carry them
                pass
            os.replace(out + ".part", out)
        finally:
            for x in (".part", ".tags.part"):
                if os.path.exists(out + x):
                    os.remove(out + x)
    if owner:
        for d in (os.path.dirname(folder), folder):
            os.chown(d, *owner)
        for x in os.listdir(folder):
            os.chown(os.path.join(folder, x), *owner)
    return len(files)


def enqueue(ident, title):
    with LOCK:
        if STATE.get(ident, {}).get("text", "").startswith(("lädt", "wartet")):
            return False
        STATE[ident] = {"titel": name(title, ident), "text": "wartet"}
    JOBS.put(ident)
    return True


def state():
    with LOCK:
        return list(STATE.values())[-12:]


def orders_of(prefs):
    """Takes the orders of one user: {identifier: "neu|title"}. Returns the new values, or None when nothing changed."""
    new = dict(prefs or {})
    for k, v in (prefs or {}).items():
        text, bar, title = str(v).partition("|")
        if not bar or not ID.fullmatch(k):
            continue
        if text == "neu" or k not in STATE and text.startswith(("wartet", "lädt")):  # the second: the service was restarted meanwhile
            enqueue(k, title[:200])
        if k in STATE:
            new[k] = STATE[k]["text"] + "|" + title[:200]
    return new if new != (prefs or {}) else None


def orders(api, log, every=10):
    """The apps leave orders in the administrators' own display preferences in Jellyfin; its sign-in is the protection. For ever."""
    bad = ""
    while True:
        try:
            for u in api("/Users"):
                if (u.get("Policy") or {}).get("IsAdministrator") is not True:
                    continue
                path = f"/DisplayPreferences/firefree-musik?userId={u['Id']}&client=firefree"
                d = api(path)
                new = orders_of(d.get("CustomPrefs"))
                if new is not None:
                    d["CustomPrefs"] = new
                    api(path, "POST", d)
            bad = ""
        except Exception as e:  # Jellyfin restarts now and then
            if type(e).__name__ != bad:
                bad = type(e).__name__
                log(f"Freie Musik: Aufträge nicht lesbar ({bad})")
        time.sleep(every)


def worker(root, log, done, owner=None):
    """Loads one item after the other, for ever. `root`: function -> music folder or None."""
    while True:
        ident = JOBS.get()
        try:
            n = load(ident, root() or "", owner=owner)
            text = f"fertig, {n} Titel"
            done()
        except Exception as e:  # one broken item must not stop the queue
            text = "Fehler: " + (str(e) if isinstance(e, OSError) and not getattr(e, "filename", None) else type(e).__name__)
        with LOCK:
            title = STATE[ident]["titel"]
            STATE[ident] = {"titel": title, "text": text}
        log(f"Freie Musik: {title}: {text}")


def self_check():
    assert orders_of(None) is None and orders_of({"chromecastVersion": "stable", "../x": "neu|A"}) is None
    assert orders_of({"abc": "neu|A|B", "x": None}) == {"abc": "wartet|A|B", "x": None} and STATE["abc"]["titel"] and JOBS.get_nowait() == "abc"
    assert orders_of({"abc": "wartet|A"}) is None and JOBS.empty()
    STATE["abc"]["text"] = "fertig, 2 Titel"
    assert orders_of({"abc": "wartet|A"}) == {"abc": "fertig, 2 Titel|A"}
    STATE.clear()
    assert orders_of({"abc": "fertig, 2 Titel|A"}) is None  # done stays done after a restart
    assert orders_of({"abc": "lädt 1/2|A"}) and JOBS.get_nowait() == "abc"
    STATE.clear()
    import io
    import tempfile
    ok = {"collection": ["x", "etree"]}
    assert kind({"format": ["Text", "VBR MP3"]}) == "MP3" and kind({"format": ["Ogg Vorbis", "24bit Flac"]}) == "FLAC" and not kind({"format": "Text"})
    assert [f["name"] for f in tracks({"files": [{"name": "b.mp3"}, {"name": "a.mp3"}, {"name": "x.txt"}]})] == ["a.mp3", "b.mp3"]
    assert free(ok) and not free({"collection": ["etree", "stream_only"]}) and not free({"collection": "opensource_audio"})
    assert not free({"collection": "netlabels"}) and free({"collection": "netlabels", "licenseurl": "http://creativecommons.org/licenses/by/4.0/"})
    seen = []
    docs = [{"identifier": "a1", "title": "T", "creator": "C", "collection": ["etree"], "item_size": 5000000, "format": ["Flac"]}, {"identifier": "../b", "collection": ["etree"]},
            {"identifier": "c1", "collection": ["etree", "stream_only"]}]
    r = search('x) OR collection:(*', get=lambda u: seen.append(urllib.parse.unquote_plus(u)) or {"response": {"docs": docs}})
    assert [i["id"] for i in r] == ["a1"] and "(x or collection) AND" in seen[0] and search(" ( ") == []
    good = hashlib.md5(b"abc").hexdigest()
    m = {"metadata": dict(ok, creator="A/B", title="..Live: 1"), "files": [{"name": "../d2.flac", "format": "Flac", "title": "zwei", "md5": good},
         {"name": "d1.flac", "format": "Flac", "title": "eins/..", "md5": good}, {"name": "d1.mp3", "format": "VBR MP3"}]}
    global SPARE
    old, SPARE = SPARE, 0
    try:
        with tempfile.TemporaryDirectory() as d:
            assert load("a1", d, get=lambda u: m, opener=lambda u: io.BytesIO(b"abc")) == 2
            got = sorted(os.path.relpath(os.path.join(p, f), d).replace(os.sep, "/") for p, _, fs in os.walk(d) for f in fs)
            assert got == ["A B/Live 1/01 - zwei.flac", "A B/Live 1/02 - eins.flac"], got  # nothing leaves the folder
        with tempfile.TemporaryDirectory() as d:
            for bad in (dict(m, metadata={"collection": "opensource_audio"}), dict(m, files=[dict(m["files"][1], md5="0")])):
                try:
                    load("a1", d, get=lambda u, b=bad: b, opener=lambda u: io.BytesIO(b"abc"))
                    raise AssertionError("must be refused")
                except OSError:
                    pass
            assert not [f for _, _, fs in os.walk(d) for f in fs]  # no half files
    finally:
        SPARE = old


if __name__ == "__main__":
    self_check()
    print("freemusic ok")
