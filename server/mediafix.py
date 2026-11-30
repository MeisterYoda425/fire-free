"""
Makes every video in the libraries uniform and direct-playable on all clients (Fire TV 4K Max, Android, Windows, web):
  container  MKV everywhere (remux is lossless)
  video      COPY H.264 (8-bit 4:2:0) and HEVC (8/10-bit 4:2:0, HDR/DV metadata kept); everything else (MPEG-4/XviD, MPEG-2,
             VC-1, VP9, AV1, H.264 10-bit/4:2:2 ...) -> HEVC 10-bit (x265 slow, CRF 18); AV1 always (Fire TV decoder fails)
  audio      every original track is kept; when the default track's codec is not Fire-TV-safe, a compatible track (same
             language) is added in front and made default: E-AC3 640k for multichannel, AAC 256k for stereo
  subtitles  copied; mov_text -> srt; PGS/VobSub stay as they are (some clients transcode them, see report)
  chapters / attachments (ASS fonts) / metadata are copied.
The original moves to /data/Originale/<same path> (outside every library), the work file lives in /data/Originale/.work
(same dataset, so the final swap is a rename). Called by trailers.py on every pass (replaces av1fix); a file is probed
once (remembered by path + mtime). Music videos (/data/Musikvideos) belong to musicvideos.py and are never touched.
"""
import os
import re
import shutil
import subprocess
import time

DATA = "/data"
LIBRARIES = [DATA + "/Filme", DATA + "/Serien"]  # not Musikvideos (musicvideos.py)
BACKUP = DATA + "/Originale"
VIDEO = (".mkv", ".mp4", ".m4v", ".webm", ".avi", ".mov", ".m2ts", ".ts", ".wmv", ".mpg", ".mpeg", ".flv", ".divx")
MAX_PER_RUN = 3  # heavy jobs (re-encode / audio) per call; trailers.py joins this thread, so a long queue must not block it
BACKUP_REMUX_ONLY = True  # keep the original after a lossless remux too (False: delete it, saves ~the whole library size)
MIN_AGE = 3600  # seconds; younger files are probably still being downloaded / moved
CRF, PRESET = "18", "slow"
CAP_FACTOR = 1.25  # re-encoded video may use at most this x the source bitrate (stops CRF 18 inflating low-bitrate sources; None = off)

COMPAT_AUDIO = {"aac", "ac3", "eac3", "mp3", "opus", "flac", "vorbis"}  # decoded natively on Fire TV / Android / PC / web
SUB_TO_SRT = {"mov_text", "text", "microdvd", "subviewer", "subviewer1", "sami", "realtext", "jacosub", "mpl2", "pjs", "vplayer", "stl"}
SUB_DROP = {"eia_608", "dvb_teletext", "cc_dec", "arib_caption", "bin_data"}  # MKV cannot carry these
IMAGE_SUBS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"}
SEEN_KEY = "mediafix-v1"  # av1fix's old path->mtime entries sit in the same file; they are ignored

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
            s["hdr"] = "smpte2084" in rest or "arib-std-b67" in rest
            s["interlaced"] = bool(re.search(r"(top|bottom)( coded)? first", rest))
        elif kind == "audio":
            s["channels"] = channels_of(rest)
        streams.append(s)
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
    reasons, vids, auds, subs, atts = [], [], [], [], []
    for s in st:
        if s["type"] == "video":
            if s["cover"]:
                vids.append({"src": s["idx"], "type": "video", "act": "copy", "cover": True})
            elif video_ok(s):
                vids.append({"src": s["idx"], "type": "video", "act": "copy", "codec": s["codec"], "hdr": s["hdr"]})
            else:
                vids.append({"src": s["idx"], "type": "video", "act": "hevc", "hdr": s["hdr"], "codec": s["codec"],
                             "w": s["w"], "h": s["h"], "interlaced": s["interlaced"],
                             "kbps": s["kbps"] or info.get("kbps", 0)})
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
    out += auds + subs + atts
    if any(v["act"] == "hevc" for v in vids):
        kind = "video"
    elif kind == "none" and (ext != ".mkv" or any(x["act"] == "srt" for x in subs) or len(out) != len(
            [s for s in st if s["type"] in ("video", "audio", "subtitle", "attachment")])):
        kind = "remux"
        if ext != ".mkv":
            reasons.append(f"container {ext} -> mkv")
    elif kind != "none" and ext != ".mkv":
        reasons.append(f"container {ext} -> mkv")
    return {"kind": kind, "out": out, "reasons": reasons}


def vbv(o):
    """x265 params capping the bitrate at CAP_FACTOR x the source's (when known)."""
    if not CAP_FACTOR or not o.get("kbps"):
        return ""
    cap = int(o["kbps"] * CAP_FACTOR)
    return f":vbv-maxrate={cap}:vbv-bufsize={2 * cap}"


def build_cmd(exe, src, dst, plan):
    cmd = [exe, "-hide_banner", "-y", "-fflags", "+genpts", "-i", src]
    for o in plan["out"]:
        cmd += ["-map", f"0:{o['src']}"]
    cmd += ["-map_chapters", "0", "-map_metadata", "0"]
    for i, o in enumerate(plan["out"]):
        t, a = o["type"], o["act"]
        if a == "hevc":
            cmd += [f"-c:{i}", "libx265", f"-preset:{i}", PRESET, f"-crf:{i}", CRF, f"-pix_fmt:{i}", "yuv420p10le",
                    f"-x265-params:{i}", "log-level=error" + vbv(o)]
            vf = []
            if o.get("interlaced"):
                vf.append("yadif=0:-1:1")
            if o["w"] % 2 or o["h"] % 2:
                vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
            if vf:
                cmd += [f"-filter:{i}", ",".join(vf)]
        elif a == "new":
            cmd += [f"-c:{i}", o["codec"], f"-b:{i}", o["br"], f"-ac:{i}", str(o["ch"]), f"-metadata:s:{i}", f"title={o['title']} (compat)",
                    f"-disposition:{i}", "+default"]
        elif a == "srt":
            cmd += [f"-c:{i}", "srt"]
        else:
            cmd += [f"-c:{i}", "copy"]
            if t == "audio" and o.get("clear_default"):
                cmd += [f"-disposition:{i}", "-default"]
    return cmd + ["-f", "matroska", dst]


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
    return ""


# ---------- running ----------

def probe(exe, path):
    r = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True, text=True, errors="replace", timeout=300)
    return parse_probe(r.stderr)


def convert(exe, path, owner, plan, info):
    """Run the plan; original goes to BACKUP, result takes its place (.mkv). Returns (final path, backup path or '')."""
    root, ext = os.path.splitext(path)
    final = root + ".mkv"
    if final != path and os.path.exists(final):
        raise RuntimeError(f"{os.path.basename(final)} already exists")
    work = os.path.join(BACKUP, ".work")
    os.makedirs(work, exist_ok=True)
    tmp = os.path.join(work, os.path.basename(root) + ".mediafix.mkv")
    before = os.path.getmtime(path)
    cmd = build_cmd(exe, path, tmp, plan)
    if shutil.which("nice"):
        cmd = ["nice", "-n", "10"] + cmd  # Jellyfin streams / library scans come first
    # worst case 4K at 0.1x realtime; plus an hour
    timeout = int((info["duration"] or 3 * 3600) * 12 + 3600) if plan["kind"] == "video" else 6 * 3600
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
        if r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) < 1024:
            raise RuntimeError((r.stderr or "").strip().splitlines()[-1:] or "ffmpeg failed")
        bad = verify(info, plan, probe(exe, tmp))
        if bad:
            raise RuntimeError("verify: " + bad)
        if os.path.getmtime(path) != before:
            raise RuntimeError("source changed during conversion")
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    backup = os.path.join(BACKUP, os.path.relpath(path, DATA))
    os.makedirs(os.path.dirname(backup), exist_ok=True)
    n = 0
    while os.path.exists(backup):
        n += 1
        backup = os.path.join(BACKUP, os.path.relpath(path, DATA)) + f".{n}"
    shutil.move(path, backup)  # same dataset: a rename, instant
    try:
        os.replace(tmp, final)
    except OSError:
        shutil.move(backup, path)
        raise
    try:
        os.utime(final, (time.time(), before))  # keep the original date ("recently added" order)
        os.chown(final, *owner)
    except OSError:
        pass
    if plan["kind"] == "remux" and not BACKUP_REMUX_ONLY:
        os.remove(backup)
        backup = ""
    return final, backup


RANK = {"remux": 0, "audio": 1, "video": 2}


def find_files():
    for lib in LIBRARIES:
        for d, dirs, files in os.walk(lib):
            dirs[:] = sorted(x for x in dirs if x.lower() != "trailers" and "trickplay" not in x.lower())
            for f in sorted(files):
                low = f.lower()
                if not low.endswith(VIDEO) or ".part" in low or ".mediafix." in low or "-trailer" in low or low.startswith("trailer."):
                    continue
                yield os.path.join(d, f)


def run(log, state_path, load_json, save_json, ffmpeg, owner, api=None):
    """Probe new/changed videos, fix the ones that need it (cheap ones first). Returns how many were converted."""
    exe = ffmpeg[1] if len(ffmpeg) > 1 else "ffmpeg"
    state = load_json(state_path, {})
    mine = state.setdefault(SEEN_KEY, {"ok": {}, "fail": {}})
    rel = lambda p: os.path.relpath(p, DATA)
    jobs = []
    for path in find_files():
        try:
            m = os.path.getmtime(path)
        except OSError:
            continue
        if mine["ok"].get(path) == m or mine["fail"].get(path) == m or time.time() - m < MIN_AGE:
            continue
        try:
            info = probe(exe, path)
            plan = decide(info, os.path.splitext(path)[1].lower())
        except Exception as e:
            log(f"fail probe {rel(path)}: {e}")
            mine["fail"][path] = m
            continue
        if plan["kind"] == "none":
            mine["ok"][path] = m
        else:
            jobs.append((RANK[plan["kind"]], path, m, info, plan))
    save_json(state_path, state)
    jobs.sort(key=lambda j: (j[0], j[1]))
    converted = 0
    for _, path, m, info, plan in jobs:
        if converted >= MAX_PER_RUN:
            break
        t0 = time.time()
        try:
            final, backup = convert(exe, path, owner, plan, info)
        except Exception as e:
            log(f"fail {plan['kind']} {rel(path)}: {e}")
            mine["fail"][path] = m
            save_json(state_path, state)
            continue
        converted += 1
        mine["ok"][final] = os.path.getmtime(final)
        save_json(state_path, state)
        log(f"{plan['kind']} {rel(path)} -> {rel(final)} ({'; '.join(plan['reasons']) or 'remux'}; {int(time.time() - t0)} s"
            + (f"; original: {rel(backup)})" if backup else ")"))
    if converted and api:
        api("/Library/Refresh", "POST")
    return converted


def self_check():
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
    # probe parsing details
    assert channels_of(", 48000 Hz, 7.1, s32") == 8 and channels_of(", 44100 Hz, mono, fltp") == 1
    assert parse_probe("  Duration: 01:42:03.50, start: 0")["duration"] == 6123.5
    assert parse_probe("  Stream #0:0[0x100]: Video: mpeg2video (Main), yuv420p(tv, top first), 720x576")["streams"][0]["interlaced"]
    assert verify({"duration": 100.0}, {"kind": "remux", "out": [{"type": "video", "act": "copy"}]},
                  {"duration": 100.4, "streams": [{"type": "video", "codec": "h264", "rest": ""}]}) == ""
