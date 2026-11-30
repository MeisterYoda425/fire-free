"""
AV1 videos show sound but a black picture in Moonfin on the Fire TV 4K Max (its AV1 decoder falls far behind in
tunneled playback). This converts every AV1 video in the libraries to HEVC, which the Fire TV decodes reliably:
only the picture is re-encoded (x265 CRF 20), sound, subtitles, chapters and other tracks are copied unchanged.
The original moves to /data/AV1-Originale/<same path> (outside every library), so nothing is lost.
Called by trailers.py on every pass; a file is probed once (remembered by path + mtime).
"""
import os
import re
import shutil
import subprocess

# not /data/Musikvideos: musicvideos.py replaces its AV1 files itself (by VP9 downloads), in a parallel thread
LIBRARIES = ["/data/Filme", "/data/Serien"]
BACKUP = "/data/AV1-Originale"
VIDEO = (".mkv", ".mp4", ".m4v", ".webm", ".avi", ".mov")


def codec_of(probe):
    """Codec of the first video stream in ffmpeg's probe output ('' if none); cover pictures count too, so the
    first match is the main video (ffmpeg lists it first)."""
    m = re.search(r"Stream #\S+?(?:\[[^\]]*\])?(?:\([^)]*\))?: Video: (\w+)", probe)
    return m.group(1) if m else ""


def video_codec(exe, path):
    r = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True, text=True, timeout=120)
    return codec_of(r.stderr)


def convert(exe, path, owner):
    """AV1 -> HEVC in place; the original goes to BACKUP. Returns the backup path."""
    root, ext = os.path.splitext(path)
    out_ext = ".mkv" if ext.lower() in (".webm", ".avi") else ext  # containers that cannot carry HEVC become mkv
    # work file outside every library (same dataset, so the final move is a rename): in the series folder Jellyfin
    # took the half-written file for an extra episode
    work = os.path.join(BACKUP, ".work")
    os.makedirs(work, exist_ok=True)
    tmp = os.path.join(work, os.path.basename(root) + ".hevc" + out_ext)
    cmd = [exe, "-hide_banner", "-y", "-i", path, "-map", "0", "-c", "copy",
           "-c:v", "libx265", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-tag:v", "hvc1",
           "-x265-params", "log-level=error", tmp]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=6 * 3600)
    if r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) < 1024:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError((r.stderr or "").strip().splitlines()[-1:] or "ffmpeg failed")
    backup = os.path.join(BACKUP, os.path.relpath(path, "/data"))
    os.makedirs(os.path.dirname(backup), exist_ok=True)
    shutil.move(path, backup)  # same dataset: a rename, instant
    final = root + out_ext
    os.replace(tmp, final)
    try:
        os.chown(final, *owner)
    except OSError:
        pass
    return backup


def run(log, state_path, load_json, save_json, ffmpeg, owner, api=None):
    """Probe new/changed videos, convert the AV1 ones. Returns how many were converted."""
    exe = ffmpeg[1] if len(ffmpeg) > 1 else "ffmpeg"
    seen = load_json(state_path, {})  # path -> mtime of a file already known not to be AV1 (or converted)
    converted = 0
    for lib in LIBRARIES:
        for d, _, files in os.walk(lib):
            for f in files:
                path = os.path.join(d, f)
                if not f.lower().endswith(VIDEO) or ".part" in f or ".hevc." in f or "-trailer" in f or f == "trailer.mp4":
                    continue
                try:
                    m = os.path.getmtime(path)
                except OSError:
                    continue
                if seen.get(path) == m:
                    continue
                codec = video_codec(exe, path)
                if codec == "av1":
                    try:
                        backup = convert(exe, path, owner)
                        converted += 1
                        log(f"av1  {os.path.relpath(path, '/data')} -> HEVC (original: {os.path.relpath(backup, '/data')})")
                    except Exception as e:
                        log(f"fail av1 {os.path.relpath(path, '/data')}: {e}")
                        continue
                    path = os.path.splitext(path)[0] + (".mkv" if os.path.splitext(path)[1].lower() in (".webm", ".avi") else os.path.splitext(path)[1])
                    m = os.path.getmtime(path)
                seen[path] = m
                save_json(state_path, seen)
    if converted and api:
        api("/Library/Refresh", "POST")
    return converted


def self_check():
    assert codec_of("  Stream #0:0(jpn): Video: av1 (libdav1d) (Main), yuv420p(tv), 1440x1080") == "av1"
    assert codec_of("  Stream #0:0[0x1](und): Video: hevc (Main 10), yuv420p10le, 3840x2160") == "hevc"
    assert codec_of("  Stream #0:1: Audio: aac") == ""
