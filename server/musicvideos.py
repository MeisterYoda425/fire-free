"""
Official HQ music videos for the songs in the Jellyfin music library, into their own library "Musikvideos".

Per song: one YouTube search ("<artist> <title> official music video"), then the first hit that
  - comes from the artist's own channel or the artist's VEVO channel (no third-party uploads at all),
  - names the song and is no lyric/live/cover/remix/audio upload,
  - is about as long as the song (a full-length video, not a teaser),
  - exists in 1080p or better (4K when the artist uploaded it) with sound of 128 kb/s or more.
Saved flat as /data/Musikvideos/<Artist> - <Title>.mp4 with .nfo, album cover, thumbnail and backdrop.
Runs in daily portions (YouTube rate limits); songs without a match are retried after 60 days.
Called by trailers.py on every pass.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.parse

ROOT = "/data/Musikvideos"
MUSIC = "/data/Musik/"
SEARCHES = int(os.environ.get("MV_SEARCHES_PER_RUN", "6000"))  # the whole library in one pass; YouTube throttling stops it early
DOWNLOADS = int(os.environ.get("MV_DOWNLOADS_PER_RUN", "1000"))  # no own cap: every match is saved; searches are the limit
BAD = re.compile(r"lyric|live|cover|karaoke|reaction|remix|visuali[sz]er|\baudio\b|8.?bit|slowed|sped up|nightcore|teaser|"
                 r"behind the scenes|making of|tutorial|instrumental|fan ?made|amv|reupload", re.I)


VIDEO_WORD = re.compile(r"official|offiziell|video|\bmv\b|\bclip\b", re.I)


def norm(s):
    """Lower case letters and digits only, for loose 'does it name the song' checks."""
    return re.sub(r"[^0-9a-zäöüßà-ÿ]+", " ", s.lower()).strip()


def clean_title(t):
    """Song title without remaster/version/feat. noise: 'Numb (2003 Remaster)' -> 'Numb'."""
    t = re.sub(r"\s*[\(\[][^)\]]*(remaster|version|edit|mix|feat|live|mono|stereo|deluxe|bonus)[^)\]]*[\)\]]", "", t, flags=re.I)
    t = re.sub(r"\s+-\s+.*(remaster|version|edit|mix|live).*$", "", t, flags=re.I)
    t = re.sub(r"\s+(feat\.?|ft\.?)\s.*$", "", t, flags=re.I).strip()
    main = re.split(r"\s*:\s|\s/\s", t)[0].strip()  # medley "Principles Of Lust: Sadeness / Find Love" -> its main title
    return main if len(main) >= 3 else t


def songs(items):
    """(artist, title, (shortest, longest) seconds) once per song (no audio books, versions of a song merged)."""
    by_key, out = {}, []
    for i in items:
        if not (i.get("Path") or "").startswith(MUSIC):
            continue
        artist = (i.get("AlbumArtist") or (i.get("Artists") or [""])[0]).strip()
        title = clean_title(i.get("Name") or "")
        secs = (i.get("RunTimeTicks") or 0) / 1e7
        key = norm(artist) + "|" + norm(title)
        if not (artist and title and secs > 60):
            continue
        if key in by_key:  # radio edit, album version, medley: the video may match any of their lengths
            a, t, (lo, hi) = out[by_key[key]]
            out[by_key[key]] = (a, t, (min(lo, secs), max(hi, secs)))
        else:
            by_key[key] = len(out)
            out.append((artist, title, (secs, secs)))
    return out


def own_channel(channel, artist):
    """The artist's own channel ('Linkin Park', 'Linkin Park - Topic' is audio only and excluded) or 'LinkinParkVEVO'."""
    ch, a = norm(channel).replace(" ", ""), norm(artist).replace(" ", "")
    return bool(a) and not channel.lower().endswith("- topic") and (ch == a or ch == a + "vevo" or ch == a + "official")


def pick(entries, artist, title, secs):
    """First search hit from the artist's own (or VEVO) channel that is the full song's video, or None.
    secs: the song's length, or (shortest, longest) over its versions."""
    t = norm(title)
    lo, hi = secs if isinstance(secs, tuple) else (secs, secs)
    for e in entries:
        name, channel, dur = e.get("title") or "", e.get("channel") or e.get("uploader") or "", e.get("duration") or 0
        if not own_channel(channel, artist) or BAD.search(name) or t not in norm(name):
            continue
        if not VIDEO_WORD.search(name) and "vevo" not in channel.lower():  # "All The Time" alone may be a still-image upload
            continue
        if lo * .8 - 20 <= dur <= hi * 1.35 + 60:  # music videos may carry a short intro/outro
            return e
    return None


def safe(s):
    return re.sub(r'[\\/:*?"<>|]+', " ", s).strip()[:120]


def search(artist, title):
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--flat-playlist", "-J",
                        f"ytsearch8:{artist} {title} official music video"], capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout).get("entries") or []
    except ValueError:
        return []


def download(video_id, target, ffmpeg, min_height=1080):
    """Best stream up to 4K as VP9 or H.264, never below min_height, sound >= 120 kb/s. No AV1: the Fire TV 4K Max
    hardware AV1 decoder manages ~6 fps at 4K in Moonfin (tunneled playback drops the frames: sound, black picture)."""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".part.mp4"
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--no-playlist", *ffmpeg,
                        "-f", f"bv*[height>={min_height}][height<=2160][vcodec!^=av01]+ba[abr>=120]", "-S", "res,vcodec:vp9,acodec:m4a",
                        "--merge-output-format", "mp4", "--max-filesize", "2500M", "-o", tmp,
                        f"https://www.youtube.com/watch?v={video_id}"], capture_output=True, text=True, timeout=3600)
    if r.returncode != 0 or not os.path.isfile(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1:] or "no HD stream")
    os.replace(tmp, target)


def nfo(path, artist, title, song, album=None, mb=None):
    """Metadata Jellyfin reads first: title, artist, original album + year (MusicBrainz), genres (music library)."""
    album, mb = album or {}, mb or {}
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    tags = [f"<title>{esc(title)}</title>", f"<artist>{esc(artist)}</artist>"]
    if mb.get("album") or song.get("Album"):
        tags.append(f"<album>{esc(mb.get('album') or song['Album'])}</album>")
    year = mb.get("year") or song.get("ProductionYear") or album.get("ProductionYear")
    if year:
        tags += [f"<year>{year}</year>", f"<premiered>{year}-01-01</premiered>"]
    genres = [g.strip() for x in (song.get("Genres") or album.get("Genres") or []) for g in str(x).split(";") if g.strip()]  # "Rock; Metal" -> two
    tags += [f"<genre>{esc(g)}</genre>" for g in dict.fromkeys(genres)]
    with open(os.path.splitext(path)[0] + ".nfo", "w", encoding="utf-8") as f:
        f.write("<musicvideo>" + "".join(tags) + "</musicvideo>\n")


def thumb(path, video_id):
    """The video's own full-size thumbnail as <video>-thumb.jpg (landscape picture) and -fanart.jpg (backdrop)."""
    import urllib.request
    for size in ("maxresdefault", "hqdefault"):
        try:
            with urllib.request.urlopen(f"https://i.ytimg.com/vi/{video_id}/{size}.jpg", timeout=20) as r:
                data = r.read()
            if len(data) > 5000:
                out = os.path.splitext(path)[0] + "-thumb.jpg"
                with open(out, "wb") as f:
                    f.write(data)
                shutil.copyfile(out, os.path.splitext(path)[0] + "-fanart.jpg")
                return out
        except Exception:
            continue
    return None


MB_LOCK = threading.Lock()  # download workers run in parallel, MusicBrainz must still see one request per second
UA = {"User-Agent": "FireFreeTrailers/1.0"}  # MusicBrainz wants a named client; no personal data


def http_bytes(url, timeout=30):
    import urllib.request
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def original_album(artist, title):
    """The song's original studio album from MusicBrainz: {'rg': release-group id, 'album': name, 'year': 'YYYY'} or None.
    Earliest official release whose group is a plain Album (no compilation, live, soundtrack, remix)."""
    # only official studio albums: otherwise live versions and samplers crowd the first page
    q = f'recording:"{title}" AND artist:"{artist}" AND primarytype:album AND status:official'
    data = None
    for _ in range(2):  # MusicBrainz is slow at times: one retry
        with MB_LOCK:  # sleep + request under one lock: parallel workers cannot fire together
            time.sleep(1.1)  # MusicBrainz allows one request per second
            try:
                data = json.loads(http_bytes("https://musicbrainz.org/ws/2/recording?fmt=json&limit=100&query="
                                             + urllib.parse.quote(q), timeout=45))
                break
            except Exception:
                data = None
    if not data:
        return None
    best = None
    for rec in data.get("recordings") or []:
        names = " ".join(norm(c.get("name") or c.get("artist", {}).get("name", "")) for c in rec.get("artist-credit") or [])
        if norm(rec.get("title") or "") != norm(title) or norm(artist) not in names:
            continue
        for rel in rec.get("releases") or []:
            rg = rel.get("release-group") or {}
            if rg.get("primary-type") != "Album" or rg.get("secondary-types") or rel.get("status", "Official") != "Official":
                continue
            date = rel.get("date") or "9999"
            if best is None or date < best[0]:
                best = (date, rg["id"], rg.get("title") or rel.get("title"))
    if not best:
        return None
    return {"rg": best[1], "album": best[2], "year": best[0][:4] if best[0][:4].isdigit() and best[0] != "9999" else None}


def cover(path, song, api_bytes, mb=None):
    """<video>-poster.jpg: the original album's front cover (Cover Art Archive, 1200 px), else the album picture
    from the Jellyfin music library."""
    data = None
    if mb:
        try:
            data = http_bytes(f"https://coverartarchive.org/release-group/{mb['rg']}/front-1200")
        except Exception:
            data = None
    if not data or len(data) < 5000:
        if not song.get("AlbumId") or not song.get("AlbumPrimaryImageTag"):
            return None
        try:
            data = api_bytes(f"/Items/{song['AlbumId']}/Images/Primary?maxWidth=1000&quality=92")
        except Exception:
            return None
    out = os.path.splitext(path)[0] + "-poster.jpg"
    with open(out, "wb") as f:
        f.write(data)
    return out


def clean_tags(path, ffmpeg):
    """Drop YouTube's container labels ('ISO Media file produced by Google Inc.' as track name); no re-encode."""
    exe = ffmpeg[1] if len(ffmpeg) > 1 else "ffmpeg"
    tmp = path + ".tags.mp4"
    r = subprocess.run([exe, "-hide_banner", "-y", "-i", path, "-map", "0", "-c", "copy", "-map_metadata", "-1",
                        "-metadata:s:v", "handler_name=Video", "-metadata:s:a", "handler_name=Audio", "-movflags", "+faststart", tmp],
                       capture_output=True, text=True, timeout=600)
    if r.returncode == 0 and os.path.isfile(tmp):
        os.replace(tmp, path)
    elif os.path.exists(tmp):
        os.remove(tmp)


def finish(target, artist, title, song, album, video_id, api_bytes, ffmpeg, owner):
    """Everything around a video file: clean labels, nfo, album cover, video thumbnail/backdrop, file owner."""
    base = os.path.splitext(target)[0]
    clean_tags(target, ffmpeg)
    mb = original_album(artist, title)
    nfo(target, artist, title, song, album, mb)
    cover(target, song, api_bytes, mb)
    if video_id:
        thumb(target, video_id)
    elif os.path.exists(base + "-thumb.jpg") and not os.path.exists(base + "-fanart.jpg"):
        shutil.copyfile(base + "-thumb.jpg", base + "-fanart.jpg")
    for p in (target, base + ".nfo", base + "-poster.jpg", base + "-thumb.jpg", base + "-fanart.jpg", os.path.dirname(target)):
        if os.path.exists(p):
            try:
                os.chown(p, *owner)
            except OSError:
                pass


def library_options(api):
    """Options with every metadata reader, metadata fetcher and image fetcher Jellyfin has for music videos."""
    avail = api("/Libraries/AvailableOptions?libraryContentType=musicvideos&isNewLibrary=true") or {}
    return {
        "PathInfos": [{"Path": ROOT}],
        "EnableRealtimeMonitor": True,
        "MetadataSavers": [],  # our .nfo files are the source: Jellyfin must read them, never rewrite them
        "SaveLocalMetadata": False,  # no folder.jpg etc. next to the videos (it kept empty artist folders alive)
        "LocalMetadataReaderOrder": [r["Name"] for r in avail.get("MetadataReaders") or []],
        "TypeOptions": [{"Type": t["Type"],
                         "MetadataFetchers": [x["Name"] for x in t.get("MetadataFetchers") or []],
                         "MetadataFetcherOrder": [x["Name"] for x in t.get("MetadataFetchers") or []],
                         "ImageFetchers": [x["Name"] for x in t.get("ImageFetchers") or []],
                         "ImageFetcherOrder": [x["Name"] for x in t.get("ImageFetchers") or []]}
                        for t in avail.get("TypeOptions") or []],
    }


def ensure_library(api, log):
    """The Jellyfin library 'Musikvideos' (type music videos) on /data/Musikvideos with all metadata services on."""
    os.makedirs(ROOT, exist_ok=True)
    try:  # report (not install) catalogue plugins that know music videos, e.g. IMVDb
        found = [f"{p.get('name')} ({p.get('guid')})" for p in api("/Packages") or []
                 if re.search(r"imvdb|music ?video", (p.get("name") or "") + " " + (p.get("description") or ""), re.I)]
        log("plugins for music videos in the catalogue: " + (", ".join(found) or "none"))
    except Exception as e:
        log(f"plugin catalogue not readable: {e}")
    folders = api("/Library/VirtualFolders") or []
    mine = next((f for f in folders if ROOT in (f.get("Locations") or [])), None)
    opts = library_options(api)
    if not mine:
        api("/Library/VirtualFolders?name=Musikvideos&collectionType=musicvideos&refreshLibrary=false&paths="
            + urllib.parse.quote(ROOT), "POST", {"LibraryOptions": opts})
        log("library 'Musikvideos' created in Jellyfin")
        return None
    have = mine.get("LibraryOptions") or {}
    want = {t["Type"]: set(t["MetadataFetchers"]) | set(t["ImageFetchers"]) for t in opts["TypeOptions"]}
    on = {t["Type"]: set(t.get("MetadataFetchers") or []) | set(t.get("ImageFetchers") or []) for t in have.get("TypeOptions") or []}
    log("library 'Musikvideos' metadata services: " + ("; ".join(f"{k}: {', '.join(sorted(v))}" for k, v in on.items() if v) or "none"))
    if any(not want[k] <= on.get(k, set()) for k in want) or have.get("MetadataSavers") or have.get("SaveLocalMetadata"):
        api("/Library/VirtualFolders/LibraryOptions", "POST", {"Id": mine["ItemId"], "LibraryOptions": {**have, **opts}})
        log("library 'Musikvideos': metadata services switched on: "
            + "; ".join(f"{k}: {', '.join(sorted(v))}" for k, v in want.items() if v))
    return mine.get("ItemId")


def flatten(done, save, log):
    """Older videos sat in one folder per artist (Jellyfin then shows folders): move them flat into ROOT."""
    moved = 0
    for junk in ("folder.jpg", "folder.png", "poster.jpg", "fanart.jpg", "backdrop.jpg"):  # Jellyfin's own folder pictures
        if os.path.exists(os.path.join(ROOT, junk)):
            os.remove(os.path.join(ROOT, junk))
    for d in [os.path.join(ROOT, x) for x in os.listdir(ROOT) if os.path.isdir(os.path.join(ROOT, x))]:
        for junk in ("folder.jpg", "folder.png", "poster.jpg", "fanart.jpg", "backdrop.jpg"):
            if os.path.exists(os.path.join(d, junk)):
                os.remove(os.path.join(d, junk))
        for f in os.listdir(d):
            src, dst = os.path.join(d, f), os.path.join(ROOT, f)
            if os.path.isfile(src) and not os.path.exists(dst):
                os.rename(src, dst)
                if src in done:
                    done.discard(src)
                    done.add(dst)
                moved += f.endswith(".mp4")
        if not os.listdir(d):
            os.rmdir(d)
            moved += 1
    if moved:
        save(sorted(done))
        log(f"music videos: artist folders removed, one flat list ({moved} files/folders)")
    return moved


def split_name(f):
    """'Artist - Title.mp4' -> (artist, title)."""
    base = os.path.splitext(f)[0]
    return tuple(base.split(" - ", 1)) if " - " in base else ("", base)


def video_info(path, ffmpeg):
    """(codec, height) of the video stream, e.g. ('vp9', 2160)."""
    exe = ffmpeg[1] if len(ffmpeg) > 1 else "ffmpeg"
    r = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True, text=True, timeout=60)
    m = re.search(r"Video: (\w+).*?\d{2,5}x(\d{3,5})", r.stderr)
    return (m.group(1), int(m.group(2))) if m else ("", 0)


def upgrade_4k(songs_by_key, ffmpeg, owner, checked, save, budget, log):
    """Videos saved in 1080p are looked up once more and replaced by the 4K upload where the artist has one;
    AV1 files (no picture in Moonfin) are replaced by VP9/H.264 in any case."""
    used = 0
    for f in sorted(os.listdir(ROOT)):
        path = os.path.join(ROOT, f)
        if used >= budget or not f.endswith(".mp4") or ".part" in f or ".4k" in f:
            continue
        codec, height = video_info(path, ffmpeg)
        if codec == "av1":
            checked.discard(path)  # must be replaced, also when it was checked before
        elif path in checked:
            continue
        checked.add(path)
        if height >= 2000 and codec != "av1":
            save(sorted(checked))
            continue
        artist, title = split_name(f)
        info = songs_by_key.get(norm(artist) + "|" + norm(title))
        used += 1
        hit = pick(search(artist, title), artist, title, info[2]) if info else None
        if hit:
            try:
                try:
                    download(hit["id"], path + ".4k.mp4", ffmpeg, min_height=2000)
                except Exception:
                    if codec != "av1":
                        raise
                    download(hit["id"], path + ".4k.mp4", ffmpeg, min_height=1080)  # AV1 must go even without 4K
                os.replace(path + ".4k.mp4", path)
                clean_tags(path, ffmpeg)
                try:
                    os.chown(path, *owner)
                except OSError:
                    pass
                log(f"mv   {'replaced AV1' if codec == 'av1' else '4K'} {artist} - {title}")
            except Exception:
                pass  # no 4K upload: the 1080p video stays
        save(sorted(checked))
        time.sleep(3)
    return used


def backfill(by_key, albums, api_bytes, ffmpeg, owner, done, save):
    """Videos saved before covers/backdrops/full nfo existed get them once (keyed by file, so it never repeats)."""
    n = 0
    for d, _, files in os.walk(ROOT):
        for f in files:
            path = os.path.join(d, f)
            if not f.endswith(".mp4") or ".part" in f or ".tags" in f or ".4k" in f or path in done:
                continue
            artist, title = split_name(f)
            song = by_key.get(norm(artist) + "|" + norm(title)) or {}
            finish(path, artist, title, song, albums.get(song.get("AlbumId")), None, api_bytes, ffmpeg, owner)
            done.add(path)
            save(sorted(done))
            n += 1
    return n


def run(api, log, state_path, load_json, save_json, ffmpeg, owner, api_bytes=None, meta_path=None):
    """One daily portion. Returns the number of videos saved."""
    library = ensure_library(api, log)
    items = api("/Items?Recursive=true&IncludeItemTypes=Audio&Fields=Path,Genres,ProductionYear&EnableImages=true")["Items"]
    albums = {a["Id"]: a for a in api("/Items?Recursive=true&IncludeItemTypes=MusicAlbum&Fields=Genres,ProductionYear&EnableImages=false")["Items"]}
    state = load_json(state_path, {})  # song key -> time it was looked up without a match
    by_key = {norm(i.get("AlbumArtist") or "") + "|" + norm(clean_title(i.get("Name") or "")): i for i in items}
    all_songs = songs(items)
    searched = 0
    if api_bytes and meta_path:
        done = set(load_json(meta_path, []))
        if flatten(done, lambda d: save_json(meta_path, d), log) and library:  # Jellyfin forgets the old folders
            api(f"/Items/{library}/Refresh?Recursive=true&MetadataRefreshMode=Default&ImageRefreshMode=Default", "POST")
        k4 = meta_path.replace(".json", "-4k.json")
        checked = set(load_json(k4, []))
        searched += upgrade_4k({norm(a) + "|" + norm(t): (a, t, s) for a, t, s in all_songs}, ffmpeg, owner, checked,
                               lambda d: save_json(k4, d), SEARCHES // 5, log)
        fixed = backfill(by_key, albums, api_bytes, ffmpeg, owner, done, lambda d: save_json(meta_path, d))
        if fixed and library:  # new covers and metadata replace what Jellyfin had read before
            # read the new .nfo and pictures; ReplaceAllMetadata would make Jellyfin ignore our .nfo
            api(f"/Items/{library}/Refresh?Recursive=true&MetadataRefreshMode=FullRefresh&ImageRefreshMode=FullRefresh"
                "&ReplaceAllMetadata=false&ReplaceAllImages=false", "POST")  # ReplaceAllImages deleted our -poster.jpg files
            log(f"music videos: {fixed} got original album covers, backdrops and full metadata; Jellyfin refresh started")
    saved = empty = started = 0
    lock = threading.Lock()  # guards state + its file, the meta_path list and the saved counter (shared by the workers)

    def work(key, artist, title, target, hit, song, album):
        """Download + finish one picked hit in a worker thread; a failure is recorded as a miss, never raised."""
        nonlocal saved
        try:
            download(hit["id"], target, ffmpeg)
            finish(target, artist, title, song, album, hit["id"], api_bytes or (lambda p: b""), ffmpeg, owner)
            with lock:
                if meta_path:
                    save_json(meta_path, sorted(set(load_json(meta_path, [])) | {target}))
                saved += 1
                log(f"mv   {artist} - {title} <- {hit.get('channel') or hit.get('uploader')} | {hit.get('title')}")
        except Exception:
            with lock:
                state[key] = time.time()
                save_json(state_path, state)

    # Searches stay sequential (YouTube rate-limits them); the slow download/finish part overlaps in 4 workers.
    with ThreadPoolExecutor(max_workers=4) as pool:  # leaving the block waits for all running downloads
        for artist, title, secs in all_songs:
            if searched >= SEARCHES or started >= DOWNLOADS:  # DOWNLOADS caps started downloads
                break
            key = norm(artist) + "|" + norm(title)
            target = os.path.join(ROOT, f"{safe(artist)} - {safe(title)}.mp4")  # flat: no folder per artist
            with lock:
                recent = time.time() - state.get(key, 0) < 60 * 86400
            if os.path.exists(target) or recent:
                continue
            searched += 1
            found = search(artist, title)
            empty = 0 if found else empty + 1
            if empty >= 25:  # 25 empty answers in a row: YouTube is throttling, continue tomorrow
                log("music videos: YouTube answers no more searches, pausing until the next pass")
                break
            hit = pick(found, artist, title, secs)
            if hit:
                started += 1
                song = by_key.get(key) or {}
                pool.submit(work, key, artist, title, target, hit, song, albums.get(song.get("AlbumId")))
            else:
                with lock:
                    state[key] = time.time()
                    save_json(state_path, state)
            time.sleep(3)
    return saved


def self_check():
    assert clean_title("Numb (2003 Remaster)") == "Numb" and clean_title("The Wizard - 2009 Remaster") == "The Wizard"
    assert clean_title("Song feat. Someone") == "Song"
    e = [{"title": "Linkin Park - Numb (Live)", "channel": "Linkin Park", "duration": 190, "id": "a"},
         {"title": "Linkin Park - Numb (Official Video)", "channel": "Some Fan", "duration": 187, "id": "b"},
         {"title": "Numb", "channel": "Linkin Park - Topic", "duration": 187, "id": "t"},
         {"title": "Linkin Park - Numb (Official Video) teaser", "channel": "Linkin Park", "duration": 30, "id": "d"},
         {"title": "Numb [Official Music Video] - Linkin Park", "channel": "Linkin Park", "duration": 200, "id": "c"}]
    assert pick(e, "Linkin Park", "Numb", 187)["id"] == "c"  # live, fan upload, audio-only Topic and teaser are skipped
    assert pick(e[:4], "Linkin Park", "Numb", 187) is None
    assert pick([{"title": "Numb", "channel": "Linkin Park", "duration": 187, "id": "s"}], "Linkin Park", "Numb", 187) is None  # maybe a still image
    assert pick([{"title": "Numb", "channel": "LinkinParkVEVO", "duration": 187, "id": "v"}], "Linkin Park", "Numb", 187)["id"] == "v"
    assert own_channel("LinkinParkVEVO", "Linkin Park") and not own_channel("Linkin Park Fans", "Linkin Park")
    s = songs([{"Path": "/data/Musik/a.mp3", "AlbumArtist": "A", "Name": "X (Remastered)", "RunTimeTicks": 2e9},
               {"Path": "/data/Musik/b.mp3", "AlbumArtist": "A", "Name": "X", "RunTimeTicks": 2e9},
               {"Path": "/data/Hoerspiele/c.mp3", "AlbumArtist": "B", "Name": "Y", "RunTimeTicks": 2e9}])
    assert s == [("A", "X", (200.0, 200.0))], s
    # medley title cut to its main part; versions of one song merge their lengths
    assert clean_title("Principles Of Lust: Sadeness / Find Love / Sadeness (Reprise)") == "Principles Of Lust"
    s = songs([{"Path": "/data/Musik/a.flac", "AlbumArtist": "Enigma", "Name": "Principles Of Lust (Radio Edit)", "RunTimeTicks": 2.02e9},
               {"Path": "/data/Musik/b.flac", "AlbumArtist": "Enigma", "Name": "Principles Of Lust: Sadeness / Find Love", "RunTimeTicks": 7.2e9}])
    assert s == [("Enigma", "Principles Of Lust", (202.0, 720.0))], s
    assert pick([{"title": "Enigma - Principles Of Lust (Official Video)", "channel": "Enigma", "duration": 260, "id": "e"}],
                "Enigma", "Principles Of Lust", (202.0, 720.0))["id"] == "e"
    assert split_name("Enigma - Principles Of Lust.mp4") == ("Enigma", "Principles Of Lust")
