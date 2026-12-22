"""
Mix playlists, found automatically: a top folder of a music library that holds a mix of songs (not an album, compilation,
soundtrack, box set) becomes a Jellyfin playlist. Same way as the earlier mix folders (musicfix.plan_moves, trailers.split_once):
  - a song whose recording is already in the library is referenced; the copy goes aside, never deleted
  - the others move to "<album artist> - <album>" (an existing album folder, else the playlist-album library)
  - .lrc/.txt/cover files of the same name move along; what is left of the folder goes to "Doppelt - <folder>"
  - the playlist is made after Jellyfin's scan
Every rename is journaled before it happens (<home>/mix-moves.jsonl + the music journals); undo: python3 mixfind.py --undo.
State in <home>/mixes.json: verdicts, the owner's decisions, and the job in progress, so a crash resumes where it stopped.
"""
import collections
import errno
import filecmp
import json
import os
import re
import shutil
import sys
import time

import ffconfig  # next to this file
import musicfix  # next to this file

MIN_SONGS, MIN_AGE = 5, 900  # s without a change: the folder is copied completely
AUDIO = musicfix.AUDIO + (".opus", ".ogg")
PL = "@pl/"  # marks tracks that lie in the playlist-album library while planning
SIDE = (".lrc", ".txt", ".jpg", ".jpeg", ".png", ".webp")
NOTICES = []  # for the status page
DISC = re.compile(r"[\s,\-–:]*[\(\[]?\s*\b(cd|dis[ck]|teil|part|vol(ume)?\.?)\s*\.?\s*\d+\b\s*(of \d+|von \d+)?\s*[\)\]]?.*$", re.I)


def album_key(s):
    """Album name without disc / volume marks: a box set is one album."""
    return re.sub(r"[^0-9a-z\u00c0-\uffff]+", "", DISC.sub("", (s or "").strip()).lower())


def key(s):
    return re.sub(r"[^0-9a-z\u00c0-\uffff]+", "", (s or "").lower())


def judge(folder, tracks, flat=True):
    """(is a mix, reason). tracks: [{album, artist, albumartist, mbid}] of one top folder (flat: no songs in subfolders)."""
    n = len(tracks)
    if not flat:
        return False, "hat Unterordner mit Musik"
    if n < MIN_SONGS:
        return False, f"nur {n} Songs"
    albums = collections.Counter(album_key(t["album"]) for t in tracks if t["album"])
    top, top_n = albums.most_common(1)[0] if albums else ("", 0)
    share = top_n / n
    ids = collections.Counter(t["mbid"] for t in tracks if t.get("mbid"))
    if ids and ids.most_common(1)[0][1] >= 0.8 * n:
        return False, "eine gemeinsame MusicBrainz-Veröffentlichung"
    if share >= 0.8:
        return False, "ein Album"
    names = {key(t["album"]) for t in tracks if t["album"]} | set(albums)
    names |= {key(a + t["album"]) for t in tracks if t["album"] for a in (t["albumartist"], t["artist"]) if a}
    f = key(folder)
    if f in names or album_key(folder) in names or (top and share >= 0.3 and (top in f or f in top)):
        return False, "Ordner heißt wie ein Album darin"
    va = [t for t in tracks if key(t["albumartist"]) in ("variousartists", "various", "va", "verschiedene", "verschiedeneinterpreten")]
    if len(va) >= 0.8 * n and len({album_key(t["album"]) for t in va}) == 1:
        return False, "Sampler (Various Artists)"
    artists = len({key(t["artist"]) for t in tracks if t["artist"]})
    if len(albums) >= 3 and share < 0.6:
        return True, f"{len(albums)} Alben, {artists} Interpreten"
    if len(albums) >= 3 and share < 0.8 and artists / n > 0.6:
        return True, f"{artists} Interpreten, {len(albums)} Alben"
    if not albums and artists / n > 0.6:
        return True, f"{artists} Interpreten, keine Album-Tags"
    return False, "wenige Alben"


def read_facts(path):
    """album / artist / albumartist / MusicBrainz release of one file ('' where missing, None when unreadable)."""
    import mutagen
    try:
        f = mutagen.File(path, easy=True)
        g = lambda k: str(((f.tags or {}).get(k) or [""])[0]).strip()  # noqa: E731
        return {"album": g("album"), "artist": g("artist"), "albumartist": g("albumartist"), "mbid": g("musicbrainz_albumid")}
    except Exception:
        return None


def audio_in(d):
    return sorted(f for f in os.listdir(d) if f.lower().endswith(AUDIO) and not f.startswith("."))


def newest_in(d, files):
    return max([os.path.getmtime(d)] + [os.path.getmtime(os.path.join(d, f)) for f in files])


def scan(root, st, facts=read_facts, now=None):
    """[{pfad, name, n, mix, grund}] for every top folder of `root` that is at least MIN_AGE unchanged. Verdicts are remembered
    per folder signature, so an unchanged folder is not read again."""
    now = now or time.time()
    cache = st.setdefault("ordner", {})
    out = []
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        if name.startswith(".") or ffconfig.skip_dir(name) or name in musicfix.SKIP_TOP or not os.path.isdir(d) or os.path.islink(d):
            continue
        try:
            files = audio_in(d)
            sub = any(f.lower().endswith(AUDIO) for s in os.listdir(d) if not s.startswith(".") and not ffconfig.skip_dir(s)
                      and os.path.isdir(os.path.join(d, s)) for _, _, fs in os.walk(os.path.join(d, s)) for f in fs)
            newest = newest_in(d, files)
        except OSError:
            continue
        if now - newest < MIN_AGE or not files:
            continue
        sig = [len(files), int(newest), sub, MIN_SONGS]
        hit = cache.get(d)
        if not (isinstance(hit, dict) and hit.get("sig") == sig):
            tr = [x for x in (facts(os.path.join(d, f)) for f in files) if x] if not sub and len(files) >= MIN_SONGS else [{}] * len(files)
            mix, why = judge(name, tr, not sub)
            hit = cache[d] = {"sig": sig, "n": len(files), "mix": mix, "grund": why}
        out.append({"pfad": d, "name": name, "n": hit["n"], "mix": hit["mix"], "grund": hit["grund"]})
    for d in [k for k in cache if os.path.dirname(k) == root and not os.path.isdir(k)]:
        del cache[d]
    return out


def settled(roots, now=None):
    """{top folder: newest mtime} of all folders at least MIN_AGE unchanged (same rule as scan). Tells whether a scan could find anything new."""
    now, out = now or time.time(), {}
    for root in roots:
        try:
            dirs = [e.path for e in os.scandir(root) if e.is_dir()]
        except OSError:
            continue
        for d in dirs:
            try:
                m = newest_in(d, audio_in(d))
            except OSError:
                continue
            if now - m >= MIN_AGE:
                out[d] = m
    return out


def move_file(src, dst):
    """Rename; across datasets copy into a hidden work folder, compare byte by byte, rename, then remove the source."""
    if os.path.lexists(dst):
        raise FileExistsError(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.rename(src, dst)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    tmp = os.path.join(musicfix.work_dir(dst), os.path.basename(dst) + ".mix")
    try:
        shutil.copy2(src, tmp)
        if not filecmp.cmp(src, tmp, shallow=False):
            raise RuntimeError(f"Kopie von {os.path.basename(src)} stimmt nicht mit dem Original überein")
        os.rename(tmp, dst)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    finally:
        w = os.path.dirname(tmp)
        if os.path.isdir(w) and os.listdir(w) == [".ignore"]:
            os.remove(os.path.join(w, ".ignore"))
            os.rmdir(w)
    os.remove(src)


def journal(home, root, src, dst, folder=False):
    """Before the rename: our own journal (undo) and the music journal restore_tags follows."""
    lib = musicfix.lib_dir(root)
    inside = lambda p: os.path.relpath(p, root).replace(os.sep, "/") if ffconfig.below(p, root) else p  # noqa: E731
    rec = [(os.path.join(home, "mix-moves.jsonl"), {"src": src, "dst": dst})]
    rec.append((os.path.join(lib, "Musik-Playlists-Moves.jsonl"), {"src": src, "dst": dst}) if folder else
               (os.path.join(lib, "Musik-Moves.jsonl"), {"src": inside(src), "dst": inside(dst)}))
    for p, r in rec:
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())


def tracks_of(root, mark="", read=None):
    read = read or musicfix.read_track
    out = []
    for d, dirs, fs in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and not ffconfig.skip_dir(x))
        if os.path.relpath(d, root).split(os.sep)[0] in musicfix.SKIP_TOP:
            continue
        for f in sorted(fs):
            if f.lower().endswith(AUDIO):
                t = read(root, os.path.join(d, f))
                if not t["err"]:
                    out.append(t)
    tr = musicfix._pl_tracks(out, {})
    for t in tr:
        if mark:
            t.update(rel=mark + t["rel"], top=mark + t["top"], dir=mark + t["dir"])
    return tr


def make_job(root, plroot, name, plname, read=None):
    """The whole plan for one mix folder, with absolute paths; nothing is touched."""
    tr = tracks_of(root, read=read) + (tracks_of(plroot, PL, read) if plroot else [])
    moves, _dups, pls, _s = musicfix.plan_moves(tr, [name])
    tops = {t["top"] for t in tr if not t["top"].startswith(PL)}

    def absolute(rel):
        if rel.startswith(PL):
            return os.path.join(plroot, *rel[len(PL):].split("/"))
        base = root if rel.split("/")[0] in tops else plroot  # an existing album folder stays in its library, a new one is a playlist album
        return os.path.join(base, *rel.split("/"))
    aside, n = os.path.join(plroot, "Doppelt - " + name), 2
    while os.path.lexists(aside):
        aside, n = os.path.join(plroot, f"Doppelt - {name} ({n})"), n + 1
    mv, taken = [], set()
    where = {}
    for m in moves:
        dst, n = absolute(m["dst"]), 2
        stem, ext = os.path.splitext(dst)
        while os.path.lexists(dst) or dst.lower() in taken:
            dst, n = f"{stem} ({n}){ext}", n + 1
        taken.add(dst.lower())
        where[m["dst"]] = dst
        mv.append([os.path.join(root, *m["src"].split("/")), dst])
    entries = [dict(e, abs=(where.get(e["new"]) or absolute(e["new"])).lstrip("/")) for e in pls[name]]
    return {"root": root, "plroot": plroot, "name": name, "playlist": plname, "moves": mv, "aside": aside, "entries": entries, "schritt": "verschieben"}


def run_moves(job, home):
    """Idempotent: what already lies at its target is skipped, so a killed run just goes on."""
    folder = os.path.join(job["root"], job["name"])
    n = 0
    for src, dst in job["moves"]:
        s0, d0 = os.path.splitext(src)[0], os.path.splitext(dst)[0]
        pairs = [(s0 + e, d0 + e) for e in SIDE if os.path.isfile(s0 + e) and not os.path.lexists(d0 + e)] + [(src, dst)]  # the song last: it marks the step as done
        for a, b in pairs:
            if os.path.isfile(a) and not os.path.lexists(b):
                journal(home, job["root"], a, b)
                move_file(a, b)
                n += 1
    return folder, n


def put_aside(job, home, move_folder):
    folder = os.path.join(job["root"], job["name"])
    if not os.path.isdir(folder):
        return
    if not [x for x in os.listdir(folder) if x != ".fft-work"]:
        shutil.rmtree(folder)
        return
    move_folder(folder, job["aside"], lambda: journal(home, job["root"], folder, job["aside"], True))


def follow_state(path, job, load_json, save_json):
    """musicfix-state.json (path -> mtime): the moved songs keep their 'done' marks."""
    st = load_json(path, None)
    if not isinstance(st, dict):
        return
    for d in [st] + [v for k, v in st.items() if k.startswith("__") and isinstance(v, dict)]:
        for src, dst in job["moves"]:
            if src in d and os.path.exists(dst):
                d[dst] = d.pop(src)
    save_json(path, st)


def step(st, home, api, log, load_json, save_json, move_folder, wait_scan, read=None):
    """Work on the job in st['job'] until it is done. A step that raises leaves the job for the next pass."""
    job, sp = st["job"], os.path.join(home, "mixes.json")
    if job["schritt"] == "verschieben":
        _, n = run_moves(job, home)
        put_aside(job, home, move_folder)
        follow_state(os.path.join(home, "musicfix-state.json"), job, load_json, save_json)
        pf = os.path.join(musicfix.lib_dir(job["root"]), "Musik-Playlists.json")
        pls = load_json(pf, {})
        pls[job["playlist"]] = job["entries"]
        save_json(pf, pls)
        job["schritt"] = "playlist"
        save_json(sp, st)
        log(f"▶ Mix-Playlist {job['playlist']}: {len(job['moves'])} Songs verschoben, {sum(1 for e in job['entries'] if e['duplicate'])} gab es schon, warte auf den Bibliotheks-Scan")
    api("/Library/Refresh", "POST")
    wait_scan()
    got = musicfix.sync_playlists(log, api, {job["playlist"]: job["entries"]}, root="", key="abs", wait_minutes=20)
    if not got.get(job["playlist"]):
        raise RuntimeError("Jellyfin kennt die verschobenen Songs noch nicht, neuer Versuch beim nächsten Durchlauf")
    st.setdefault("fertig", {})[os.path.join(job["root"], job["name"])] = {"playlist": job["playlist"], "n": len(job["entries"]), "gefunden": got[job["playlist"]]}
    st["job"] = None
    save_json(sp, st)
    log(f"✓ Mix-Playlist {job['playlist']}: {got[job['playlist']]} von {len(job['entries'])} Songs · rückgängig: mixfind.py --undo")


def load_state(home, load_json):
    st = load_json(os.path.join(home, "mixes.json"), {})
    st = st if isinstance(st, dict) else {}
    for k in ("ordner", "entscheidung", "fertig"):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    return st


def decide(home, pfad, ja, load_json, save_json):
    """The owner's answer on the status page. Only folders that are on the list."""
    if not any(n["pfad"] == pfad for n in NOTICES):
        return None
    st = load_state(home, load_json)
    st["entscheidung"][pfad] = "ja" if ja else "nein"
    save_json(os.path.join(home, "mixes.json"), st)
    for n in NOTICES:
        if n["pfad"] == pfad:
            n["entscheidung"] = st["entscheidung"][pfad]
            return n["name"]


def run(mode, roots, plroots, home, api, log, load_json, save_json, move_folder, wait_scan, facts=read_facts, read=None, now=None):
    """One pass. mode probelauf: list, and work only on folders answered with Ja. mode an: work on every recognised mix.
    Returns the number of playlists made."""
    sp = os.path.join(home, "mixes.json")
    st, before = load_state(home, load_json), None
    before = json.dumps(st, sort_keys=True)
    n = 0
    if st.get("job"):  # a run that was killed: first finish it
        try:
            step(st, home, api, log, load_json, save_json, move_folder, wait_scan)
            n += 1
        except Exception as e:
            log(f"✗ Mix-Playlist {st['job']['playlist']}: {str(e).splitlines()[0][:150] if str(e) else type(e).__name__}")
            return n
    found = []
    for root in roots:
        try:
            found += [dict(f, root=root) for f in scan(root, st, facts, now)]
        except OSError as e:
            log(f"✗ Mix-Playlists: {os.path.basename(root)}: {e.strerror or e}")
    dec = st["entscheidung"]
    NOTICES[:] = [{"pfad": f["pfad"], "name": f["name"], "n": f["n"], "grund": f["grund"], "entscheidung": dec.get(f["pfad"])}
                  for f in found if f["mix"] or f["pfad"] in dec]
    new = [x for x in NOTICES if not x["entscheidung"] and x["pfad"] not in st.get("gemeldet", [])]
    if new:
        log("Mix-Playlists: " + "; ".join(f"würde als Wiedergabeliste gelten: {x['name']} ({x['n']} Songs)" for x in new))
        st["gemeldet"] = sorted(set(st.get("gemeldet", [])) | {x["pfad"] for x in new})
    todo = [f for f in found if dec.get(f["pfad"]) == "ja" or (mode == "an" and f["mix"] and dec.get(f["pfad"]) != "nein")]
    if todo and not plroots:
        log("✗ Mix-Playlists: kein Ordner für Playlist-Alben gewählt (Einstellungen, Ordner), nichts verschoben")
        todo = []
    if todo:
        have = {i.get("Name") for i in (api("/Items?Recursive=true&IncludeItemTypes=Playlist") or {}).get("Items", [])}
        known = [x for v in api("/Library/VirtualFolders") or [] for x in v.get("Locations") or []]
        if not any(ffconfig.below(plroots[0], x) for x in known):
            log("✗ Mix-Playlists: der Ordner für Playlist-Alben ist keine Bibliothek in Jellyfin, nichts verschoben")
            todo = []
    for f in todo:
        name, k = f["name"], 2
        while name in have:  # an existing playlist of that name is never replaced
            name, k = f"{f['name']} ({k})", k + 1
        have.add(name)
        try:
            st["job"] = make_job(f["root"], plroots[0], f["name"], name, read)
            save_json(sp, st)  # before the first move
            step(st, home, api, log, load_json, save_json, move_folder, wait_scan)
            n += 1
            NOTICES[:] = [x for x in NOTICES if x["pfad"] != f["pfad"]]
        except Exception as e:
            log(f"✗ Mix-Playlist {name}: {str(e).splitlines()[0][:150] if str(e) else type(e).__name__}")
            return n
    if json.dumps(st, sort_keys=True) != before:
        save_json(sp, st)
    return n


def undo(home, log=print):
    """Newest move first; a target that is gone or a source that is taken again is left alone. The playlist itself stays."""
    p = os.path.join(home, "mix-moves.jsonl")
    n = 0
    for r in reversed(musicfix._jsonl(p)):
        if os.path.lexists(r["dst"]) and not os.path.lexists(r["src"]):
            os.makedirs(os.path.dirname(r["src"]), exist_ok=True)
            shutil.move(r["dst"], r["src"])
            n += 1
            try:
                os.rmdir(os.path.dirname(r["dst"]))
            except OSError:
                pass
    if os.path.exists(p):
        os.replace(p, p + time.strftime(".undone-%Y%m%d-%H%M%S"))
    log(f"Mix-Playlists: {n} Dateien/Ordner zurück")
    return n


def self_check():
    import tempfile
    T = lambda album, artist, aa="", mbid="": {"album": album, "artist": artist, "albumartist": aa, "mbid": mbid}  # noqa: E731
    rng = range(12)
    yes = {
        "Cool Rock": [T(f"Album {i}", f"Band {i}") for i in rng],
        "Rap": [T(f"LP {i % 5}", f"MC {i % 3}", f"MC {i % 3}") for i in range(64)],  # few artists, several albums
        "Best Songs": [T(f"Platte {i % 4}", "Eine Band", "Eine Band") for i in rng],  # single-artist mix
        "Ohne Alben": [T("", f"Band {i}") for i in rng],
    }
    no = {
        "Falco 3": [T("Falco 3", "Falco", "Falco")] * 9,
        "THE GHOST IN THE SHELL O.S.T": [T("Ghost in the Shell", f"K {i % 2}") for i in rng],
        "Filmmusik": [T("Great Film (Original Soundtrack)", f"Band {i}", "Various Artists") for i in rng],  # OST, many artists
        "Bravo Hits": [T(f"Bravo Hits {90}", f"Band {i}", "Various Artists") for i in rng],
        "Sampler 2 CD": [T(f"Sampler (CD {1 + i % 2})", f"Band {i}", "Various Artists") for i in rng],
        "Greatest": [T("Greatest Hits", "Queen", "Queen")] * 17,  # best-of
        "Werke Box": [T(f"Die Werke, CD {1 + i % 6}", "Orchester", "Bach") for i in range(60)],  # classical box set
        "Beethoven": [T("Beethoven: Symphonies", f"Dirigent {i}", "Beethoven") for i in rng],
        "DJ Mix": [T(f"T {i}", f"Band {i}", "", "mb-1") for i in rng],  # one MusicBrainz release
        "Live": [T("Live", "A")] * 6 + [T("Live in Rom", "A")] * 3 + [T("Live in Ulm", "A")] * 3,  # folder named like the main album
        "Kurz": [T(f"Album {i}", f"Band {i}") for i in range(4)],
        "Zwei": [T(f"LP {i % 2}", "A") for i in rng],
    }
    for k, v in yes.items():
        assert judge(k, v)[0], (k, judge(k, v))
    for k, v in no.items():
        assert not judge(k, v)[0], (k, judge(k, v))
    assert not judge("Cool Rock", yes["Cool Rock"], flat=False)[0]
    # a whole run in temp folders with made-up tags
    td = os.path.realpath(tempfile.mkdtemp(prefix="mix-"))
    home, root, plr = (os.path.join(td, x) for x in ("home", "Musik", "Musik-Playlists"))
    for d in (home, root, plr):
        os.mkdir(d)
    tags = {}

    def put(path, album, artist, title, dur=200.0, old=True):
        p = os.path.join(td, *path.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(path)
        tags[os.path.basename(p)] = (album, artist, title, dur)
        for x in (p, os.path.dirname(p)):
            os.utime(x, (time.time() - 7200,) * 2) if old else None
        return p

    def read(r, p):
        a, ar, ti, du = tags[os.path.basename(p)]
        f = {k: [] for k in ("title", "artist", "albumartist", "album")}
        f.update(title=[ti], artist=[ar], albumartist=[ar], album=[a])
        return {"path": p, "rel": os.path.relpath(p, r).replace(os.sep, "/"), "ext": p.rsplit(".", 1)[-1], "fields": f, "length": du, "side": {}, "mtime": 1, "size": 1, "err": None}
    facts = lambda p: (lambda x: T(x[0], x[1]))(tags[os.path.basename(p)])  # noqa: E731
    put("Musik/Band 0 - Album 0/alt0.flac", "Album 0", "Band 0", "Lied 0")  # the same recording is in the library already
    put("Musik/Band 1 - Album 1/anders.flac", "Album 1", "Band 1", "Anderes")  # an existing album folder for song 1
    put("Musik-Playlists/Band 2 - Album 2/alt2.flac", "Album 2", "Band 2", "Lied 2")  # already in the playlist albums
    for i in range(9):
        put(f"Musik/Mein Mix/{i} s.flac", f"Album {i}", f"Band {i}", f"Lied {i}")
    put("Musik/Mein Mix/3 s.lrc", "", "", "")
    put("Musik/Mein Mix/cover.jpg", "", "", "")
    for i in range(9):
        put(f"Musik/Neu/n{i}.flac", f"X {i}", f"Y {i}", f"N {i}", old=False)  # changed a moment ago
    logs, calls, broken = [], [], [False]
    LJ = lambda p, d: json.load(open(p, encoding="utf-8")) if os.path.exists(p) else d  # noqa: E731

    def SJ(p, o):
        with open(p, "w", encoding="utf-8") as f:
            json.dump(o, f)

    def api(path, method="GET", body=None):
        calls.append((method, path))
        if broken[0] and path == "/Library/Refresh":
            raise RuntimeError("Jellyfin weg")
        if "IncludeItemTypes=Audio" in path:
            it = [{"Path": os.path.join(d, f), "Id": f, "Name": tags[f][2], "Artists": [tags[f][1]], "RunTimeTicks": tags[f][3] * 1e7}
                  for r in (root, plr) for d, _, fs in os.walk(r) for f in fs if f.endswith(".flac")]
            return {"Items": it, "TotalRecordCount": len(it)}
        if "Playlist" in path and method == "GET":
            return {"Items": [{"Name": "Mein Mix", "Id": "fremd"}]}  # a foreign playlist of that name must survive
        if path == "/Library/VirtualFolders":
            return [{"Locations": [plr]}]
        if path == "/Users":
            return [{"Id": "u", "Policy": {"IsAdministrator": True}}]
        if path == "/Playlists":
            made.append(body)
        return {}
    made = []
    mf = lambda s, d, j: (j(), os.rename(s, d))  # noqa: E731
    go = lambda mode: run(mode, [root], [plr], home, api, logs.append, LJ, SJ, mf, lambda: None, facts, read)  # noqa: E731
    tree = lambda: sorted(os.path.relpath(os.path.join(d, f), td).replace(os.sep, "/") for d, _, fs in os.walk(td) for f in fs if "home" not in d)  # noqa: E731
    try:
        late = os.path.join(root, "Mein Mix", audio_in(os.path.join(root, "Mein Mix"))[0])  # a file rewritten later keeps the folder waiting
        was = os.stat(late)
        os.utime(late)
        assert os.path.join(root, "Mein Mix") not in settled([root])
        os.utime(late, ns=(was.st_atime_ns, was.st_mtime_ns))
        t0 = tree()
        assert os.path.join(root, "Mein Mix") in settled([root, "/gibt-es-nicht"]) and os.path.join(root, "Neu") not in settled([root])
        assert go("probelauf") == 0 and tree() == t0 and not calls, "a Probelauf changes nothing and asks nobody"
        assert [(x["name"], x["n"], x["entscheidung"]) for x in NOTICES] == [("Mein Mix", 9, None)] and "würde als Wiedergabeliste gelten: Mein Mix (9 Songs)" in logs[-1]
        k = len(logs)
        assert go("probelauf") == 0 and len(logs) == k  # said once
        mix = os.path.join(root, "Mein Mix")
        assert decide(home, "/etc", True, LJ, SJ) is None and decide(home, mix, False, LJ, SJ) == "Mein Mix"
        assert go("an") == 0 and tree() == t0 and NOTICES[0]["entscheidung"] == "nein"  # a no counts also in automatic mode, and is listed
        assert decide(home, mix, True, LJ, SJ) == "Mein Mix"
        broken[0] = True  # Jellyfin dies between the moves and the playlist: the job stays and is finished later
        assert go("probelauf") == 0 and not made and "✗" in logs[-1] and LJ(os.path.join(home, "mixes.json"), {})["job"]["schritt"] == "playlist"
        broken[0] = False
        assert go("probelauf") == 1 and len(made) == 1 and made[0]["Name"] == "Mein Mix (2)" and len(made[0]["Ids"]) == 9, made
        assert made[0]["Ids"] == ["alt0.flac", "1 s.flac", "alt2.flac"] + [f"{i} s.flac" for i in range(3, 9)], made  # the folder's order
        assert not [c for c in calls if c[0] == "DELETE"]
        t1 = tree()
        assert "Musik/Band 1 - Album 1/1 s.flac" in t1 and "Musik-Playlists/Band 3 - Album 3/3 s.flac" in t1 and "Musik-Playlists/Band 3 - Album 3/3 s.lrc" in t1, t1
        assert "Musik-Playlists/Doppelt - Mein Mix/0 s.flac" in t1 and "Musik-Playlists/Doppelt - Mein Mix/2 s.flac" in t1 and "Musik-Playlists/Doppelt - Mein Mix/cover.jpg" in t1
        assert not os.path.exists(mix) and not [x for x in NOTICES if x["name"] == "Mein Mix"] and LJ(os.path.join(home, "mixes.json"), {})["job"] is None
        k = len(made)
        assert go("an") == 0 and len(made) == k and "Musik/Neu/n0.flac" in tree()  # nothing twice; the fresh folder waits
        assert len([1 for l in musicfix._jsonl(os.path.join(td, "Musik-Moves.jsonl"))]) == 8  # 7 songs + 1 lrc, for restore_tags
        undo(home, logs.append)
        media = lambda t: [x for x in t if x.startswith(("Musik/", "Musik-Playlists/"))]  # noqa: E731
        assert media(tree()) == media(t0), (tree(), t0)
        # killed in the middle of the moves: the rest follows, nothing is lost or moved twice
        for d, _, fs in os.walk(mix):
            for x in fs:
                os.utime(os.path.join(d, x), (time.time() - 7200,) * 2)
            os.utime(d, (time.time() - 7200,) * 2)
        real, cnt = globals()["move_file"], [0]

        def die(a, b):
            cnt[0] += 1
            if cnt[0] == 4:
                raise KeyboardInterrupt()
            real(a, b)
        globals()["move_file"] = die
        try:
            go("an")
            raise AssertionError
        except KeyboardInterrupt:
            pass
        finally:
            globals()["move_file"] = real
        assert go("an") == 1 and media(tree()) == media(t1) and len(made) == k + 1, (tree(), t1)
        # another dataset: copy, compare, then remove
        a, b = os.path.join(td, "a.bin"), os.path.join(td, "x", "b.bin")
        open(a, "w").write("inhalt")
        rr = os.rename

        def exdev(s, d):
            if s == a:
                raise OSError(errno.EXDEV, "x")
            return rr(s, d)
        os.rename = exdev
        try:
            move_file(a, b)
        finally:
            os.rename = rr
        assert open(b).read() == "inhalt" and not os.path.exists(a) and os.listdir(os.path.dirname(b)) == ["b.bin"]
    finally:
        NOTICES.clear()
        shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    if "--undo" in sys.argv:
        undo(ffconfig.HOME)
    elif "--list" in sys.argv:  # read only: python3 mixfind.py --list <music folder>
        for x in scan(sys.argv[-1], {}):
            print(("MIX   " if x["mix"] else "Album ") + f"{x['name']} ({x['n']}): {x['grund']}")
    else:
        self_check()
        print("mixfind: ok")
