"""
Fire Free trailer downloader for Jellyfin (no Radarr/Sonarr needed).

Asks Jellyfin for movies and series that have a YouTube trailer link (RemoteTrailers) but no
local trailer file, downloads each once with yt-dlp as MP4 next to the media, and lets Jellyfin
pick it up as a local trailer. Then sleeps and repeats once a day.

Environment:
  JELLYFIN_URL       e.g. http://jellyfin.local:8096
  JELLYFIN_API_KEY   created in Jellyfin: Dashboard -> API Keys (never logged)
  MAX_HEIGHT         default 1080
  INTERVAL_HOURS     default 24
  OWNER              uid:gid for created files, default 568:568 (TrueNAS "apps")
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

import av1fix  # next to this file
import library_tidy  # next to this file
import movie_folders  # next to this file
import musicvideos

URL = os.environ.get("JELLYFIN_URL", "").rstrip("/")
KEY = os.environ.get("JELLYFIN_API_KEY", "")
MAX_H = int(os.environ.get("MAX_HEIGHT", "1080"))
INTERVAL = float(os.environ.get("INTERVAL_HOURS", "24")) * 3600
UID, GID = (int(x) for x in os.environ.get("OWNER", "568:568").split(":"))
HOME = os.path.dirname(os.path.abspath(__file__))
FAILED = os.path.join(HOME, "failed-v3.json")  # items with no HD trailer in any source; retried after 7 days (v3: new sources, retry all)
THEMES_HQ = os.path.join(HOME, "themes-hq-v2.json")  # ids whose theme.mp3 came from the current pipeline (v2: replace all once)
RENEWED = os.path.join(HOME, "trailers-renewed-v6.json")  # ids whose trailer came from the current pipeline (replace all once)
CROPPED = os.path.join(HOME, "trailers-cropped-v2.json")  # trailer file -> mtime when it was checked for black bars
TRIMMED = os.path.join(HOME, "trailers-intro-cut.json")  # trailer file -> mtime after its channel intro was cut
MV_META = os.path.join(HOME, "musicvideos-meta-v3.json")  # music video files with original album cover, backdrop, full nfo (v2: MusicBrainz)
OUTRO = os.path.join(HOME, "trailers-outro-v1.json")  # trailer file -> mtime after its channel outro was cut
MV_STATE = os.path.join(HOME, "musicvideos-missing-v2.json")  # songs without an official 1080p video, retried after 60 days
THEMES_FAILED = os.path.join(HOME, "themes-failed.json")  # theme retries in their own file: the themes thread runs next to the trailers thread
AV1_STATE = os.path.join(HOME, "av1-checked.json")  # videos already checked for AV1 / converted to HEVC
TIDY_FLAG = os.path.join(HOME, "tidy-apply")  # exists: rename the libraries once on the next pass (library_tidy.py)
LOG = os.path.join(HOME, "trailers.log")  # readable without root (docker logs need it)
MIN_HEIGHT = 700  # below 720p a trailer looks worse than no trailer at all (enforced by the download format)
SOURCE_MAX = 1440  # download up to 1440p (YouTube then serves VP9/AV1, far more detail) and scale to MAX_H
MOVIES = "/data/Filme"  # loose movies here get their own folder first (Jellyfin ignores trailers in a shared folder)


def load_json(path, default):
    """State file, or `default` if missing or half-written (e.g. NAS restarted mid-write)."""
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    """Write to a temp file, then rename: a crash leaves either the old or the new file, never a broken one."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def search_query(item, extra=""):
    return f"ytsearch5:{item['Name']} {item.get('ProductionYear') or ''} official trailer{extra}"


LOG_LOCK = threading.Lock()  # stages run in parallel threads: one whole line per write, no interleaving


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    with LOG_LOCK:
        print(line, flush=True)
        try:
            if os.path.exists(LOG) and os.path.getsize(LOG) > 2 << 20:  # keep it small: one old copy
                os.replace(LOG, LOG + ".1")
            with open(LOG, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass


def api(path, method="GET", body=None):
    # Jellyfin 10.11+/12 dropped the legacy X-Emby-Token header; this is the current scheme.
    auth = f'MediaBrowser Client="Fire Free Trailers", Device="TrueNAS", DeviceId="fire-free-trailers", Version="1.0", Token="{KEY.strip()}"'
    headers = {"Authorization": auth, "Accept": "application/json"}
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(URL + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
    return json.loads(body) if body else None


def api_bytes(path):
    """Raw bytes from Jellyfin (images), with the same authorization as api()."""
    auth = f'MediaBrowser Client="Fire Free Trailers", Device="TrueNAS", DeviceId="fire-free-trailers", Version="1.0", Token="{KEY.strip()}"'
    with urllib.request.urlopen(urllib.request.Request(URL + path, headers={"Authorization": auth}), timeout=60) as r:
        return r.read()


def target_for(item):
    """Where Jellyfin looks for a local trailer of this item, or None if the path is unusable."""
    path = item.get("Path") or ""
    if not path.startswith("/data/"):
        return None
    if item["Type"] == "Series":
        # series: a "trailers" subfolder inside the series folder
        return os.path.join(path, "trailers", "trailer.mp4") if os.path.isdir(path) else None
    if not os.path.isfile(path):
        return None
    # movie: "<moviefile>-trailer.mp4" next to the file (Jellyfin links it only when the movie has its own folder)
    return os.path.splitext(path)[0] + "-trailer.mp4"


def kinocheck(item):
    """Official trailers from KinoCheck (free, no key; German first, then English) as YouTube links."""
    tmdb = (item.get("ProviderIds") or {}).get("Tmdb")
    if not tmdb:
        return []
    kind = "shows" if item["Type"] == "Series" else "movies"
    out = []
    for lang in ("de", "en"):
        try:
            req = urllib.request.Request(f"https://api.kinocheck.com/{kind}?tmdb_id={tmdb}&language={lang}",
                                         headers={"User-Agent": "fire-free-trailers/1.0"})  # default Python agent gets refused
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read() or b"null") or {}
        except Exception:
            continue
        vids = [d.get("trailer")] + [v for v in d.get("videos") or [] if "trailer" in (v.get("title") or "").lower()]
        out += [f"https://www.youtube.com/watch?v={v['youtube_video_id']}" for v in vids if v and v.get("youtube_video_id")]
    return out


def sources_for(item):
    """Every candidate in order of trust: all Jellyfin links, KinoCheck, then YouTube searches (flag = is a search)."""
    links = [t["Url"] for t in item.get("RemoteTrailers") or [] if t.get("Url")]
    seen, out = set(), []
    for u in links + kinocheck(item):
        if u not in seen:
            seen.add(u)
            out.append((u, False))
    out += [(search_query(item), True), (search_query(item, " trailer deutsch"), True), (search_query(item, " 4k"), True)]
    return out


def ffmpeg_args():
    """ffmpeg from the persistent venv (imageio-ffmpeg), else whatever is on PATH."""
    try:
        import imageio_ffmpeg
        return ["--ffmpeg-location", imageio_ffmpeg.get_ffmpeg_exe()]
    except Exception:
        return []


def update_ytdlp():
    # YouTube changes often; a stale yt-dlp is the usual reason downloads start failing
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "yt-dlp[default]"], capture_output=True, timeout=600)


def download(url, target, searched=False):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".part.mp4"
    # a search hit must look like a trailer: short and not a live stream
    # search: skip hits that are too long, live, or not HD (-i), keep the first good one
    cmd = [
        sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--no-playlist", *ffmpeg_args(),
        # Highest resolution up to SOURCE_MAX, then YouTube's best codec (AV1/VP9 carry much more detail than its
        # low-bitrate H.264); finalize() turns it into one clean H.264 file for the TV.
        *(["-i", "--match-filter", "duration < 360 & !is_live" + (f" & {searched}" if isinstance(searched, str) else ""),
           "--max-downloads", "1"] if searched else []),
        # HD only: a source without a 720p+ stream fails here and the next source is tried
        "-f", f"bv*[height>={MIN_HEIGHT}][height<={SOURCE_MAX}]+ba/b[height>={MIN_HEIGHT}][height<={SOURCE_MAX}]",
        "-S", "res,vcodec,acodec:m4a",
        "--merge-output-format", "mp4", "--max-filesize", "400M", "--print", "after_move:%(channel)s | %(title)s | %(height)sp",
        "-o", tmp, url,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if r.returncode not in (0, 101) or not os.path.isfile(tmp):  # 101 = stopped after --max-downloads, that is success
        for f in (tmp,):
            if os.path.exists(f):
                os.remove(f)
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1:] or "yt-dlp failed")
    os.replace(tmp, target)  # replaces an old trailer only now, after the new one is complete
    for p in (target, os.path.dirname(target)):
        try:
            os.chown(p, UID, GID)
        except OSError:
            pass
    return (r.stdout.strip().splitlines() or [url])[-1]


def black_bars(path):
    """(w, h, x, y) of the picture inside baked-in black bars, or None if there are none worth cutting.
    cropdetect without reset keeps the union of every non-black area it saw, so a dark scene is never cut away;
    only keyframes are decoded, which keeps this fast on the NAS."""
    exe = (ffmpeg_args()[1:] or ["ffmpeg"])[0]
    r = subprocess.run([exe, "-hide_banner", "-skip_frame", "nokey", "-i", path, "-vf", "cropdetect=limit=24:round=2:reset=0",
                        "-an", "-f", "null", "-"], capture_output=True, text=True, timeout=900)
    size = re.search(r"Video: .*?(\d{3,5})x(\d{3,5})", r.stderr)
    crops = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r.stderr)
    if not size or not crops:
        return None
    W, H = int(size.group(1)), int(size.group(2))
    w, h, x, y = (int(v) for v in crops[-1])
    return (w, h, x, y) if (w < W * .96 or h < H * .96) and w > W * .4 and h > H * .4 else None


def crop_bars(path):
    """Cut baked-in black bars once (re-encode at high quality). Returns the crop that was applied, or None."""
    crop = black_bars(path)
    if not crop:
        return None
    exe = (ffmpeg_args()[1:] or ["ffmpeg"])[0]
    tmp = path + ".crop.mp4"
    r = subprocess.run([exe, "-hide_banner", "-y", "-i", path, "-vf", "crop=%d:%d:%d:%d" % crop, "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", "18", "-c:a", "copy", "-movflags", "+faststart", tmp],
                       capture_output=True, text=True, timeout=3600)
    if r.returncode != 0 or not os.path.isfile(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError((r.stderr or "").strip().splitlines()[-1:] or "ffmpeg crop failed")
    os.replace(tmp, path)
    try:
        os.chown(path, UID, GID)
    except OSError:
        pass
    return crop


def intro_end(path):
    """Second where a channel intro ends: the first hard cut between 1.5 s and 7 s, or None."""
    exe = (ffmpeg_args()[1:] or ["ffmpeg"])[0]
    r = subprocess.run([exe, "-hide_banner", "-t", "8", "-i", path, "-vf", r"select=gt(scene\,0.3),showinfo", "-an", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=300)
    cuts = [float(t) for t in re.findall(r"pts_time:([0-9.]+)", r.stderr)]
    return next((t for t in cuts if 1.5 <= t <= 7), None)


def cut_intro(path):
    """Remove a channel intro (KinoCheck: 3 s logo) frame-exactly. Returns the seconds cut, or None."""
    t = intro_end(path)
    if not t:
        return None
    exe = (ffmpeg_args()[1:] or ["ffmpeg"])[0]
    tmp = path + ".cut.mp4"
    r = subprocess.run([exe, "-hide_banner", "-y", "-ss", f"{t:.3f}", "-i", path, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", tmp], capture_output=True, text=True, timeout=3600)
    if r.returncode != 0 or not os.path.isfile(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError((r.stderr or "").strip().splitlines()[-1:] or "ffmpeg cut failed")
    os.replace(tmp, path)
    try:
        os.chown(path, UID, GID)
    except OSError:
        pass
    return t


def pick_outro(cuts, dur):
    """Start of a channel outro from scene cuts [(second, score)] and the file length, or None.
    Only the LAST strong cut counts and must leave 8-25 s: an earlier one would cut real trailer content."""
    strong = [t for t, score in cuts if score > 0.3]
    return strong[-1] if strong and 8 <= dur - strong[-1] <= 25 else None


def outro_start(path):
    """Second where the channel outro (KinoCheck: red end card, ~15.7 s) starts, or None."""
    exe = (ffmpeg_args()[1:] or ["ffmpeg"])[0]
    probe = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True, text=True, timeout=120).stderr
    m = re.search(r"Duration: (\d+):(\d+):([0-9.]+)", probe)
    if not m:
        return None
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    start = max(0.0, dur - 30)
    r = subprocess.run([exe, "-hide_banner", "-ss", f"{start:.3f}", "-i", path, "-vf", r"select=gt(scene\,0.1),metadata=print", "-an", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=300)
    cuts = [(start + float(t), float(sc)) for t, sc in re.findall(r"pts_time:([0-9.]+)\s*\n[^\n]*lavfi\.scene_score=([0-9.]+)", r.stderr)]
    return pick_outro(cuts, dur)


def cut_outro(path):
    """Remove a channel outro frame-exactly (video re-encoded, sound copied). Returns the seconds cut, or None."""
    t = outro_start(path)
    if not t:
        return None
    exe = (ffmpeg_args()[1:] or ["ffmpeg"])[0]
    probe = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True, text=True, timeout=120).stderr
    m = re.search(r"Duration: (\d+):(\d+):([0-9.]+)", probe)
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    tmp = path + ".cut.mp4"
    r = subprocess.run([exe, "-hide_banner", "-y", "-i", path, "-t", f"{t:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                        "-c:a", "copy", "-movflags", "+faststart", tmp], capture_output=True, text=True, timeout=3600)
    if r.returncode != 0 or not os.path.isfile(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError((r.stderr or "").strip().splitlines()[-1:] or "ffmpeg cut failed")
    os.replace(tmp, path)
    try:
        os.chown(path, UID, GID)
    except OSError:
        pass
    return dur - t


def kinocheck_names():
    """Titles whose trailer came from a KinoCheck channel, from the log."""
    names = set()
    for p in (LOG + ".1", LOG):
        try:
            with open(p) as f:
                names.update(m.group(1) for m in re.finditer(r" ok   (.+?) <- (KinoCheck[^|]*)\|", f.read()))
        except OSError:
            pass
    return names


def intros_once(items):
    """Trailers that came from a KinoCheck channel (known from the log) lose their 3 s intro, once per file."""
    names = kinocheck_names()
    done = load_json(TRIMMED, {})
    for i in items:
        path = target_for(i)
        if i["Name"] not in names or not path or not os.path.exists(path) or done.get(path) == os.path.getmtime(path):
            continue
        try:
            t = cut_intro(path)
            log(f"intro {i['Name']}: " + (f"first {t:.1f} s cut" if t else "no intro found"))
        except Exception as e:
            log(f"fail intro {i['Name']}: {e}")
        done[path] = os.path.getmtime(path)
        save_json(TRIMMED, done)


def outros_once(items):
    """Same for the red KinoCheck end card (~16 s), once per file."""
    names = kinocheck_names()
    done = load_json(OUTRO, {})
    for i in items:
        path = target_for(i)
        if i["Name"] not in names or not path or not os.path.exists(path) or done.get(path) == os.path.getmtime(path):
            continue
        try:
            t = cut_outro(path)
            log(f"outro {i['Name']}: " + (f"last {t:.1f} s cut" if t else "no outro found"))
        except Exception as e:
            log(f"fail outro {i['Name']}: {e}")
        done[path] = os.path.getmtime(path)
        save_json(OUTRO, done)


def finalize(path, intro=False):
    """One clean encode for the TV, in a single pass: cut a channel intro and outro, cut black bars, scale to MAX_H,
    25 fps (PAL uploads) back to film speed 23.976 (judders on a 60 Hz TV otherwise), H.264 CRF 17.
    Returns a short note of what was done."""
    exe = (ffmpeg_args()[1:] or ["ffmpeg"])[0]
    probe = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True, text=True, timeout=120).stderr
    fps = float((re.search(r"(\d+(?:\.\d+)?) fps", probe) or [0, "0"])[1])
    start = intro_end(path) if intro else None
    end = outro_start(path) if intro else None  # absolute in the source; -t before -i counts source seconds from the seek point
    if end and end - (start or 0) < 10:
        end = None
    crop = black_bars(path)
    vf, af, done = [], [], []
    if crop:
        vf.append("crop=%d:%d:%d:%d" % crop)
        done.append("bars")
    vf.append(f"scale=-2:'min(ih,{MAX_H})':flags=lanczos")
    pal = 24.5 < fps < 25.5
    if pal:
        vf.append("setpts=PTS*25*1001/24000")
        # slow the sound by resampling like a PAL->film conversion: pitch drops ~4 %, but no hollow time-stretch artefacts (atempo)
        hz = int((re.search(r"(\d+) Hz", probe) or [0, "48000"])[1])
        af.append(f"asetrate={round(hz * 24000 / (1001 * 25))},aresample={hz}")  # asetrate takes a number, not a formula
        done.append("25->23.976 fps")
    if start:
        done.append(f"intro {start:.1f}s")
    if end:
        done.append(f"outro {end:.1f}s")
    tmp = path + ".final.mp4"
    cmd = [exe, "-hide_banner", "-y", *(["-ss", f"{start:.3f}"] if start else []),
           *(["-t", f"{end - (start or 0):.3f}"] if end else []), "-i", path, "-vf", ",".join(vf),
           *(["-af", ",".join(af)] if af else []), *(["-r", "24000/1001"] if pal else []),
           "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-profile:v", "high", "-pix_fmt", "yuv420p",
           *(["-c:a", "aac", "-b:a", "256k"] if af else ["-c:a", "copy"]),  # untouched sound is not re-encoded
           "-movflags", "+faststart", tmp]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=7200)
    if r.returncode != 0 or not os.path.isfile(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError((r.stderr or "").strip().splitlines()[-1:] or "ffmpeg finalize failed")
    os.replace(tmp, path)
    try:
        os.chown(path, UID, GID)
    except OSError:
        pass
    m = os.path.getmtime(path)  # the separate bar/intro passes must not touch this file again
    for state in (CROPPED, TRIMMED, OUTRO):
        s = load_json(state, {})
        s[path] = m
        save_json(state, s)
    return ", ".join(done) or "clean"


def trailer_files():
    """Every trailer file on disk (found by name, not through Jellyfin, whose paths can lag behind a move)."""
    for root in ("/data/Filme", "/data/Serien"):
        for d, _, files in os.walk(root):
            for n in files:
                if n.endswith("-trailer.mp4") or (n == "trailer.mp4" and os.path.basename(d) == "trailers"):
                    yield os.path.join(d, n)


def bars_once():
    """Each trailer file is checked once for black bars; a replaced file (new mtime) is checked again."""
    done = load_json(CROPPED, {})
    cut = 0
    for path in trailer_files():
        mtime = os.path.getmtime(path)
        if done.get(path) == mtime:
            continue
        name = os.path.basename(os.path.dirname(path) if path.endswith("/trailer.mp4") else path)
        try:
            crop = crop_bars(path)
            if crop:
                cut += 1
                log(f"crop {name}: black bars removed -> {crop[0]}x{crop[1]}")
        except Exception as e:
            log(f"fail crop {name}: {e}")
        done[path] = os.path.getmtime(path) if os.path.exists(path) else mtime
        save_json(CROPPED, done)
    return cut


def theme_target(item):
    """theme.mp3 in the title's own folder; None for a movie that still lies loose in a shared folder."""
    path = item.get("Path") or ""
    if not path.startswith("/data/"):
        return None
    folder = path if item["Type"] == "Series" else os.path.dirname(path)
    if not os.path.isdir(folder) or os.path.normpath(folder) in ("/data/Filme", "/data/Serien"):
        return None
    return os.path.join(folder, "theme.mp3")


# official label audio on YouTube ("Artist - Topic" channels): the real recording at full quality
TOPIC = "channel~='(?i) - Topic$'"
# a fan upload must at least say what it is, and must not be a cover, remix or reaction
NOT_COVER = "title!~='(?i)(cover|piano|remix|8.?bit|reaction|lyrics|slowed|nightcore|karaoke|guitar|violin|tutorial|ringtone)'"


def title_rx(item):
    """Regex for 'the video title names this film/series': its German or original title, punctuation-tolerant."""
    out = []
    for n in {item.get("Name") or "", item.get("OriginalTitle") or ""}:
        words = re.findall(r"[0-9A-Za-zÄÖÜäöüß]+", re.split(r"\s[-–:]\s|:\s", n)[0])  # main title, before a subtitle
        if words:
            out.append(".{0,3}".join(words))
    return "|".join(out) or "."


def other_year(item):
    """Filter: no year in the video title other than the title's own (+-1), e.g. 'Total Recall 2070' for Total Recall (2012)."""
    y = item.get("ProductionYear")
    keep = "|".join(str(y + d) for d in (-1, 0, 1)) if y else "0000"
    return f"title!~='(?<![0-9])(?!({keep})(?![0-9]))(19|20)[0-9][0-9](?![0-9])'"


def named(item):
    """Match filter for an upload that is not official label audio: it names the title and says what it is."""
    kinds = "theme|soundtrack|score|OST|main title" + ("|opening" if item["Type"] == "Series" else "")  # "intro" let sports intros in
    return f"title~='(?i)({title_rx(item)})' & title~='(?i)({kinds})' & {other_year(item)} & {NOT_COVER}"


# search hits that are no trailer for the title itself: box-set/Blu-ray ads, fan cuts, remasters, promos, game reveals
NOT_TRAILER = ("complete|box.?set|blu.?ray|dvd|remaster|fan.?(made|trailer)|fantrailer|promo|reveal|comeback|watch |"
               "storytime|review|reaction|recap|explained|featurette|behind.the|making.of|gameplay|amv")


def trailer_filter(item):
    """Match filter for a searched trailer: names the title, says trailer/teaser, is no ad or fan cut; films: no other year."""
    f = f"title~='(?i)({title_rx(item)})' & title~='(?i)(trailer|teaser)' & title!~='(?i)({NOT_TRAILER})'"
    return f + (f" & {other_year(item)}" if item.get("Type") == "Movie" else "")


def theme_sources(item):
    """(source, extra yt-dlp match filter): Plex's TV theme archive for series, official label audio, then named uploads."""
    out = []
    tvdb = (item.get("ProviderIds") or {}).get("Tvdb")
    if item["Type"] == "Series" and tvdb:
        out.append((f"https://tvthemes.plexapp.com/{tvdb}.mp3", None))
    name, year = item["Name"], item.get("ProductionYear") or ""
    kind = "opening theme" if item["Type"] == "Series" else "soundtrack main theme"
    out += [(f"ytsearch10:{name} {year} {kind}", TOPIC + f" & title~='(?i)({title_rx(item)})'"),
            (f"ytsearch10:{name} {year} {kind}", named(item))]
    return out


MIN_KBPS = 128  # theme music below this sounds dull on a TV sound system


def audio_kbps(path):
    """Bit rate of an audio file in kb/s from ffmpeg's probe line; 0 if unknown."""
    exe = ffmpeg_args()[1:] or ["ffmpeg"]
    try:
        r = subprocess.run([exe[0], "-hide_banner", "-i", path], capture_output=True, text=True, timeout=60)
    except Exception:
        return 0
    m = re.search(r"bitrate: (\d+) kb/s", r.stderr)
    return int(m.group(1)) if m else 0


def download_theme(url, target, only=None):
    """One audio track as MP3; searches keep only song-length hits (40 s to 7 min)."""
    tmp = target + ".part"
    if url.startswith("https://tvthemes.plexapp.com/"):
        req = urllib.request.Request(url, headers={"User-Agent": "fire-free-trailers/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
            f.write(r.read())
        if os.path.getsize(tmp) < 50_000 or audio_kbps(tmp) < MIN_KBPS:  # error page, or a low bit rate rip
            os.remove(tmp)
            raise RuntimeError("no HQ Plex theme")
    else:
        r = subprocess.run([sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--no-playlist", *ffmpeg_args(),
                            "-i", "--match-filter", "duration > 40 & duration < 420 & !is_live" + (f" & {only}" if only else ""), "--max-downloads", "1",
                            "-f", f"ba[abr>={MIN_KBPS - 8}]", "-x", "--audio-format", "mp3", "--audio-quality", "0",
                            "--print", "after_move:%(channel)s | %(title)s | %(abr)s kb/s",
                            "-o", tmp + ".%(ext)s", url], capture_output=True, text=True, timeout=900)
        if not os.path.isfile(tmp + ".mp3"):
            raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1:] or "no theme found")
        os.replace(tmp + ".mp3", tmp)
        url = (r.stdout.strip().splitlines() or [url])[-1]
    os.replace(tmp, target)
    try:
        os.chown(target, UID, GID)
    except OSError:
        pass
    return url


def themes_once(items, failed, failed_path):
    """Theme music for every movie and series in its own folder that has none yet. Returns how many were added."""
    added = 0
    hq = set(load_json(THEMES_HQ, []))  # checked HQ once: no ffmpeg probe on every run
    for i in items:
        target = theme_target(i)
        if not target or time.time() - failed.get("theme:" + i["Id"], 0) < 7 * 86400:
            continue
        if i["Id"] in hq and os.path.exists(target):
            continue
        err, got = None, None
        for url, only in theme_sources(i):  # an existing theme is replaced only by a successful new download
            try:
                got = download_theme(url, target, only)
                err = None
                break
            except Exception as e:
                err = e
        if err:
            failed["theme:" + i["Id"]] = time.time()
            save_json(failed_path, failed)
            if os.path.exists(target) and audio_kbps(target) < MIN_KBPS:
                os.remove(target)  # nothing better found and the old one is low quality: rather no theme
                log(f"removed theme {i['Name']}: low quality, no HQ source")
            else:
                log(f"fail theme {i['Name']}: {err}")
        else:
            added += 1
            hq.add(i["Id"])
            save_json(THEMES_HQ, sorted(hq))
            log(f"ok   theme {i['Name']} <- {got}")
        time.sleep(3)
    save_json(THEMES_HQ, sorted(hq))
    return added


def trailers_once(items):
    """Download/renew trailers, then cut channel intros and black bars (same thread: they touch the same files).
    Returns (trailers done, files fixed, True if files exist that Jellyfin has not linked yet)."""
    failed = load_json(FAILED, {})
    renewed = set(load_json(RENEWED, []))
    todo = [i for i in items if not i.get("LocalTrailerCount") or i["Id"] not in renewed]
    todo.sort(key=lambda i: not i.get("RemoteTrailers"))  # linked trailers first, searches after
    log(f"{len(items)} titles, {len(todo)} without trailer or still to renew")
    done = 0
    skipped = {"no path": [], "file exists, Jellyfin ignores it": []}
    for i in todo:
        target = target_for(i)
        renew = bool(i.get("LocalTrailerCount"))  # has a trailer: replace it once with the current pipeline
        if renew and target and not os.path.exists(target):  # its trailer has another name: leave it, no second one
            renewed.add(i["Id"])
            continue
        if not target or (os.path.exists(target) and not renew):
            skipped["no path" if not target else "file exists, Jellyfin ignores it"].append(f"{i['Name']} [{i.get('Path')}]")
            continue
        if time.time() - failed.get(i["Id"], 0) < 7 * 86400:
            continue

        try:
            err, searched = None, False
            got = None
            for url, searched in sources_for(i):  # first source with an HD trailer wins
                try:
                    got = download(url, target, searched and trailer_filter(i))
                    err = None
                    break
                except Exception as e:  # blocked, removed, or no 720p+ stream: next source
                    err = e
            if err:
                raise err
            note = finalize(target, got.lower().startswith("kinocheck"))
            renewed.add(i["Id"])
            save_json(RENEWED, sorted(renewed))
            done += 1
            try:  # tell Jellyfin right away (cheap per-item refresh), so the trailer shows up without a full scan
                api(f"/Items/{i['Id']}/Refresh?MetadataRefreshMode=Default&ImageRefreshMode=None&ReplaceAllMetadata=false", "POST")
            except Exception:
                pass
            log(f"ok   {i['Name']} <- {got} | {note}")
        except Exception as e:  # one bad trailer must not stop the rest; an old trailer stays
            failed[i["Id"]] = time.time()
            save_json(FAILED, failed)
            log(f"fail {i['Name']}: {e}" + (" (old trailer kept)" if renew else ""))
        time.sleep(5)  # be gentle with YouTube
    for why, names in skipped.items():
        if names:
            log(f"skipped ({why}): {len(names)}: " + "; ".join(names[:15]))
    save_json(FAILED, failed)
    intros_once(items)
    outros_once(items)  # before the bar check: the cut file gets a new mtime and is checked for bars again
    cropped = bars_once()
    return done, cropped, bool(skipped["file exists, Jellyfin ignores it"])


def themes_thread(items):
    """themes_once with its own failed-state file, so it never writes the dict the trailers thread uses."""
    failed = load_json(THEMES_FAILED, None)
    if failed is None:  # first run: take over the theme entries from the shared file
        failed = {k: v for k, v in load_json(FAILED, {}).items() if k.startswith("theme:")}
    themes = themes_once(items, failed, THEMES_FAILED)
    save_json(THEMES_FAILED, failed)
    return themes


def musicvideos_thread():
    videos = musicvideos.run(api, log, MV_STATE, load_json, save_json, ffmpeg_args(), (UID, GID), api_bytes, MV_META)
    if videos:
        log(f"{videos} music videos saved")
    return videos


def tidy_once():
    """One library rename (library_tidy.py), started by the flag file TIDY_FLAG. Runs here, as the app's user, so new
    folders belong to Jellyfin's group; the path-keyed state files follow the moves so nothing is redone."""
    if not os.path.exists(TIDY_FLAG):
        return
    os.remove(TIDY_FLAG)  # one try only, also when it fails
    root = os.path.dirname(MOVIES)
    p = library_tidy.plan(root, library_tidy.fetch_items())
    library_tidy.write_plan(p, os.path.join(HOME, "tidy-applied.txt"))
    moves = [(s, shown) for k, s, d, shown in p.ops if k == "mv"]
    try:
        library_tidy.apply(root, p.ops, os.path.join(root, "configstorage", "data", "collections"))
    finally:  # also after a partial run: keys of the files moved so far must follow (unmoved paths stay as they are)
        for state in (CROPPED, TRIMMED, OUTRO, AV1_STATE):
            old = load_json(state, {})
            save_json(state, {moved(k, moves) if not os.path.exists(k) else k: v for k, v in old.items()})
    log(f"tidy: {len(moves)} renames/moves applied (undo: {root}/undo-library-tidy.sh)")
    api("/Library/Refresh", "POST")


def moved(path, moves):
    """Where `path` lies after the moves (each move renames a file or a whole folder)."""
    for src, dst in moves:
        if path == src or path.startswith(src + "/"):
            path = dst + path[len(src):]
    return path


def run_once():
    try:
        tidy_once()
    except Exception as e:
        log(f"fail tidy: {e}")
    if os.path.isdir(MOVIES):
        moves, _ = movie_folders.plan(MOVIES)
        if moves:
            movie_folders.apply(MOVIES, moves)
            log(f"{len(moves)} loose movies moved into their own folder: " + "; ".join(b for b, _ in moves[:10]))
            api("/Library/Refresh", "POST")  # Jellyfin sees the new paths; their trailers follow on the next pass
    items = api("/Items?Recursive=true&IncludeItemTypes=Movie,Series&Fields=Path,RemoteTrailers,LocalTrailerCount,ProductionYear,ProviderIds,OriginalTitle&EnableImages=false")["Items"]
    # Independent stages run side by side; each catches its own errors so one failing stage never kills the others.
    res = {"trailers": (0, 0, False), "themes": 0, "videos": 0}

    def stage(name, fn, default):
        try:
            res[name] = fn()
        except Exception as e:
            log(f"{name} failed: {e}")
            res[name] = default

    jobs = [
        ("trailers", lambda: trailers_once(items), (0, 0, False)),
        ("themes", lambda: themes_thread(items), 0),
        ("videos", musicvideos_thread, 0),  # music videos must never stop trailers and themes
        ("av1", lambda: av1fix.run(log, AV1_STATE, load_json, save_json, ffmpeg_args(), (UID, GID), api), 0),
    ]
    threads = [threading.Thread(target=stage, args=job, name=job[0]) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    done, cropped, unlinked = res["trailers"]
    themes, videos = res["themes"], res["videos"]
    if done or themes or cropped or videos or unlinked:  # also when files are on disk Jellyfin has not linked yet
        api("/Library/Refresh", "POST")
        log(f"{done} trailers, {themes} theme songs downloaded, library scan started")


def self_check():
    # target_for: movie file -> sibling "-trailer.mp4"; paths outside /data are refused
    assert target_for({"Type": "Movie", "Path": "/elsewhere/x.mkv"}) is None
    real, os.path.isfile = os.path.isfile, lambda p: True  # pretend the movie file exists
    try:
        assert target_for({"Type": "Movie", "Path": "/data/Filme/A (2000)/A (2000).mkv"}) == "/data/Filme/A (2000)/A (2000)-trailer.mp4"
    finally:
        os.path.isfile = real
    # outro: the LAST strong cut, only if 8-25 s remain; a late strong cut (<8 s left) vetoes an earlier one
    assert pick_outro([(104.3, 0.33), (113.4, 0.39)], 129.0) == 113.4
    assert pick_outro([(113.4, 0.39), (125.0, 0.5)], 129.0) is None
    assert pick_outro([(50.0, 0.9)], 129.0) is None and pick_outro([(100.0, 0.29)], 129.0) is None and pick_outro([], 129.0) is None
    assert pick_outro([(100.0, 0.5)], 125.0) == 100.0 and pick_outro([(100.0, 0.5)], 107.0) is None
    movie_folders.self_check()
    ms = [("/d/F/a/a.mp4", "/d/F/a/A (1).mp4"), ("/d/F/a/a-trailer.mp4", "/d/F/a/A (1)-trailer.mp4"), ("/d/F/a", "/d/F/A (1)")]
    assert moved("/d/F/a/a-trailer.mp4", ms) == "/d/F/A (1)/A (1)-trailer.mp4" and moved("/d/F/ab/x", ms) == "/d/F/ab/x"
    musicvideos.self_check()
    av1fix.self_check()
    # sources_for: every Jellyfin link first (deduplicated), searches last; no TMDB id -> no KinoCheck call
    s = sources_for({"Name": "Airwolf", "Type": "Movie", "ProductionYear": 1984, "RemoteTrailers": [{"Url": "u"}, {"Url": "v"}, {"Url": "u"}]})
    assert s[:3] == [("u", False), ("v", False), ("ytsearch5:Airwolf 1984 official trailer", True)], s
    assert all(flag for _, flag in s[2:])
    # theme music: own folder only (a loose movie would put its theme on every movie of the shared folder)
    assert theme_target({"Type": "Movie", "Path": "/elsewhere/a.mkv"}) is None
    assert theme_sources({"Name": "Airwolf", "Type": "Series", "ProviderIds": {"Tvdb": "1"}})[0] == ("https://tvthemes.plexapp.com/1.mp3", None)
    assert theme_sources({"Name": "Up", "Type": "Movie", "ProductionYear": 2009})[0][0] == "ytsearch10:Up 2009 soundtrack main theme"
    # a film's theme must name the film (German or original title) and be a theme/soundtrack: no "Carrie Underwood intro"
    f = named({"Name": "Der Tag, an dem die Erde stillstand", "OriginalTitle": "The Day the Earth Stood Still", "Type": "Movie"})
    assert "The.{0,3}Day.{0,3}the.{0,3}Earth" in f and "intro" not in f, f
    yr = re.compile(r"(?<![0-9])(?!(2011|2012|2013)(?![0-9]))(19|20)[0-9][0-9](?![0-9])")
    assert yr.search("Total Recall 2070 - Main Theme") and not yr.search("Total Recall (2012) Main Theme"), "year guard"
    assert "2011|2012|2013" in other_year({"ProductionYear": 2012})
    assert title_rx({"Name": "The Core - Der innere Kern"}) == "The.{0,3}Core"
    # a half-written state file must not stop the script
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as t:
        t.write('{"broken": ')
    assert load_json(t.name, {}) == {}
    os.remove(t.name)


if __name__ == "__main__":
    self_check()
    # yt-dlp needs the JS runtime (deno, installed in the venv) for YouTube's HD formats; without it on PATH
    # YouTube only hands out low-resolution streams.
    os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")
    if not URL or not KEY:
        sys.exit("JELLYFIN_URL and JELLYFIN_API_KEY must be set")
    try:
        update_ytdlp()
        run_once()
        wait = INTERVAL
    except Exception as e:
        log(f"run failed: {e} (retry in 10 min)")
        wait = 600
    time.sleep(wait)
    # restart this file for the next run, so an updated script takes effect without restarting the app
    os.execv(sys.executable, [sys.executable, "-u", os.path.abspath(__file__)])
