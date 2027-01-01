"""
Makes every video in the libraries uniform and direct-playable on all clients (Fire TV 4K Max, Android, Windows, web):
  container  MKV everywhere (remux is lossless)
  video      COPY H.264 (8-bit 4:2:0) and HEVC (8/10-bit 4:2:0, HDR/DV metadata kept); everything else (MPEG-4/XviD, MPEG-2,
             VC-1, VP9, AV1, H.264 10-bit/4:2:2 ...) -> HEVC 10-bit (x265 slow, CRF 18); AV1 always (Fire TV decoder fails)
  audio      every original track is kept; when the default track's codec is not Fire-TV-safe, a compatible track (same
             language) is added in front and made default: E-AC3 640k for multichannel, AAC 256k for stereo
  subtitles  copied; mov_text -> srt; PGS/VobSub stay as they are (some clients transcode them, see report)
  chapters / attachments (ASS fonts) / metadata are copied.
The original moves to `<library>/.originale/<same path>` (hidden, with .ignore), the work file lives in `<library>/.originale/.work`
(same dataset, so the final swap is a rename). The film is never absent: the new file takes its place first (hard link
for the backup / rename), only then the original goes aside. Called by trailers.py on every pass (replaces av1fix); a file is probed
once (remembered by path + mtime). Music videos (/data/Musikvideos) belong to musicvideos.py and are never touched.
"""
import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

import ffconfig  # next to this file

DATA = "/data"
LIBRARIES = [DATA + "/Filme", DATA + "/Serien", DATA + "/GFilme", DATA + "/GSerien"]  # not Musikvideos (musicvideos.py)
BACKUP = DATA + "/Originale"
VIDEO = (".mkv", ".mp4", ".m4v", ".webm", ".avi", ".mov", ".m2ts", ".ts", ".wmv", ".mpg", ".mpeg", ".flv", ".divx")
MAX_PER_RUN = 3  # heavy jobs (re-encode / new audio track; remuxes are free) per call
MAX_HEAVY_SECONDS = 4 * 3600  # no new heavy job after this long in one call (trailers.py joins this thread)
BACKUP_REMUX_ONLY = True  # keep the original after a lossless remux too (False: delete it, saves ~the whole library size)
MIN_AGE = 3600  # seconds; younger files are probably still being downloaded / moved
CRF, PRESET = "18", "slow"
CAP_FACTOR = 1.25  # re-encoded video may use at most this x the source bitrate (stops CRF 18 inflating low-bitrate sources; None = off)

CAP_DENSE = {"hevc", "av1", "vp9"}  # already as dense as the target: at 1.25 x every busy scene loses, 4 x keeps the picture (the file may grow)

COMPAT_AUDIO = {"aac", "ac3", "eac3", "mp3", "opus", "flac", "vorbis"}  # decoded natively on Fire TV / Android / PC / web
PICTURES = {"png": ("image/png", ".png"), "mjpeg": ("image/jpeg", ".jpg")}
SUB_TO_SRT = {"mov_text", "text", "microdvd", "subviewer", "subviewer1", "sami", "realtext", "jacosub", "mpl2", "pjs", "vplayer", "stl"}
SUB_DROP = {"eia_608", "dvb_teletext", "cc_dec", "arib_caption", "bin_data"}  # MKV cannot carry these
IMAGE_SUBS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"}
SEEN_KEY = "mediafix-v1"  # av1fix's old path->mtime entries sit in the same file; they are ignored

# Night mode: re-encoding (the heavy part) only starts inside CONVERT_HOURS ("23-7", "8-17" or "immer"), local time (TZ).
# A job that is still running when the window ends is paused (SIGSTOP) and goes on when it opens again (SIGCONT).
DEFAULT_HOURS = (23, 7)
PAUSE_FILE = None  # trailers.py sets a path: the file exists = "Umwandlung pausieren" was pressed on the status page
WAKE = threading.Event()  # set by the status page / shutdown: do not wait out the 10 minutes
HOLD = threading.Event()  # set: start no further file (the service wants to restart itself)
WANT = {}  # step/restart name -> last asked (time): it waits for the running conversion, so NO new one starts meanwhile (no starving)
WANT_TTL = 48 * 3600  # an entry nobody renews any more (thread gone) stops holding after this long
BUSY = threading.Lock()  # held while one file is converted (also outside ffmpeg: probe, verify, swap); exclusive() takes it for moves
QUIT = threading.Event()  # the service is ending: the killed file did not fail, and no other one starts
READERS = set()  # processes that only read a file to its end (read_reach)
CHILDREN = set()  # running ffmpeg processes (a service shutdown kills them, also a stopped one)
QUEUE = []  # waiting files for the status page: [{"id", "name", "art"}] (no paths)
PRIORITY = []  # ids picked with "Diese Datei zuerst", in click order
KINDS = {"remux", "audio", "video"}  # what may be done (settings: umwandeln_umpacken / _ton / _video)
DRY = [None]  # Probelauf: a path = only write the plan there, change nothing
HOURS = [None]  # settings.ini umwandeln_zeit; CONVERT_HOURS (environment) wins
GPU = [False]  # re-encode on the graphics unit
SHRINK = [False]  # settings: umwandeln_kleiner. Big H.264 videos -> HEVC, uncompressed sound -> FLAC (lossless); every track stays
SHRINK_CRF, SHRINK_PRESET = "20", "medium"
SHRINK_KBPS = 3000  # H.264 pictures below this are small enough already
SHRINK_MAX = 0.75  # a result bigger than this share of the source is thrown away, the source stays
FREE = [False]  # settings: umwandeln_originale_loeschen
FREE_DAYS = 7  # an original stays this long next to its converted film
GEN = [0]  # counted up when the settings change: run() stops between two files and is called again
_LOG = [print]
_SAID = set()
_TZ = [None]

STREAM_RE = re.compile(r"^\s*Stream #\d+:(\d+)(?:\[[^\]]*\])?(?:\(([^)]*)\))?: (\w+): (\S+)(.*)$")


# ---------- probe parsing ----------

def parse_probe(text):
    """ffmpeg -i output -> {'duration': seconds|None, 'streams': [dict]}. Each stream: idx, type, codec, lang, default,
    cover (attached pic) and per type: pix_fmt/bits/w/h/hdr/interlaced (video), channels/layout (audio)."""
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)
    kb = re.search(r"Duration:.*?bitrate: (\d+) kb/s", text)
    duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    streams = []
    for line in text.splitlines():
        m = STREAM_RE.match(line)
        if not m:
            continue
        idx, lang, kind, codec, rest = int(m.group(1)), m.group(2) or "", m.group(3).lower(), m.group(4).rstrip(","), m.group(5)
        s = {"idx": idx, "type": kind, "codec": codec.lower(), "lang": lang, "default": "(default)" in rest,
             "cover": "(attached pic)" in rest, "rest": rest}
        if kind == "video":
            pf = re.search(r",\s*((?:yuvj?|gray|gbr|rgb|bgr|nv|p0)\w*)", rest)
            s["pix_fmt"] = pf.group(1) if pf else ""
            b = re.search(r"(\d+)(?:le|be)$", s["pix_fmt"])
            s["bits"] = int(b.group(1)) if b else 8
            wh = re.search(r",\s*(\d{2,5})x(\d{2,5})(?:\s|,|$)", rest)
            s["w"], s["h"] = (int(wh.group(1)), int(wh.group(2))) if wh else (0, 0)
            k = re.search(r"(\d+) kb/s", rest)
            s["kbps"] = int(k.group(1)) if k else 0
            c = re.search(r"\((?:tv|pc)[^)]*?, ([a-z0-9]+)/([a-z0-9-]+)/([a-z0-9-]+)", rest)
            s["color"] = c.groups() if c else ()  # (matrix, primaries, transfer)
            s["hdr"] = "smpte2084" in rest or "arib-std-b67" in rest
            s["interlaced"] = bool(re.search(r"(top|bottom)( coded)? first", rest))
        elif kind == "audio":
            s["channels"] = channels_of(rest)
        streams.append(s)
    if any(s["type"] == "video" and s["codec"] not in PICTURES for s in streams):
        for s in streams:  # a picture next to the film is its cover, also where an older version of this script lost the mark
            s["cover"] = s["cover"] or (s["type"] == "video" and s["codec"] in PICTURES)
    return {"duration": duration, "kbps": int(kb.group(1)) if kb else 0, "streams": streams}


def channels_of(rest):
    m = re.search(r"\d+ Hz, ([^,]+)", rest)
    layout = m.group(1).strip() if m else ""
    if layout.startswith("mono"):
        return 1
    if layout.startswith("stereo"):
        return 2
    m = re.match(r"(\d+)\.(\d+)", layout)
    if m:
        return int(m.group(1)) + int(m.group(2))
    m = re.match(r"(\d+) channels", layout)
    return int(m.group(1)) if m else 2


def video_ok(s):
    """Can the stream be copied? H.264 8-bit 4:2:0, HEVC 8/10-bit 4:2:0. Anything else is re-encoded."""
    if not s["pix_fmt"].startswith(("yuv420p", "yuvj420p")) and s["pix_fmt"] not in ("nv12", "p010le"):
        return False
    if s["codec"] == "h264":
        return s["bits"] == 8
    if s["codec"] == "hevc":
        return s["bits"] in (8, 10)
    return False


# ---------- decision: probe -> plan ----------

def decide(info, ext):
    """Plan for one file. Returns {'kind': none|remux|audio|video, 'out': [stream plans in output order], 'reasons': [...]}.
    kind: none = nothing to do; remux = container/subtitle only (lossless, fast); audio = adds a compatible audio track;
    video = at least one video stream is re-encoded. Stream plan: {'src': input idx, 'type', 'act', ...}."""
    st = info["streams"]
    reasons, vids, auds, subs, atts, shown = [], [], [], [], [], set()
    for s in st:
        if s["type"] == "subtitle" and s["default"]:
            shown.add(s["idx"])
        if s["type"] == "video":
            if s["cover"]:
                vids.append({"src": s["idx"], "type": "video", "act": "copy", "cover": True, "codec": s["codec"]})
            elif video_ok(s):
                vids.append({"src": s["idx"], "type": "video", "act": "copy", "codec": s["codec"], "hdr": s["hdr"]})
            else:
                vids.append({"src": s["idx"], "type": "video", "act": "hevc", "hdr": s["hdr"], "codec": s["codec"],
                             "w": s["w"], "h": s["h"], "interlaced": s["interlaced"],
                             "kbps": s["kbps"] or info.get("kbps", 0), "color": s["color"],
                             **({"cap": 4} if s["codec"] in CAP_DENSE else {}), **({"preset": "medium"} if s["codec"] in CAP_DENSE or s["w"] > 1920 else {})})  # measured: same picture as "slow" in half the time
                reasons.append(f"video {s['codec']} {s['pix_fmt']} -> hevc 10-bit")
        elif s["type"] == "audio":
            auds.append({"src": s["idx"], "type": "audio", "act": "copy", "codec": s["codec"], "ch": s["channels"],
                         "lang": s["lang"], "default": s["default"]})
        elif s["type"] == "subtitle":
            if s["codec"] in SUB_DROP:
                reasons.append(f"drop subtitle {s['codec']}")
            elif s["codec"] in SUB_TO_SRT:
                subs.append({"src": s["idx"], "type": "subtitle", "act": "srt", "codec": s["codec"]})
                reasons.append(f"subtitle {s['codec']} -> srt")
            elif s["codec"] == "xsub":  # DivX pictures: MKV cannot carry them, DVD pictures it can
                subs.append({"src": s["idx"], "type": "subtitle", "act": "dvdsub", "codec": s["codec"]})
                reasons.append("subtitle xsub -> dvdsub")
            else:
                subs.append({"src": s["idx"], "type": "subtitle", "act": "copy", "codec": s["codec"]})
        elif s["type"] == "attachment":
            atts.append({"src": s["idx"], "type": "attachment", "act": "copy"})
        # data streams (timecodes, bin_data) are not mapped
    if not any(not v.get("cover") for v in vids):
        return {"kind": "none", "out": [], "reasons": ["no video stream"]}
    out = list(vids)
    kind = "none"
    if auds:
        main = next((a for a in auds if a["default"]), auds[0])
        if main["codec"] not in COMPAT_AUDIO:
            ch = main["ch"]
            if ch <= 2:
                new = {"codec": "aac", "ch": max(ch, 1), "br": "256k" if ch == 2 else "128k", "title": "AAC " + ("stereo" if ch == 2 else "mono")}
            elif ch >= 6:
                new = {"codec": "eac3", "ch": 6, "br": "640k", "title": "E-AC3 5.1"}
            else:
                new = {"codec": "eac3", "ch": ch, "br": "448k", "title": f"E-AC3 {ch}ch"}
            out.append({"src": main["src"], "type": "audio", "act": "new", "lang": main["lang"], "default": True, **new})
            for a in auds:
                a["clear_default"] = True
            reasons.append(f"default audio {main['codec']} {ch}ch -> add {new['codec']} {new['br']}")
            kind = "audio"
    for s in subs:
        s["default"] = s["src"] in shown
    out += auds + subs + atts
    if any(v["act"] == "hevc" for v in vids):
        kind = "video"
    elif kind == "none" and (ext != ".mkv" or any(x["act"] in ("srt", "dvdsub") for x in subs) or len(out) != len(
            [s for s in st if s["type"] in ("video", "audio", "subtitle", "attachment")])):
        kind = "remux"
        if ext != ".mkv":
            reasons.append(f"container {ext} -> mkv")
    elif kind != "none" and ext != ".mkv":
        reasons.append(f"container {ext} -> mkv")
    return {"kind": kind, "out": out, "reasons": reasons}


def _tracks(info):
    """What must survive a conversion: (kind, codec, language, channels, default, forced) of every sound and subtitle track."""
    codec = lambda c: "flac" if c.startswith("pcm_") else "subrip" if c in SUB_TO_SRT or c == "srt" else "dvd_subtitle" if c == "xsub" else c
    lang = lambda x: "" if x == "und" else x
    return [(s["type"], codec(s["codec"]), lang(s["lang"]), s.get("channels", 0), s["default"], "(forced)" in s["rest"])
            for s in info["streams"] if s["type"] in ("audio", "subtitle")]


def _count(info, kind):
    return len([s for s in info["streams"] if s["type"] == kind])


def shrink(info, plan):
    """The plan that makes a finished file smaller, or None. Only SDR, progressive H.264 with a high picture bitrate
    (HEVC would lose quality for little gain) and only files where decide() keeps every track."""
    pics = [s for s in info["streams"] if s["type"] == "video" and not s["cover"]]
    if plan["kind"] != "none" or len(pics) != 1 or not info["duration"]:
        return None
    v = pics[0]
    sound = sum(int(m.group(1)) for s in info["streams"] if s["type"] == "audio" for m in [re.search(r"(\d+) kb/s", s["rest"])] if m)
    kbps = v["kbps"] or info.get("kbps", 0) - sound
    if v["codec"] != "h264" or v["hdr"] or v["interlaced"] or kbps < SHRINK_KBPS:
        return None
    out, by = [dict(o) for o in plan["out"]], {s["idx"]: s for s in info["streams"]}
    for o in out:
        s = by[o["src"]]
        if s is v:
            o.update(act="hevc", crf=SHRINK_CRF, preset=SHRINK_PRESET, w=v["w"], h=v["h"], kbps=kbps, color=v["color"])
        elif re.fullmatch(r"pcm_(s16|s24)(le|be)", s["codec"]):
            o["act"] = "flac"
    return {"kind": "video", "shrink": True, "out": out, "reasons": [f"h264 {kbps} kb/s -> hevc"]}


def covered(old, new):
    """Does the converted film hold everything the original has? Returns '' or what is missing."""
    if not old["duration"] or not new["duration"] or abs(old["duration"] - new["duration"]) > 1.0:
        return f"Länge {old['duration']} / {new['duration']}"
    left = [t[:4] for t in _tracks(new)]
    for t in _tracks(old):
        if t[0] == "subtitle" and t[1] in SUB_DROP:
            return f"Untertitel {t[1]} fehlt"
        if t[:4] not in left:
            return f"Spur {t[1]} {t[2] or '?'} fehlt"
        left.remove(t[:4])
    pic = lambda i: max([s["h"] for s in i["streams"] if s["type"] == "video" and not s["cover"]] or [0])
    if not pic(new) or pic(new) < pic(old) - 1:
        return f"Bild {pic(old)} / {pic(new)}"
    if _count(new, "attachment") < _count(old, "attachment"):
        return "Schriften fehlen"
    return ""


def free_originals(exe, log, now=None):
    """Delete originals that were set aside at least FREE_DAYS ago, but only where the converted film next to them is
    complete (checked again now). Everything else stays and is named once. Returns (files, bytes)."""
    now, n, size = now or time.time(), 0, 0
    for lib in LIBRARIES:
        store = os.path.join(lib, ".originale")
        for d, dirs, files in os.walk(store):
            dirs[:] = sorted(x for x in dirs if x != ".work")
            for f in sorted(files):
                plain, path = re.sub(r"\.\d+$", "", f), os.path.join(d, f)
                if not plain.lower().endswith(VIDEO) or paused() or holding():
                    continue
                final = os.path.join(DATA if ffconfig.below(lib, DATA) else os.sep, os.path.relpath(d, store), os.path.splitext(plain)[0] + ".mkv")
                try:
                    st = os.stat(path)  # ctime = when it was moved here
                    if now - st.st_ctime < FREE_DAYS * 86400 or st.st_nlink > 1:
                        continue
                    new = probe(exe, final) if os.path.isfile(final) else None
                    why = covered(probe(exe, path), new) if new else "kein Film dazu"
                    if not why and (reach_of(exe, final, new["duration"], WATCHING[0]) or 0) < new["duration"] * 0.98:  # a header still names the full length when the end is gone
                        why = "neuer Film nicht bis zum Ende lesbar"
                    if why:
                        _say_once(f"Umwandlung: Original bleibt ({why}): {os.path.relpath(path, DATA)}")
                        continue
                    if not DRY[0]:
                        os.remove(path)
                    n, size = n + 1, size + st.st_size
                except Exception as e:
                    _say_once(f"✗ Umwandlung: Original nicht prüfbar: {f}: {str(e).splitlines()[0][:100] if str(e) else type(e).__name__}")
    if n:
        log(f"Umwandlung: {n} geprüfte Originale {'würden gelöscht' if DRY[0] else 'gelöscht'}, {size_de(size)} frei")
    return n, size


def vbv(o):
    """x265 params capping the peak bitrate at CAP_FACTOR (or the plan's own factor) x the source's (when known)."""
    if not CAP_FACTOR or not o.get("kbps"):
        return ""
    cap = int(o["kbps"] * o.get("cap", CAP_FACTOR))
    return f":vbv-maxrate={cap}:vbv-bufsize={2 * cap}"


GPU_ENC = {"hevc_nvenc": ["-preset:{i}", "p6", "-rc:{i}", "vbr", "-cq:{i}", "22", "-b:{i}", "0", "-pix_fmt:{i}", "p010le"],
           "hevc_qsv": ["-preset:{i}", "slow", "-global_quality:{i}", "21", "-pix_fmt:{i}", "p010le"],
           "hevc_vaapi": ["-qp:{i}", "22"]}
VAAPI = ["-vaapi_device", "/dev/dri/renderD128"]
_GPU = {}


def gpu_encoder(exe):
    """The hardware HEVC encoder that really works here (a one-frame test, remembered), or ''."""
    if exe not in _GPU:
        _GPU[exe] = ""
        for enc in GPU_ENC:
            va = enc == "hevc_vaapi"
            cmd = [exe, "-hide_banner", "-nostdin"] + (VAAPI if va else []) + ["-f", "lavfi", "-i", "color=black:s=256x256:d=0.2"] \
                + (["-vf", "format=p010,hwupload"] if va else ["-pix_fmt", "p010le"]) + ["-c:v", enc, "-f", "null", "-"]
            try:
                if subprocess.run(cmd, capture_output=True, timeout=60).returncode == 0:
                    _GPU[exe] = enc
                    break
            except (OSError, subprocess.TimeoutExpired):
                pass
        _say_once(f"Umwandlung: Grafikeinheit {_GPU[exe]}" if _GPU[exe] else
                  "✗ Umwandlung: keine nutzbare Grafikeinheit im Container, es wird nicht neu kodiert (umwandeln_gpu = aus nimmt den Prozessor)")
    return _GPU[exe]


def build_cmd(exe, src, dst, plan):
    enc = gpu_encoder(exe) if GPU[0] and plan["kind"] == "video" else ""
    cmd = [exe, "-hide_banner", "-y", "-fflags", "+genpts"] + (VAAPI if enc == "hevc_vaapi" else []) + ["-i", src]
    pics = [o for o in plan["out"] if o.get("file")]  # covers convert() has saved: MKV knows them only as attachments
    outs = [o for o in plan["out"] if not o.get("file")]
    for o in outs:
        cmd += ["-map", f"0:{o['src']}"]
    cmd += ["-map_chapters", "0", "-map_metadata", "0"]
    for i, o in enumerate(pics, len(outs)):
        mime, end = PICTURES[o["codec"]]
        cmd += ["-attach", o["file"], f"-metadata:s:{i}", f"mimetype={mime}", f"-metadata:s:{i}", f"filename=cover{end}"]
    for i, o in enumerate(outs):
        t, a = o["type"], o["act"]
        if a == "hevc":
            if enc:
                cmd += [f"-c:{i}", enc] + [x.format(i=i) for x in GPU_ENC[enc]]
            else:
                cmd += [f"-c:{i}", "libx265", f"-preset:{i}", o.get("preset", PRESET), f"-crf:{i}", o.get("crf", CRF), f"-pix_fmt:{i}", "yuv420p10le",
                        f"-x265-params:{i}", "log-level=error" + vbv(o)]
            if o.get("color") and "unknown" not in o["color"]:  # keep HDR10 / HLG / BT.709 tags explicitly
                cs, pr, tr = o["color"]
                cmd += [f"-colorspace:{i}", cs, f"-color_primaries:{i}", pr, f"-color_trc:{i}", tr]
            vf = []
            if o.get("interlaced"):
                vf.append("yadif=0:-1:1")
            if o["w"] % 2 or o["h"] % 2:
                vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
            if enc == "hevc_vaapi":
                vf += ["format=p010", "hwupload"]
            if vf:
                cmd += [f"-filter:{i}", ",".join(vf)]
        elif a == "new":
            cmd += [f"-c:{i}", o["codec"], f"-b:{i}", o["br"], f"-ac:{i}", str(o["ch"]), f"-metadata:s:{i}", f"title={o['title']} (compat)",
                    f"-disposition:{i}", "+default"]
        elif a in ("srt", "dvdsub", "flac"):
            cmd += [f"-c:{i}", a]
        else:
            cmd += [f"-c:{i}", "copy"]
            if t == "audio" and o.get("clear_default"):
                cmd += [f"-disposition:{i}", "-default"]
        if t in ("audio", "subtitle") and o.get("default") is False:  # else ffmpeg marks the first of several unmarked tracks: subtitles nobody asked for
            cmd += [f"-disposition:{i}", "-default"]
    if plan.get("shrink"):
        cmd += ["-default_mode", "passthrough"]  # the muxer must not mark a track as default by itself
    return cmd + ["-metadata", MARKER, "-f", "matroska", dst]


def verify(info_in, plan, info_out):
    """Output must have the planned streams and (nearly) the input's duration. Returns '' if fine, else the problem."""
    vs = [s for s in info_out["streams"] if s["type"] == "video"]
    n = lambda kind: len([s for s in info_out["streams"] if s["type"] == kind])
    want = lambda kind: len([o for o in plan["out"] if o["type"] == kind])
    if len(vs) != want("video") or n("audio") != want("audio") or n("subtitle") != want("subtitle"):
        return f"streams {len(vs)}/{n('audio')}/{n('subtitle')} != planned {want('video')}/{want('audio')}/{want('subtitle')}"
    if any(o["act"] == "hevc" for o in plan["out"]) and not any(s["codec"] == "hevc" for s in vs):
        return "no hevc video in output"
    first_audio = next((o for o in plan["out"] if o["type"] == "audio"), None)
    if first_audio and first_audio["act"] == "new":
        a0 = next(s for s in info_out["streams"] if s["type"] == "audio")
        if a0["codec"] != first_audio["codec"] or not a0["default"]:
            return "compat audio is not first/default"
    di, do = info_in["duration"], info_out["duration"]
    if di and (do is None or abs(di - do) > 1.0):
        return f"duration {do} vs {di}"
    if plan.get("shrink"):
        if _tracks(info_in) != _tracks(info_out) or _count(info_in, "attachment") != _count(info_out, "attachment"):
            return "Spuren weichen ab"
    elif plan["kind"] == "video":
        was = [t for t in _tracks(info_in) if t[1] not in SUB_DROP]
        now = _tracks(info_out)[1 if first_audio and first_audio["act"] == "new" else 0:]
        # by kind (an avi or mp4 may mix the order); which sound is the default may change on purpose
        same = lambda ts: [t[:4] + t[5:] for t in ts if t[0] == "audio"] + [t for t in ts if t[0] == "subtitle"]
        if same(was) != same(now) or _count(info_in, "attachment") != _count(info_out, "attachment"):
            return "Spuren weichen ab"
        if any(s["hdr"] for s in info_in["streams"] if s["type"] == "video") and not any(s["hdr"] for s in vs):
            return "HDR-Angaben fehlen"
    return ""


# ---------- night window ----------

def parse_hours(text):
    """"23-7" -> (23, 7); "immer" (or start == end) -> None = any time. ValueError for anything else."""
    t = (text or "").strip().lower()
    if t in ("immer", "always", "24h", "24/7"):
        return None
    m = re.fullmatch(r"(\d{1,2})(?::00)?\s*-\s*(\d{1,2})(?::00)?", t)
    if not m or int(m.group(1)) > 24 or int(m.group(2)) > 24:
        raise ValueError(f"CONVERT_HOURS {text!r} nicht lesbar")
    a, b = int(m.group(1)) % 24, int(m.group(2)) % 24
    return None if a == b else (a, b)


def in_window(hours, hour):
    if hours is None:
        return True
    a, b = hours
    return a <= hour < b if a < b else (hour >= a or hour < b)


def _say_once(msg):
    if msg not in _SAID:
        _SAID.add(msg)
        _LOG[0](msg)


def local_hour(now=None):
    """Hour of day in the TZ zone. python:3.12-slim may lack tzdata: then zoneinfo fails and UTC is used (logged once)."""
    import datetime
    if _TZ[0] is None:
        name = os.environ.get("TZ", "").strip()
        try:
            from zoneinfo import ZoneInfo
            _TZ[0] = ZoneInfo(name) if name else datetime.timezone.utc
            if not name:
                _say_once("Umwandlung: TZ nicht gesetzt, Nachtfenster in UTC")
        except Exception:
            _TZ[0] = datetime.timezone.utc
            _say_once(f"✗ Umwandlung: Zeitzone {name!r} unbekannt (tzdata fehlt?), Nachtfenster in UTC")
    return datetime.datetime.fromtimestamp(now or time.time(), _TZ[0]).hour


def hours_setting():
    text = os.environ.get("CONVERT_HOURS") or HOURS[0] or "23-7"
    try:
        return parse_hours(text)
    except ValueError as e:
        _say_once(f"✗ Umwandlung: {e}, nehme 23-7")
        return DEFAULT_HOURS


def window_open(now=None):
    return in_window(hours_setting(), local_hour(now))


WATCHING = [lambda: False]  # set by the service: True while somebody watches a video


def paused():
    return bool(PAUSE_FILE) and os.path.exists(PAUSE_FILE)


def kill_children():
    """The service ends."""
    QUIT.set()
    for p in list(CHILDREN):
        try:
            p.kill()  # SIGKILL also ends a stopped process
        except OSError:
            pass


def want(what):
    """Remember that `what` waits for the running conversion. True the first time (the caller logs once)."""
    first = what not in WANT
    WANT[what] = time.time()
    return first


def unwant(what):
    """`what` ran, raised, or is not wanted any more (its flag file is gone): new conversions may start again."""
    if WANT.pop(what, None) is not None:
        WAKE.set()


def holding(now=None):
    """True while no new conversion may start: restart attempt (HOLD) or a step waits for the running one (WANT)."""
    now = now or time.time()
    return HOLD.is_set() or any(now - t < WANT_TTL for t in list(WANT.values()))


@contextlib.contextmanager
def exclusive(what, log=None):
    """For steps that move or rename library files (tidy, audit repair, playlist split, movie folders): yields True when
    no conversion is running (and starts none meanwhile: HOLD + BUSY), False (one log line) when one is: the step then
    waits for the next pass, so the film mediafix works on never changes its path under it. A waiting step stays in WANT:
    the running conversion is the last one until the step has run (never interrupted, nothing new started)."""
    was = HOLD.is_set()
    HOLD.set()
    got = False
    try:
        got = (not CHILDREN) and BUSY.acquire(blocking=False)
        if not got:
            if want(what):
                (log or _LOG[0])(f"{what}: Umwandlung läuft, wartet auf den nächsten Durchlauf (danach startet keine neue)")
        yield got
    finally:
        if got:
            unwant(what)  # ran (also when the step raised): released
            BUSY.release()
        if not was:
            HOLD.clear()
        WAKE.set()


def lib_of(path):
    """The library folder a file belongs to (as before: the top folder below DATA when it is none of LIBRARIES)."""
    hit = [x for x in LIBRARIES if ffconfig.below(path, x)]
    return max(hit, key=len) if hit else os.path.join(DATA, os.path.relpath(path, DATA).split(os.sep)[0])


def rel_of(path, data=None):
    """Path below the originals folder: relative to DATA; a file on another mount keeps its whole path."""
    data = data or DATA
    return os.path.relpath(path, data) if ffconfig.below(path, data) else os.path.splitdrive(path)[1].lstrip("/\\")


def clean_work(libs=None, now=None, log=None):
    """Leftovers of a killed conversion: `<library>/.originale/.work/*.mediafix.mkv` older than an hour, while no ffmpeg
    of ours runs, are deleted. Returns the names."""
    gone = []
    if CHILDREN:
        return gone
    for lib in (LIBRARIES if libs is None else libs):
        work = os.path.join(lib, ".originale", ".work")
        try:
            names = os.listdir(work)
        except OSError:
            continue
        for n in names:
            f = os.path.join(work, n)
            try:
                if n.endswith(".mediafix.mkv") and (now or time.time()) - os.path.getmtime(f) > 3600:
                    os.remove(f)
                    gone.append(n)
                    (log or _LOG[0])(f"Umwandlung: Rest einer abgebrochenen Umwandlung gelöscht: {n}")
            except OSError:
                pass
    return gone


def orphans(libs=None, data=None):
    """Originals in `<library>/.originale/<same path>` whose folder in the library holds no video of that name any more
    (the converted film is missing). Only reported, never moved. Returns the paths relative to the data folder."""
    data = data or DATA
    out = []
    for lib in (LIBRARIES if libs is None else libs):
        store = os.path.join(lib, ".originale")
        for d, dirs, files in os.walk(store):
            dirs[:] = sorted(x for x in dirs if x != ".work" and not ffconfig.skip_dir(x))
            for f in sorted(files):
                low = re.sub(r"\.\d+$", "", f.lower())
                if not low.endswith(VIDEO):
                    continue
                lib_dir = os.path.join(data if ffconfig.below(lib, data) else os.sep, os.path.relpath(d, store))
                stem = os.path.splitext(low)[0]
                try:
                    have = {os.path.splitext(n.lower())[0] for n in os.listdir(lib_dir) if n.lower().endswith(VIDEO)}
                except OSError:
                    have = set()
                if stem not in have:
                    out.append(os.path.relpath(os.path.join(d, f), data))
    return out


def job_id(path):
    return hashlib.sha1(path.encode("utf-8", "replace")).hexdigest()[:10]


def prioritize(jid):
    """'Diese Datei zuerst': only ids of files that are in the queue right now are accepted. Returns the name or ''."""
    for q in QUEUE:
        if q["id"] == jid:
            if jid not in PRIORITY:
                PRIORITY.append(jid)
            WAKE.set()
            return q["name"]
    return ""


# ---------- source check (a truncated source must never be converted) ----------

def source_problem(dur, reach, others):
    """dur: container duration of the source (s). reach: where the end of the file can really be read (None = unknown,
    0 = nothing readable there). others: {label: seconds} of references (a sibling original). '' = fine.
    A reference only counts when it is LONGER than the source (a shorter one may be an old or other cut)."""
    if not dur or dur < 120:
        return ""
    if reach is not None and reach < dur * 0.98:
        return f"Ende der Datei nur bis {hm(reach)} lesbar, Kopfzeile sagt {hm(dur)}" if reach else f"Ende der Datei nicht lesbar (Kopfzeile sagt {hm(dur)})"
    for label, d in others.items():
        if d and d > dur * 1.02:
            return f"{label} ist {hm(d)} lang, die Quelle nur {hm(dur)}"
    return ""


def tail_reach(exe, path, dur, window=60):
    """Seek `window` s before the end the cheap way (no decode, stream copy to nowhere) and see how far it really goes.
    Returns the reachable end in seconds, 0.0 when nothing could be read there, None when ffmpeg gave no verdict."""
    try:
        r = subprocess.run([exe, "-hide_banner", "-nostdin", "-sseof", f"-{window}", "-i", path, "-map", "0:v:0?", "-c", "copy", "-f", "null", "-"],
                           capture_output=True, text=True, errors="replace", timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if re.search(r"time=-\d", r.stderr):
        return None  # the seek landed far too early (seen on an intact film): says nothing about the end
    t = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    tail = int(t[-1][0]) * 3600 + int(t[-1][1]) * 60 + float(t[-1][2]) if t else 0.0
    return max(0.0, dur - window) + tail if tail >= 1.0 else 0.0


def lowest():
    """Put before a command: lowest priority for processor and disk."""
    return (["nice", "-n", "19"] if shutil.which("nice") else []) + (["ionice", "-c", "3"] if shutil.which("ionice") else [])


def read_reach(exe, path, stop=None, timeout=2 * 3600, poll=2):
    """Reads the whole file (no decoding, lowest priority): seconds until its data ends. None = no verdict (stop() became true, killed,
    timeout, read error)."""
    cmd = [exe, "-hide_banner", "-v", "error", "-stats", "-nostdin", "-i", path, "-map", "0:v:0?", "-map", "0:a?", "-map", "0:s?", "-c", "copy", "-f", "null", "-"]
    with tempfile.TemporaryFile("w+", errors="replace") as errf:
        p = subprocess.Popen(lowest() + cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errf)
        READERS.add(p)
        try:
            end = time.time() + timeout
            while True:
                try:
                    p.wait(poll)
                    break
                except subprocess.TimeoutExpired:
                    if time.time() > end or (stop and stop()):
                        return None
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            READERS.discard(p)
        errf.seek(0)
        text = errf.read()
    if p.returncode < 0 or TRANSIENT_TEXT.search(text):
        return None
    t = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    return int(t[-1][0]) * 3600 + int(t[-1][1]) * 60 + float(t[-1][2]) if t else 0.0


def stop_reading():
    for p in list(READERS):
        try:
            p.kill()
        except OSError:
            pass


def reach_of(exe, path, dur, stop=None):
    """Where the file really ends (s), None = no verdict. The look at its end is cheap; only when that finds no good end is the whole file read."""
    reach = tail_reach(exe, path, dur) if dur and dur >= 120 else None
    return reach if reach is not None and reach >= dur * 0.98 else read_reach(exe, path, stop)


# ---------- broken videos (only reported, nothing is changed) ----------

CHECK_PAUSE = 20  # s between two files
CHECK_AGAIN = 7 * 86400  # a finding is looked at again after this long (it may have been the disk, not the file)


def examine(exe, path, stop=None):
    """'' = fine, a German sentence = broken, None = no verdict."""
    info = probe(exe, path)
    dur = info["duration"]
    if not any(s["type"] == "video" and not s["cover"] for s in info["streams"]):
        return "Lässt sich nicht öffnen"
    reach = reach_of(exe, path, dur, stop)
    if reach is None:
        return None
    if reach < 1 and (not dur or dur >= 2):
        return "Lässt sich nicht abspielen"
    if dur and reach < dur * 0.98 and dur - reach > 2:
        return f"Bricht nach {hm(reach)} ab, sollte {hm(dur)} lang sein"
    full = max([probe(exe, o)["duration"] or 0 for o in sibling_originals(path)], default=0)
    return f"Nur {hm(dur)} lang, das Original hat {hm(full)}" if dur and dur >= 120 and full > dur * 1.02 else ""


def check_videos(exe, state_path, load_json, save_json, log, busy, wait):
    """One round over all videos, one after the other. busy() = something else goes first; wait(s) -> True = the service ends.
    State: {path: [size, mtime, finding, checked at]}; what did not change is not read again."""
    seen, n = load_json(state_path, {}), 0  # shortcut: entries of deleted files stay (about 150 bytes each), prune when the file gets big
    for path in list(find_files()):
        while busy():
            if wait(60):
                return save_json(state_path, seen)
        try:
            st, old = os.stat(path), seen.get(path)
            if time.time() - st.st_mtime < MIN_AGE or (old and old[:2] == [st.st_size, st.st_mtime] and (not old[2] or time.time() - old[3] < CHECK_AGAIN)):
                continue
            why, now = examine(exe, path, busy), os.stat(path)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if why is not None and (now.st_size, now.st_mtime) == (st.st_size, st.st_mtime):
            seen[path] = [st.st_size, st.st_mtime, why, int(time.time())]
            n += 1
            if why and not (old and old[2] == why):
                log(f"✗ Kaputtes Video: {os.path.relpath(path, lib_of(path))}: {why}")
            if why or n % 20 == 0:
                save_json(state_path, seen)
        if wait(CHECK_PAUSE):
            break
    save_json(state_path, seen)


def broken(state_path, load_json):
    """({path: finding} of files that are still as they were checked, number of checked files)."""
    seen, out = load_json(state_path, {}), {}
    for path, (size, mtime, why, _t) in seen.items():
        if why:
            try:
                st = os.stat(path)
            except OSError:
                continue
            if [st.st_size, st.st_mtime] == [size, mtime]:
                out[path] = why
    return out, len(seen)


def sibling_originals(path, backup=True):
    """Stored originals of this file: `<library>/.originale/<same folder>/<same name>.<any ext>[.N]` and (backup=True)
    the older `/data/Originale/...`. Read-only, creates nothing."""
    parts = rel_of(path).split(os.sep)
    stem = os.path.splitext(parts[-1])[0].lower()
    dirs = [os.path.join(lib_of(path), ".originale", *parts[:-1])] + ([os.path.join(BACKUP, *parts[:-1])] if backup else [])
    out = []
    for d in dirs:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for f in sorted(names):
            low = re.sub(r"\.\d+$", "", f.lower())
            full = os.path.join(d, f)
            if os.path.splitext(low)[0] == stem and low.endswith(VIDEO) and full != path:
                out.append(full)
    return out[:4]


class SourceIncomplete(RuntimeError):
    pass


class NotSmaller(RuntimeError):
    pass


def check_source(exe, path, info):
    """Raises SourceIncomplete when the source looks cut off. Cheap: one seek near the end plus header probes."""
    dur = info["duration"]
    if not dur or dur < 120:
        return
    others = {}
    for sib in sibling_originals(path):
        try:
            others["Original " + os.path.basename(sib)] = probe(exe, sib)["duration"]
        except Exception:
            pass
    why = source_problem(dur, tail_reach(exe, path, dur), others)
    if why:
        raise SourceIncomplete(why)


# ---------- running ----------

def probe(exe, path):
    r = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True, text=True, errors="replace", timeout=300)
    return parse_probe(r.stderr)


def store_for(path):
    """Originals and work files of a library live inside that library (`<library>/.originale`): each library can be
    its own dataset, and only a move within one dataset is a rename (across datasets it failed). A `.ignore` file keeps
    Jellyfin out of it."""
    store = os.path.join(lib_of(path), ".originale")
    os.makedirs(store, exist_ok=True)
    ign = os.path.join(store, ".ignore")
    if not os.path.exists(ign):
        open(ign, "w").close()
    return store


class Transient(RuntimeError):
    """A failure that says nothing about the file (disk full, I/O error, timeout, killed, file gone): tried again later."""


TRANSIENT_ERRNO = {errno.ENOSPC, errno.EIO, errno.EDQUOT, errno.ENOMEM, errno.EBUSY, errno.ENOENT}
TRANSIENT_TEXT = re.compile(r"no space left|input/output error|disk quota|cannot allocate memory|stale file|timed? ?out", re.I)
RULES = 2  # counted up when a cause of failures in this script is fixed: remembered failures are then tried once more
RETRY_AFTER, RETRY_MAX = 24 * 3600, 5  # a transient failure is retried after 24 h, 48 h, ... at most 5 times


def is_transient(e):
    return isinstance(e, (Transient, subprocess.TimeoutExpired)) or (isinstance(e, OSError) and e.errno in TRANSIENT_ERRNO)         or bool(TRANSIENT_TEXT.search(str(e)))


def fail_entry(old, m, transient, now=None):
    """What goes into fail[path]: the mtime (never retried until the file changes) or, for a transient error,
    {"m", "n" (tries), "t" (last try)}."""
    if not transient:
        return m
    n = (old.get("n", 1) if isinstance(old, dict) and old.get("m") == m else 0) + 1
    return {"m": m, "n": n, "t": now or time.time()}


def fail_blocks(v, m, now=None):
    """True while a remembered failure keeps the file out: same mtime and (permanent, or retries used up / too soon)."""
    if not isinstance(v, dict):
        return v == m
    if v.get("m") != m:
        return False
    n = v.get("n", 1)
    return n >= RETRY_MAX or (now or time.time()) - v.get("t", 0) < RETRY_AFTER * n


def run_ffmpeg(cmd, timeout, duration, tick=None, gate=None, note=None, poll=5):
    """Run ffmpeg (started with -progress pipe:1); tick(fraction 0..1) follows out_time / duration. Raises RuntimeError
    with the last stderr line when it fails or runs past the timeout. gate() -> False pauses the process (SIGSTOP) until
    it is True again (SIGCONT); the time spent stopped does not count against `timeout`."""
    with tempfile.TemporaryFile("w+", errors="replace") as errf:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, text=True, errors="replace")
        CHILDREN.add(p)
        late, done, said = [], threading.Event(), []

        def safe(fn, *a):
            """gate/note/tick come from outside: when one raises, say so once and carry on (never leave ffmpeg stopped)."""
            try:
                return fn(*a)
            except Exception as e:
                if not said:
                    said.append(1)
                    try:
                        _LOG[0](f"✗ Umwandlung: Rückruf fehlgeschlagen ({type(e).__name__}), läuft ohne weiter")
                    except Exception:
                        pass
                return None

        def watch():
            used, last, stopped = 0.0, time.time(), False
            while not done.wait(poll):
                now = time.time()
                if not stopped:
                    used += now - last
                last = now
                g = safe(gate) if gate and hasattr(signal, "SIGSTOP") else True
                want = True if g is None else g  # a failing gate means "go": a stopped ffmpeg is resumed
                try:
                    if want and stopped:
                        p.send_signal(signal.SIGCONT)
                        stopped = False
                        note and safe(note, "▶ Umwandlung läuft weiter")
                    elif not want and not stopped:
                        p.send_signal(signal.SIGSTOP)
                        stopped = True
                        note and safe(note, "⏸ Umwandlung angehalten")
                except OSError:
                    pass
                if used > timeout:
                    late.append(1)
                    p.kill()
                    return

        threading.Thread(target=watch, daemon=True, name="ffmpeg-watch").start()
        try:
            for line in p.stdout:
                if tick and duration and line.startswith(("out_time_us=", "out_time_ms=")):  # both are microseconds
                    try:
                        frac = min(int(line.split("=", 1)[1]) / 1e6 / duration, 1.0)
                    except ValueError:  # "N/A" at the start
                        continue
                    safe(tick, frac)
            p.wait()
        finally:
            done.set()
            if p.poll() is None:
                p.kill()
            try:
                p.wait(30)  # reap it: no zombie (also after a SIGKILL of a stopped process)
            except subprocess.TimeoutExpired:
                pass
            CHILDREN.discard(p)
        if p.returncode != 0:
            errf.seek(0)
            lines = errf.read().strip().splitlines()
            msg = "Zeitüberschreitung" if late else f"beendet (Signal {-p.returncode})" if p.returncode < 0 else (lines[-1] if lines else "ffmpeg failed")
            if late or (p.returncode or 0) < 0:  # timeout / killed by a signal: not the file's fault, tried again later
                raise Transient(msg)
            raise RuntimeError(msg)


def swap(tmp, path, final, backup):
    """The new file `tmp` takes the place of `path` (as `final`), the original ends up as `backup`; the film is never
    absent. Same path: the backup is a hard link made first, then one atomic replace (where links do not work: move,
    replace, move back on failure). New name: tmp is renamed into place first, then the original goes aside; if that
    second step fails nothing is removed (both files stay, logged) and False is returned. True otherwise."""
    if final == path:
        try:
            os.link(path, backup)
        except FileExistsError:
            raise
        except OSError:  # no hard links here: the old order
            shutil.move(path, backup)
            try:
                os.replace(tmp, final)
            except OSError:
                shutil.move(backup, path)
                raise
            return True
        try:
            os.replace(tmp, final)
        except OSError:
            if os.path.samefile(backup, path):
                os.remove(backup)  # only the extra name; the original stays
            raise
        return True
    if os.path.lexists(final):
        raise RuntimeError(f"{os.path.basename(final)} already exists")
    os.rename(tmp, final)
    try:
        shutil.move(path, backup)  # same dataset: a rename, instant
    except OSError as e:
        _LOG[0](f"✗ Umwandlung: {os.path.basename(path)} liegt neben {os.path.basename(final)}, Original konnte nicht beiseite: {e}")
        return False
    return True


def backup_name(store, path):
    """Free name for the original inside `store`: the same relative path, `.N` appended when taken."""
    backup = os.path.join(store, rel_of(path))
    n = 0
    while os.path.lexists(backup):
        n += 1
        backup = os.path.join(store, rel_of(path)) + f".{n}"
    return backup


MARKER = "FIREFREE_MEDIAFIX=1"  # global tag of every file we write: a leftover film.mkv next to film.mp4 can be recognised


def finish_leftover(exe, path, final, info, pending, store):
    """A swap killed between its two renames leaves film.mp4 AND film.mkv. When the mkv is a result of OUR conversion (the
    state recorded it as pending, or it carries our marker) and verifies (duration within 1 s of the source, video and
    audio present, last 30 s decode without error), the original goes aside as swap would have done: returns that
    backup path. Anything else: False (both stay, the caller reports once). Nothing is ever deleted."""
    try:
        out = subprocess.run([exe, "-hide_banner", "-i", final], capture_output=True, text=True, errors="replace", timeout=300).stderr
        got = parse_probe(out)
        ours = pending.get(final) == path or MARKER.split("=")[0] in out
        vs = [x for x in got["streams"] if x["type"] == "video" and not x["cover"]]
        au = [x for x in got["streams"] if x["type"] == "audio"]
        has_audio = any(x["type"] == "audio" for x in info["streams"])
        if not (ours and vs and (au or not has_audio) and info["duration"] and got["duration"]
                and abs(got["duration"] - info["duration"]) <= 1.0):
            return False
        r = subprocess.run([exe, "-v", "error", "-nostdin", "-sseof", "-30", "-i", final, "-f", "null", "-"],
                           capture_output=True, text=True, errors="replace", timeout=900)
        if r.returncode != 0 or r.stderr.strip():
            return False
        backup = backup_name(store, path)
        os.makedirs(os.path.dirname(backup), exist_ok=True)
        shutil.move(path, backup)
        return backup
    except (OSError, subprocess.TimeoutExpired):
        return False


def convert(exe, path, owner, plan, info, tick=None, pending=None, intent=None):
    """Run the plan; original goes to BACKUP, result takes its place (.mkv). Returns (final path, backup path or '').
    pending: {final: source} the state remembers from a killed swap; intent(final, path) records one before the swap."""
    root, ext = os.path.splitext(path)
    final = root + ".mkv"
    if not os.path.isfile(path):
        raise Transient("Datei nicht mehr da (verschoben?)")
    if final != path and os.path.exists(final):
        done = finish_leftover(exe, path, final, info, pending or {}, store_for(path))
        if done:
            _LOG[0](f"Umwandlung: {os.path.basename(final)} lag schon neben {os.path.basename(path)} (Tausch unterbrochen), Original beiseite: {os.path.relpath(done, DATA)}")
            return final, done
        raise RuntimeError(f"{os.path.basename(final)} already exists (nicht als unser fertiges Ergebnis bestätigt: beide Dateien bleiben)")
    check_source(exe, path, info)  # before hours of encoding: a cut-off source gives a cut-off film
    store = store_for(path)
    work = os.path.join(store, ".work")
    os.makedirs(work, exist_ok=True)
    tmp = os.path.join(work, os.path.basename(root) + ".mediafix.mkv")
    before = os.path.getmtime(path)
    plan = dict(plan, out=[dict(o) for o in plan["out"]])
    for o in plan["out"]:
        if o.get("cover") and o["codec"] in PICTURES:
            pic = f"{tmp}.{o['src']}{PICTURES[o['codec']][1]}"
            subprocess.run([exe, "-v", "error", "-nostdin", "-y", "-i", path, "-map", f"0:{o['src']}", "-c", "copy", "-frames:v", "1", "-f", "image2pipe", pic],
                           capture_output=True, timeout=600)
            if os.path.isfile(pic) and os.path.getsize(pic):  # else it is copied as before
                o["file"] = pic
    cmd = build_cmd(exe, path, tmp, plan)
    cmd = cmd[:2] + ["-nostats", "-progress", "pipe:1"] + cmd[2:]  # progress lines on stdout, errors stay on stderr
    if shutil.which("nice"):
        cmd = ["nice", "-n", "10"] + cmd  # Jellyfin streams / library scans come first
    # only against a hanging ffmpeg: 4K at 60 pictures a second next to other work runs far below 0.1x realtime; plus an hour
    slow = 40 if any(o.get("w", 0) > 1920 for o in plan["out"]) else 12
    timeout = int((info["duration"] or 3 * 3600) * slow + 3600) if plan["kind"] == "video" else 6 * 3600
    try:
        name = os.path.basename(path)
        night = plan["kind"] == "video"  # re-encoding only in the night window, remux / audio any time
        run_ffmpeg(cmd, timeout, info["duration"], tick, gate=lambda: not paused() and not WATCHING[0]() and (not night or window_open()),
                   note=lambda m: _LOG[0](f"{m}: {name}"))
        if not os.path.isfile(tmp) or os.path.getsize(tmp) < 1024:
            raise RuntimeError("ffmpeg wrote no usable file")
        bad = verify(info, plan, probe(exe, tmp))
        if bad:
            raise RuntimeError("verify: " + bad)
        if os.path.getmtime(path) != before:
            raise RuntimeError("source changed during conversion")
        if plan.get("shrink") and os.path.getsize(tmp) > SHRINK_MAX * os.path.getsize(path):
            raise NotSmaller(f"{size_de(os.path.getsize(path))} → {size_de(os.path.getsize(tmp))}")
        backup = backup_name(store, path)
        os.makedirs(os.path.dirname(backup), exist_ok=True)
        if intent and final != path:
            intent(final, path)  # saved BEFORE the renames: a kill between them is recognisable afterwards
        if not swap(tmp, path, final, backup):
            backup = ""  # the film is in place, the original could not be moved aside: it stays, nothing deleted
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    finally:
        for o in plan["out"]:
            if o.get("file"):
                os.remove(o["file"])
    if final != path:  # new path = new item anyway: keep its date. Same path: leave the new mtime so Jellyfin re-probes it
        try:
            os.utime(final, (time.time(), before))
        except OSError:
            pass
    try:
        os.chown(final, *owner)
    except OSError:
        pass
    if backup and plan["kind"] == "remux" and not BACKUP_REMUX_ONLY:
        os.remove(backup)
        backup = ""
    return final, backup


SAMPLE_RE = re.compile(r"(^|[-._ ])sample([-._ ]\d+)?\.[a-z0-9]+$")  # release samples: Jellyfin ignores them
RANK = {"remux": 0, "audio": 1, "video": 2}


def order(job):
    """Cheap jobs first, then what no TV plays by itself (HEVC 12 bit, H.264 10 bit), then the other formats Jellyfin has to
    convert while somebody watches, shrinking last (highest bitrate first: most space per hour)."""
    rank, path, _m, info, plan = job
    if plan.get("shrink"):
        return rank, 2, -info["kbps"], path
    return rank, 0 if any(s["type"] == "video" and not s["cover"] and s["bits"] > 8 for s in info.get("streams", ())) else 1, 0, path


def find_files():
    for lib in LIBRARIES:
        for d, dirs, files in os.walk(lib):
            # hidden folders hold our own originals and work files (.originale, .fft-work): never convert those again
            dirs[:] = sorted(x for x in dirs if not x.startswith(".") and not ffconfig.skip_dir(x) and x.lower() not in ("trailers", "sample", "samples")
                             and "trickplay" not in x.lower())
            for f in sorted(files):
                low = f.lower()
                if low.startswith("._") or SAMPLE_RE.search(low) or not low.endswith(VIDEO) or ".part" in low or ".mediafix." in low or "-trailer" in low or low.startswith("trailer."):
                    continue
                yield os.path.join(d, f)


KIND_DE = {"remux": "umpacken", "audio": "Ton ergänzen", "video": "neu kodieren"}


def hm(sec):
    """'1 Std. 50 Min.' / '12 Min.' / '40 Sek.' (German, short)."""
    sec = int(sec)
    if sec < 60:
        return f"{sec} Sek."
    m = (sec + 30) // 60
    h, m = divmod(m, 60)
    return f"{m} Min." if not h else (f"{h} Std." if not m else f"{h} Std. {m} Min.")


def size_de(n):
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def run(log, state_path, load_json, save_json, ffmpeg, owner, api=None, progress=None, count=None):
    """Probe new/changed videos, fix the ones that need it (cheap ones first). Returns how many were converted.
    progress (optional): trailers.Progress; count (optional): trailers.count(key, n) for the status page."""
    exe = ffmpeg[1] if len(ffmpeg) > 1 else "ffmpeg"
    _LOG[0] = log
    try:
        if not DRY[0]:
            clean_work()
        if time.time() - run.scanned > 3600:  # the originals tree is only listed once an hour
            run.scanned = time.time()
            alone = orphans()
            if alone:  # one line: the page keeps only the last ten problems
                _say_once(f"✗ Umwandlung: {len(alone)} Originale ohne Film (bleiben liegen), z. B. {alone[0]}")
    except Exception as e:
        log(f"✗ Umwandlung: Aufräumen: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}")
    if FREE[0] and time.time() - run.freed > 86400:
        run.freed = time.time()
        free_originals(exe, log)
    changes = {"ok": {}, "fail": {}, "pend": {}, "small": {}}  # what THIS run learned; merged into the file's current content on every save

    def load():
        st = load_json(state_path, {})
        mn = st.setdefault(SEEN_KEY, {})
        mn.setdefault("ok", {})
        if mn.get("rules") != RULES:
            mn["fail"], mn["rules"] = {}, RULES
        mn.setdefault("small", {})  # path -> mtime of files shrink() has decided about
        if not isinstance(mn.get("pend"), dict):
            mn["pend"] = {}  # {final: source} of a swap in progress
        return st, mn

    def commit():
        """Reload first: tidy_once may have renamed keys of the file meanwhile; only our own entries are put on top."""
        nonlocal state, mine
        state, mine = load()
        for k in ("ok", "fail", "pend", "small"):
            mine[k].update(changes[k])
        for k in [k for k, v in mine["pend"].items() if v is None]:
            del mine["pend"][k]  # swap finished (None = done)
        save_json(state_path, state)

    state, mine = load()
    rel = lambda p: rel_of(p)
    jobs, gen = [], GEN[0]
    for path in find_files():
        try:
            m = os.path.getmtime(path)
        except OSError:
            continue
        if (mine["ok"].get(path) == m and (not SHRINK[0] or mine["small"].get(path) == m)) or fail_blocks(mine["fail"].get(path), m) or time.time() - m < MIN_AGE:
            continue
        try:
            info = probe(exe, path)
            plan = decide(info, os.path.splitext(path)[1].lower())
        except Exception as e:
            log(f"✗ Umwandlung: {os.path.basename(path)} nicht lesbar: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}")
            changes["fail"][path] = fail_entry(mine["fail"].get(path), m, is_transient(e))
            continue
        small = shrink(info, plan) if SHRINK[0] and "video" in KINDS else None
        if small:
            plan = small
        if plan["kind"] == "none":
            changes["ok"][path] = m
            if SHRINK[0]:
                changes["small"][path] = m
        elif plan["kind"] in KINDS:
            jobs.append((RANK[plan["kind"]], path, m, info, plan))
    commit()
    run.idle = not jobs
    converted = heavy = failed = 0
    start = time.time()
    P = None
    heavy_n = [j[0] for j in jobs].count(2)
    sig = (len(jobs), heavy_n)
    if jobs:
        kinds = [j[4]["kind"] for j in jobs]
        if run.last != sig:  # the same line every 10 minutes while files wait for the night would only be noise
            run.last = sig
            log(f"Umwandlung: {len(jobs)} Dateien offen ({kinds.count('remux')} umpacken, {kinds.count('audio')} Ton ergänzen, "
                f"{kinds.count('video')} neu kodieren)" + ("" if window_open() else f" · Neu kodieren erst im Nachtfenster ({os.environ.get('CONVERT_HOURS', '23-7')})"))
        P = progress("Umwandlung", len(jobs), every=0) if progress else None

    def publish():
        QUEUE[:] = [{"id": job_id(j[1]), "name": os.path.basename(j[1]), "art": KIND_DE[j[4]["kind"]]}
                    for j in sorted(jobs, key=order)[:60]]
        PRIORITY[:] = [i for i in PRIORITY if any(q["id"] == i for q in QUEUE)]

    def pick():
        """Next job: files chosen on the status page first, then cheap before heavy; no re-encode outside the night window."""
        for j in sorted(jobs, key=lambda j: (PRIORITY.index(job_id(j[1])) if job_id(j[1]) in PRIORITY else 99, order(j))):
            if j[0] == 2 and (not window_open() or (GPU[0] and not gpu_encoder(exe))):
                continue
            if j[0] > 0 and (heavy >= MAX_PER_RUN or time.time() - start > MAX_HEAVY_SECONDS):
                continue
            return j

    if DRY[0]:
        publish()
        if jobs:
            with open(DRY[0], "w", encoding="utf-8") as f:
                f.writelines(f"{KIND_DE[j[4]['kind']]}: {j[1]}\n" for j in sorted(jobs, key=lambda j: (j[0], j[1])))
        log(f"Umwandlung (Probelauf): {len(jobs)} Dateien würden umgewandelt, nichts geändert" + (f" (Liste: {os.path.basename(DRY[0])})" if jobs else ""))
        run.idle = True
        return 0
    while jobs and not QUIT.is_set() and not paused() and not holding() and gen == GEN[0]:
        publish()
        job = pick()
        if not job:
            break
        jobs.remove(job)
        rank, path, m, info, plan = job
        if job_id(path) in PRIORITY:
            PRIORITY.remove(job_id(path))
        t0 = time.time()
        name = os.path.basename(path)
        try:
            size0 = os.path.getsize(path)
            if os.path.getmtime(path) != m:
                continue  # another file by now: the plan is for the old one, the next look makes a new plan
        except OSError:
            continue  # deleted or moved while it waited (hours or days)
        dur = info["duration"]
        log(f"▶ Umwandlung: {name} ({KIND_DE[plan['kind']]}, {hm(dur) if dur else 'Länge unbekannt'})")
        if P:
            P.begin(name)
        try:
            with BUSY:  # steps that move library files (exclusive()) wait for / skip this one
                final, backup = convert(exe, path, owner, plan, info, tick=P.fraction if P else None, pending=mine["pend"],
                                        intent=lambda fin, src: (changes["pend"].__setitem__(fin, src), commit()))
        except NotSmaller as e:
            log(f"Umwandlung: {name} bleibt, wie es ist: kaum kleiner ({e})")
            changes["ok"][path] = changes["small"][path] = m
            commit()
            heavy += 1
            if P:
                P.step(name)
            continue
        except Exception as e:
            if QUIT.is_set():
                return converted
            tr = is_transient(e) and not isinstance(e, SourceIncomplete)
            entry = fail_entry(mine["fail"].get(path), m, tr)
            if isinstance(e, SourceIncomplete):
                log(f"✗ Umwandlung: Quelle unvollständig: {name} ({e}) · nicht umgewandelt")
            else:
                log(f"✗ Umwandlung: {name}: {str(e).splitlines()[0][:150] if str(e) else type(e).__name__}"
                    + ((f" · Versuch {entry['n']}/{RETRY_MAX}, nächster frühestens in {hm(RETRY_AFTER * entry['n'])}" if entry["n"] < RETRY_MAX
                        else " · gibt auf (keine weiteren Versuche)") if tr else ""))
            changes["fail"][path] = entry
            commit()
            failed += 1
            if P:
                P.step(name)
            continue
        converted += 1
        heavy += rank > 0
        changes["ok"][final] = os.path.getmtime(final)
        changes["pend"][final] = None
        commit()
        size1 = os.path.getsize(final)
        log(f"✓ Umwandlung fertig: {os.path.basename(final)} ({size_de(size0)} → {size_de(size1)}, Dauer {hm(time.time() - t0)})"
            + (f" · Original: {rel(backup)}" if backup else ""))
        if count:
            count("conv_" + plan["kind"])
            count("bytes_before", size0)
            count("bytes_after", size1)
        if P:
            P.step(name)
    publish()
    run.idle = not jobs
    if P:
        P.done(f"{converted} Dateien umgewandelt" + (f", {failed} fehlgeschlagen" if failed else "") if converted or failed else "wartet",
               quiet=not (converted or failed))
    if converted and api:
        api("/Library/Refresh", "POST")
    return converted


run.last = None
run.idle = False  # True: looked at everything, nothing is waiting
run.scanned = 0.0
run.freed = 0.0


def self_check():
    assert hm(6600) == "1 Std. 50 Min." and hm(40) == "40 Sek." and hm(3600) == "1 Std." and size_de(2.5e9) == "2.5 GB" and size_de(5e8) == "500 MB"
    ticks = []  # ffmpeg progress lines -> fractions (a fake "ffmpeg" that prints three progress lines)
    run_ffmpeg([sys.executable, "-c", "print('out_time_us=N/A');print('out_time_us=2500000');print('out_time_ms=10000000')"], 20, 10.0, ticks.append)
    assert ticks == [0.25, 1.0], ticks
    try:
        run_ffmpeg([sys.executable, "-c", "import sys;sys.stderr.write('boom');sys.exit(3)"], 20, 10.0)
        assert False
    except RuntimeError as e:
        assert str(e) == "boom", e
    assert SAMPLE_RE.search("unfired-rush-x265.mkv-sample.mp4") and SAMPLE_RE.search("movie-sample.mkv") and not SAMPLE_RE.search("samples of love.mkv")
    def d(*lines, ext=".mkv", dur="Duration: 01:00:00.00, start: 0.0"):
        text = "Input #0, x, from 'f':\n  " + dur + "\n" + "\n".join(f"  Stream #0:{i}: {l}" for i, l in enumerate(lines))
        return decide(parse_probe(text), ext)
    H264 = "Video: h264 (High), yuv420p(tv, bt709, progressive), 1920x1080 [SAR 1:1 DAR 16:9], 24 fps"
    HEVC10 = "Video: hevc (Main 10), yuv420p10le(tv, bt2020nc/bt2020/smpte2084), 3840x2160, 24 fps"
    AAC = "Audio: aac (LC), 48000 Hz, stereo, fltp (default)"
    DTS = "Audio: dts (DTS-HD MA), 48000 Hz, 5.1(side), s32p (24 bit) (default)"
    # mkv, H.264 + AAC: nothing to do
    assert d(H264, AAC)["kind"] == "none"
    # same in mp4: lossless remux only
    assert d(H264, AAC, ext=".mp4")["kind"] == "remux"
    # HEVC 10-bit HDR copied, DTS 5.1 default -> E-AC3 640k added first and default, DTS kept after it
    p = d(HEVC10, DTS)
    assert p["kind"] == "audio" and [o["act"] for o in p["out"]] == ["copy", "new", "copy"], p
    assert p["out"][1]["codec"] == "eac3" and p["out"][1]["ch"] == 6 and p["out"][2].get("clear_default")
    # stereo DTS -> AAC 256k
    assert d(H264, "Audio: dts, 48000 Hz, stereo, s16 (default)")["out"][1]["codec"] == "aac"
    # XviD in AVI with mp3 -> video re-encode, audio fine
    p = d("Video: mpeg4 (Advanced Simple Profile), yuv420p, 720x400 [SAR 1:1 DAR 9:5], 25 fps", "Audio: mp3, 48000 Hz, stereo, fltp, 128 kb/s", ext=".avi")
    assert p["kind"] == "video" and p["out"][0]["act"] == "hevc" and [o["act"] for o in p["out"]] == ["hevc", "copy"]
    # AV1 and 10-bit H.264 are re-encoded, 8-bit HEVC is copied
    assert d("Video: av1 (libdav1d) (Main), yuv420p(tv), 1920x1080", AAC)["kind"] == "video"
    assert d("Video: h264 (High 10), yuv420p10le(tv), 1920x1080", AAC)["kind"] == "video"
    assert d("Video: hevc (Main), yuv420p(tv), 1920x1080", AAC)["kind"] == "none"
    assert d("Video: h264 (High 4:2:2), yuv422p10le(tv), 1920x1080", AAC)["kind"] == "video"
    # mov_text -> srt (remux), PGS stays, cover art is copied, data stream dropped
    p = d(H264, AAC, "Subtitle: mov_text (tx3g / 0x67337874) (default)", "Data: bin_data (tmcd / 0x64636D74)", ext=".mp4")
    assert [o["act"] for o in p["out"]] == ["copy", "copy", "srt"], p
    p = d(H264, AAC, "Subtitle: hdmv_pgs_subtitle", "Video: mjpeg (Baseline), yuvj420p(pc), 600x900 (attached pic)")
    assert p["kind"] == "none" and len(p["out"]) == 4
    # an mkv holding an unmuxable subtitle that gets dropped counts as a change; odd sizes get a scale filter
    assert d(H264, AAC, "Subtitle: eia_608")["kind"] == "remux"
    cmd = build_cmd("ffmpeg", "a.avi", "b.mkv", d("Video: mpeg4 (Simple Profile), yuv420p, 853x479", AAC, ext=".avi"))
    assert "scale=trunc(iw/2)*2:trunc(ih/2)*2" in cmd and "libx265" in cmd and cmd[-1] == "b.mkv"
    # HEVC 12 bit is re-encoded with room for its dense source; 4K faster; a track that got lost is noticed
    def job(*lines, ext=".mkv"):
        text = "Input #0, x, from 'f':\n  Duration: 01:00:00.00, start: 0.0, bitrate: 900 kb/s\n" + "\n".join(f"  Stream #0:{i}: {l}" for i, l in enumerate(lines))
        i = parse_probe(text)
        return i, decide(i, ext)
    H12, FORCED = "Video: hevc (Rext), yuv420p12le(tv, bt709), 1280x720, 600 kb/s, 24 fps", "Subtitle: subrip (forced)"
    i12, p12 = job(H12, AAC, FORCED, "Attachment: ttf")
    c12 = build_cmd("ffmpeg", "a", "b", p12)
    assert p12["kind"] == "video" and "yuv420p10le" in c12 and c12[c12.index("-preset:0") + 1] == "medium" and "vbv-maxrate=2400:" in " ".join(c12), c12
    H12K = "Video: hevc (Rext), yuv420p12le(tv, bt2020nc/bt2020/smpte2084), 3840x2160, 6158 kb/s, 60 fps"
    assert job(H12K, AAC)[1]["out"][0]["preset"] == "medium"
    assert "vbv-maxrate=750:" in " ".join(build_cmd("ffmpeg", "a", "b", job("Video: mpeg4, yuv420p, 720x400, 600 kb/s, 25 fps", AAC)[1]))
    N10 = "Video: hevc (Main 10), yuv420p10le(tv), 1280x720"
    assert verify(i12, p12, job(N10, AAC, FORCED, "Attachment: ttf")[0]) == ""
    for lost in ((N10, AAC, "Subtitle: subrip", "Attachment: ttf"), (N10, AAC, FORCED, FORCED.replace("Subtitle: subrip", "Data: bin"))):
        assert verify(i12, p12, job(*lost)[0]) == "Spuren weichen ab"
    assert "HDR" in verify(*job(H12K, AAC), job(N10, AAC)[0]) and verify(*job(H12K, AAC), job(HEVC10, AAC)[0]) == ""
    iv, pv = job(H12, DTS, "Subtitle: eia_608")
    assert verify(iv, pv, job(N10, "Audio: eac3, 48000 Hz, 5.1(side), fltp, 640 kb/s (default)", DTS.replace(" (default)", ""))[0]) == ""
    ix, px = job("Video: mpeg4, yuv420p, 720x576", "Subtitle: xsub", ext=".divx")
    assert [o["act"] for o in px["out"]] == ["hevc", "dvdsub"] and "dvdsub" in build_cmd("ffmpeg", "a", "b", px)
    assert verify(ix, px, job(N10, "Subtitle: dvd_subtitle (dvdsub), 640x480")[0]) == ""
    # a cover stays a cover: also one that an older version copied as a second film track; saved to a file it is attached
    for mark in (" (attached pic)", ""):
        ic, pc = job("Video: hevc (Main), yuv420p(tv), 1280x720", "Video: png, rgb24(pc), 1080x608" + mark, AAC)
        assert pc["kind"] == "none" and ic["streams"][1]["cover"]
    pc["out"][1]["file"] = "c.png"
    cc = build_cmd("ffmpeg", "a", "b", pc)
    assert "0:1" not in cc and cc[cc.index("-attach") + 1] == "c.png" and "-metadata:s:2" in cc and cc[cc.index("-c:1") + 1] == "copy"
    assert job("Video: mjpeg, yuvj420p(pc), 640x480, 25 fps", AAC, ext=".avi")[1]["kind"] == "video"  # an old camera film
    # what stutters while watching comes before what only saves space
    big = job(H264.replace("1920x1080", "1920x1080, 9000 kb/s"), AAC)[0]
    todo = [(2, "a", 0, big, shrink(big, decide(big, ".mkv"))), (2, "b", 0, *job("Video: mpeg4, yuv420p, 720x576", AAC)), (2, "z", 0, i12, p12), (0, "q", 0, *job(H264, ext=".mp4"))]
    assert [t[1] for t in sorted(todo, key=order)] == ["q", "z", "b", "a"]
    # shrinking: only big SDR H.264; every track stays, PCM becomes FLAC
    def small(*lines, kb=9000):
        text = f"Input #0, x, from 'f':\n  Duration: 01:00:00.00, start: 0.0, bitrate: {kb} kb/s\n" + "\n".join(f"  Stream #0:{i}: {l}" for i, l in enumerate(lines))
        info = parse_probe(text)
        return info, shrink(info, decide(info, ".mkv"))
    PCM, SUB = "Audio: pcm_s16be, 48000 Hz, stereo, s16, 1536 kb/s", "Subtitle: hdmv_pgs_subtitle (forced)"
    src, p = small(H264, AAC, PCM.replace("Audio", "Audio", 1), SUB, "Attachment: ttf")
    assert p["shrink"] and [o["act"] for o in p["out"]] == ["hevc", "copy", "flac", "copy", "copy"], p
    cmd = build_cmd("ffmpeg", "a.mkv", "b.mkv", p)
    assert cmd[cmd.index("-crf:0") + 1] == SHRINK_CRF and cmd[cmd.index("-c:2") + 1] == "flac" and "passthrough" in cmd
    assert small(H264, AAC, kb=2500)[1] is None and small(H264, PCM, PCM, AAC, kb=5500)[1] is None  # the sound is big, not the picture
    assert small("Video: hevc (Main), yuv420p(tv), 1920x1080", AAC)[1] is None and small(HEVC10, AAC)[1] is None
    assert small(H264.replace("progressive", "top first"), AAC)[1] is None and small(H264, AAC, "Subtitle: eia_608")[1] is None
    X265, FLAC = "Video: hevc (Main 10), yuv420p10le(tv), 1920x1080", "Audio: flac, 48000 Hz, stereo, s16"
    good = small(X265, AAC, FLAC, SUB, "Attachment: ttf")[0]
    assert verify(src, p, good) == "" and covered(src, good) == ""
    for bad in ((X265, AAC, FLAC, SUB), (X265, AAC, FLAC, SUB.replace(" (forced)", ""), "Attachment: ttf"), (X265, FLAC, AAC, SUB, "Attachment: ttf")):
        assert verify(src, p, small(*bad)[0]), bad
    assert "fehlt" in covered(src, small(X265, AAC, SUB, "Attachment: ttf")[0]) and "Schriften" in covered(src, small(X265, AAC, FLAC, SUB)[0])
    assert "Bild" in covered(src, small(X265.replace("1920x1080", "1280x720"), AAC, FLAC, SUB, "Attachment: ttf")[0])
    jobs = [(2, "a", 0, {"kbps": 1}, {}), (2, "b", 0, {"kbps": 5}, {"shrink": True}), (2, "c", 0, {"kbps": 9}, {"shrink": True}), (0, "d", 0, {"kbps": 1}, {})]
    assert [j[1] for j in sorted(jobs, key=order)] == ["d", "a", "c", "b"]
    # probe parsing details
    assert channels_of(", 48000 Hz, 7.1, s32") == 8 and channels_of(", 44100 Hz, mono, fltp") == 1
    assert parse_probe("  Duration: 01:42:03.50, start: 0")["duration"] == 6123.5
    assert parse_probe("  Stream #0:0[0x100]: Video: mpeg2video (Main), yuv420p(tv, top first), 720x576")["streams"][0]["interlaced"]
    assert verify({"duration": 100.0}, {"kind": "remux", "out": [{"type": "video", "act": "copy"}]},
                  {"duration": 100.4, "streams": [{"type": "video", "codec": "h264", "rest": ""}]}) == ""
    # night window: "23-7" wraps midnight, "immer" and "5-5" are always open, junk is refused
    assert parse_hours("23-7") == (23, 7) and parse_hours(" 8 - 17 ") == (8, 17) and parse_hours("immer") is None and parse_hours("5-5") is None
    assert parse_hours("23:00-07:00") == (23, 7)
    for bad in ("", "abc", "25-3", "7"):
        try:
            parse_hours(bad)
            assert False, bad
        except ValueError:
            pass
    assert [in_window((23, 7), h) for h in (22, 23, 0, 6, 7, 12)] == [False, True, True, True, False, False]
    assert in_window((8, 17), 8) and not in_window((8, 17), 17) and in_window(None, 13)
    # local hour: UTC noon is 13 or 14 in Berlin; an unknown zone falls back to UTC instead of failing
    noon = 1767268800  # 2026-01-01 12:00:00 UTC
    old_tz, _TZ[0], old_log = os.environ.get("TZ"), None, _LOG[0]
    _LOG[0] = lambda m: None
    try:
        os.environ["TZ"] = "Nirgendwo/Unbekannt"
        assert local_hour(noon) == 12 and _TZ[0] is not None
        _TZ[0] = None
        os.environ["TZ"] = "UTC"
        assert local_hour(noon) == 12
    finally:
        _TZ[0], _LOG[0] = None, old_log
        _SAID.clear()
        os.environ.pop("TZ", None) if old_tz is None else os.environ.__setitem__("TZ", old_tz)
    # truncated source: the Evangelion case (header 1:40:59, file ends at 0:49:44) is refused, healthy and short files pass
    assert source_problem(6059, 0.0, {}) != "" and source_problem(6059, 2984.0, {}) != ""
    assert source_problem(6059, 6055.0, {}) == "" and source_problem(6059, None, {}) == "" and source_problem(60, 0.0, {}) == ""
    assert source_problem(2984, 2984.0, {"Original x.m2ts": 6059.0}) != "" and source_problem(2984, 2984.0, {"Jellyfin": 2990.0}) == ""
    assert source_problem(6059, 6059.0, {"Original": 2984.0}) == ""  # a shorter reference proves nothing
    # sibling originals: <lib>/.originale/<same folder>/<stem>.<ext>[.N]
    import tempfile as _t
    global DATA
    old_data, DATA = DATA, _t.mkdtemp()
    try:
        os.makedirs(os.path.join(DATA, "Filme", "A (2000)"))
        os.makedirs(os.path.join(DATA, "Filme", ".originale", "Filme", "A (2000)"))
        for f in ("a (2000).m2ts", "A (2000).mp4.1", "A (2000).nfo", "B.mkv"):
            open(os.path.join(DATA, "Filme", ".originale", "Filme", "A (2000)", f), "w").close()
        got = sibling_originals(os.path.join(DATA, "Filme", "A (2000)", "A (2000).mkv"), backup=False)
        assert sorted(os.path.basename(g) for g in got) == ["A (2000).mp4.1", "a (2000).m2ts"], got
    finally:
        DATA = old_data
    # swap: the film is never absent; hard link where possible, the old order where not; a failure keeps the original
    d = _t.mkdtemp()
    try:
        def mk(name, text):
            f = os.path.join(d, name)
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "w") as fh:
                fh.write(text)
            return f
        seen = []
        real_replace = os.replace
        for linkable in (True, False):
            old_link = os.link
            if not linkable:
                def no_link(a, b):
                    raise OSError(errno.EPERM, "no links")
                os.link = no_link
            try:
                path, tmp = mk("l/a.mkv", "OLD"), mk("w/a.mediafix.mkv", "NEW")
                backup = os.path.join(d, "o", "a%d.mkv" % linkable)
                os.makedirs(os.path.dirname(backup), exist_ok=True)
                assert swap(tmp, path, path, backup) is True
                assert open(path).read() == "NEW" and open(backup).read() == "OLD" and not os.path.exists(tmp)
                # replace fails: the original stays, no extra backup name is left behind
                path, tmp = mk("l/b.mkv", "OLD"), mk("w/b.mediafix.mkv", "NEW")
                backup = os.path.join(d, "o", "b%d.mkv" % linkable)
                os.replace = lambda a, b: (_ for _ in ()).throw(OSError(errno.EIO, "boom"))
                try:
                    swap(tmp, path, path, backup)
                    assert False
                except OSError:
                    pass
                finally:
                    os.replace = real_replace
                assert open(path).read() == "OLD" and not os.path.exists(backup) and os.path.exists(tmp)
            finally:
                os.link = old_link
        # new name: new file first, then the original aside; a failing second step removes nothing
        path, tmp = mk("l/c.avi", "OLD"), mk("w/c.mediafix.mkv", "NEW")
        final, backup = os.path.join(d, "l", "c.mkv"), os.path.join(d, "o", "c.avi")
        assert swap(tmp, path, final, backup) is True and open(final).read() == "NEW" and open(backup).read() == "OLD" and not os.path.exists(path)
        path, tmp = mk("l/e.avi", "OLD"), mk("w/e.mediafix.mkv", "NEW")
        final, backup = os.path.join(d, "l", "e.mkv"), os.path.join(d, "o", "e.avi")
        old_move, old_log, shutil.move = shutil.move, _LOG[0], lambda a, b: (_ for _ in ()).throw(OSError(errno.EIO, "boom"))
        _LOG[0] = seen.append
        try:
            assert swap(tmp, path, final, backup) is False
        finally:
            shutil.move, _LOG[0] = old_move, old_log
        assert open(path).read() == "OLD" and open(final).read() == "NEW" and seen and "Original konnte nicht beiseite" in seen[0]
        path, tmp = mk("l/f.avi", "OLD"), mk("w/f.mediafix.mkv", "NEW")
        mk("l/f.mkv", "OTHER")
        try:
            swap(tmp, path, os.path.join(d, "l", "f.mkv"), os.path.join(d, "o", "f.avi"))
            assert False
        except RuntimeError:
            pass
        assert open(os.path.join(d, "l", "f.mkv")).read() == "OTHER" and open(path).read() == "OLD"
        # leftovers of a killed conversion: only .mediafix.mkv older than an hour
        lib = os.path.join(d, "Lib")
        old, young, other = (mk("Lib/.originale/.work/" + n, "x") for n in ("a.mediafix.mkv", "b.mediafix.mkv", "c.txt"))
        os.utime(old, (time.time() - 7200,) * 2)
        os.utime(other, (time.time() - 7200,) * 2)
        quiet = lambda m: None
        assert clean_work([lib], log=quiet) == ["a.mediafix.mkv"] and os.path.exists(young) and os.path.exists(other)
        # original without film: reported, nothing moved
        mk("Lib/.originale/Lib/X (2000)/X (2000).mp4", "o")
        mk("Lib/.originale/Lib/Y (2001)/Y (2001).avi.1", "o")
        mk("Lib/Y (2001)/y (2001).mkv", "film")
        mk("Lib/.originale/Lib/Y (2001)/Y (2001).nfo", "o")
        assert orphans([lib], data=d) == [os.path.relpath(os.path.join(lib, ".originale", "Lib", "X (2000)", "X (2000).mp4"), d)], orphans([lib], data=d)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    # exclusive(): a running conversion keeps the other steps out (one log line), flags are not consumed by the caller
    lines = []
    with exclusive("Test", lines.append) as ok:
        assert ok and HOLD.is_set() and not BUSY.acquire(blocking=False)
    assert not HOLD.is_set() and BUSY.acquire(blocking=False)
    BUSY.release()
    with BUSY:
        with exclusive("Test", lines.append) as ok:
            assert not ok and HOLD.is_set()
    assert not HOLD.is_set() and len(lines) == 1 and "Umwandlung läuft" in lines[0]
    # a waiting step stays wanted: no NEW conversion starts after the running one (no starving), logged once; released when
    # it ran, when it raised, or when nobody renews it any more
    assert "Test" in WANT and holding()
    with BUSY:
        with exclusive("Test", lines.append) as ok:
            assert not ok
    assert len(lines) == 1, lines  # second pass: no second line
    with exclusive("Test", lines.append) as ok:
        assert ok
    assert not WANT and not holding()
    try:
        with BUSY:
            with exclusive("T2", lines.append) as ok:
                assert not ok
        with exclusive("T2", lines.append) as ok:
            raise ValueError("step failed")
    except ValueError:
        pass
    assert not WANT and not HOLD.is_set() and BUSY.acquire(blocking=False)
    BUSY.release()
    WANT["T3"] = time.time() - WANT_TTL - 1
    assert not holding()  # nobody renews it: no deadlock
    unwant("T3")
    WAKE.clear()
    # transient failures are retried later (24 h, 48 h, ..., at most RETRY_MAX), permanent ones stay remembered
    t_ = 1e9
    e1 = fail_entry(None, 5.0, True, t_)
    assert e1 == {"m": 5.0, "n": 1, "t": t_} and fail_blocks(e1, 5.0, t_ + 3600) and not fail_blocks(e1, 5.0, t_ + RETRY_AFTER + 1)
    assert not fail_blocks(e1, 6.0, t_) and fail_entry(e1, 5.0, True, t_ + 1)["n"] == 2 and fail_entry(e1, 6.0, True)["n"] == 1
    assert fail_blocks({"m": 5.0, "n": RETRY_MAX, "t": t_}, 5.0, t_ + 10 ** 9) and fail_blocks(5.0, 5.0) and not fail_blocks(5.0, 6.0)
    assert fail_entry(e1, 5.0, False) == 5.0
    assert is_transient(OSError(errno.ENOSPC, "x")) and is_transient(Transient("x")) and is_transient(RuntimeError("av: No space left on device"))
    assert not is_transient(RuntimeError("verify: duration 5 vs 10")) and not is_transient(OSError(errno.EACCES, "x"))
    quiet_, _LOG[0] = _LOG[0], (lambda m: None)  # the callbacks below fail on purpose
    try:
        run_ffmpeg([sys.executable, "-c", "import time;time.sleep(30)"], 1, 1.0, gate=lambda: 1 / 0, note=lambda m: 1 / 0, poll=0.2)
        assert False
    except Transient as e:  # timeout keeps working although gate/note raise; the process is gone (reaped), not left in CHILDREN
        assert "Zeitüberschreitung" in str(e) and not CHILDREN
    run_ffmpeg([sys.executable, "-c", "print('out_time_us=2500000')"], 20, 10.0, tick=lambda f: 1 / 0)  # tick raising does not fail the job
    assert not CHILDREN
    _LOG[0] = quiet_
    if hasattr(signal, "SIGKILL"):
        try:
            run_ffmpeg([sys.executable, "-c", "import os,signal;os.kill(os.getpid(),signal.SIGKILL)"], 20, 1.0)
            assert False
        except Transient:
            pass  # killed by a signal: not the file's fault
    # a swap killed between its two renames (film.mp4 + film.mkv): only a verified result of ours lets the original go aside
    exe_ = shutil.which("ffmpeg")
    if not exe_:
        try:
            import imageio_ffmpeg
            exe_ = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            exe_ = None
    if exe_:
        d = _t.mkdtemp()
        try:
            def make(name, secs, marker):
                out = os.path.join(d, name)
                subprocess.run([exe_, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=d={secs}:s=64x64:r=10", "-f", "lavfi", "-i",
                                f"sine=d={secs}", "-c:v", "mpeg4", "-c:a", "aac"] + (["-metadata", MARKER] if marker else []) + [out], check=True, timeout=120)
                return out
            # unmarked subtitles stay unmarked (ffmpeg marks the first of several), a forced one stays forced
            srt, marked = os.path.join(d, "s.srt"), os.path.join(d, "subs.mkv")
            with open(srt, "w") as f:
                f.write("1\n00:00:00,000 --> 00:00:01,000\nx\n")
            two = make("two.mkv", 3, False)
            subprocess.run([exe_, "-v", "error", "-y", "-i", two, "-i", srt, "-i", srt, "-map", "0", "-map", "1", "-map", "2", "-c", "copy", "-c:s", "srt",
                            "-disposition:2", "0", "-disposition:3", "forced", marked], check=True, timeout=120)
            inf = probe(exe_, marked)
            plan = decide(inf, ".avi")
            subprocess.run(build_cmd(exe_, marked, two, dict(plan, out=[dict(o, act="copy") for o in plan["out"]])), check=True, capture_output=True, timeout=120)
            assert [t[4:] for t in _tracks(probe(exe_, two)) if t[0] == "subtitle"] == [(False, False), (False, True)] == [t[4:] for t in _tracks(inf) if t[0] == "subtitle"]
            # a cut-off film: its header still names the full length, reading it finds the end
            whole, cut = make("whole.mkv", 150, False), os.path.join(d, "cut.mkv")
            with open(whole, "rb") as f, open(cut, "wb") as g:
                g.write(f.read(os.path.getsize(whole) // 2))
            assert covered(probe(exe_, whole), probe(exe_, cut)) == "" and examine(exe_, whole) == ""
            late = os.path.join(d, "late.mkv")  # a subtitle long after the picture makes the file longer, not broken
            with open(srt, "w") as f:
                f.write("1\n00:00:01,000 --> 00:00:02,000\nx\n\n2\n00:03:18,000 --> 00:03:20,000\ny\n")
            subprocess.run([exe_, "-v", "error", "-y", "-i", whole, "-i", srt, "-map", "0", "-map", "1", "-c", "copy", "-c:s", "srt", late], check=True, timeout=120)
            assert probe(exe_, late)["duration"] > 195 and examine(exe_, late) == "", (probe(exe_, late)["duration"], examine(exe_, late))
            assert re.fullmatch(r"Bricht nach .* ab, sollte .* lang sein", examine(exe_, cut)) and 50 < read_reach(exe_, cut) < 100
            real_popen = subprocess.Popen
            subprocess.Popen = lambda cmd, **k: real_popen([sys.executable, "-c", "import time;time.sleep(60)"], **k)
            try:
                t0 = time.time()
                assert read_reach(exe_, cut, stop=lambda: True, poll=.05) is None and time.time() - t0 < 20 and not READERS  # somebody watches: ended, no verdict
            finally:
                subprocess.Popen = real_popen
            lib, old_libs, old_age, old_data = os.path.join(d, "Lib2"), list(LIBRARIES), MIN_AGE, DATA
            LIBRARIES[:], globals()["MIN_AGE"], DATA = [lib], -1, d
            try:
                os.makedirs(os.path.join(lib, "A"))
                bad_, junk = os.path.join(lib, "A", "a.mkv"), os.path.join(lib, "A", "b.mkv")
                shutil.move(cut, bad_)
                with open(junk, "wb") as f:
                    f.write(b"x" * 5000)
                disk_, said_, waits_ = [{}], [], []
                go = lambda busy=lambda: None: check_videos(exe_, "s", lambda p, x: json.loads(json.dumps(disk_[0])), lambda p, o: disk_.__setitem__(0, o),  # noqa: E731
                                                            said_.append, busy, lambda s: waits_.append(s) or s == 60)
                go(lambda: "es wird ein Video geschaut")
                assert waits_ == [60] and not disk_[0]  # busy: nothing is read
                go()
                assert len(said_) == 2 and set(broken("s", lambda p, x: disk_[0])[0]) == {bad_, junk} and broken("s", lambda p, x: disk_[0])[0][junk] == "Lässt sich nicht öffnen", said_
                waits_.clear()
                go()
                assert not waits_ and len(said_) == 2  # unchanged: not read again
                shutil.copy(whole, bad_)
                assert set(broken("s", lambda p, x: disk_[0])[0]) == {junk}  # replaced: the old finding is gone at once
                go()
                assert disk_[0][bad_][2] == "" and len(said_) == 2 and os.path.getsize(junk) == 5000
                # free_originals: a complete-looking but cut film does not cost the original
                stored = os.path.join(lib, ".originale", "Lib2", "A", "a.mkv")
                os.makedirs(os.path.dirname(stored))
                shutil.copy(whole, stored)
                with open(whole, "rb") as f, open(bad_, "wb") as g:
                    g.write(f.read(os.path.getsize(whole) // 2))
                later = time.time() + (FREE_DAYS + 1) * 86400
                assert free_originals(exe_, lambda m: None, later)[0] == 0 and os.path.exists(stored)
                shutil.copy(whole, bad_)
                assert free_originals(exe_, lambda m: None, later)[0] == 1 and not os.path.exists(stored) and os.path.exists(bad_)
            finally:
                LIBRARIES[:] = old_libs
                globals()["MIN_AGE"], DATA = old_age, old_data
            store = os.path.join(d, "store")
            src = make("film.mp4", 3, False)
            inf = probe(exe_, src)
            mkv = make("film.mkv", 3, True)
            bk = finish_leftover(exe_, src, mkv, inf, {}, store)
            assert bk and not os.path.exists(src) and os.path.exists(bk) and os.path.exists(mkv), bk  # marker + verifies: original aside
            src = make("film.mp4", 3, False)
            plain, short = make("film.mkv", 3, False), None
            assert finish_leftover(exe_, src, plain, inf, {}, store) is False and os.path.exists(src)  # nothing says it is ours: both stay
            assert finish_leftover(exe_, src, plain, inf, {plain: src}, store) and not os.path.exists(src)  # the state says so
            src = make("film.mp4", 3, False)
            short = make("film.mkv", 1, True)
            assert finish_leftover(exe_, src, short, inf, {short: src}, store) is False and os.path.exists(src) and os.path.exists(short)  # cut short
        finally:
            shutil.rmtree(d, ignore_errors=True)
    else:
        print("mediafix.self_check: leftover-swap test skipped (no ffmpeg)")
    # state: a key renamed by tidy_once while we work survives; our own entries are added to the file's current content
    d = _t.mkdtemp()
    old_libs, LIBRARIES[:] = list(LIBRARIES), [os.path.join(d, "Lib")]
    try:
        f = os.path.join(d, "Lib", "x.avi")
        os.makedirs(os.path.dirname(f))
        open(f, "wb").write(b"x")
        os.utime(f, (time.time() - 7200,) * 2)
        disk, calls = [{"other": 1, SEEN_KEY: {"ok": {"/old/a.mkv": 1.0}, "fail": {}}}], [0]
        def lj(p, default):
            calls[0] += 1
            if calls[0] == 2:  # tidy_once renamed the key between our load and our save
                disk[0] = {"other": 1, SEEN_KEY: {"ok": {"/new/a.mkv": 1.0}, "fail": {}}}
            return json.loads(json.dumps(disk[0]))
        def sj(p, o):
            disk[0] = o
        run.scanned = time.time()
        run(lambda m: None, "state", lj, sj, [sys.executable, sys.executable], (-1, -1))
        mine = disk[0][SEEN_KEY]
        assert "/new/a.mkv" in mine["ok"] and "/old/a.mkv" not in mine["ok"] and disk[0]["other"] == 1, disk[0]
        assert f in mine["ok"] or f in mine["fail"], mine
    finally:
        LIBRARIES[:] = old_libs
        shutil.rmtree(d, ignore_errors=True)
    # stopping and resuming a running process (POSIX only): the stopped time does not count against the timeout
    if hasattr(signal, "SIGSTOP"):
        flips, gate_open = [], [True]
        gate = lambda: gate_open[0]
        t0 = time.time()
        threading.Timer(0.5, lambda: gate_open.__setitem__(0, False)).start()
        threading.Timer(2.5, lambda: gate_open.__setitem__(0, True)).start()
        run_ffmpeg([sys.executable, "-c", "import time;e=time.process_time()+1.0;exec('while time.process_time()<e: pass')"], 3, 1.0, gate=gate, note=flips.append, poll=0.2)
        assert time.time() - t0 > 2.8 and len(flips) == 2, (time.time() - t0, flips)  # 1 s of CPU work took >2.8 s (stopped in between), timeout 3 s not hit
