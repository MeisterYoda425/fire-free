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
BUSY = ("wartet", "lädt", "kommt in")
KINDS = (("FLAC", "flac"), ("WAV", "wav"), ("AIFF", "aif aiff"), ("M4A", "m4a"), ("Opus", "opus"), ("OGG", "ogg"), ("MP3", "mp3"), ("AAC", "aac"), ("WMA", "wma"))  # best first


def _open(url):
    r = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "fire-free"}), timeout=60)
    host = urllib.parse.urlparse(r.geturl()).hostname or ""
    if host not in ("archive.org", "itunes.apple.com") and not host.endswith((".archive.org", ".mzstatic.com")):  # mzstatic: the covers of iTunes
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


def song(f, artist):
    """Song name; without one the file name, freed of artist and number ("A_-_01_-_Song.ogg" -> "Song")."""
    if f.get("title"):
        return f["title"]
    s = " ".join(os.path.splitext(os.path.basename(f["name"]))[0].replace("_", " ").split())
    if s.lower().startswith(artist.lower() + " - "):
        s = s[len(artist) + 3:]
    return re.sub(r"^\d{1,3}( - |\. ?| )", "", s).strip() or s


def cover(m):
    """Name of the item's own front picture, or None."""
    songs = {os.path.splitext(f.get("name", ""))[0] for f in m.get("files", []) if ext(f) in " ".join(e for _, e in KINDS).split()}  # NAME.png beside NAME.ogg is its wave form
    l = [f for f in m.get("files", []) if ext(f) in ("jpg", "jpeg", "png") and "thumb" not in (f.get("name", "") + f.get("format", "")).lower()
         and "spectrogram" not in f.get("name", "").lower() and "spectrogram" not in f.get("format", "").lower() and int(f.get("size") or 0) < 10**7
         and os.path.splitext(f["name"])[0] not in songs]
    l.sort(key=lambda f: (not re.search(r"cover|front|folder", f["name"], re.I), -int(f.get("size") or 0)))  # the biggest one
    return l[0]["name"] if l else next((f["name"] for f in m.get("files", []) if f.get("name") == "__ia_thumb.jpg"), None)  # the small tile is better than nothing


def _same(s):
    """Letters and digits only, without "(LP)", "[Deluxe]", "- EP", "- Single"."""
    return re.sub(r"[\W_]+", "", re.sub(r"[(\[].*?[)\]]| - (EP|Single)$", "", str(s))).lower()


def store_cover(artist, album, title=None, get=_json):
    """Address of the big cover (1200 px) in the iTunes catalogue, only for the same artist and the same album (or song), else None."""
    for what, field in ((album, "collectionName"), (title, "trackName")):
        if not what or not _same(what) or not _same(artist):
            continue
        d = get("https://itunes.apple.com/search?" + urllib.parse.urlencode({"term": f"{artist} {re.sub(r'[(].*?[)]', '', what)}", "entity": "song", "limit": 25}))
        for r in d.get("results", []):
            if _same(r.get("artistName", "")) == _same(artist) and _same(r.get(field, "")) == _same(what) and "100x100" in r.get("artworkUrl100", ""):
                return r["artworkUrl100"].replace("100x100", "1200x1200")
    return None


def lyrics(path, title, artist, album):
    """Text for the .lrc beside the song, or None. LRCLIB only answers for the same length, so a live take gets no wrong text."""
    import musicfix
    import mutagen
    dur, net = mutagen.File(path).info.length, musicfix.Net(None, None, None)
    d = net.lrclib_synced(title, artist, album, dur)
    raw = d["text"] if isinstance(d, dict) else net.lrclib(title, artist, album, dur)
    return musicfix.clean_lrc(raw, title, artist) if raw and raw != musicfix.LRCLIB_PENDING else None


def load(ident, root, get=_json, opener=_open, owner=None, only=None, flat=False, words=lyrics, big=store_cover):
    """Loads one item, or only its file `only`, into `root`/artist/title (flat: `root`/artist - title, like the playlist music).
    Returns the paths of the songs. A half file never gets its final name."""
    m = get(BASE + "/metadata/" + ident)
    meta, files = m.get("metadata", {}), tracks(m)
    if not free(meta) or not files:
        raise OSError("nicht frei verfügbar")
    wanted = [(n, f) for n, f in enumerate(files, 1) if only in (None, f["name"])]
    if not wanted:
        raise OSError("Titel nicht gefunden")
    if shutil.disk_usage(root).free - sum(int(f.get("size") or 0) for _, f in wanted) < SPARE:
        raise OSError("zu wenig Speicherplatz")
    artist, album = name((_list(meta.get("creator")) or [""])[0]), name(meta.get("title"), ident)
    folder = os.path.join(root, name(f"{artist} - {album}")) if flat else os.path.join(root, artist, album)
    os.makedirs(folder, exist_ok=True)
    key, paths = ident + ("/" + only if only else ""), []
    for k, (n, f) in enumerate(wanted, 1):
        title = name(song(f, artist), f"Titel {n}")
        out = os.path.join(folder, f"{n:02d} - {title}.{ext(f)}")
        paths.append(out)
        if os.path.exists(out):
            write_words(words, out, title, artist, album)
            continue
        with LOCK:
            STATE[key] = {"titel": title if only else album, "text": f"lädt {k} von {len(wanted)}"}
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
        write_words(words, out, title, artist, album)
    if not any(x.startswith("folder.") for x in os.listdir(folder)):
        pics, pic = [], cover(m)
        try:  # a concert has no cover in a shop
            url = None if "etree" in _list(meta.get("collection")) else big(artist, album, title if only else None)
            pics += [(url, "jpg")] if url else []
        except Exception:
            pass
        pics += [(f"{BASE}/download/{ident}/{urllib.parse.quote(pic)}", ext({"name": pic}))] if pic else []
        for url, e in pics:
            out = os.path.join(folder, "folder." + e)
            try:
                with opener(url) as r, open(out + ".part", "wb") as w:
                    shutil.copyfileobj(r, w)
                os.replace(out + ".part", out)
                break
            except OSError:  # the music is what counts
                if os.path.exists(out + ".part"):
                    os.remove(out + ".part")
    if owner:
        for d in (folder,) if flat else (os.path.dirname(folder), folder):
            os.chown(d, *owner)
        for x in os.listdir(folder):
            os.chown(os.path.join(folder, x), *owner)
    return paths


def write_words(words, song, title, artist, album):
    out = os.path.splitext(song)[0] + ".lrc"
    try:
        text = None if os.path.exists(out) else words(song, title, artist, album)
        if text:
            with open(out + ".part", "w", encoding="utf-8") as w:
                w.write(text)
            os.replace(out + ".part", out)
    except Exception:  # without lyrics the song still plays; the daily run asks again
        pass


def enqueue(ident, title, playlist=None, user=None):
    with LOCK:
        if STATE.get(ident, {}).get("text", "").startswith(BUSY):
            return False
        STATE[ident] = {"titel": name(title, ident), "text": "wartet"}
    JOBS.put((ident, playlist, user))
    return True


def state():
    with LOCK:
        return list(STATE.values())[-12:]


def orders_of(prefs, user=None):
    """Takes the orders of one user: {identifier or identifier/file: "neu|title" or "neu>playlist id|title"}. Returns the new values, or None when nothing changed."""
    new = dict(prefs or {})
    for k, v in (prefs or {}).items():
        text, bar, title = str(v).partition("|")
        if not bar or not ID.fullmatch(k.partition("/")[0]):
            continue
        text, _, pl = text.partition(">")
        pl = pl if re.fullmatch(r"[0-9a-f]{32}", pl) else None
        if text == "neu" or k not in STATE and text.startswith(BUSY):  # the second: the service was restarted meanwhile
            enqueue(k, title[:200], pl, user)
        if k in STATE:
            now = STATE[k]["text"]
            new[k] = now + (">" + pl if pl and now.startswith(BUSY) else "") + "|" + title[:200]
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
                new = orders_of(d.get("CustomPrefs"), u["Id"])
                if new is not None:
                    d["CustomPrefs"] = new
                    api(path, "POST", d)
            bad = ""
        except Exception as e:  # Jellyfin restarts now and then
            if type(e).__name__ != bad:
                bad = type(e).__name__
                log(f"Freie Musik: Aufträge nicht lesbar ({bad})")
        time.sleep(every)


def add_to_playlist(api, paths, playlist, user, tries=60, wait=10):
    """Waits until the scan knows the new files, then puts them into the playlist in order. Returns how many arrived."""
    want, found = [os.path.join(*os.path.normpath(p).split(os.sep)[-2:]) for p in paths], {}
    for _ in range(tries):
        for p, w in zip(paths, want):
            if w not in found:
                q = re.sub(r"^\d+ - ", "", os.path.splitext(os.path.basename(p))[0])
                for i in api("/Items?" + urllib.parse.urlencode({"userId": user, "recursive": "true", "includeItemTypes": "Audio", "fields": "Path", "limit": 200, "searchTerm": q})).get("Items", []):
                    if os.path.normpath(i.get("Path") or "").endswith(w):
                        found[w] = i["Id"]
        if len(found) == len(want):
            break
        time.sleep(wait)
    ids = [found[w] for w in want if w in found]
    for n in range(0, len(ids), 50):
        api(f"/Playlists/{playlist}/Items?" + urllib.parse.urlencode({"ids": ",".join(ids[n:n + 50]), "userId": user}), "POST")
    return len(ids)


def worker(root, log, done, owner=None, api=None):
    """Loads one item after the other, for ever. `root`: function(for a playlist?) -> music folder or None."""
    while True:
        key, playlist, user = JOBS.get()
        ident, _, only = key.partition("/")
        try:
            paths = load(ident, root(bool(playlist)) or "", owner=owner, only=only or None, flat=bool(playlist))
            text = f"fertig, {len(paths)} Titel"
            done()
            if playlist:
                with LOCK:
                    STATE[key]["text"] = "kommt in die Playlist"
                n = add_to_playlist(api, paths, playlist, user)
                text = f"fertig, {n} Titel in der Playlist" if n == len(paths) else f"geladen, nur {n} von {len(paths)} in der Playlist"
        except Exception as e:  # one broken item must not stop the queue
            text = "Fehler: " + (str(e) if isinstance(e, OSError) and not getattr(e, "filename", None) else type(e).__name__)
        with LOCK:
            title = STATE[key]["titel"]
            STATE[key] = {"titel": title, "text": text}
        log(f"Freie Musik: {title}: {text}")


def self_check():
    assert orders_of(None) is None and orders_of({"chromecastVersion": "stable", "../x": "neu|A"}) is None
    assert orders_of({"abc": "neu|A|B", "x": None}) == {"abc": "wartet|A|B", "x": None} and STATE["abc"]["titel"] and JOBS.get_nowait()[0] == "abc"
    assert orders_of({"abc": "wartet|A"}) is None and JOBS.empty()
    STATE["abc"]["text"] = "fertig, 2 Titel"
    pl = "a" * 32
    assert orders_of({"abc/d 1.ogg": f"neu>{pl}|S"}, "u") == {"abc/d 1.ogg": f"wartet>{pl}|S"} and JOBS.get_nowait() == ("abc/d 1.ogg", pl, "u")
    sent = []
    fake = lambda p, *a: sent.append(p) if a else {"Items": [{"Id": "7", "Path": "/x/A - B/01 - S.ogg"}, {"Id": "8", "Path": "/x/C/01 - S.ogg"}]}
    assert add_to_playlist(fake, [os.path.join("m", "A - B", "01 - S.ogg")], pl, "u", 1, 0) == 1 and "ids=7&" in sent[0] and pl in sent[0]
    assert song({"name": "d/A_-_01_-_Song.ogg"}, "a") == "Song" and song({"name": "1.ogg", "title": "01 X"}, "a") == "01 X"
    assert cover({"files": [{"name": "a.jpg", "size": "5"}, {"name": "x_front.png", "size": "5"}, {"name": "cover_thumb.jpg"}]}) == "x_front.png"
    assert cover({"files": [{"name": "S 1.ogg"}, {"name": "S 1.png"}, {"name": "z.jpg"}]}) == "z.jpg"
    assert orders_of({"abc": "wartet|A"}) == {"abc": "fertig, 2 Titel|A"}
    STATE.clear()
    assert orders_of({"abc": "fertig, 2 Titel|A"}) is None  # done stays done after a restart
    assert orders_of({"abc": "lädt 1/2|A"}) and JOBS.get_nowait()[0] == "abc"
    STATE.clear()
    import io
    import tempfile
    ok = {"collection": ["x", "etree"]}
    assert kind({"format": ["Text", "VBR MP3"]}) == "MP3" and kind({"format": ["Ogg Vorbis", "24bit Flac"]}) == "FLAC" and not kind({"format": "Text"})
    assert [f["name"] for f in tracks({"files": [{"name": "b.mp3"}, {"name": "a.mp3"}, {"name": "x.txt"}]})] == ["a.mp3", "b.mp3"]
    assert free(ok) and not free({"collection": ["etree", "stream_only"]}) and not free({"collection": "opensource_audio"})
    assert not free({"collection": "netlabels"}) and free({"collection": "netlabels", "licenseurl": "http://creativecommons.org/licenses/by/4.0/"})
    hit = {"artistName": "Proleter", "collectionName": "Curses from Past Times", "trackName": "April Showers", "artworkUrl100": "http://x/100x100bb.jpg"}
    shop = lambda u: {"results": [hit]}
    assert store_cover("ProleteR", "Curses From Past Times (LP)", get=shop) == "http://x/1200x1200bb.jpg" and store_cover("Andere", "Curses From Past Times", get=shop) is None
    assert store_cover("ProleteR", "Sampler", "April Showers", get=shop) and store_cover("ProleteR", "Sampler", get=shop) is None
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
            assert len(load("a1", d, get=lambda u: m, opener=lambda u: io.BytesIO(b"abc"), words=lambda p, t, *a: "[00:01.00]x" if t == "zwei" else None)) == 2
            got = sorted(os.path.relpath(os.path.join(p, f), d).replace(os.sep, "/") for p, _, fs in os.walk(d) for f in fs)
            assert got == ["A B/Live 1/01 - zwei.flac", "A B/Live 1/01 - zwei.lrc", "A B/Live 1/02 - eins.flac"], got  # nothing leaves the folder
        with tempfile.TemporaryDirectory() as d:
            cc, asked = {"creator": "A", "title": "B", "collection": "netlabels", "licenseurl": "http://creativecommons.org/licenses/by/4.0/"}, []
            load("a1", d, get=lambda u: dict(m, metadata=cc), opener=lambda u: asked.append(u) or io.BytesIO(b"abc"), words=lambda *a: None, big=lambda *a: "http://big/1200x1200.jpg")
            assert "http://big/1200x1200.jpg" in asked and os.path.exists(os.path.join(d, "A", "B", "folder.jpg"))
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
