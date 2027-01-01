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
  STATUS_PASSWORD    unset: status page is read-only. Set: buttons on the page (pause, file first, renew trailer, Wächter)
  CONVERT_HOURS      "23-7" (default), "8-17" or "immer": when videos may be re-encoded (local time, TZ)
"""
import http.server
import base64
import calendar
import contextlib
import errno
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from collections import deque
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

import musicfix  # next to this file
import mediafix  # next to this file (replaces av1fix: every format, not only AV1)
import library_tidy  # next to this file
import movie_folders  # next to this file
import musicvideos
import mvremux  # next to this file (VP9 mp4 -> mkv, lossless)
import ffconfig  # next to this file (settings.ini, chosen folders, guard)
import freemusic  # next to this file (free concerts and albums)
import lyricsearch  # next to this file (GET /lyrics/search over the .lrc files)
import mixfind  # next to this file (mix playlists found automatically)
import watchdog  # next to this file (library counts, conversion lengths)
import appapi  # next to this file (/api/... for the apps, signed in with the user's Jellyfin token)
import beats  # next to this file (tempo, beats, key, audible part of every song)
import homeassistant  # next to this file (lamps, doorbell and more for the apps; light follows the film)
import karaoke  # next to this file (instrumental tracks on request)
import libcheck  # next to this file (covers, lyrics, duplicates, seasons; read only)
import platz  # next to this file (biggest films and series; read only)
import playlog  # next to this file (what ran when, per user)
import quotes  # next to this file (the scene for a quote, from the subtitles)
import stories  # next to this file (something to tell about every song)
import voice  # next to this file (the DJ's sentences as sound)

URL = os.environ.get("JELLYFIN_URL", "").rstrip("/")
KEY = os.environ.get("JELLYFIN_API_KEY", "")
MAX_H = 1080  # set_config() takes MAX_HEIGHT / INTERVAL_HOURS from the settings
INTERVAL = 24 * 3600.0
MIX_EVERY = 600  # s between two looks for new mix folders while the next pass is still far away
try:
    UID, GID = (int(x) for x in os.environ.get("OWNER", "568:568").split(":"))
except ValueError:
    UID, GID = -1, -1  # unreadable OWNER: new files keep the owner they get
HOME = os.environ.get("FF_HOME") or os.path.dirname(os.path.abspath(__file__))
REQUESTED = os.path.join(HOME, "trailers-requested.json")  # "Trailer neu suchen" while existing trailers are not replaced
FAILED = os.path.join(HOME, "failed-v3.json")  # items with no HD trailer in any source; retried after 7 days (v3: new sources, retry all)
THEMES_HQ = os.path.join(HOME, "themes-hq-v2.json")  # ids whose theme.mp3 came from the current pipeline (v2: replace all once)
RENEWED = os.path.join(HOME, "trailers-renewed-v6.json")  # ids whose trailer came from the current pipeline (replace all once)
CROPPED = os.path.join(HOME, "trailers-cropped-v2.json")  # trailer file -> mtime when it was checked for black bars
TRIMMED = os.path.join(HOME, "trailers-intro-cut.json")  # trailer file -> mtime after its channel intro was cut
MV_META = os.path.join(HOME, "musicvideos-meta-v3.json")  # music video files with original album cover, backdrop, full nfo (v2: MusicBrainz)
OUTRO = os.path.join(HOME, "trailers-outro-v1.json")  # trailer file -> mtime after its channel outro was cut
MV_STATE = os.path.join(HOME, "musicvideos-missing-v3.json")  # songs without an official 1080p video, retried after 60 days
THEMES_FAILED = os.path.join(HOME, "themes-failed.json")  # theme retries in their own file: the themes thread runs next to the trailers thread
AV1_STATE = os.path.join(HOME, "av1-checked.json")  # videos already checked for AV1 / converted to HEVC
SPLIT_FLAG = os.path.join(HOME, "playlists-split")  # exists: move playlist-only albums to their own library once
PLAYLIST_FLAG = os.path.join(HOME, "playlists-apply")  # exists: turn the music playlist folders into playlists once
TIDY_FLAG = os.path.join(HOME, "tidy-apply")  # exists: rename the libraries once on the next pass (library_tidy.py)
MVREMUX_FLAG = os.path.join(HOME, "musicvideos-remux")  # content "dry" (count only) or "apply": music videos VP9 mp4 -> mkv; stays for later passes
MVREMUX_UNDO = os.path.join(HOME, "musicvideos-remux-undo")  # exists: put the original mp4 files back (journal below)
MVREMUX_JOURNAL = os.path.join(HOME, "musicvideos-remux.jsonl")  # one line per swap, written before it
MVREMUX_USERDATA = os.path.join(HOME, "musicvideos-userdata.json")  # played/favourite/position of every user, saved before the first swap
WATCHDOG_STATE = os.path.join(HOME, "watchdog.json")  # last good item count per library, duration cache, open alarms
VIDEO_CHECK = os.path.join(HOME, "videos-geprueft.json")  # which videos were read to their end, and what was found
BACKUP_STATE = os.path.join(HOME, "sicherung.json")  # weekly Jellyfin backup: last try, last success, last problem
PAUSE_FILE = os.path.join(HOME, "convert-paused")  # exists: "Umwandlung pausieren" on the status page
RUN_NOW = os.path.join(HOME, "jetzt-starten")  # "Jetzt kompletten Durchlauf starten": survives the restart between passes
LYRICS_NOW = os.path.join(HOME, "jetzt-wortgenau")  # the same button for the word-lyrics run
mediafix.PAUSE_FILE = PAUSE_FILE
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
    """Write to a temp file, then rename: a crash leaves either the old or the new file, never a broken one. The temp name
    is unique per process and thread (several stages save the same state file), the data is on disk before the rename."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(obj, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def work_tmp(path, tag):
    """Temp file for re-encoding `path`: a hidden folder next to it (same dataset, so the final replace is a rename);
    a plain `x.mp4.crop.mp4` next to the trailer showed up in Jellyfin as an extra movie."""
    d = os.path.join(os.path.dirname(path), ".fft-work")
    os.makedirs(d, exist_ok=True)
    ign = os.path.join(d, ".ignore")
    if not os.path.exists(ign):
        open(ign, "w").close()
    return os.path.join(d, os.path.basename(path) + tag)


def search_query(item, extra=""):
    return f"ytsearch5:{item['Name']} {item.get('ProductionYear') or ''} official trailer{extra}"


LOG_LOCK = threading.Lock()  # stages run in parallel threads: one whole line per write, no interleaving


TESTING = [False]  # self_check at start: its made-up errors must not reach the log, the events or status.json


def log(msg):
    if TESTING[0]:
        return
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    with LOG_LOCK:
        try:
            print(line, flush=True)
        except UnicodeEncodeError:  # console without UTF-8 (local Windows): never let a symbol kill the service
            print(line.encode("ascii", "replace").decode(), flush=True)
        try:
            if os.path.exists(LOG) and os.path.getsize(LOG) > 2 << 20:  # keep it small: one old copy
                os.replace(LOG, LOG + ".1")
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    _note(msg)


def log_nowait(msg):
    """For the SIGTERM handler: never waits for LOG_LOCK (another thread may hold it while writing); no status events."""
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    got = LOG_LOCK.acquire(blocking=False)
    try:
        try:
            print(line, flush=True)
        except Exception:
            pass
        try:
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    finally:
        if got:
            LOG_LOCK.release()


# ---------- Fortschritt, Herzschlag, Status-Seite ----------
# Alles, was der Nutzer im TrueNAS-Log (und auf der Status-Seite) sieht: kurze deutsche Zeilen.
#   ▶ Start   … Fortschritt (höchstens einmal pro Minute)   ✓ fertig   ✂ geschnitten   ✗ Fehler   ♥ Herzschlag (alle 10 Min.)
DEBUG = bool(os.environ.get("DEBUG"))
STATUS_PORT = int(os.environ.get("STATUS_PORT", "8095"))
STATUS_FILE = os.path.join(HOME, "status.json")  # Summen über alle Läufe + letzte Ereignisse (überlebt Neustarts)
STARTED = time.time()
STATE_LOCK = threading.RLock()
STAGES = {}  # Anzeigename -> Progress (der letzte Stand jeder Stufe)
EVENTS = deque(maxlen=20)
ERRORS = deque(maxlen=10)
SESSION, TOTAL = {}, {}  # Zähler seit dem Start dieses Prozesses / über alle Läufe
STAGE_ORDER = ("Trailer", "Intros", "Outros", "Schwarze Ränder", "Titelmusik", "Musikvideos", "Musikvideos 4K", "Musik-Reparatur", "Mix-Playlists", "Umwandlung")
COUNTERS = [
    ("trailers", "Trailer geladen oder erneuert"), ("intros", "Intros abgeschnitten"), ("outros", "Outros abgeschnitten"),
    ("crops", "Schwarze Ränder entfernt"), ("themes", "Titelmusiken"), ("videos", "Musikvideos"),
    ("videos4k", "Musikvideos in 4K oder ersetzt"), ("conv_remux", "Dateien umgepackt"), ("conv_audio", "Dateien mit neuer Tonspur"),
    ("conv_video", "Dateien neu kodiert"), ("tracks", "Musikdateien repariert (Tags, Texte)"), ("playlists", "Playlists"),
]
_saved_at = [0.0]


def scrub(s):
    """Nothing sensitive on the status page or in the event list: no API key, no paths outside /data."""
    s = str(s)
    if KEY:
        s = s.replace(KEY, "***")
    s = re.sub(r"(?i)(api_?key|token)=\S+", r"\1=***", s)
    s = re.sub(r"\beyJ[\w.\-]{20,}", "***", s)  # keys of Home Assistant
    s = re.sub(r"\bAIza[\w-]{20,}|\bAQ\.[\w-]{20,}", "***", s)  # keys of Google
    return re.sub(r"(?<![\w.])/(?!data/)(?:[\w.\- ]+/)+", ".../", s)


def short(s, n=60):
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def fmt_eta(sec):
    """'1 Std. 50 Min.', '12 Min.', 'unter 1 Min.' (also used for durations)."""
    sec = int(sec)
    if sec < 60:
        return "unter 1 Min."
    m = (sec + 30) // 60
    if m < 60:
        return f"{m} Min."
    h, m = divmod(m, 60)
    if h >= 48:
        return f"{h // 24} Tage {h % 24} Std."
    return f"{h} Std." if m == 0 else f"{h} Std. {m} Min."


def fmt_dur(sec):
    return f"{int(sec)} Sek." if sec < 60 else fmt_eta(sec)


def err(stage, what, e, extra=""):
    """One line: '✗ <Stufe>: <was>: <warum>'. A traceback only with DEBUG=1."""
    lines = str(e).strip().splitlines()
    why = short(lines[0] if lines else type(e).__name__, 160)
    log(f"✗ {stage}: {short(what, 70)}: {why}{extra}")
    if DEBUG and isinstance(e, BaseException):
        log(traceback.format_exc())


def count(key, n=1):
    with STATE_LOCK:
        SESSION[key] = SESSION.get(key, 0) + n
        TOTAL[key] = TOTAL.get(key, 0) + n
    save_status()


def save_status(force=False):
    if TESTING[0]:  # the totals are not loaded yet: saving now would wipe them
        return
    if not force and time.time() - _saved_at[0] < 20:
        return
    _saved_at[0] = time.time()
    with STATE_LOCK:
        data = {"gesamt": dict(TOTAL), "ereignisse": list(EVENTS), "fehler": list(ERRORS)}
    try:
        save_json(STATUS_FILE, data)
    except OSError:
        pass


def load_status():
    """All-time totals from status.json; the first time (no file) a rough start from the existing state files."""
    d = load_json(STATUS_FILE, None)
    with STATE_LOCK:
        if isinstance(d, dict):
            TOTAL.update(d.get("gesamt") or {})
            EVENTS.extend((d.get("ereignisse") or [])[-20:])
            ERRORS.extend((d.get("fehler") or [])[-10:])
        else:
            TOTAL.update({"trailers": len(load_json(RENEWED, [])), "themes": len(load_json(THEMES_HQ, [])),
                          "videos": len(load_json(MV_META, []))})


def _note(msg):
    """Log lines that mark a result or a problem also land in the event list of the status page."""
    if not msg or not (msg[0] in "✓✗✂" or msg.startswith("fail")):
        return
    bad = msg[0] == "✗" or msg.startswith("fail")
    ev = {"t": int(time.time()), "text": scrub(msg)[:200]}
    with STATE_LOCK:
        EVENTS.append(ev)
        if bad:
            ERRORS.append(ev)
    save_status()


class Progress:
    """Progress of one stage: step() for counted items, begin()/fraction() for one long item (ffmpeg).
    Logs at most once per `every` seconds (0 = never from step), start/end lines always."""

    def __init__(self, name, total=None, what=None, every=60, clock=None, logf=None, track=True):
        self.name, self.total, self.every = name, total, every
        self.clock, self.logf = clock or time.time, logf or log
        self.t0 = self.last = self.upd = self.t_item = self.clock()
        self.cur, self.item, self.frac, self.status = 0, None, None, "läuft"
        if track:
            with STATE_LOCK:
                STAGES[name] = self
        if what is not None:
            self.logf(f"▶ {name}: {what}" + (f" ({total})" if total else ""))

    def eta(self):
        now = self.clock()
        if self.frac is not None:
            return (now - self.t_item) * (1 - self.frac) / self.frac if self.frac > 0.005 else None
        if self.total and self.cur and self.cur < self.total:
            return (now - self.t0) * (self.total - self.cur) / self.cur
        return None

    def line(self):
        if self.frac is not None:
            s = f"… {self.name} {short(self.item, 50)}: {int(self.frac * 100)} %"
        elif self.total:
            s = f"… {self.name} {self.cur}/{self.total} ({int(100 * self.cur / self.total)} %)"
            if self.item:
                s += f" · {short(self.item, 50)}"
        else:
            s = f"… {self.name} {self.cur}" + (f" · {short(self.item, 50)}" if self.item else "")
        e = self.eta()
        return s + (f" · noch ca. {fmt_eta(e)}" if e is not None else "")

    def _tick(self, every):
        now = self.clock()
        self.upd = now
        if every and now - self.last >= every:
            self.last = now
            self.logf(self.line())

    def step(self, item=None, n=1):
        self.cur += n
        self.frac = None
        if item is not None:
            self.item = item
        self._tick(self.every)

    def begin(self, item):
        """A long single item starts (its fraction() calls follow)."""
        self.item, self.frac = item, 0.0
        self.t_item = self.last = self.upd = self.clock()

    def fraction(self, f):
        self.frac = max(0.0, min(float(f), 1.0))
        self._tick(120)

    def done(self, summary, quiet=False):
        self.status = "fertig"
        self.frac = None
        self.upd = self.clock()
        if not quiet:
            self.logf(f"✓ {self.name} fertig: {summary} · Dauer {fmt_dur(self.upd - self.t0)}")

    def short(self):
        if self.frac is not None:
            return f"{self.name} {short(self.item, 30)} {int(self.frac * 100)} %"
        if self.total:
            return f"{self.name} {self.cur}/{self.total}"
        return "Musik-Reparatur (eigene Zeilen)" if self.name == "Musik-Reparatur" else self.name

    def snapshot(self, now):
        pct = self.frac if self.frac is not None else (self.cur / self.total if self.total else None)
        e = self.eta() if self.status == "läuft" else None
        return {"name": self.name, "status": self.status, "cur": self.cur, "total": self.total,
                "prozent": None if pct is None else round(100 * min(pct, 1.0), 1), "eta_s": None if e is None else int(e),
                "item": scrub(self.item) if self.item else None, "seit": int(self.t0), "aktualisiert": int(self.upd)}


def stage_start(name):
    Progress(name, None, logf=lambda m: None)  # plain "läuft" entry; a real Progress of the same name replaces it


def stage_end(name, ok=True):
    with STATE_LOCK:
        s = STAGES.get(name)
        if s and s.status == "läuft":
            s.status = "fertig" if ok else "Fehler"
            s.upd = time.time()


def reset_stages():
    """New pass: forget the finished stages of the last one (the conversion keeps running next to the passes)."""
    with STATE_LOCK:
        for k in [k for k, s in STAGES.items() if k != "Umwandlung" or s.status != "läuft"]:
            del STAGES[k]


def _order(s):
    return (STAGE_ORDER.index(s.name) if s.name in STAGE_ORDER else 99, s.name)


def heartbeat_text():
    with STATE_LOCK:
        parts = []
        for s in sorted(STAGES.values(), key=_order):
            if s.status == "läuft":
                parts.append(s.short())
            elif s.name in STAGE_ORDER:
                parts.append(f"{s.name} " + ("fertig" if s.status == "fertig" else "Fehler"))
    return "♥ läuft: " + " · ".join(parts) if parts else "♥ läuft: wartet auf den nächsten Durchlauf"


def heartbeat_loop(every=600, stop=None):
    """Ends only with the service (MEDIA_STOP), never for a restart attempt (that is RESTART, for the media loop)."""
    stop = stop or MEDIA_STOP
    while not stop.wait(every):
        log(heartbeat_text())


def status_snapshot(now=None, full=True):
    """Everything the status page shows (German labels; read-only). full=False (nobody signed in): nothing that names a title.
    Without a password there is nothing to sign in to: the page then shows its messages as always, but no lists."""
    now = now or time.time()
    shut = not full and controls_on()
    gb = lambda d: round((d.get("bytes_before", 0) - d.get("bytes_after", 0)) / 1e9, 1)
    wort = lyrics_progress(now)
    with STATE_LOCK:
        z = [{"key": k, "label": l, "sitzung": SESSION.get(k, 0), "gesamt": TOTAL.get(k, 0)} for k, l in COUNTERS]
        z.append({"key": "gb", "label": "Speicher durch Umwandlung gespart (GB)", "sitzung": gb(SESSION), "gesamt": gb(TOTAL)})
        steps = [s.snapshot(now) for s in sorted(STAGES.values(), key=_order)] + ([wort] if wort else [])
        return {"zeit": int(now), "gestartet": int(STARTED),
                "stufen": [dict(s, item=None) for s in steps] if shut else steps, "zaehler": z,
                "ereignisse": [] if shut else list(EVENTS)[::-1], "fehler": [] if shut else list(ERRORS)[::-1],
                "waechter": [] if shut else [{"art": n["art"], "id": n["id"] if controls_on() else None, "text": n["text"]} for n in watchdog.NOTICES],
                "steuerung": control_state(full), "einstellungen": settings_view(), "pruefungen": list(CHECKS),
                "hinweise": [] if shut else [scrub(x) for x in saved_config().errors],
                "geschichten": stories_view(), "stimme": voice_view(), "sicherung": backup_view(), "zuhause": HOUSE.view(),
                "mix": [dict(id=mediafix.job_id(x["pfad"]), name=x["name"], n=x["n"], grund=x["grund"], entscheidung=x["entscheidung"])
                        for x in mixfind.NOTICES] if full and controls_on() else []}


# ---------- Einstellungen (ffconfig.py) ----------
CHECKS = []  # first-run checks for the page: [{"ok", "text"}]
_SAVED = [None, None]  # ((mtime_ns, size) of settings.ini, Config read from it)
RISKY_AGAIN = "Wirklich einschalten? Das verändert Dateien oder braucht viel Platz und Rechenzeit."


AT_ONCE = ("homeassistant", "ha_filmlicht", "ha_musiklicht")  # these read settings.ini themselves: "off" must not wait for the next pass


def saved_config():
    """What settings.ini says now (it takes effect at the next pass; ffconfig.CUR is what runs)."""
    try:
        st = os.stat(os.path.join(ffconfig.HOME, ffconfig.INI))
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return ffconfig.CUR
    if _SAVED[0] != key:
        _SAVED[0], _SAVED[1] = key, ffconfig.load()
    return _SAVED[1]


def settings_view():
    s, c = saved_config(), ffconfig.CUR
    return [{"key": f[0], "gruppe": f[1], "name": f[2], "art": f[3], "risiko": f[6], "hilfe": f[7] + (backup_text() if f[0] == "sicherung" else QUOTES.view() if f[0] == "zitate" else takt_text() if f[0] == "takt" else ""), "wert": s.get(f[0]), "fest": f[0] in s.fixed,
             "spaeter": s.get(f[0]) != c.get(f[0]) and f[0] not in AT_ONCE} for f in ffconfig.FEATURES]


def playlog_settings(act, key, body):
    """Who the play log records (administrator, behind the status password)."""
    if not playlog.PATH[0]:
        return 503, "Das Hörprotokoll ist nicht bereit.", None
    try:
        names = {u["Id"]: u.get("Name") or "" for u in api("/Users")}
    except Exception:
        return 502, "Jellyfin antwortet gerade nicht.", None
    stored, on = playlog.counts(), playlog.chosen()
    if act == "protokoll_liste":
        users = [{"id": i, "name": names.get(i, "gelöschter Benutzer"), "an": i in on, "eintraege": stored.get(i, 0)}
                 for i in dict.fromkeys([*names, *stored, *on])]
        return 200, "", {"benutzer": users}
    if not isinstance(key, str) or (key not in names and key not in stored and key not in on):
        return 404, "unbekannter Benutzer", None
    name = names.get(key, "gelöschter Benutzer")
    if act == "protokoll":
        v = body.get("wert")
        if v not in ("an", "aus") or (v == "an" and key not in names):
            return 400, "unbekannte Einstellung", None
        playlog.choose(key, v == "an")
        log(f"Einstellungen: Hörprotokoll für einen Benutzer {v}")
        return 200, f"Hörprotokoll für {name}: {v}.", None
    if body.get("bestaetigt") is not True:
        return 428, f"Der Verlauf von {name} wird endgültig gelöscht. Bitte ein zweites Mal bestätigen.", None
    if not playlog.delete(key):
        return 409, "Erst den Haken entfernen, dann löschen.", None
    return 200, f"Verlauf von {name} gelöscht.", None


def do_settings(body):
    """POST /einstellungen (same protection as /aktion) -> (HTTP code, text, data)."""
    act, key = (body.get("aktion"), body.get("id")) if isinstance(body, dict) else (None, None)
    if act == "frei_suchen":
        q = body.get("wert")
        if not isinstance(q, str) or not 1 < len(q.strip()) <= 100:
            return 400, "Bitte einen Suchbegriff eingeben.", None
        try:
            hits = freemusic.search(q)
        except Exception:
            return 502, "Das Internet Archive antwortet gerade nicht.", None
        return 200, "" if hits else "Nichts Freies gefunden.", {"treffer": hits}
    if act == "frei_laden":
        if not isinstance(key, str) or not freemusic.ID.fullmatch(key):
            return 400, "unbekannter Titel", None
        if not ffconfig.CUR.roots["musik"]:
            return 409, "Es ist kein Musikordner eingerichtet.", None
        new = freemusic.enqueue(key, body.get("wert") if isinstance(body.get("wert"), str) else "")
        return 200, "Wird geladen und erscheint danach in deiner Musik." if new else "Wird schon geladen.", None
    if act in ("protokoll_liste", "protokoll", "protokoll_loeschen"):
        return playlog_settings(act, key, body)
    if isinstance(act, str) and act.startswith("ha_"):
        return HOUSE.settings(act, key, body)
    if act == "gemini_schluessel":
        return (*set_gemini_key(body.get("wert")), None)
    if act in ("geschichten_grenze", "stimme_grenze"):
        name = {"geschichten_grenze": "geschichten_anfragen", "stimme_grenze": "stimme_platz"}[act]
        v = body.get("wert")
        if name in saved_config().fixed:
            return 409, "Durch eine Umgebungsvariable festgelegt.", None
        if not isinstance(v, str) or not v.isascii() or not ffconfig.VALUES[name][2](v):
            return 400, "Bitte eine Zahl von 1 bis 50." if act == "stimme_grenze" else "Bitte eine Zahl von 0 bis 500.", None
        ffconfig.set_key("werte", name, v)
        return 200, f"Höchstens {int(v)} GB." if act == "stimme_grenze" else f"Höchstens {int(v)} Anfragen am Tag.", None
    if act == "ordner_liste":
        s = saved_config()
        return 200, "", {"ordner": ffconfig.list_folders(ffconfig.CUR), "bereiche": [[a, l] for a, l, _t in ffconfig.AREAS] + [["nicht_anfassen", "Nicht anfassen"]],
                         "gewaehlt": dict({a: s.folders[a] for a in ffconfig.AREA_KEYS}, nicht_anfassen=s.exclude),
                         "aktiv": {a: ffconfig.CUR.roots[a] for a in ffconfig.AREA_KEYS}, "fest": [k[7:] for k in s.fixed if k.startswith("ordner:")]}
    if act == "funktion":
        f, v = ffconfig.BY_KEY.get(key) if isinstance(key, str) else None, body.get("wert")
        if not f or v not in (("aus", "an") if f[3] == "s" else ("aus", "probelauf", "an")):
            return 400, "unbekannte Einstellung", None
        s, name = saved_config(), f[2].lstrip("· ")
        if key in s.fixed:
            return 409, "Durch eine Umgebungsvariable festgelegt.", None
        if f[6] and v == "an":
            if f[3] == "p" and "probelauf" not in (ffconfig.CUR.get(key), s.get(key)):
                return 409, "Erst Probelauf einschalten und ins Protokoll sehen, danach an.", None
            if f[3] == "p" and ffconfig.CUR.get(key) not in ("probelauf", "an"):
                return 409, "Der Probelauf ist noch nicht gelaufen. Bitte den nächsten Durchlauf abwarten.", None
            if body.get("bestaetigt") is not True:
                return 428, RISKY_AGAIN, None
        ffconfig.set_key("funktionen", key, v)
        if key in AT_ONCE:
            log(f"Einstellungen: {name} = {v}")
            house_threads()
            return 200, f"{name}: {v}.", None
        log(f"Einstellungen: {name} = {v} (ab dem nächsten Durchlauf)")
        WAKE_MAIN.set()
        return 200, f"{name}: {v}. Gilt ab dem nächsten Durchlauf.", None
    if act == "ordner":
        s, v = saved_config(), body.get("wert")
        if key not in ffconfig.AREA_KEYS + ["nicht_anfassen"]:
            return 400, "unbekannter Bereich", None
        if "ordner:" + key in s.fixed:
            return 409, "Durch eine Umgebungsvariable festgelegt.", None
        if v == "auto" and key != "nicht_anfassen":
            text = "auto"
        else:
            if not isinstance(v, list) or len(v) > 100 or not all(isinstance(x, str) for x in v):
                return 400, "keine gültige Auswahl", None
            offered = {x["pfad"]: x for x in ffconfig.list_folders(ffconfig.CUR)}  # only what the service itself offered
            if any(x not in offered or "|" in x or (key != "nicht_anfassen" and offered[x]["gesperrt"]) for x in v):
                return 400, "Ordner nicht wählbar", None
            text = " | ".join(v)
        if body.get("bestaetigt") is not True:
            return 428, "Der Dienst arbeitet danach nur noch in den gewählten Ordnern. Bitte ein zweites Mal bestätigen.", None
        ffconfig.set_key("ordner", key, text)
        log(f"Einstellungen: Ordner {key} = {text or '(keine)'} (ab dem nächsten Durchlauf)")
        WAKE_MAIN.set()
        return 200, "Gespeichert. Gilt ab dem nächsten Durchlauf.", None
    if act in ("mix_ja", "mix_nein"):
        path = next((x["pfad"] for x in list(mixfind.NOTICES) if mediafix.job_id(x["pfad"]) == key), None)
        name = path and mixfind.decide(HOME, path, act == "mix_ja", load_json, save_json)
        if not name:
            return 404, "Ordner nicht mehr auf der Liste.", None
        log(f"Steuerung: {name} " + ("wird eine Wiedergabeliste" if act == "mix_ja" else "ist ein Album"))
        WAKE_MAIN.set()
        return 200, f"{name}: gemerkt.", None
    return 400, "unbekannte Aktion", None


def set_config(c):
    """Make `c` the running settings: folders and switches of every module, and the guard. Only between two steps."""
    global MAX_H, INTERVAL, LYRIC_HOME, LYRIC_ROOTS
    ffconfig.CUR = c
    MAX_H, INTERVAL = int(c.get("max_hoehe") or 1080), float(c.get("pause_stunden") or 24) * 3600
    pm = c.pathmap()
    musicvideos.OUT[0] = (lambda p: ffconfig.map_out(p, pm)) if pm else (lambda p: p)
    musicvideos.ROOT = mvremux.ROOT = (c.roots["musikvideos"] or [os.path.join(HOME, "keine-musikvideos")])[0]
    musicvideos.MUSIC = tuple(r + "/" for r in c.roots["musik"] + c.roots["playlists"]) or ("\0",)
    musicvideos.MIN_HEIGHT[0] = int(c.get("musikvideo_mindesthoehe") or 240)
    if c.get("mixplaylist_ordner"):  # also for an existing installation: its playlist folder names live in settings.ini, not in the public code
        musicfix.PLAYLIST_FOLDERS = ffconfig.split_list(c.get("mixplaylist_ordner"))
    if not c.legacy:
        musicfix.BACKUP_DIR = os.path.join(HOME, "sicherung")
        musicfix.PLAYLIST_FOLDERS = ffconfig.split_list(c.get("mixplaylist_ordner"))
        LYRIC_HOME = os.environ.get("LYRICALIGN_HOME") or os.path.join(HOME, "wortgenau")
    names, roots = set(), []
    for r in c.music_roots():
        if os.path.basename(r) not in names:  # results are stored per folder name
            names.add(os.path.basename(r))
            roots.append(r)
    LYRIC_ROOTS = tuple(roots)
    mediafix.LIBRARIES = c.convert_roots()
    mediafix.KINDS = {k for k, s in (("remux", "umwandeln_umpacken"), ("audio", "umwandeln_ton"), ("video", "umwandeln_video")) if c.on(s)}
    mediafix.DRY[0] = os.path.join(HOME, "umwandlung-plan.txt") if c.dry("umwandeln") else None
    mediafix.HOURS[0], mediafix.GPU[0] = c.get("umwandeln_zeit"), c.on("umwandeln_gpu")
    mediafix.SHRINK[0], mediafix.FREE[0] = c.on("umwandeln_kleiner"), c.on("umwandeln_originale_loeschen")
    mediafix.GEN[0] += 1
    ffconfig.guard(ffconfig.policy_for(c, extra=[LYRIC_HOME]))


def run_checks(c):
    """First-run checks (status page + log): address, key, libraries, folders."""
    out, libs = [], []
    add = lambda ok, text: out.append({"ok": ok, "text": text})  # noqa: E731
    if not URL or not KEY:
        add(False, "JELLYFIN_URL oder JELLYFIN_API_KEY fehlt (eintragen und den Container neu starten)")
    else:
        try:
            libs = [v for v in ffconfig.map_answer(api_raw("/Library/VirtualFolders"), c.pathmap()) or [] if isinstance(v, dict)]
            add(True, f"Jellyfin erreichbar, Schlüssel gültig, {len(libs)} Bibliotheken")
        except urllib.error.HTTPError as e:
            add(False, "Jellyfin antwortet, aber der API-Schlüssel ist ungültig" if e.code in (401, 403) else f"Jellyfin antwortet mit Fehler {e.code}")
        except Exception as e:
            add(False, f"Jellyfin ist nicht erreichbar ({short(scrub(getattr(e, 'reason', None) or e), 80)}): JELLYFIN_URL prüfen")
    ffconfig.resolve(c, libs or ffconfig.CUR.vfolders)
    for a, label, _t in ffconfig.AREAS:
        for p in c.roots[a]:
            if not os.path.isdir(p):
                add(False, f"{label}: Ordner {p} ist nicht da")
            elif not os.access(p, os.R_OK | os.X_OK):
                add(False, f"{label}: Ordner {p} ist nicht lesbar (Rechte für PUID/PGID geben)")
            elif not os.access(p, os.W_OK):
                add(False, f"{label}: Ordner {p} ist nicht beschreibbar (Rechte für PUID/PGID geben)")
    for n in c.notes:
        add(False, n)
    old = [x["text"] for x in CHECKS]
    CHECKS[:] = [dict(x, text=scrub(x["text"])) for x in out]  # the open page: no paths outside /data
    for x, raw in zip(CHECKS, out):
        if x["text"] not in old:  # the log is the owner's own: the whole folder, so a wrong mount or PATH_MAP is easy to see
            log(("Prüfung: " if x["ok"] else "✗ Prüfung: ") + (raw["text"].replace(KEY, "***") if KEY else raw["text"]))


def reload_config(first=False):
    """Read settings.ini at the start of a pass. While a file is being converted nothing is swapped (never mid-step)."""
    if not mediafix.BUSY.acquire(blocking=False):
        return
    try:
        c = ffconfig.bootstrap(log) if first else ffconfig.load()
        run_checks(c)
        set_config(c)
        for key, _old, new in ffconfig.transitions(c):  # one-shot features: switching them on starts them once
            if new in ("probelauf", "an"):
                flag, text = {"aufraeumen": (TIDY_FLAG, ""), "mixplaylists": (PLAYLIST_FLAG, ""),
                              "musikvideos_umpacken": (MVREMUX_FLAG, "apply" if new == "an" else "dry")}[key]
                with open(flag, "w") as f:
                    f.write(text)
    except OSError as e:
        err("Einstellungen", "nicht übernommen", e)
    finally:
        mediafix.BUSY.release()


THREADS = {}  # background threads of the features that are on


def house_threads():
    """Both stay once started and only look whether they are wanted; also wanted: a light the restart interrupted."""
    if HOUSE.wanted():
        for name, target in (("zuhause", HOUSE.run), ("filmlicht", HOUSE.film_loop)):
            if not (name in THREADS and THREADS[name].is_alive()):
                THREADS[name] = threading.Thread(target=target, name=name, daemon=True)
                THREADS[name].start()


def ensure_threads():
    """A feature that is off has no thread."""
    c = ffconfig.CUR
    house_threads()
    for name, on, target in (("waechter", c.on("waechter"), watchdog_loop), ("wortgenau", c.on("wortgenau"), lyrics_loop),
                             ("sicherung", c.on("sicherung"), backup_loop), ("videos", c.on("videos_pruefen"), videocheck_loop), ("zitate", c.on("zitate"), quotes_loop), ("media", c.active("umwandeln"), media_loop)):
        t = THREADS.get(name)
        if on and not (t and t.is_alive()):
            if name == "wortgenau":
                LYRICS_STOP.clear()
            THREADS[name] = threading.Thread(target=target, name=name, daemon=name != "media")
            THREADS[name].start()


# ---------- Steuerung (nur mit STATUS_PASSWORD) ----------
ACTIONS = ("pausieren", "fortsetzen", "zuerst", "neu_suchen", "annehmen", "starten")  # fixed allow-list
MAX_BODY = 2048
KNOWN_TITLES = {}  # Jellyfin id -> title of the last pass: the only ids "Trailer neu suchen" accepts
RENEW_PENDING = set()  # ids whose renewed-state entry was removed; trailers_once applies it to its in-memory copy
RENEW_LOCK = threading.Lock()
WAKE_MAIN = threading.Event()  # ends the wait between passes early (new search requested)


def controls_on():
    return has_password() and ffconfig.CUR.on("steuerung")


PW_FILE = os.path.join(HOME, "passwort.json")  # set on the page when STATUS_PASSWORD is not given: salted hash only
SETUP_SECONDS = 1800  # the first password can only be set this long after a start: nobody finds an open form weeks later
PW_ROUNDS = 200_000
PW_LOCK = threading.Lock()


def has_password():
    return bool(os.environ.get("STATUS_PASSWORD")) or os.path.exists(PW_FILE)


def setup_open():
    return not has_password() and ffconfig.CUR.on("steuerung") and time.time() - STARTED < SETUP_SECONDS


def set_password(pw):
    """First password from the page. Returns (code, text)."""
    if not isinstance(pw, str) or not 8 <= len(pw) <= 200:
        return 400, "Mindestens 8 Zeichen."
    with PW_LOCK:
        if not setup_open():
            return 403, "Nur in den ersten 30 Minuten nach einem Neustart und nur, solange kein Passwort gesetzt ist."
        salt = os.urandom(16)
        h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, PW_ROUNDS)
        fd = os.open(PW_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # EXCL: the first one wins
        with os.fdopen(fd, "w") as f:
            json.dump({"salt": salt.hex(), "hash": h.hex(), "n": PW_ROUNDS}, f)
            f.flush()
            os.fsync(f.fileno())
    log("Status-Seite: Passwort wurde festgelegt")
    return 200, "Passwort gespeichert."


def password_ok(header):
    """STATUS_PASSWORD wins; else the hash file. A broken file lets nobody in."""
    if os.environ.get("STATUS_PASSWORD"):
        return basic_ok(header, os.environ["STATUS_PASSWORD"])
    try:
        kind, _, token = (header or "").partition(" ")
        if kind.lower() != "basic":
            return False
        pw = base64.b64decode(token.strip(), validate=True).decode("utf-8").partition(":")[2]
        with open(PW_FILE, encoding="utf-8") as f:
            d = json.load(f)
        h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(d["salt"]), int(d["n"]))
        return hmac.compare_digest(h, bytes.fromhex(d["hash"]))
    except Exception:
        return False


def basic_ok(header, password):
    """HTTP Basic: only the password counts (any user name), compared in constant time."""
    try:
        kind, _, token = (header or "").partition(" ")
        if kind.lower() != "basic":
            return False
        pw = base64.b64decode(token.strip(), validate=True).decode("utf-8").partition(":")[2]
    except Exception:
        return False
    return hmac.compare_digest(pw.encode("utf-8"), password.encode("utf-8"))


def auto_on():
    """Switch "Durchläufe automatisch" as saved now (the page changes it between passes, CUR only learns it at the next one)."""
    try:
        return ffconfig.load().on("automatik")
    except Exception:
        return ffconfig.CUR.on("automatik")


PASSES = {"trailer": "Trailer", "titelmusik": "Titelmusik", "musikvideos": "Musikvideos", "musik": "Musik-Tags und Genres",
          "mixe": "Mix-Playlists", "liedtexte": "Wortgenaue Liedtexte", "bibliothek": "Jellyfin-Bibliothek"}  # what "Nur das suchen" offers
NEXT_PASS = [None]  # when the next pass starts by itself (page)


def wanted_pass():
    """The step the button asked for (the content of the flag file); None = everything. Read before take_flag removes it."""
    try:
        with open(RUN_NOW, encoding="utf-8") as f:
            what = f.read(40).strip()
    except OSError:
        return None
    return what if what in PASSES else None


def take_flag(path):
    """True once per press of "Jetzt starten" (the flag file is used up)."""
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return False


def log_tail(n=150):
    """The last lines of the log for the page, newest first, without the heartbeat."""
    try:
        with open(os.path.join(HOME, "trailers.log"), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 60000))
            lines = f.read().decode("utf-8", "replace").splitlines()[1:]
    except OSError:
        return []
    return [scrub(x)[:300] for x in lines if "♥" not in x][-n:][::-1]


def control_state(full=True):
    """For the page. Without STATUS_PASSWORD only {'aktiv': False}; not signed in: "gesperrt", no file names, no titles."""
    if not controls_on():
        return {"aktiv": False, "einrichten": True} if setup_open() else {"aktiv": False}
    return {"aktiv": True, "automatik": auto_on(), "angefordert": os.path.exists(RUN_NOW), "naechster": NEXT_PASS[0], "suchen": list(PASSES.items()),
            "protokoll": log_tail() if full else [], "frei": freemusic.state() if full else [], "pausiert": mediafix.paused(), "fenster": os.environ.get("CONVERT_HOURS") or mediafix.HOURS[0] or "23-7",
            "offen": mediafix.window_open(), "gesperrt": not full, "warteschlange": list(mediafix.QUEUE) if full else [],
            "titel": sorted(([i, n] for i, n in KNOWN_TITLES.items()), key=lambda t: t[1].lower()) if full else []}


def drain_renew():
    with RENEW_LOCK:
        ids = set(RENEW_PENDING)
        RENEW_PENDING.clear()
    return ids


def do_action(body):
    """One validated action -> (HTTP code, German text). Ids must be known to the service; the client sends no paths."""
    act, ident = (body.get("aktion"), body.get("id")) if isinstance(body, dict) else (None, None)
    if act not in ACTIONS:
        return 400, "unbekannte Aktion"
    if act in ("zuerst", "neu_suchen", "annehmen") and not (isinstance(ident, str) and 0 < len(ident) <= 120):
        return 400, "Kennung fehlt"
    if act == "starten":
        what = body.get("stufe")
        if what is not None and what not in PASSES:
            return 400, "unbekannte Stufe"
        if what == "bibliothek":
            api("/Library/Refresh", "POST")
            log("Steuerung: Jellyfin liest die Bibliothek neu ein")
            return 200, "Jellyfin liest die Bibliothek neu ein."
        if what == "liedtexte":
            open(LYRICS_NOW, "w").close()
            log("Steuerung: wortgenaue Liedtexte von Hand gestartet")
            return 200, "Neue Lieder werden gleich bearbeitet (beginnt in den nächsten Minuten)."
        if what:
            with open(RUN_NOW, "w", encoding="utf-8") as f:
                f.write(what)
            WAKE_MAIN.set()
            log(f"Steuerung: Suchlauf nur für {PASSES[what]} von Hand gestartet")
            return 200, f"{PASSES[what]}: Suchlauf startet. Läuft gerade einer, beginnt er direkt danach."
        for f in (RUN_NOW, LYRICS_NOW):
            open(f, "w").close()
        WAKE_MAIN.set()
        log("Steuerung: kompletter Durchlauf von Hand gestartet")
        return 200, "Durchlauf startet. Läuft gerade einer, beginnt der nächste direkt danach."
    if act == "pausieren":
        open(PAUSE_FILE, "w").close()
        log("Steuerung: Umwandlung pausiert")
        return 200, "Umwandlung pausiert (laufende Datei wird angehalten)."
    if act == "fortsetzen":
        try:
            os.remove(PAUSE_FILE)
        except FileNotFoundError:
            pass
        mediafix.WAKE.set()
        log("Steuerung: Umwandlung fortgesetzt")
        return 200, "Umwandlung läuft weiter."
    if act == "zuerst":
        name = mediafix.prioritize(ident)
        if not name:
            return 404, "Datei nicht mehr in der Warteschlange."
        log(f"Steuerung: {name} zuerst")
        return 200, f"{name} kommt als Nächstes dran (Neu kodieren nur im Nachtfenster)."
    if act == "neu_suchen":
        name = KNOWN_TITLES.get(ident)
        if not name:
            return 404, "Titel unbekannt."
        with RENEW_LOCK:
            RENEW_PENDING.add(ident)
            save_json(RENEWED, sorted(set(load_json(RENEWED, [])) - {ident}))
            failed = load_json(FAILED, {})
            if failed.pop(ident, None) is not None:
                save_json(FAILED, failed)
            if not ffconfig.CUR.on("vorhandene_ersetzen"):  # survives the restart between two passes
                save_json(REQUESTED, sorted(set(load_json(REQUESTED, [])) | {ident}))
        WAKE_MAIN.set()
        log(f"Steuerung: Trailer neu suchen: {name} (der alte bleibt, bis der neue fertig ist)")
        return 200, f"{name}: der Trailer wird beim nächsten Durchlauf neu gesucht."
    if not watchdog.accept(WATCHDOG_STATE, load_json, save_json, ident):
        return 404, "Kein offener Alarm für diese Bibliothek."
    log(f"Steuerung: Wächter-Stand für {ident} angenommen")
    return 200, f"Neuer Stand für {ident} angenommen."


PAGE = r"""<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Fire Free · Dienst</title>
<style>
/* Same look as launcher and player (Ui.java, Dim.java): black, cards #1C1C1E, white pills, orange corner only in the logo */
:root{color-scheme:dark;--card:#1C1C1E;--line:#2A2A2C;--mute:#B0B0B0;--logo:#FF6A2B;--bad:#FF6B6B}
*{box-sizing:border-box}
body{margin:0;background:#000;color:#fff;font:16px/1.5 Roboto,system-ui,-apple-system,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}
main{max-width:760px;margin:0 auto;padding:32px 16px 64px}
h1{font-size:30px;font-weight:700;letter-spacing:-.03em;margin:0;line-height:1.2}
h1::after{content:"";display:inline-block;width:9px;height:11px;margin-left:3px;vertical-align:14px;background:var(--logo);clip-path:polygon(0 0,100% 50%,0 100%)}
h2{font-size:20px;font-weight:700;margin:40px 0 12px}
.sub{color:var(--mute);font-size:14px;margin-top:6px}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#555;margin-right:8px}
.dot.on{background:#fff}
#stages,#mix,#checks,#events,#errors,#counts,#set:not(:empty),#dirs:not(:empty),#queue:not(:empty){background:var(--card);border-radius:14px;padding:4px 16px}
.st{padding:14px 0;border-top:1px solid var(--line)}
.row{display:flex;justify-content:space-between;gap:12px;align-items:baseline;flex-wrap:wrap}
.nm{font-weight:500}.mu{color:var(--mute);font-size:14px}
.bar{height:4px;border-radius:2px;background:#3A3A3C;margin-top:10px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:2px;background:#fff;transition:width .6s}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:20px 24px}
#counts{padding:16px}
.num{font-size:30px;font-weight:700;line-height:1.1}
.lab{font-size:13px;color:var(--mute)}
.ev{padding:10px 0;border-top:1px solid var(--line);font-size:14px;display:flex;gap:14px}
.st:first-child,.ev:first-child,.opt:first-child,h3:first-child+.opt,h3+.opt{border-top:0}
.ev time{color:var(--mute);flex:none;font-variant-numeric:tabular-nums}
.ev span{overflow-wrap:anywhere}
.bad span{color:var(--bad)}
.none{color:var(--mute);font-size:14px;padding:10px 0}
.alarm{border-radius:14px;background:#3A1A1C;color:#FFB4B4;padding:12px 16px;margin:20px 0 0;font-size:14px;display:flex;gap:12px;justify-content:space-between;align-items:center;flex-wrap:wrap}
.alarm span{overflow-wrap:anywhere}
button{background:#2A2A2C;color:#fff;border:0;border-radius:999px;min-height:36px;padding:6px 16px;font:inherit;font-size:14px;font-weight:500;cursor:pointer;transition:background .16s}
button:hover{background:#3A3A3C}button:disabled{opacity:.4;cursor:default}
#go{background:#fff;color:#000}#go:hover{background:#E8E8EC}
input,select{background:#2A2A2C;color:#fff;border:0;border-radius:999px;min-height:36px;padding:6px 14px;font:inherit;font-size:14px;max-width:100%}
input[type=checkbox]{min-height:0;accent-color:#fff}
.ctl{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
#msg,#smsg{color:var(--mute);font-size:13px;min-height:20px}
.tag{color:var(--mute);font-size:13px}
#set h3,#dirs h3{font-size:16px;font-weight:700;margin:24px 0 4px}
#set h3:first-child,#dirs h3:first-child{margin-top:12px}
.opt{padding:12px 0;border-top:1px solid var(--line);display:flex;gap:16px;justify-content:space-between;align-items:center;flex-wrap:wrap}
.opt>div:first-child{flex:1 1 260px;min-width:0;overflow-wrap:anywhere}
.opt .ctl{margin:0}
label.dir{display:flex;gap:10px;align-items:baseline;padding:6px 0;overflow-wrap:anywhere;font-size:14px}
label.dir input{flex:none}
button:focus-visible,select:focus-visible,input:focus-visible{outline:2px solid #fff;outline-offset:2px}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
</style></head><body><main>
<h1 aria-label="Fire Free">fire free</h1>
<div class="sub"><span id="live" class="dot"></span><span id="sub">Verbinde …</span></div>
<div id="notes"></div>
<h2>Jetzt</h2><div id="stages"></div>
<div id="ctl" hidden><h2>Steuerung</h2>
<div class="ctl"><button id="go" type="button">Alles jetzt suchen</button><span id="gos" class="mu"></span></div>
<div class="lab">Oder nur eins davon:</div><div class="ctl" id="only"></div>
<div class="ctl"><button id="pz" type="button"></button><span id="pzs" class="mu"></span></div>
<div id="queue"></div>
<div class="ctl" style="margin-top:20px"><input id="tf" placeholder="Titel suchen" autocomplete="off"><select id="ts"></select><button id="tb" type="button">Trailer neu suchen</button></div>
<div id="msg"></div></div>
<div id="freebox" hidden><h2>Freie Musik</h2>
<p class="mu">Freigegebene Konzerte und Alben (FLAC, MP3 und andere) aus dem Internet Archive. Kostenlos und erlaubt.</p>
<form class="ctl" id="ff"><input id="fq" type="search" placeholder="Künstler oder Titel" aria-label="Freie Musik suchen"><button>Suchen</button><span id="fm" class="mu"></span></form>
<div id="fs"></div><div id="fr"></div></div>
<div id="mixbox" hidden><h2>Mix-Playlists</h2><div id="mix"></div></div>
<h2>Prüfungen</h2><div id="checks"></div>
<h2>Einstellungen</h2><div id="smsg" role="status"></div><div id="set"></div>
<div id="vobox" hidden><h2>Stimme des KI-DJs</h2><div class="lab" id="vostat"></div>
<div class="ctl" id="voedit" hidden><label class="lab" for="vomax">Platz in GB</label><input id="vomax" type="number" min="1" max="50" style="width:5em"><button id="vomaxsave" type="button">Grenze speichern</button></div></div>
<div id="djbox" hidden><h2>Hintergründe zu Liedern</h2><div class="lab" id="djstat"></div>
<div class="ctl" id="djedit" hidden><input id="djkey" type="password" autocomplete="off" aria-label="Gemini-Schlüssel"><button id="djsave" type="button">Schlüssel speichern</button><button id="djdrop" type="button">Schlüssel löschen</button>
<label class="lab" for="djmax">Anfragen am Tag</label><input id="djmax" type="number" min="0" max="500" style="width:5em"><button id="djmaxsave" type="button">Grenze speichern</button></div></div>
<div id="logusers" hidden><div class="ctl" style="margin-top:28px"><button id="lub" type="button">Hörprotokoll: Benutzer wählen</button></div><div id="lul"></div></div>
<div id="dirbox" hidden><div class="ctl" style="margin-top:28px"><button id="dirb" type="button">Ordner auswählen</button></div><div id="dirs"></div></div>
<div id="habox" hidden><h2>Home Assistant</h2><div class="lab" id="hastat" style="margin-bottom:12px"></div>
<div id="haedit" hidden><div class="ctl"><input id="haurl" type="url" autocomplete="off" placeholder="http://IP-Adresse:8123" aria-label="Adresse von Home Assistant" style="width:20em"><input id="hakey" type="password" autocomplete="off" aria-label="Zugangsschlüssel"><button id="hasave" type="button">Zugang speichern</button><button id="hadrop" type="button">Zugang löschen</button></div>
<div class="ctl"><button id="hab" type="button">Geräte und Benutzer auswählen</button></div><div id="hal"></div></div></div>
<h2>Geschafft</h2><div id="counts" class="grid"></div>
<h2>Letzte Ereignisse</h2><div id="events"></div>
<h2>Fehler</h2><div id="errors"></div>
<div id="logbox" hidden><h2>Protokoll</h2><div class="ctl"><input id="lf" type="search" placeholder="Filtern" aria-label="Protokoll filtern"></div><div id="log"></div></div>
</main><script>
const $=id=>document.getElementById(id);
function el(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e}
function dur(s){if(s<60)return 'unter 1 Min.';let m=Math.round(s/60);if(m<60)return m+' Min.';let h=Math.floor(m/60);m%=60;if(h>=48)return Math.floor(h/24)+' Tage '+(h%24)+' Std.';return h+' Std.'+(m?' '+m+' Min.':'')}
function ago(t,now){const s=Math.max(0,now-t);return s<60?'gerade eben':'vor '+dur(s)}
function num(v){return typeof v==='number'?v.toLocaleString('de-DE'):v}
function clock(t){const d=new Date(t*1000);return d.toLocaleDateString('de-DE',{day:'2-digit',month:'2-digit'})+' '+d.toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'})}
let CTL={};
async function act(aktion,id,stufe){
  $('msg').textContent='…';
  try{
    const r=await fetch('aktion',{method:'POST',headers:{'Content-Type':'application/json','X-Fire-Free':'1'},body:JSON.stringify({aktion,id,stufe})});
    const j=await r.json().catch(()=>({}));
    $('msg').textContent=r.ok?(j.text||'Erledigt.'):(r.status===401?'Anmeldung nötig oder falsches Passwort.':(j.text||'Nicht möglich ('+r.status+').'));
    tick();
  }catch(e){$('msg').textContent='Keine Verbindung zum Dienst'}
}
async function post(aktion,id,wert,bestaetigt){
  $('smsg').textContent='…';
  try{
    const r=await fetch('einstellungen',{method:'POST',headers:{'Content-Type':'application/json','X-Fire-Free':'1'},body:JSON.stringify({aktion,id,wert,bestaetigt})});
    const j=await r.json().catch(()=>({}));
    $('smsg').textContent=r.status===401?'Anmeldung nötig oder falsches Passwort.':(j.text||(r.ok?'':'Nicht möglich ('+r.status+').'));
    return {ok:r.ok,code:r.status,daten:j.daten,text:j.text};
  }catch(e){$('smsg').textContent='Keine Verbindung zum Dienst';return {}}
}
// risky: the server answers 428 first, a second click in the page confirms
async function change(box,aktion,id,wert,done){
  const r=await post(aktion,id,wert);
  if(r.code!==428){SET='';tick();return r}
  box.replaceChildren(el('span','tag',r.text));
  const y=el('button',null,'Ja, ändern'),n=el('button',null,'Abbrechen');y.type=n.type='button';
  y.onclick=async()=>{await post(aktion,id,wert,true);SET='';tick();if(done)done()};
  n.onclick=()=>{$('smsg').textContent='';SET='';tick();if(done)done()};
  box.append(y,n);n.focus();
  return r;
}
const WERT={aus:'aus',probelauf:'Probelauf',an:'an'};
let SET='';
function settings(d){
  const edit=!!(d.steuerung||{}).aktiv,neu=!!(d.steuerung||{}).einrichten,key=JSON.stringify([edit,neu,d.einstellungen,d.hinweise]);
  $('dirbox').hidden=$('logusers').hidden=!edit;
  told(d.geschichten||{},edit);talks(d.stimme||{},edit);house(d.zuhause||{},edit);
  if(SET===key)return;SET=key;
  const s=$('set');s.replaceChildren();
  for(const h of d.hinweise||[]){const r=el('div','ev bad');r.append(el('span',null,h));s.append(r)}
  if(neu){
    const b=el('div','ctl'),p1=el('input'),p2=el('input'),k=el('button',null,'Passwort festlegen');
    for(const [p,n] of [[p1,'Neues Passwort (mindestens 8 Zeichen)'],[p2,'Noch einmal']]){p.type='password';p.autocomplete='new-password';p.placeholder=n;p.setAttribute('aria-label',n)}
    k.onclick=async()=>{
      if(p1.value!==p2.value){$('smsg').textContent='Die Eingaben sind verschieden.';return}
      const r=await fetch('passwort',{method:'POST',headers:{'Content-Type':'application/json','X-Fire-Free':'1'},body:JSON.stringify({neu:p1.value})}).catch(()=>null);
      const j=r?await r.json().catch(()=>({})):{};
      $('smsg').textContent=r?(j.text||''):'Keine Verbindung zum Dienst';tick();
    };
    b.append(p1,p2,k);s.append(el('div','none','Einmal ein Passwort festlegen, dann lassen sich die Schalter hier ändern (nur kurz nach dem Start möglich).'),b);
  }else if(!edit)s.append(el('div','none','Nur Anzeige. Zum Ändern den Dienst neu starten und hier ein Passwort festlegen (oder STATUS_PASSWORD setzen).'));
  let g='';
  for(const f of d.einstellungen||[]){
    if(f.gruppe!==g){g=f.gruppe;s.append(el('h3',null,g))}
    const o=el('div','opt'),l=el('div'),c=el('div','ctl');
    l.append(el('div',null,f.name));
    const hint=f.hilfe+(f.fest?' Durch eine Umgebungsvariable festgelegt.':'')+(f.spaeter?' Gilt ab dem nächsten Durchlauf.':'');
    if(hint)l.append(el('div','lab',hint.trim()));
    if(edit&&!f.fest){
      const q=el('select');q.setAttribute('aria-label',f.name);
      for(const v of f.art==='s'?['aus','an']:['aus','probelauf','an'])q.append(Object.assign(el('option',null,WERT[v]),{value:v}));
      q.value=f.wert;q.onchange=()=>change(c,'funktion',f.key,q.value);c.append(q);
    }else c.append(el('span','tag',WERT[f.wert]||f.wert));
    o.append(l,c);s.append(o);
  }
}
async function dirs(){
  const r=await post('ordner_liste');if(!r.ok)return;
  const d=r.daten,box=$('dirs');box.replaceChildren();
  for(const [a,label] of d.bereiche){
    box.append(el('h3',null,label));
    const ch=d.gewaehlt[a],fest=d.fest.includes(a),ck=[];
    let auto=null;
    if(a!=='nicht_anfassen'){
      const l=el('label','dir');auto=el('input');auto.type='checkbox';auto.checked=ch===null;auto.disabled=fest;
      l.append(auto,el('span',null,'automatisch: die Bibliotheken aus Jellyfin'+(ch===null&&(d.aktiv[a]||[]).length?' ('+d.aktiv[a].join(', ')+')':'')));box.append(l);
    }else box.append(el('div','lab','Gilt auch für alle Unterordner und gewinnt immer. Tiefere Ordner: in settings.ini eintragen.'));
    for(const o of d.ordner){
      const l=el('label','dir'),i=el('input');i.type='checkbox';i.checked=(ch||[]).includes(o.pfad);i.disabled=fest||(a!=='nicht_anfassen'&&!!o.gesperrt);
      const t=[o.quelle];
      if(!o.da)t.push('nicht vorhanden');else t.push(o.lesbar?(o.schreibbar?'lesen und schreiben':'nur lesen'):'nicht lesbar');
      if(o.dateien!=null)t.push(num(o.dateien)+' Dateien');
      if(o.gesperrt&&a!=='nicht_anfassen')t.push(o.gesperrt);
      const n=el('span');n.append(o.pfad,el('span','lab','  '+t.join(' · ')));l.append(i,n);box.append(l);ck.push([i,o.pfad]);
      i.onchange=()=>{if(auto&&i.checked)auto.checked=false};
    }
    if(auto)auto.onchange=()=>{if(auto.checked)for(const x of ck)x[0].checked=false};
    if(!fest){const c=el('div','ctl'),b=el('button',null,label+' speichern');b.type='button';
      b.onclick=async()=>{const r=await change(c,'ordner',a,auto&&auto.checked?'auto':ck.filter(x=>x[0].checked).map(x=>x[1]));if(r.code!==428)dirs()};
      c.append(b);box.append(c)}
  }
}
$('dirb').onclick=dirs;
async function users(){
  const said=$('smsg').textContent,r=await post('protokoll_liste');if(!r.ok)return;
  $('smsg').textContent=said==='…'?'':said;
  const box=$('lul');box.replaceChildren(el('div','lab','Mitgeschrieben wird nur für angehakte Benutzer. Jeder sieht nur seinen eigenen Verlauf.'));
  for(const u of r.daten.benutzer){
    const row=el('div','ctl'),l=el('label','dir'),i=el('input');i.type='checkbox';i.checked=u.an;
    l.append(i,el('span',null,u.name),el('span','lab','  '+num(u.eintraege)+' Einträge'));row.append(l);
    i.onchange=async()=>{await post('protokoll',u.id,i.checked?'an':'aus');users()};
    if(!u.an&&u.eintraege){const b=el('button',null,'Verlauf löschen');b.type='button';
      b.onclick=async()=>{const x=await change(row,'protokoll_loeschen',u.id,undefined,users);if(x.code!==428)users()};row.append(b)}
    box.append(row);
  }
}
$('lub').onclick=users;
function house(h,edit){
  HA=h;if(THINGS)THINGS();
  $('habox').hidden=!h.an&&!edit;$('haedit').hidden=!edit;
  $('hastat').textContent=(!h.an?'Ausgeschaltet.':h.verbunden?'Verbunden.':h.fehler||(h.schluessel?'Wird verbunden.':'Noch kein Zugang.'))+(h.schluessel?' · Schlüssel ist hinterlegt':' · kein Schlüssel');
  $('hakey').placeholder=h.schluessel?'Neuer Zugangsschlüssel':'Zugangsschlüssel';$('hadrop').hidden=!h.schluessel;
}
function pick(label,options,value,done){
  const s=el('select');s.setAttribute('aria-label',label);
  for(const [v,t] of options){const o=el('option',null,t);o.value=v;s.append(o)}
  s.value=value;s.onchange=()=>done(s.value);return s;
}
function tickbox(label,on,done){
  const l=el('label','dir'),i=el('input');i.type='checkbox';i.checked=on;i.onchange=()=>done(i.checked?'an':'aus');l.append(i,el('span',null,label));return l;
}
const ART={lampe:'Lampe',schalter:'Schalter',heizung:'Heizung',rollladen:'Rollladen',szene:'Szene',sensor:'Sensor',schloss:'Schloss',alarm:'Alarmanlage'};
let HA={},THINGS=null;  // THINGS: the open list, redraws only the devices, so nothing typed elsewhere gets lost
async function things(){
  const r=await post('ha_liste');if(!r.ok)return;
  let d=r.daten;const box=$('hal'),list=el('div'),find=el('input'),all=el('div'),room=el('div'),cam=el('div');$('haurl').value=$('haurl').value||d.adresse;
  find.type='search';find.placeholder='Gerät suchen';find.setAttribute('aria-label','Gerät suchen');
  const load=async()=>{const said=$('smsg').textContent,r=await post('ha_liste');if(!r.ok)return;$('smsg').textContent=said==='…'?'':said;d=r.daten;show()};
  const row=g=>{
    const e=el('div','ctl');
    e.append(tickbox(g.name,g.an,async v=>{const x=await change(e,'ha_geraet',g.id,v,load);if(x.code!==428){if(x.ok)g.an=v==='an';const n=row(g);e.replaceWith(n);n.querySelector('input').focus()}}),
      el('span','lab',[ART[g.art],g.raum].filter(Boolean).join(' · ')));
    if(g.heikel)e.append(el('span','tag','heikel'));
    if(!g.an)return e;
    const o=el('div','ctl');o.style.cssText='flex-basis:100%;margin:0 0 0 28px;color:var(--mute)';  // own line, or a wrapped option looks like a device
    if(g.filmbar)o.append(tickbox('Licht zum Film',g.film,v=>post('ha_film',g.id,v)));
    if(g.musikbar)o.append(tickbox('Licht zur Musik',g.musik,v=>post('ha_musik',g.id,v)));
    if(g.filmbar)o.append(tickbox('bei „Gute Nacht“ aus',g.nacht,v=>post('ha_nacht',g.id,v)));
    if(g.meldbar){
      o.append(pick('Meldung von '+g.name,[['nein','keine Meldung'],['ja','melden'],['klingel','ist die Klingel']],g.melden,async v=>{const x=await post('ha_melden',g.id,v);if(x.ok){g.melden=v;e.replaceWith(row(g))}}));
      if(g.melden==='klingel'&&d.kameras.length)o.append(pick('Kamera zu '+g.name,[['','ohne Kamerabild'],...d.kameras.map(k=>[k.id,k.name])],g.kamera,async v=>{const x=await post('ha_kamera',g.id,v);if(x.ok)g.kamera=v}));
    }
    if(o.firstChild)e.append(o);
    return e;
  };
  const rooms=()=>{const c=el('div');for(const r of d.raeume||[]){const e=el('div','ctl');
    e.append(tickbox(r.name,r.an===r.von,v=>change(e,'ha_raum',r.name,v,load).then(x=>{if(x.code!==428)load()})),el('span','lab',r.an+' von '+r.von));c.append(e)}
    if(!c.firstChild)c.append(el('div','lab','Home Assistant kennt noch keine Räume mit passenden Geräten. Ordne die Geräte dort einem Bereich zu.'));return c};
  const who=()=>d.nutzer.filter(u=>u.admin||u.an);
  const cams=()=>{const c=el('div');for(const k of d.kameras){const e=el('div','ctl');
    e.append(tickbox(k.name,k.an,v=>post('ha_kam',k.id,v).then(load)),el('span','lab',k.raum));
    if(k.an){const o=el('div','ctl');o.style.cssText='flex-basis:100%;margin:0 0 0 28px;color:var(--mute)';o.append(el('span','lab',k.nutzer.length?'Sehen dürfen:':'Noch niemand ausgewählt:'));
      for(const u of who())o.append(tickbox(u.name,k.nutzer.includes(u.id),v=>post('ha_kam_nutzer',k.id,{nutzer:u.id,an:v==='an'}).then(load)));e.append(o)}
    c.append(e)}
    if(!d.kameras.length)c.append(el('div','lab','Home Assistant hat noch keine Kamera. Reolink hat dort eine eigene Integration, andere IP-Kameras gehen über ONVIF oder „Generic Camera“.'));return c};
  const show=()=>{
    const q=find.value.trim().toLowerCase();list.replaceChildren(...d.geraete.filter(g=>!q||(g.name+' '+g.raum+' '+(ART[g.art]||'')).toLowerCase().includes(q)).map(row));
    if(!d.verbunden)list.prepend(el('div','lab',!HA.an?'Home Assistant ist ausgeschaltet. Schalte oben „Home Assistant verbinden“ ein.':HA.schluessel?'Noch nicht verbunden. Die Geräte erscheinen von selbst, sobald die Verbindung steht.':'Trage zuerst oben Adresse und Schlüssel ein.'));
    else if(!d.geraete.length)list.append(el('div','lab','Verbunden, aber Home Assistant liefert keine Geräte. Darf der Benutzer, zu dem der Schlüssel gehört, sie dort sehen?'));
    const bar=el('div','ctl');bar.style.marginTop='12px';const b=(text,v)=>{const x=el('button',null,text);x.type='button';x.onclick=async()=>{const r=await change(bar,'ha_alle',undefined,v,load);if(r.code!==428)load()};return x};
    bar.append(b('Alle Geräte freigeben','an'),b('Alle abwählen','aus'));all.replaceChildren(bar);all.hidden=!d.verbunden&&!d.geraete.length;
    room.replaceChildren(rooms());cam.replaceChildren(cams());
  };
  find.oninput=show;show();
  THINGS=()=>{if(HA.verbunden&&!d.verbunden)load()};
  const f=el('div','ctl'),n=(label,v)=>{const l=el('label','lab',label+' '),i=el('input');i.type='number';i.min=0;i.max=100;i.value=v;i.style.width='5em';l.append(i);f.append(l);return i};
  let tv=d.film.geraet;
  f.append(pick('Gerät für das Filmlicht',[['','Gerät wählen'],...d.abspieler.map(a=>[a.id,a.name])],tv,v=>{tv=v}));
  const dim=n('Helligkeit beim Film in %',d.film.hell),up=n('bei Pause in %',d.film.pause),b=el('button',null,'Filmlicht speichern');b.type='button';
  b.onclick=()=>post('ha_film_werte',undefined,{geraet:tv,hell:+dim.value,pause:+up.value});f.append(b);
  const m=el('div','ctl');m.append(pick('Gerät für das Musiklicht',[['','Gerät wählen'],...d.abspieler.map(a=>[a.id,a.name])],d.musik.geraet,v=>post('ha_musik_geraet',undefined,v)));
  const h=t=>{const x=el('h3',null,t);x.style.marginTop='36px';return x};
  box.replaceChildren(h('Räume'),el('div','lab','Ein Haken gibt Lampen, Heizung, Rollläden, Szenen, Temperatur und Fenster eines Raums frei. Schalter, Unklares und alles, was eine Tür oder ein Tor öffnet, bleibt aus und steht unten einzeln.'),room,
    h('Kameras'),el('div','lab','Jede Kamera ist aus, bis du sie anhakst und auswählst, wer sie sehen darf, auch bei Administratoren. Bilder werden nicht gespeichert. Das Bild beim Klingeln sehen alle, die „Zuhause“ benutzen dürfen.'),cam,
    h('Was darf Fire Free schalten?'),el('div','lab','Angehakte Geräte erscheinen in den Apps und lassen sich dort schalten oder ansehen. Alles andere bleibt für Fire Free unsichtbar. Eine Szene schaltet alles, was in ihr steckt.'),all,find,list,
    h('Licht passt zum Film'),el('div','lab','Eine eigene Funktion: Nur Lampen, bei denen oben zusätzlich „Licht zum Film“ angehakt ist, werden beim Film dunkler. Dazu das Gerät wählen, auf dem du schaust.'),f,
    h('Licht folgt der Musik'),el('div','lab','Farblampen mit „Licht zur Musik“ nehmen die Farben des Covers an, solange auf diesem Gerät Musik läuft. Lampen, die aus sind, bleiben aus.'),m,
    h('Gute Nacht'),el('div','lab','Geräte mit „bei Gute Nacht aus“ gehen aus, wenn der Einschlaftimer abläuft oder du in der App auf „Gute Nacht“ drückst. Es geht nie etwas an oder auf.'),
    h('Wer darf schalten?'),el('div','lab','Administratoren dürfen immer.'),
    ...d.nutzer.filter(u=>!u.admin).map(u=>tickbox(u.name,u.an,v=>post('ha_nutzer',u.id,v))));
}
$('hab').onclick=things;
$('hasave').onclick=async()=>{const r=await post('ha_zugang',undefined,{adresse:$('haurl').value.trim(),schluessel:$('hakey').value.trim()});if(r.ok)$('hakey').value='';tick()};
$('hadrop').onclick=async()=>{await post('ha_loeschen');tick()};
function told(g,edit){
  $('djbox').hidden=!g.an&&!edit;$('djedit').hidden=!edit;
  $('djstat').textContent=(g.an?num(g.fertig||0)+' fertig · '+num(g.ohne||0)+' ohne Fund · '+num(g.offen||0)+' offen · heute '+num(g.heute||0)+' von '+num(g.grenze||0)+' Anfragen'+(g.pause?' · '+g.pause:''):'Ausgeschaltet.')+(g.schluessel?' · Schlüssel ist hinterlegt':' · kein Schlüssel');
  $('djkey').placeholder=g.schluessel?'Neuer Gemini-Schlüssel':'Gemini-Schlüssel';$('djdrop').hidden=!g.schluessel;
  if(document.activeElement!==$('djmax'))$('djmax').value=g.grenze??'';
}
function talks(v,edit){
  $('vobox').hidden=!v.an&&!edit;$('voedit').hidden=!edit||!v.bereit;
  const h=(v.rest_s||0)/3600;
  $('vostat').textContent=!v.an?'Ausgeschaltet.':!v.bereit?'Wird eingerichtet.':num(v.gesprochen)+' gesprochen · '+num(v.offen)+' offen · '+num(Math.round(v.platz/1e6))+' MB von '+num(v.grenze/1e9)+' GB'+(v.offen?' · noch etwa '+(h<1?'eine Stunde':h<48?Math.round(h)+' Stunden':Math.round(h/24)+' Tage')+' Rechenzeit':'')+(v.pause?' · Pause: '+v.pause:'');
  if(document.activeElement!==$('vomax'))$('vomax').value=v.grenze?v.grenze/1e9:'';
}
$('vomaxsave').onclick=async()=>{$('vomax').blur();await post('stimme_grenze',undefined,$('vomax').value);tick()};
$('djsave').onclick=async()=>{const v=$('djkey').value.trim();if(!v)return;const r=await post('gemini_schluessel',undefined,v);if(r.ok)$('djkey').value='';tick()};
$('djdrop').onclick=async()=>{await post('gemini_schluessel',undefined,'');tick()};
$('djmaxsave').onclick=async()=>{$('djmax').blur();await post('geschichten_grenze',undefined,$('djmax').value);tick()};
function mixes(d){
  $('mixbox').hidden=!(d.mix||[]).length;const m=$('mix');m.replaceChildren();
  for(const x of d.mix||[]){
    const r=el('div','ev'),c=el('div','ctl');r.style.justifyContent='space-between';c.style.margin='0';
    r.append(el('span',null,(x.entscheidung==='nein'?'Album: ':x.entscheidung==='ja'?'Wird beim nächsten Durchlauf Wiedergabeliste: ':'Würde als Wiedergabeliste gelten: ')+x.name+' ('+x.n+' Songs, '+x.grund+')'));
    for(const [t,a,e] of [['Ja','mix_ja','ja'],['Nein, ist ein Album','mix_nein','nein']])if(x.entscheidung!==e){const b=el('button',null,t);b.type='button';b.onclick=async()=>{await post(a,x.id);tick()};c.append(b)}
    r.append(c);m.append(r);
  }
}
function titles(list){
  const f=$('tf').value.trim().toLowerCase(),s=$('ts'),keep=s.value;s.replaceChildren();
  for(const [id,n] of list){if(!f||n.toLowerCase().includes(f))s.append(Object.assign(el('option',null,n),{value:id}))}
  if(keep)s.value=keep;
}
function render(d){
  const nt=$('notes');nt.replaceChildren();
  for(const w of d.waechter||[]){
    const a=el('div','alarm');a.append(el('span',null,'Wächter: '+w.text));
    if(w.art==='zaehlung'&&w.id){const b=el('button',null,'Neuen Stand annehmen');b.type='button';b.onclick=()=>act('annehmen',w.id);a.append(b)}
    nt.append(a);
  }
  const sc=d.steuerung||{};$('ctl').hidden=!sc.aktiv;
  if(sc.aktiv){
    $('go').onclick=()=>act('starten');
    const on=$('only');if(!on.children.length)for(const [k,n] of sc.suchen||[]){const b=el('button',null,n);b.type='button';b.onclick=()=>act('starten',undefined,k);on.append(b)}
    $('freebox').hidden=sc.gesperrt;
    $('fs').replaceChildren(...(sc.frei||[]).map(x=>el('div','lab',x.titel+': '+x.text)));
    $('ff').onsubmit=async e=>{e.preventDefault();$('fm').textContent='sucht …';const j=await post('frei_suchen',null,$('fq').value);$('fm').textContent=j.text||'';
      $('fr').replaceChildren(...((j.daten||{}).treffer||[]).map(x=>{const d=el('div','ctl'),b=el('button',null,'Laden');b.type='button';b.setAttribute('aria-label',x.titel+' laden');
        b.onclick=async()=>{b.disabled=true;const a=await post('frei_laden',x.id,x.titel);b.textContent=a.ok?'Geladen wird':'Laden';b.disabled=!!a.ok;$('fm').textContent=a.text||'';tick()};
        d.append(b,el('span',null,x.titel),el('span','mu',[x.von,x.art,x.format,x.mb+' MB'].filter(Boolean).join(' · ')));return d}))};
    $('logbox').hidden=sc.gesperrt||!(sc.protokoll||[]).length;
    const lg=()=>{const q=$('lf').value.trim().toLowerCase();$('log').replaceChildren(...(sc.protokoll||[]).filter(x=>!q||x.toLowerCase().includes(q)).map(x=>el('div','lab',x)))};$('lf').oninput=lg;lg();
    $('gos').textContent=(sc.angefordert?'angefordert · ':'')+(sc.automatik?'Durchläufe automatisch: an'+(sc.naechster?' · nächster '+new Date(sc.naechster*1000).toLocaleString('de-DE',{weekday:'short',hour:'2-digit',minute:'2-digit'}):''):'Durchläufe automatisch: aus (nur über diesen Knopf)');
    $('pz').textContent=sc.pausiert?'Umwandlung fortsetzen':'Umwandlung pausieren';
    $('pz').onclick=()=>act(sc.pausiert?'fortsetzen':'pausieren');
    $('pzs').textContent=(sc.pausiert?'pausiert · ':'')+'Neu kodieren: '+sc.fenster+(sc.offen?' (jetzt offen)':' (jetzt zu)');
    const q=$('queue');q.replaceChildren();
    if(sc.gesperrt){const b=el('button',null,'Anmelden, um Titel, Warteschlange und Meldungen zu sehen');b.type='button';
      b.onclick=async()=>{await fetch('status.json?anmelden',{cache:'no-store'}).catch(()=>null);tick()};q.append(b)}
    for(const j of sc.warteschlange){const r=el('div','ev'),b=el('button',null,'Diese Datei zuerst');b.type='button';b.onclick=()=>act('zuerst',j.id);
      r.append(el('span',null,j.name+' · '+j.art),b);r.style.justifyContent='space-between';q.append(r)}
    if(CTL.n!==sc.titel.length){CTL.n=sc.titel.length;CTL.t=sc.titel;titles(CTL.t);$('tf').oninput=()=>titles(CTL.t);
      $('tb').onclick=()=>{const v=$('ts').value;if(v)act('neu_suchen',v)}}
  }
  $('sub').textContent='Dienst läuft seit '+dur(d.zeit-d.gestartet)+' · aktualisiert '+new Date(d.zeit*1000).toLocaleTimeString('de-DE');
  const st=$('stages');st.replaceChildren();
  if(!d.stufen.length)st.append(el('div','none','Wartet auf den nächsten Durchlauf.'));
  for(const s of d.stufen){
    const w=el('div','st'),r=el('div','row');
    r.append(el('span','nm',s.name));
    let t=s.status==='läuft'?'läuft':s.status;
    if(s.total&&s.status==='läuft')t=s.cur+' / '+s.total;
    if(s.prozent!=null&&s.status==='läuft')t+=' · '+Math.round(s.prozent)+' %';
    if(s.eta_s!=null)t+=' · noch ca. '+dur(s.eta_s);
    if(s.wort)t=s.cur+' von '+s.total+(s.eta_s!=null?', noch ca. '+dur(s.eta_s):'')+(s.status!=='läuft'&&s.status!=='fertig'?' · '+s.status:'');
    r.append(el('span','mu',t));w.append(r);
    if(s.item&&s.status==='läuft')w.append(el('div','mu',s.item));
    if(s.prozent!=null||s.status==='fertig'){const b=el('div','bar'),i=el('i');i.style.width=(s.status==='fertig'?100:s.prozent)+'%';b.append(i);w.append(b)}
    w.append(el('div','mu','zuletzt '+ago(s.aktualisiert,d.zeit)));
    st.append(w);
  }
  settings(d);mixes(d);
  const ch=$('checks');ch.replaceChildren();
  if(!(d.pruefungen||[]).length)ch.append(el('div','none','Noch nicht geprüft.'));
  for(const x of d.pruefungen||[]){const r=el('div','ev'+(x.ok?'':' bad'));r.append(el('span',null,(x.ok?'✓ ':'✗ ')+x.text));ch.append(r)}
  const c=$('counts');c.replaceChildren();
  for(const z of d.zaehler){const w=el('div');w.append(el('div','num',num(z.gesamt)),el('div','lab',z.label),el('div','lab','seit Start: '+num(z.sitzung)));c.append(w)}
  for(const [id,list,txt] of [['events',d.ereignisse,'Noch nichts.'],['errors',d.fehler,'Keine Fehler.']]){
    const n=$(id);n.replaceChildren();
    if(!list.length)n.append(el('div','none',txt));
    for(const e of list){const r=el('div','ev'+(id==='errors'?' bad':''));r.append(el('time',null,clock(e.t)),el('span',null,e.text));n.append(r)}
  }
}
async function tick(){try{const r=await fetch('status.json',{cache:'no-store'});render(await r.json());$('live').className='dot on'}catch(e){$('live').className='dot';$('sub').textContent='Keine Verbindung zum Dienst'}}
tick();setInterval(tick,5000);
</script></body></html>
"""


AUTH_LOCK = threading.Lock()  # a wrong password waits here: one guess per AUTH_DELAY for ALL connections together
AUTH_DELAY = 1.0
MAX_CONNECTIONS = 32


class StatusServer(http.server.ThreadingHTTPServer):
    """At most MAX_CONNECTIONS requests at a time; more are closed at once (a slow or hostile client cannot pile up threads)."""

    def __init__(self, *a, **k):
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(*a, **k)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class StatusHandler(http.server.BaseHTTPRequestHandler):
    """GET / (page), /status.json, /health: open and read-only. POST /aktion: only with STATUS_PASSWORD, see post_action()."""
    timeout = 15  # a client that stops sending does not hold its thread for ever

    def log_message(self, *a):
        pass

    def _send(self, code, ctype, body, extra=None):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", PAGE)
        elif path == "/status.json":
            auth = self.headers.get("Authorization")
            full = bool(auth) and controls_on() and password_ok(auth)
            login = controls_on() and "anmelden" in self.path  # the page's "Anmelden" button: makes the browser ask
            if (auth or login) and controls_on() and not full:
                with AUTH_LOCK:
                    time.sleep(AUTH_DELAY)  # no guessing here either
            if login and not full:
                return self._send(401, "text/plain; charset=utf-8", "Anmeldung nötig", {"WWW-Authenticate": 'Basic realm="Fire Free", charset="UTF-8"'})
            self._send(200, "application/json; charset=utf-8", json.dumps(status_snapshot(full=full), ensure_ascii=False))
        elif path == "/health":
            self._send(200, "text/plain; charset=utf-8", "ok")
        elif path.startswith("/words/"):  # word-timed lyrics of one Jellyfin audio item, read-only like the other status GETs
            code, body = words_for(path[len("/words/"):])
            self._send(code, "application/json; charset=utf-8" if code == 200 else "text/plain; charset=utf-8", body)
        elif path == "/lyrics/search":  # lyrics search, open + read-only like /words; [] while the index is still being built
            qs = urllib.parse.parse_qs(self.path.partition("?")[2])
            q = (qs.get("q") or [""])[0][:100]
            try:
                lim = int((qs.get("limit") or ["20"])[0])
            except ValueError:
                lim = 20
            self._send(200, "application/json; charset=utf-8", json.dumps(lyricsearch.search(q, lim), ensure_ascii=False))
        elif path.startswith("/api/"):
            APP.serve(self, "GET")
        else:
            self._send(404, "text/plain; charset=utf-8", "nicht gefunden")


    def do_OPTIONS(self):
        APP.serve(self, "OPTIONS") if self.path.startswith("/api/") else self._send(404, "text/plain; charset=utf-8", "nicht gefunden")

    def do_POST(self):
        self.close_connection = True
        if self.path.startswith("/api/"):  # own sign-in (Jellyfin), works without the status password
            return APP.serve(self, "POST")
        reply = lambda code, text, extra=None: self._send(code, "application/json; charset=utf-8", json.dumps({"text": text}, ensure_ascii=False), extra)
        path = self.path.split("?")[0]
        first = path == "/passwort" and setup_open()
        if not first and not controls_on():  # controls are off: refuse before reading anything
            return reply(403, "Steuerung ist nicht eingeschaltet")
        if path not in ("/aktion", "/einstellungen") and not first:
            return reply(404, "nicht gefunden")
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlparse(origin).netloc != self.headers.get("Host", ""):
            return reply(403, "fremde Herkunft")
        if self.headers.get("X-Fire-Free") != "1":
            return reply(403, "Kopfzeile fehlt")
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return reply(415, "nur JSON")
        if not first and not password_ok(self.headers.get("Authorization")):
            with AUTH_LOCK:
                time.sleep(AUTH_DELAY)  # slows guessing down, for all connections together
            return reply(401, "Anmeldung nötig", {"WWW-Authenticate": 'Basic realm="Fire Free", charset="UTF-8"'})
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return reply(411, "Länge fehlt")
        if not 0 < n <= (MAX_BODY if path == "/aktion" else 32 * 1024):  # a folder choice is longer
            return reply(413, "Anfrage zu groß")
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, OSError, RecursionError):  # RecursionError: deeply nested "[[[[..."
            return reply(400, "kein gültiges JSON")
        if first:
            code, text = set_password(body.get("neu") if isinstance(body, dict) else None)
            return reply(code, text)
        if path == "/aktion":
            try:
                code, text = do_action(body)
            except OSError as e:  # Jellyfin does not answer, disk full: say so instead of closing the connection
                code, text = 502, f"Hat nicht geklappt ({type(e).__name__})."
            return reply(code, text)
        try:
            code, text, data = do_settings(body)
        except OSError as e:
            code, text, data = 500, f"Nicht gespeichert: {e.strerror or 'Fehler'}", None
        self._send(code, "application/json; charset=utf-8", json.dumps({"text": text, "daten": data}, ensure_ascii=False))


def start_status_server(port=None):
    try:
        srv = StatusServer(("0.0.0.0", port or STATUS_PORT), StatusHandler)
    except OSError as e:
        err("Status-Seite", f"Port {port or STATUS_PORT}", e)
        return None
    threading.Thread(target=srv.serve_forever, daemon=True, name="status").start()
    log(f"▶ Status-Seite: http://<NAS>:{srv.server_address[1]}/")
    return srv


# ---------- Wortgenaue Liedtexte (lyricsalign.py): Auslieferung + Hintergrundlauf ----------
LYRIC_HOME = os.environ.get("LYRICALIGN_HOME", "/data/fire-free-lyricalign")  # models/, site/ (packages), words/ (results), stop
LYRIC_ROOTS = ("/data/Musik", "/data/Musik-Playlists")
WORDS_MAX = 2 * 1024 * 1024  # a result larger than this is never served
_ID32 = re.compile(r"[0-9a-fA-F]{32}\Z")
_WORDS_IDS = {}  # Jellyfin id -> (expires, audio path or None); at most WORDS_IDS_MAX entries
WORDS_IDS_MAX, WORDS_IDS_TTL = 512, 600
_WORDS_LOCK = threading.Lock()
WORDS_SLOTS = threading.BoundedSemaphore(4)  # at most 4 Jellyfin look-ups at a time (the status port is open to the LAN)


def words_dir():
    return os.path.join(LYRIC_HOME, "words")


def words_item_path(ident):
    """Audio path of a Jellyfin item (cached 10 min, bounded; 'not found' is cached too). None if unknown or on any error."""
    now = time.time()
    with _WORDS_LOCK:
        hit = _WORDS_IDS.get(ident)
        if hit and hit[0] > now:
            return hit[1]
    if not WORDS_SLOTS.acquire(timeout=5):
        return None
    try:
        items = (api(f"/Items?Ids={ident}&Fields=Path&EnableImages=false") or {}).get("Items") or []
        path = items[0].get("Path") if items and isinstance(items[0], dict) else None
        path = path if isinstance(path, str) else None
    except Exception:
        return None  # Jellyfin not reachable: no verdict, not cached
    finally:
        WORDS_SLOTS.release()
    with _WORDS_LOCK:
        if len(_WORDS_IDS) >= WORDS_IDS_MAX:
            for k in sorted(_WORDS_IDS, key=lambda k: _WORDS_IDS[k][0])[:WORDS_IDS_MAX // 4]:
                del _WORDS_IDS[k]
        _WORDS_IDS[ident] = (now + WORDS_IDS_TTL, path)
    return path


def words_split(path):
    """'/data/Musik/A/x.flac' -> ('Musik', 'A/x.flac'); None unless the path is clean and below one of LYRIC_ROOTS."""
    import posixpath
    if not path or "\x00" in path or "\\" in path or posixpath.normpath(path) != path:
        return None
    for root in LYRIC_ROOTS:
        if path.startswith(root + "/"):
            rel = path[len(root) + 1:]
            if rel and all(p not in ("", ".", "..") for p in rel.split("/")):
                return posixpath.basename(root), rel
    return None


def words_lrc_stat(audio):
    """stat of the sidecar .lrc of an audio file (case-insensitive), or None."""
    stem = os.path.splitext(audio)[0]
    try:
        return os.stat(stem + ".lrc")
    except OSError:
        pass
    try:
        want = os.path.basename(stem).lower() + ".lrc"
        for f in os.listdir(os.path.dirname(audio)):
            if f.lower() == want:
                return os.stat(os.path.join(os.path.dirname(audio), f))
    except OSError:
        pass
    return None


def words_for(ident):
    """GET /words/<id> -> (HTTP code, body text). 200 {"lines": [...]} only for a clean library path whose result file lies below
    <LYRIC_HOME>/words (realpath checked), is <= 2 MB and was made from the lrc as it is now (size + mtime); else 404."""
    if not isinstance(ident, str) or not _ID32.match(ident) or not ffconfig.CUR.on("wortgenau"):
        return 404, "nicht gefunden"
    parts = words_split(words_item_path(ident.lower()))
    if not parts:
        return 404, "nicht gefunden"
    rname, rel = parts
    audio = next(r for r in LYRIC_ROOTS if os.path.basename(r) == rname) + "/" + rel
    wd = os.path.realpath(words_dir())
    target = os.path.realpath(os.path.join(wd, rname, *(rel + ".words.json").split("/")))
    if not target.startswith(wd + os.sep) or not target.endswith(".words.json"):
        return 404, "nicht gefunden"
    try:
        if os.stat(target).st_size > WORDS_MAX:
            return 404, "nicht gefunden"
        with open(target, "rb") as f:
            data = f.read(WORDS_MAX + 1)
        if len(data) > WORDS_MAX:
            return 404, "nicht gefunden"
        doc = json.loads(data.decode("utf-8"))
        lines, sig = doc["lines"], doc["lrc"]
        ls = words_lrc_stat(audio)
        if not isinstance(lines, list) or ls is None or sig.get("size") != ls.st_size or sig.get("mtime_ns") != ls.st_mtime_ns:
            return 404, "nicht gefunden"  # the lyrics changed since the alignment: the words no longer fit
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return 404, "nicht gefunden"
    return 200, json.dumps({"lines": lines}, ensure_ascii=False, separators=(",", ":"))


_PROG_CACHE = [None, None]  # (mtime_ns, size) of state.json, its "run" part


def lyrics_progress(now=None):
    """Stage-like entry for the status page from <words>/state.json, or None (no run yet)."""
    sp = os.path.join(words_dir(), "state.json")
    try:
        st = os.stat(sp)
        key = (st.st_mtime_ns, st.st_size)
        if _PROG_CACHE[0] != key:
            _PROG_CACHE[0], _PROG_CACHE[1] = key, json.load(open(sp, encoding="utf-8")).get("run") or {}
        run = _PROG_CACHE[1]
    except (OSError, ValueError, AttributeError):
        return None
    if not run.get("total"):
        return None
    now = now or time.time()
    phase = run.get("phase") or "läuft"
    if run.get("running") and now - run.get("updated", now) > 7200:
        phase = "angehalten"  # no sign of life for 2 h (a single song takes minutes)
    if phase == "läuft" and not run.get("running"):
        phase = "angehalten"
    done, total, eta = run.get("done", 0), run["total"], run.get("eta_s")
    return {"name": "Wortgenaue Texte", "status": phase, "cur": done, "total": total, "wort": True,
            "prozent": round(100.0 * done / total, 1), "eta_s": eta if phase == "läuft" else None, "item": None,
            "seit": run.get("started", 0), "aktualisiert": run.get("updated", 0)}


# --- the background run: ONE child `lyricsalign.py run` next to the passes; never blocks the main loop
LYRICS_THREADS = int(os.environ.get("LYRICS_THREADS", "8") or 8)
LYRICS_EVERY = 6 * 3600  # a new run (for new songs) starts at most this often
LYRICS_MIN_MEM = 3 * 1024 ** 3
LYRICS_STOP = threading.Event()  # set on service stop / restart
LYRICS_PROC = [None]


def lyrics_ready():
    """Packages + models present and no stop file."""
    import glob
    return (os.path.isdir(os.path.join(LYRIC_HOME, "site", "onnxruntime")) and bool(glob.glob(os.path.join(LYRIC_HOME, "models", "*.onnx")))
            and not os.path.exists(os.path.join(LYRIC_HOME, "stop")))


def mem_available(path="/proc/meminfo"):
    """MemAvailable in bytes plus three quarters of the ZFS cache above its minimum (the kernel does not count it as available, yet ZFS
    gives it back), None where unknown."""
    try:
        for ln in open(path, encoding="utf-8"):
            if ln.startswith("MemAvailable:"):
                return int(ln.split()[1]) * 1024 + (arc_spare() if path == "/proc/meminfo" else 0)
    except (OSError, ValueError, IndexError):
        pass
    return None


def box_memory(folder="/sys/fs/cgroup"):
    """Bytes this container may still take (its file cache counts as free), None without a limit."""
    for most, used, cache in (("memory.max", "memory.current", "inactive_file"), ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes", "total_inactive_file")):
        try:
            with open(os.path.join(folder, most)) as f, open(os.path.join(folder, used)) as g, open(os.path.join(folder, os.path.dirname(most), "memory.stat")) as h:
                limit, now, stat = f.read().strip(), int(g.read()), dict(ln.split()[:2] for ln in h)
            return int(limit) - now + int(stat.get(cache, 0)) if limit.isdigit() and int(limit) < 1 << 60 else None
        except (OSError, ValueError):
            pass
    return None


def arc_spare(path="/proc/spl/kstat/zfs/arcstats"):
    try:
        d = {f[0]: int(f[2]) for f in (ln.split() for ln in open(path, encoding="utf-8")) if len(f) == 3 and f[2].isdigit()}
        return max(0, d["size"] - d["c_min"]) * 3 // 4  # measured: ZFS gave back this much while the voice model loaded
    except (OSError, ValueError, KeyError):
        return 0


def lyrics_command():
    cmd = [sys.executable, "-u", os.path.join(os.path.dirname(os.path.abspath(__file__)), "lyricsalign.py"), "run"]
    for r in LYRIC_ROOTS:
        cmd += ["--root", r]
    return cmd + ["--out", words_dir(), "--models", os.path.join(LYRIC_HOME, "models"), "--threads", str(LYRICS_THREADS), "--nice", "19",
                  "--stop-file", os.path.join(LYRIC_HOME, "stop"), "--pause-file", os.path.join(LYRIC_HOME, "pause")]


def lyrics_env():
    env = dict(os.environ)
    site = os.path.join(LYRIC_HOME, "site")
    env["PYTHONPATH"] = site + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["LYRICALIGN_HOME"] = LYRIC_HOME
    if ffconfig.POLICY[0] is not None:
        env["FF_GUARD"] = ffconfig.guard_env(ffconfig.POLICY[0])
    env["PYTHONIOENCODING"] = "utf-8"
    env["OMP_NUM_THREADS"] = str(LYRICS_THREADS)
    try:
        import imageio_ffmpeg
        env["FFMPEG"] = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    return env


_WATCH = [0.0, False]  # asked at, answer


def someone_watches(ask=None, clock=time.time):
    """True while a video plays on any device: the heavy background work then stops, so streams start and jump quickly.
    Jellyfin runs in its own container, so `nice` in this one does not help it. No answer = nobody watches."""
    if clock() - _WATCH[0] >= 5:
        try:
            _WATCH[1] = any((s.get("NowPlayingItem") or {}).get("MediaType") == "Video" and not (s.get("PlayState") or {}).get("IsPaused")
                            for s in (ask or api)("/Sessions") or [])
        except Exception:
            _WATCH[1] = False
        _WATCH[0] = clock()
    return _WATCH[1]


mediafix.WATCHING[0] = lambda: not ffconfig.CUR.on("umwandeln_beim_schauen") and someone_watches()


def lyrics_hold(p, held, want):
    """Stops or continues the child; returns whether it is stopped now."""
    if want == held or not hasattr(signal, "SIGSTOP"):
        return held
    try:
        p.send_signal(signal.SIGSTOP if want else signal.SIGCONT)
    except OSError:
        return held
    log("⏸ Wortgenaue Texte: angehalten, es wird ein Video geschaut" if want else "▶ Wortgenaue Texte: läuft weiter")
    return want


def lyrics_terminate(wait=8.0):
    """End the child (service stop / restart). SIGTERM first, SIGKILL after `wait`; never raises."""
    LYRICS_STOP.set()
    end_lyrics_child(wait)


def end_lyrics_child(wait=8.0):
    """End only the running child; the supervisor thread goes on. Never raises."""
    p = LYRICS_PROC[0]
    if p is None:
        return
    try:
        if p.poll() is None:
            p.terminate()
            if hasattr(signal, "SIGCONT"):
                p.send_signal(signal.SIGCONT)  # a stopped child ends only when it runs
            try:
                p.wait(wait)
            except Exception:
                p.kill()
    except Exception:
        pass


def lyrics_first_wait():
    """Seconds to wait before the first start: a finished run younger than LYRICS_EVERY is not repeated at once (restart of the service)."""
    try:
        run = json.load(open(os.path.join(words_dir(), "state.json"), encoding="utf-8")).get("run") or {}
        if run.get("phase") == "fertig":
            return max(0.0, run.get("updated", 0) + LYRICS_EVERY - time.time())
    except (OSError, ValueError, AttributeError):
        pass
    return 0.0


def lyrics_wait(sec):
    """Default wait of lyrics_loop in 5 s steps: True = the service stops; False = time is over or "Jetzt starten" was pressed."""
    end = time.time() + sec
    while not os.path.exists(LYRICS_NOW) and end > time.time():
        if LYRICS_STOP.wait(min(5.0, end - time.time())):
            return True
    return LYRICS_STOP.is_set()


def lyrics_gate(waitf, seconds, auto):
    """Pause before the next run: `seconds` (automatic) or, with "Durchläufe automatisch" off, until the button. True = stop."""
    while True:
        on = auto()
        if waitf(seconds if on else 3600):
            return True
        if take_flag(LYRICS_NOW) or (on and auto()):
            return False


def lyrics_loop(popen=subprocess.Popen, waitf=None, clock=time.time, first_wait=None, auto=None):
    """Supervisor thread. Starts the child when allowed, waits for it in small steps (stop event), then waits out LYRICS_EVERY
    (counted from the start) or, after a crash, a growing back-off. `waitf(seconds)` -> True when the service is stopping.
    "Durchläufe automatisch" off: a run starts only after "Jetzt kompletten Durchlauf starten"."""
    waitf = waitf or lyrics_wait
    auto = auto or auto_on
    fails = 0
    if lyrics_gate(waitf, lyrics_first_wait() if first_wait is None else first_wait, auto):
        return
    while not LYRICS_STOP.is_set() and ffconfig.CUR.on("wortgenau"):
        if not lyrics_ready():
            lyrics_setup()
        if not lyrics_ready():
            if waitf(600):
                return
            continue
        japanese_setup()
        if karaoke_wants():  # one heavy job at a time
            take_flag(LYRICS_NOW)  # a run follows anyway; the file would end every wait at once
            if waitf(30):
                return
            continue
        mem = mem_available()
        if mem is not None and mem < LYRICS_MIN_MEM:
            log(f"Wortgenaue Texte: Start verschoben, nur {mem / 1024 ** 3:.1f} GB Speicher frei")
            if waitf(600):
                return
            continue
        t0 = clock()
        try:
            with open(os.path.join(LYRIC_HOME, "run-child.log"), "w", encoding="utf-8") as lf:
                LYRICS_PROC[0] = popen(lyrics_command(), env=lyrics_env(), stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            log("▶ Wortgenaue Texte: Lauf gestartet")
        except Exception as e:
            err("Wortgenaue Texte", "Start fehlgeschlagen", e)
            fails += 1
            if waitf(min(3600, 60 * 2 ** fails)):
                return
            continue
        held, yielded = False, False
        while LYRICS_PROC[0].poll() is None:
            if karaoke_wants():  # ended, not stopped: a stopped process keeps the memory karaoke needs; the run resumes
                log("⏸ Wortgenaue Texte: beendet für ein Karaoke-Lied, geht danach weiter")
                end_lyrics_child()
                yielded = True
                break
            held = lyrics_hold(LYRICS_PROC[0], held, someone_watches())
            if waitf(5) or not ffconfig.CUR.on("wortgenau"):
                lyrics_terminate()
                return
        if yielded:
            continue
        rc = LYRICS_PROC[0].returncode
        if rc == 0:
            fails = 0
            pause = max(0.0, LYRICS_EVERY - (clock() - t0))
        else:
            fails += 1
            pause = min(3600, 60 * 2 ** fails)
            log(f"Wortgenaue Texte: Lauf endete mit Code {rc} (neuer Versuch in {int(pause / 60)} Min.)")
        if (lyrics_gate(waitf, pause, auto) if rc == 0 else waitf(pause)):
            return


LYRIC_MODELS = {  # file -> (address with a fixed version, sha256). The aligner is CC-BY-NC-4.0: private use only
    "Kim_Vocal_2.onnx": ("https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/Kim_Vocal_2.onnx",
                         "ce74ef3b6a6024ce44211a07be9cf8bc6d87728cc852a68ab34eb8e58cde9c8b"),
    "model_int8.onnx": ("https://huggingface.co/onnx-community/mms-300m-1130-forced-aligner-ONNX/resolve/2100fb247d8e43962eef24491597fbeb8b469531/onnx/model_int8.onnx",
                        "2eb5c3d2f6db2ef476aa7a7e1e5800145973e9064eb5292b1b9b8ada1207712a"),
    "vocab.json": ("https://huggingface.co/onnx-community/mms-300m-1130-forced-aligner-ONNX/resolve/2100fb247d8e43962eef24491597fbeb8b469531/vocab.json",
                   "0ff83fc9d044537f7c72d92db15b04917f1e50cada799957963bca61e4305971"),
    # English songs: wav2vec2-large-960h-lv60-self (Apache-2.0), clearly more exact than the aligner above (lyricsalign.LANG_MODELS)
    "en.onnx": ("https://huggingface.co/linandrea/wav2vec2-large-960h-lv60-self-onnx/resolve/20eaa6d7ea9cd7abb5460b4a697010ca3562377d/onnx/model.onnx",
                "581a140ecbe710e3cc7727a5faf9355f90d65d70771ed2d20f34a7add65e845c"),
    "en_vocab.json": ("https://huggingface.co/linandrea/wav2vec2-large-960h-lv60-self-onnx/resolve/20eaa6d7ea9cd7abb5460b4a697010ca3562377d/vocab.json",
                      "4178db26b3c7570f6a47f14ac6a1c7b32950b8c2800fb097287e53776934f1c5"),
}
_SETUP_AT = [0.0]


def fetch_checked(url, dst, sha, opener=urllib.request.urlopen):
    """Download to <dst>.part; only a file with the expected sha256 gets its name."""
    import hashlib
    tmp, h = dst + ".part", hashlib.sha256()
    try:
        with opener(url, timeout=60) as r, open(tmp, "wb") as f:
            for b in iter(lambda: r.read(1 << 20), b""):
                h.update(b)
                f.write(b)
        if h.hexdigest() != sha:
            raise RuntimeError("Prüfsumme stimmt nicht")
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


_JA_SETUP_AT = [0.0]


def japanese_setup():
    """Kanji readings for Japanese lyrics: janome (Apache-2.0), loaded by the user's own install under the same switch as the
    models. Also on installations that already have everything else; without it Japanese songs stay as they are."""
    site = os.path.join(LYRIC_HOME, "site")
    if os.path.isdir(os.path.join(site, "janome")) or not ffconfig.CUR.on("wortgenau_laden") or time.time() - _JA_SETUP_AT[0] < 6 * 3600:
        return
    _JA_SETUP_AT[0] = time.time()
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--only-binary=:all:", "--target", site, "janome==0.5.3"],
                           capture_output=True, text=True, timeout=3600)
        if r.returncode:
            raise RuntimeError((r.stderr.strip().splitlines() or ["pip fehlgeschlagen"])[-1])
        log("✓ Wortgenaue Texte: Japanisch eingerichtet")
    except Exception as e:
        err("Wortgenaue Texte", "Japanisch einrichten", e, " (neuer Versuch in 6 Std.)")


def lyrics_setup():
    """Packages and models for the word lyrics, only after the separate switch wortgenau_laden. At most one try in 6 hours."""
    if not ffconfig.CUR.on("wortgenau_laden") or os.path.exists(os.path.join(LYRIC_HOME, "stop")) or time.time() - _SETUP_AT[0] < 6 * 3600:
        return
    _SETUP_AT[0] = time.time()
    models, site = os.path.join(LYRIC_HOME, "models"), os.path.join(LYRIC_HOME, "site")
    try:
        os.makedirs(models, exist_ok=True)
        log("▶ Wortgenaue Texte: Modelle werden geladen (etwa 1,7 GB, einmalig)")
        for name, (url, sha) in LYRIC_MODELS.items():
            if not os.path.exists(os.path.join(models, name)):
                fetch_checked(url, os.path.join(models, name), sha)
        if not os.path.isdir(os.path.join(site, "onnxruntime")):
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--only-binary=:all:", "--target", site, "onnxruntime", "numpy"],
                               capture_output=True, text=True, timeout=3600)
            if r.returncode:
                raise RuntimeError((r.stderr.strip().splitlines() or ["pip fehlgeschlagen"])[-1])
        log("✓ Wortgenaue Texte: Modelle geladen")
    except Exception as e:
        err("Wortgenaue Texte", "Einrichtung", e, " (neuer Versuch in 6 Std.)")


def api(path, method="GET", body=None):
    return ffconfig.map_answer(api_raw(path, method, body), ffconfig.CUR.pathmap())


def api_raw(path, method="GET", body=None, timeout=60):
    # Jellyfin 10.11+/12 dropped the legacy X-Emby-Token header; this is the current scheme.
    auth = f'MediaBrowser Client="Fire Free Trailers", Device="TrueNAS", DeviceId="fire-free-trailers", Version="1.0", Token="{KEY.strip()}"'
    headers = {"Authorization": auth, "Accept": "application/json"}
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(URL + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return json.loads(body) if body else None


def api_bytes(path):
    """Raw bytes from Jellyfin (images), with the same authorization as api()."""
    auth = f'MediaBrowser Client="Fire Free Trailers", Device="TrueNAS", DeviceId="fire-free-trailers", Version="1.0", Token="{KEY.strip()}"'
    with urllib.request.urlopen(urllib.request.Request(URL + path, headers={"Authorization": auth}), timeout=60) as r:
        return r.read()


KARAOKE_MODEL = "Kim_Vocal_2.onnx"


def karaoke_setup_problem():
    if not ffconfig.CUR.on("karaoke"):
        return "Karaoke ist ausgeschaltet"
    if not os.path.isfile(os.path.join(LYRIC_HOME, "models", KARAOKE_MODEL)) or not os.path.isdir(os.path.join(LYRIC_HOME, "site", "onnxruntime")):
        return "Modell ist nicht geladen (Schalter „Modelle für wortgenaue Liedtexte herunterladen“)"
    return None


def karaoke_problem():
    """Why no instrumental can be made right now, or None."""
    p = LYRICS_PROC[0]
    if p is not None and p.poll() is None:
        return karaoke_setup_problem() or "wortgenaue Texte werden gerade beendet"
    mem = mem_available()
    return karaoke_setup_problem() or ("zu wenig Speicher frei" if mem is not None and mem < LYRICS_MIN_MEM else None)


def karaoke_wants():
    """True: the word alignment makes room. Memory is not asked (the alignment child is what may be using it)."""
    if KARAOKE.running is not None:
        return True
    return KARAOKE.next_job() is not None and not karaoke_setup_problem() and not KARAOKE.full() and not someone_watches()


def karaoke_command(src, dst):
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lyricsalign.py")
    return [sys.executable, "-u", script, "karaoke", "--in", src, "--out", dst, "--model", os.path.join(LYRIC_HOME, "models", KARAOKE_MODEL),
            "--threads", str(LYRICS_THREADS), "--nice", "19"]


KARAOKE = karaoke.Karaoke(lambda: os.path.join(LYRIC_HOME, "karaoke"), karaoke_command, lyrics_env, karaoke_problem, someone_watches, log,
                          float(os.environ.get("KARAOKE_MAX_GB") or 5) * 1e9)


def takt_command(src):
    return mediafix.lowest() + [sys.executable, "-u", os.path.join(os.path.dirname(os.path.abspath(__file__)), "beats.py"), "--in", src]


def takt_env():
    return dict(lyrics_env(), OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")  # one core is enough


def takt_songs():
    """[(id, path)] of every song below the music and playlist folders."""
    roots, out, start = ffconfig.CUR.roots["musik"] + ffconfig.CUR.roots["playlists"], [], 0
    while True:
        page = api(f"/Items?IncludeItemTypes=Audio&Recursive=true&Fields=Path&EnableImages=false&SortBy=DateCreated&StartIndex={start}&Limit=1000")["Items"]
        out += [(i["Id"], i["Path"]) for i in page if i.get("Path") and ffconfig.under(i["Path"], roots)]
        if len(page) < 1000:
            return out
        start += 1000


def takt_problem():
    if not ffconfig.CUR.on("takt"):
        return "Messen ist ausgeschaltet"
    if not os.path.isdir(os.path.join(LYRIC_HOME, "site", "numpy")):
        return "es fehlen Pakete, dafür „Wortgenaue Liedtexte“ und „Modelle für wortgenaue Liedtexte herunterladen“ einschalten"  # only lyrics_loop() loads them
    return None


def takt_busy():
    """Why nothing is measured right now, or None. Conversions are no reason: they can run for months, and this takes one core."""
    if not auto_on():
        return "Durchläufe automatisch ist aus"
    if someone_watches():
        return "es wird ein Video geschaut"
    return lyrics_busy()


def lyrics_busy():
    """The word alignment or karaoke computes (8 threads): no second heavy job next to a conversion."""
    if LYRICS_PROC[0] is not None and LYRICS_PROC[0].poll() is None:
        return "wortgenaue Texte werden berechnet"
    return "Karaoke wird berechnet" if karaoke_wants() else None


def takt_text():
    """For the help text of the switch: how far, and why it stands still."""
    if not ffconfig.CUR.on("takt") or not TAKT.file:
        return ""  # not asked: progress() would create the database
    try:
        p = TAKT.progress()
    except Exception:  # e.g. the own disk is full: the page must still open
        p = {"gemessen": 0, "gesamt": 0}
    why = None if p["gesamt"] and p["gemessen"] == p["gesamt"] else takt_problem() or TAKT.waiting  # as of its last look, Jellyfin is not asked
    return (f" Gemessen: {p['gemessen']} von {p['gesamt']} Liedern." if p["gesamt"] else "") + (f" Wartet gerade: {why}." if why else "")


def voice_problem():
    if not ffconfig.CUR.on("dj_stimme"):
        return "Die eigene DJ-Stimme ist ausgeschaltet"
    if not VOICE.ready():
        return "Die eigene DJ-Stimme ist noch nicht geladen"
    if VOICE.proc is not None:
        return None
    if (box := box_memory()) is not None and box < voice.MIN_MEM:
        return f"der Container darf zu wenig Arbeitsspeicher benutzen ({voice.MIN_MEM // 1024 ** 3} GB müssen darin frei sein)"
    mem = mem_available()
    return "zu wenig Speicher frei" if mem is not None and mem < voice.MIN_MEM else None


def voice_busy():
    return stories_busy() or lyrics_busy()


def voice_view():
    on = ffconfig.CUR.on("dj_stimme")
    if not on or not VOICE.ready():
        return {"an": on, "bereit": False}
    return dict(VOICE.progress(), an=True, bereit=True)


GEMINI_FILE = os.path.join(HOME, "gemini.key")  # typed in on the page, readable for the service only; never shown again, never logged


def gemini_key():
    try:
        with open(GEMINI_FILE, encoding="ascii") as f:
            return f.read().strip()
    except (OSError, ValueError):
        return ""


def set_gemini_key(v):
    """-> (code, text). "" takes it away."""
    if not isinstance(v, str) or not re.fullmatch(r"[\w.\-]{20,200}|", v.strip(), re.A):
        return 400, "Das sieht nicht wie ein Gemini-Schlüssel aus."
    if v.strip():
        tmp = GEMINI_FILE + ".tmp"
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(v.strip())
        os.replace(tmp, GEMINI_FILE)
        STORIES.unstop()
    else:
        with contextlib.suppress(FileNotFoundError):
            os.remove(GEMINI_FILE)
    log("Einstellungen: Gemini-Schlüssel " + ("gespeichert" if v.strip() else "gelöscht"))
    return 200, "Schlüssel gespeichert." if v.strip() else "Schlüssel gelöscht."


def story_songs():
    """Every song Jellyfin knows, as stories.py wants it."""
    out, start = [], 0
    while True:
        page = api(f"/Items?IncludeItemTypes=Audio&Recursive=true&EnableImages=false&SortBy=DateCreated&StartIndex={start}&Limit=1000")["Items"]
        out += [{"id": i["Id"], "title": i.get("Name") or "", "artist": (i.get("Artists") or [i.get("AlbumArtist") or ""])[0], "album": i.get("Album") or "",
                 "year": i.get("ProductionYear") or 0} for i in page]
        if len(page) < 1000:
            return out
        start += 1000


def story_ranks():
    """{song: how much it is heard}, of all users together: favourites and what ran lately first."""
    out, month = {}, time.strftime("%Y-%m-%d", time.gmtime(time.time() - 30 * 86400))
    for u in api("/Users"):
        for only in ("IsPlayed", "IsFavorite"):
            for i in api(f"/Items?userId={u['Id']}&IncludeItemTypes=Audio&Recursive=true&EnableImages=false&Filters={only}")["Items"]:
                d = i.get("UserData") or {}
                n = 20 if only == "IsFavorite" else min(d.get("PlayCount") or 0, 50) + (30 if (d.get("LastPlayedDate") or "") >= month else 0)
                out[i["Id"]] = out.get(i["Id"], 0) + n
    return out


def stories_busy():
    """Nearly all of it is waiting for the net: only a video goes first."""
    return "Durchläufe automatisch ist aus" if not auto_on() else "es wird ein Video geschaut" if someone_watches() else None


def stories_view():
    return dict(STORIES.progress() if STORIES.file else {}, an=ffconfig.CUR.on("dj_geschichten"), schluessel=os.path.exists(GEMINI_FILE))


STORIES = stories.Stories(story_songs, story_ranks, gemini_key, lambda: int(saved_config().get("geschichten_anfragen") or 40),
                          lambda: ffconfig.CUR.on("dj_geschichten"), stories_busy, log)
VOICE = voice.Voice(lambda: os.path.join(HOME, "stimme"), voice_problem, log, voice_busy, lambda: int(saved_config().get("stimme_platz") or 2) * 10 ** 9,
                    lambda: STORIES.texts() if ffconfig.CUR.on("dj_geschichten") else [], lambda: (ffmpeg_args() or [None, "ffmpeg"])[1])
STORIES.spoken = VOICE.has
TAKT = beats.Takt(takt_command, takt_env, takt_songs, takt_problem, takt_busy, log)
def turn_switch(key, v):
    """A switch set from an app, with the same checks as on the status page."""
    return do_settings({"aktion": "funktion", "id": key, "wert": v})[:2]


HOUSE = homeassistant.Home(HOME, log, api, lambda key: saved_config().on(key), load_json, save_json, turn_switch)
QUOTES = quotes.Quotes(os.path.join(HOME, "zitate.db"), log)
APP = appapi.Api(lambda: URL, words_item_path,
                 {"platz": appapi.Report(lambda: platz.build(api), log),
                  "check": appapi.Report(lambda: libcheck.build(api, ffconfig.CUR.roots["musik"] + ffconfig.CUR.roots["playlists"],
                                                                 mediafix.broken(VIDEO_CHECK, load_json)), log)},
                 KARAOKE, lambda key: ffconfig.CUR.on(key), takt=TAKT, voice=VOICE, stories=STORIES, settings=(settings_view, do_settings), home=HOUSE, quotes=QUOTES)


def target_for(item):
    """Where Jellyfin looks for a local trailer of this item, or None if the path is unusable."""
    path = item.get("Path") or ""
    if not ffconfig.under(path, ffconfig.CUR.video_roots()):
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
        named = re.compile(title_rx(item), re.I)  # KinoCheck sometimes answers with another film's trailer ("Der Pianist" got "The Pitt")
        out += [f"https://www.youtube.com/watch?v={v['youtube_video_id']}" for v in vids
                if v and v.get("youtube_video_id") and named.search(v.get("title") or "")]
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
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "yt-dlp[default]"], capture_output=True, text=True, timeout=600)
        why = (r.stderr or "").strip()[-200:] if r.returncode else ""
    except (OSError, subprocess.TimeoutExpired) as e:
        why = type(e).__name__
    if why:  # the pass goes on with the installed version
        log(f"yt-dlp nicht aktualisiert, weiter mit der vorhandenen Version: {why}")


def download(url, target, searched=False):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = work_tmp(target, ".part.mp4")  # hidden work folder: a broken download must not show up in Jellyfin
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
    tmp = work_tmp(path, ".final.mp4")  # hidden work folder, never a ghost movie in Jellyfin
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
    tmp = work_tmp(path, ".crop.mp4")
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
    tmp = work_tmp(path, ".cut.mp4")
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
    tmp = work_tmp(path, ".cut.mp4")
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
            with open(p, encoding="utf-8", errors="replace") as f:
                names.update(m.group(1) for m in re.finditer(r"(?: ok   |✓ Trailer: )(.+?) <- (KinoCheck[^|]*)\|", f.read()))
        except OSError:
            pass
    return names


def cut_once(items, state, fn, name, label, side, key):
    """Trailers from a KinoCheck channel lose their intro / end card, once per file. Returns how many were cut."""
    names = kinocheck_names()
    done = load_json(state, {})
    todo = []
    for i in items:
        path = target_for(i)
        if i["Name"] in names and path and os.path.exists(path) and done.get(path) != os.path.getmtime(path):
            todo.append((i, path))
    if not todo:
        return 0
    P = Progress(name, len(todo), f"Trailer auf {label} prüfen")
    cut = 0
    for i, path in todo:
        try:
            t = fn(path)
            if t:
                cut += 1
                count(key)
                log(f"✂ {label}: {i['Name']} ({side} {t:.1f} s abgeschnitten)")
        except Exception as e:
            err(name, i["Name"], e)
        done[path] = os.path.getmtime(path)
        save_json(state, done)
        P.step(i["Name"])
    P.done(f"{cut} abgeschnitten")
    return cut


def intros_once(items):
    return cut_once(items, TRIMMED, cut_intro, "Intros", "Intro", "erste", "intros")


def outros_once(items):
    return cut_once(items, OUTRO, cut_outro, "Outros", "Outro", "letzte", "outros")


def trailer_files():
    """Every trailer file on disk (found by name, not through Jellyfin, whose paths can lag behind a move)."""
    for root in ffconfig.CUR.roots["filme"] + ffconfig.CUR.roots["serien"]:
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not ffconfig.skip_dir(x)]
            for n in files:
                if n.endswith("-trailer.mp4") or (n == "trailer.mp4" and os.path.basename(d) == "trailers"):
                    yield os.path.join(d, n)


def bars_once():
    """Each trailer file is checked once for black bars; a replaced file (new mtime) is checked again."""
    done = load_json(CROPPED, {})
    todo = [p for p in trailer_files() if done.get(p) != os.path.getmtime(p)]
    if not todo:
        return 0
    P = Progress("Schwarze Ränder", len(todo), "Trailer auf schwarze Ränder prüfen")
    cut = 0
    for path in todo:
        mtime = os.path.getmtime(path)
        name = os.path.basename(os.path.dirname(path) if path.endswith("/trailer.mp4") else path)
        try:
            crop = crop_bars(path)
            if crop:
                cut += 1
                count("crops")
                log(f"✂ Ränder: {name} ({crop[0]}x{crop[1]})")
        except Exception as e:
            err("Schwarze Ränder", name, e)
        done[path] = os.path.getmtime(path) if os.path.exists(path) else mtime
        save_json(CROPPED, done)
        P.step(name)
    P.done(f"{cut} beschnitten")
    return cut


def theme_target(item):
    """theme.mp3 in the title's own folder; None for a movie that still lies loose in a shared folder."""
    path = item.get("Path") or ""
    if not ffconfig.under(path, ffconfig.CUR.video_roots()):
        return None
    folder = path if item["Type"] == "Series" else os.path.dirname(path)
    if not os.path.isdir(folder) or os.path.normpath(folder) in ffconfig.CUR.roots["filme"] + ffconfig.CUR.roots["serien"]:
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
    tmp = work_tmp(target, ".part")  # hidden work folder: an aborted "theme.mp3.part" became a fake movie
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

    replace = ffconfig.CUR.on("vorhandene_ersetzen")

    def wanted(i):
        target = theme_target(i)
        if target and not replace and os.path.exists(target):
            return False  # a theme that is there already stays
        return bool(target) and time.time() - failed.get("theme:" + i["Id"], 0) >= 7 * 86400 and not (i["Id"] in hq and os.path.exists(target))

    todo = [i for i in items if wanted(i)]
    if not todo:
        return 0
    P = Progress("Titelmusik", len(todo), "Titel ohne (guten) Titelsong")
    fails = 0
    for i in todo:
        target = theme_target(i)
        err_obj, got = None, None
        for url, only in theme_sources(i):  # an existing theme is replaced only by a successful new download
            try:
                got = download_theme(url, target, only)
                err_obj = None
                break
            except Exception as e:
                err_obj = e
        if err_obj:
            failed["theme:" + i["Id"]] = time.time()
            save_json(failed_path, failed)
            if os.path.exists(target) and audio_kbps(target) < MIN_KBPS:
                os.remove(target)  # nothing better found and the old one is low quality: rather no theme
                log(f"✗ Titelmusik: {i['Name']} entfernt: schlechte Qualität, keine bessere Quelle")
            else:
                err("Titelmusik", i["Name"], err_obj)
            fails += 1
        else:
            added += 1
            hq.add(i["Id"])
            save_json(THEMES_HQ, sorted(hq))
            count("themes")
            log(f"✓ Titelmusik: {i['Name']} <- {short(got, 50)}")
        P.step(i["Name"])
        time.sleep(3)
    save_json(THEMES_HQ, sorted(hq))
    P.done(f"{added} geladen, {fails} ohne Treffer")
    return added


def trailers_once(items):
    """Download/renew trailers, then cut channel intros and black bars (same thread: they touch the same files).
    Returns (trailers done, files fixed, True if files exist that Jellyfin has not linked yet)."""
    failed = load_json(FAILED, {})
    renewed = set(load_json(RENEWED, []))
    c = ffconfig.CUR
    replace, asked = c.on("vorhandene_ersetzen"), set(load_json(REQUESTED, []))
    todo = [i for i in items if not i.get("LocalTrailerCount") or (i["Id"] not in renewed and (replace or i["Id"] in asked))]
    if c.dry("vorhandene_ersetzen"):
        log(f"Vorhandene ersetzen (Probelauf): {sum(1 for i in items if i.get('LocalTrailerCount') and i['Id'] not in renewed)} Trailer würden neu geladen, nichts geändert")
    if not c.on("trailer"):
        todo = []
    todo.sort(key=lambda i: not i.get("RemoteTrailers"))  # linked trailers first, searches after

    def wanted(i):  # same skips as the loop below: only titles that really get a download attempt count
        t = target_for(i)
        return bool(t) and os.path.exists(t) == bool(i.get("LocalTrailerCount")) and time.time() - failed.get(i["Id"], 0) >= 7 * 86400

    if c.on("trailer"):  # one line per pass: where every title stands, so "why so few?" has an answer
        has = sum(1 for i in items if i.get("LocalTrailerCount"))
        tg = {i["Id"]: target_for(i) for i in todo}
        wait = [i for i in todo if tg[i["Id"]] and time.time() - failed.get(i["Id"], 0) < 7 * 86400]
        other = sum(1 for i in todo if i.get("LocalTrailerCount") and tg[i["Id"]] and not os.path.exists(tg[i["Id"]]))
        log(f"Trailer-Übersicht: {len(items)} Titel, {has} mit Trailer"
            + (f" ({len(renewed & {i['Id'] for i in items})} schon erneuert)" if replace else "")
            + f", {sum(1 for i in todo if wanted(i))} jetzt dran, {len(wait)} warten nach erfolgloser Suche (7 Tage)"
            + f", {sum(1 for i in todo if not tg[i['Id']])} ohne passenden Ordner"
            + (f", {other} mit anders benanntem Trailer (bleibt)" if other else ""))
    P = Progress("Trailer", sum(1 for i in todo if wanted(i)), f"von {len(items)} Titeln laden oder erneuern" if c.on("trailer") else None)
    done = fails = 0

    def sync():  # "Trailer neu suchen" pressed meanwhile: our in-memory copies must not write the entry back
        for rid in drain_renew():
            renewed.discard(rid)
            failed.pop(rid, None)

    skipped = {"no path": [], "file exists, Jellyfin ignores it": []}
    for i in todo:
        sync()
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
            last, searched = None, False
            got = None
            for url, searched in sources_for(i):  # first source with an HD trailer wins
                try:
                    got = download(url, target, searched and trailer_filter(i))
                    last = None
                    break
                except Exception as e:  # blocked, removed, or no 720p+ stream: next source
                    last = e
            if last:
                raise last
            note = finalize(target, got.lower().startswith("kinocheck"))
            renewed.add(i["Id"])
            if i["Id"] in asked:
                asked.discard(i["Id"])
                save_json(REQUESTED, sorted(set(load_json(REQUESTED, [])) - {i["Id"]}))
            sync()
            save_json(RENEWED, sorted(renewed))
            done += 1
            count("trailers")
            try:  # tell Jellyfin right away (cheap per-item refresh), so the trailer shows up without a full scan
                api(f"/Items/{i['Id']}/Refresh?MetadataRefreshMode=Default&ImageRefreshMode=None&ReplaceAllMetadata=false", "POST")
            except Exception:
                pass
            log(f"✓ Trailer: {i['Name']} <- {got}" + (f" | {note}" if note else ""))  # kinocheck_names() reads this line
        except Exception as e:  # one bad trailer must not stop the rest; an old trailer stays
            failed[i["Id"]] = time.time()
            sync()
            save_json(FAILED, failed)
            fails += 1
            err("Trailer", i["Name"], e, " (alter Trailer bleibt)" if renew else "")
        P.step(i["Name"])
        time.sleep(5)  # be gentle with YouTube
    for why, names in skipped.items():
        if names:
            log(f"Trailer übersprungen ({'kein Pfad' if why == 'no path' else 'Datei da, Jellyfin ignoriert sie'}): {len(names)}: " + "; ".join(names[:15]))
    sync()
    save_json(FAILED, failed)
    P.done(f"{done} geladen, {fails} ohne Treffer", quiet=not c.on("trailer"))
    cropped = 0
    if c.on("trailer_schneiden"):
        intros_once(items)
        outros_once(items)  # before the bar check: the cut file gets a new mtime and is checked for bars again
        cropped = bars_once()
    elif c.dry("trailer_schneiden"):
        checked = load_json(CROPPED, {})
        log(f"Trailer schneiden (Probelauf): {sum(1 for p in trailer_files() if checked.get(p) != os.path.getmtime(p))} Trailer würden geprüft und bei Bedarf beschnitten, nichts geändert")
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
    c = ffconfig.CUR
    modes = {"new": c.get("musikvideos"), "k4": c.get("musikvideos_4k"), "existing": c.get("musikvideos_vorhandene")}
    n = musicvideos.run(api, log, MV_STATE, load_json, save_json, ffmpeg_args(), (UID, GID), api_bytes, MV_META,
                        progress=Progress, count=count, **modes) if set(modes.values()) & {"an", "probelauf"} else 0
    lists = (MV_META, MV_META.replace(".json", "-4k.json"))  # path lists: the old mp4 name follows to the mkv
    try:
        k = musicvideos.add_search_titles(musicvideos.ROOT, log=log) if c.on("musikvideos_vorhandene") else 0
        if k:
            log(f"✓ Musikvideos: {k} über den Künstlernamen auffindbar gemacht")
            api("/Library/Refresh", "POST")
    except Exception as e:
        err("Musikvideos", "Suchtitel abgebrochen", e)
    try:  # after the downloads (same thread: nothing else touches the files meanwhile); needs no GPU and no exclusive()
        if os.path.exists(MVREMUX_UNDO) and c.on("musikvideos_umpacken"):
            os.remove(MVREMUX_UNDO)  # one try only
            log(f"Musikvideos: {mvremux.undo(MVREMUX_JOURNAL, log, load_json, save_json, lists)} mkv zurück zu mp4")
            api("/Library/Refresh", "POST")
        if c.active("musikvideos_umpacken"):
            mvremux.run(log, MVREMUX_FLAG, MVREMUX_JOURNAL, MVREMUX_USERDATA, ffmpeg_args(), api, load_json, save_json, lists,
                        root=musicvideos.ROOT, apply=False if c.dry("musikvideos_umpacken") else None)
    except Exception as e:
        err("Musikvideos", "Umpacken abgebrochen", e)
    return n


def tidy_once():
    """One library rename (library_tidy.py), started by the flag file TIDY_FLAG. Runs here, as the app's user, so new
    folders belong to Jellyfin's group; the path-keyed state files follow the moves so nothing is redone."""
    if not os.path.exists(TIDY_FLAG):
        return
    os.remove(TIDY_FLAG)  # one try only, also when it fails
    c = ffconfig.CUR
    items = library_tidy.fetch_items()
    for v in items.values():
        ffconfig.map_answer({"Items": v}, c.pathmap())
    if c.legacy:
        return tidy_root(os.path.dirname(MOVIES), "Filme", "Serien", items)
    for area in ("filme", "serien"):
        for folder in c.roots[area]:
            name = os.path.basename(folder)
            tidy_root(os.path.dirname(folder), name if area == "filme" else None, name if area == "serien" else None, items)


def tidy_root(root, movies, series, items):
    c = ffconfig.CUR
    library_tidy.JF_ROOT = root.rstrip("/")
    p = library_tidy.plan(root, items, movies, series)
    what = "" if c.legacy else "-" + (re.sub(r"[^0-9A-Za-z]+", "_", os.path.join(root, movies or series)).strip("_") or "x")
    if c.dry("aufraeumen"):
        library_tidy.write_plan(p, os.path.join(HOME, f"tidy-plan{what}.txt"))
        log(f"Aufräumen (Probelauf) {movies or series}: {sum(1 for o in p.ops if o[0] == 'mv')} Umbenennungen geplant, nichts geändert (Liste: tidy-plan{what}.txt)")
        return
    library_tidy.write_plan(p, os.path.join(HOME, f"tidy-applied{what}.txt"))
    undo = f"{root}/undo-library-tidy.sh" if c.legacy else os.path.join(HOME, "undo-library-tidy.sh")
    moves = [(s, shown) for k, s, d, shown in p.ops if k == "mv"]
    try:
        library_tidy.apply(root, p.ops, os.path.join(root, "configstorage", "data", "collections") if c.legacy else None, undo)
    finally:  # also after a partial run: keys of the files moved so far must follow (unmoved paths stay as they are)
        for state in (CROPPED, TRIMMED, OUTRO, AV1_STATE):
            old = load_json(state, {})
            save_json(state, {moved(k, moves) if not os.path.exists(k) else k: v for k, v in old.items()})
    log(f"✓ Bibliotheken aufgeräumt: {len(moves)} Umbenennungen/Verschiebungen (rückgängig: {undo})")
    api("/Library/Refresh", "POST")


def moved(path, moves):
    """Where `path` lies after the moves (each move renames a file or a whole folder)."""
    for src, dst in moves:
        if path == src or path.startswith(src + "/"):
            path = dst + path[len(src):]
    return path


def playlists_once():
    """Music playlist folders -> real album folders + Jellyfin playlists (musicfix.py), once, started by PLAYLIST_FLAG."""
    if not os.path.exists(PLAYLIST_FLAG):
        return
    os.remove(PLAYLIST_FLAG)
    c = ffconfig.CUR
    if not c.roots["musik"] or not musicfix.PLAYLIST_FOLDERS:
        log("Mix-Playlists: kein Musikordner gewählt oder mixplaylist_ordner ist leer, nichts zu tun")
        return
    if c.dry("mixplaylists"):
        res = musicfix.apply_playlists(log, api, root=c.roots["musik"][0], dry=True, owner=(UID, GID), out_dir=os.path.join(HOME, "reports", "playlists-probelauf"))
        log(f"Mix-Playlists (Probelauf): {res['moves']} Songs würden verschoben, nichts geändert")
        return
    res = musicfix.apply_playlists(log, api, root=c.roots["musik"][0], dry=False, owner=(UID, GID))
    log(f"✓ Playlists angelegt: {res}")
    count("playlists", len(res) if hasattr(res, "__len__") and not isinstance(res, str) else 1)


PL_FOLDERS = ()


def wait_scan(minutes=60):
    """Until Jellyfin's library scan is over (it must have started first: give it a minute)."""
    time.sleep(60)
    end = time.time() + minutes * 60
    while time.time() < end:
        if not [t for t in api("/ScheduledTasks") if t.get("Key") == "RefreshLibrary" and t.get("State") == "Running"]:
            return
        time.sleep(30)


def tree_size(p):
    """(files, bytes) below p."""
    n = b = 0
    for d, _, files in os.walk(p):
        for f in files:
            n += 1
            b += os.path.getsize(os.path.join(d, f))
    return n, b


def move_folder(src, dst, journal=lambda: None):
    """Folder move that never leaves a half copy under the final name: a rename where possible; across datasets (EXDEV)
    the copy goes to `<parent of dst>/.fft-work/<name>` first, is compared (files, bytes), renamed into place, journaled,
    and only then is the source deleted. Any other error is raised untouched."""
    try:
        os.rename(src, dst)
        journal()
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    work = os.path.join(os.path.dirname(dst), ".fft-work")
    os.makedirs(work, exist_ok=True)
    if not os.path.exists(os.path.join(work, ".ignore")):
        open(os.path.join(work, ".ignore"), "w").close()
    tmp = os.path.join(work, os.path.basename(dst))
    if os.path.lexists(tmp):
        shutil.rmtree(tmp)  # leftover of an interrupted copy
    try:
        shutil.copytree(src, tmp)
        if tree_size(src) != tree_size(tmp):
            raise RuntimeError(f"Kopie von {os.path.basename(src)} stimmt nicht mit dem Original überein")
        os.rename(tmp, dst)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        try:
            if not [n for n in os.listdir(work) if n != ".ignore"]:
                os.remove(os.path.join(work, ".ignore"))
                os.rmdir(work)
        except OSError:
            pass
    journal()
    shutil.rmtree(src)


def split_once():
    """Album folders that only hold playlist songs move to their own library 'Playlist-Songs', so the album view of
    'Musik' shows the real albums only; then the playlists are matched again AFTER the scan (matching right after the
    move found the old, soon deleted items: the playlists came out nearly empty). Started by SPLIT_FLAG."""
    if not os.path.exists(SPLIT_FLAG) or not ffconfig.CUR.legacy or not ffconfig.CUR.on("mixplaylists"):
        return  # one-time step of the existing installation (its folder names are fixed below)
    os.remove(SPLIT_FLAG)
    music, dest = "/data/Musik", "/data/Musik-Playlists"
    moved = {json.loads(l)["dst"] for l in open("/data/Musik-Moves.jsonl")}
    audio = (".flac", ".mp3", ".m4a", ".ogg", ".opus", ".wav")
    only = []
    for d in sorted({m.split("/")[0] for m in moved}):
        p = os.path.join(music, d)
        aud = [f for f in os.listdir(p) if f.lower().endswith(audio)] if os.path.isdir(p) else []
        if aud and all(f"{d}/{f}" in moved for f in aud):
            only.append((d, d))
    only += [(d, f"Doppelt - {d}") for d in PL_FOLDERS if os.path.isdir(os.path.join(music, d))]  # copies of songs kept elsewhere
    os.makedirs(dest, exist_ok=True)
    with open("/data/Musik-Playlists-Moves.jsonl", "a") as j:
        for d, new in only:
            if os.path.exists(os.path.join(dest, new)):
                continue
            move_folder(os.path.join(music, d), os.path.join(dest, new),
                        lambda d=d, new=new: (j.write(json.dumps({"src": f"Musik/{d}", "dst": f"Musik-Playlists/{new}"}, ensure_ascii=False) + "\n"), j.flush(), os.fsync(j.fileno())))
    where = {d: new for d, new in only}
    pls = load_json("/data/Musik-Playlists.json", {})
    for entries in pls.values():
        for e in entries:
            top, _, rest = e["new"].partition("/")
            e["abs"] = f"Musik-Playlists/{where[top]}/{rest}" if top in where else f"Musik/{e['new']}"
    save_json("/data/Musik-Playlists.json", pls)
    if not [v for v in api("/Library/VirtualFolders") if dest in v.get("Locations", [])]:
        api("/Library/VirtualFolders?name=Playlist-Songs&collectionType=music&paths=" + urllib.parse.quote(dest) + "&refreshLibrary=false", "POST")
    log(f"▶ Playlist-Alben: {len(only)} Ordner nach {dest} verschoben, warte auf den Bibliotheks-Scan")
    api("/Library/Refresh", "POST")
    wait_scan()
    res = musicfix.sync_playlists(log, api, pls, root='/data', key='abs', wait_minutes=20)
    log(f"✓ Playlists abgeglichen: {res}")


def tags_once():
    """Music tags + lyrics repair incl. LRCLIB timing (musicfix.run, not dry) for both music libraries, on every pass;
    musicfix remembers checked files (path + mtime), so only new or changed tracks cost time. Not while the playlist
    split still has to run. Tags change in place (same paths), so Jellyfin items and playlists keep their ids."""
    c = ffconfig.CUR
    if os.path.exists(SPLIT_FLAG) and c.legacy and c.on("mixplaylists"):
        return 0
    n_all = 0
    music = c.active("musik_tags") or c.active("genres")
    if music and not musicfix.have_mutagen():
        log("✗ Musik-Reparatur: das Paket mutagen fehlt (Container neu anlegen), Stufe übersprungen")
        music = False
    for root in c.music_roots() if music else ():
        if not os.path.isdir(root):
            continue
        if c.dry("musik_tags") or c.dry("genres"):
            k = musicfix.run(log, os.path.join(HOME, "musicfix-state.json"), load_json, save_json, api=api, dry=True, root=root,
                             out_dir=os.path.join(HOME, "reports", "musicfix-probelauf"), minutes=240, do_moves=False, timing_minutes=20,
                             do_tags=c.dry("musik_tags"), do_genres=c.dry("genres"))
            log(f"Musik-Reparatur (Probelauf) {os.path.basename(root)}: {k or 0} Dateien würden geändert, nichts geändert")
        if not (c.on("musik_tags") or c.on("genres")):
            continue
        n = musicfix.run(log, os.path.join(HOME, "musicfix-state.json"), load_json, save_json, owner=(UID, GID), api=api,
                         dry=False, root=root, out_dir=os.path.join(HOME, "reports", "musicfix-applied"), minutes=240,
                         do_moves=False, timing_minutes=20, do_tags=c.on("musik_tags"), do_genres=c.on("genres"))  # LRCLIB is slow: tags first, the rest of the timing next pass
        log(f"✓ Musik-Reparatur {root.replace('/data/', '')}: {n or 0} Dateien geändert")
        n_all += n or 0
    count("tracks", n_all)
    try:  # music videos: same clean genres in the nfo files (idempotent, backup .bak-genre)
        ch = musicvideos.fix_nfo_genres(musicvideos.ROOT, log=log) if c.on("musikvideos_vorhandene") else []
        if ch:
            log(f"✓ Musikvideo-Genres bereinigt: {len(ch)} nfo-Dateien")
    except Exception as e:
        log(f"✗ Musikvideo-Genres: {e}")
    return n_all


LIBRARY_ROOTS = ("Filme", "Serien", "Musik", "Musik-Playlists", "Musikvideos", "Hoerspiele", "Bücher")


def unhide_libraries(root="/data", roots=None, dry=False):
    """A `.ignore` belongs inside our hidden work folders only. In a library's top folder Jellyfin skips the whole
    library (on 01.12.2026 all 638 music videos vanished that way), so one there is removed on every pass."""
    for lib in LIBRARY_ROOTS if roots is None else roots:
        p = os.path.join(root, lib, ".ignore")  # an absolute `lib` stays itself
        if os.path.isfile(p) and os.path.getsize(p) == 0:
            if dry:
                log(f"{os.path.basename(lib)}: leere .ignore im Hauptordner würde entfernt (Probelauf)")
                continue
            os.remove(p)
            log(f"✗ {lib}: .ignore im Hauptordner entfernt (hatte die ganze Bibliothek ausgeblendet)")


def watchdog_once():
    watchdog.run(log, api, WATCHDOG_STATE, load_json, save_json, lambda p: mediafix.probe(ffmpeg_args()[1] if len(ffmpeg_args()) > 1 else "ffmpeg", p)["duration"])


def watchdog_loop(every=3600, stop=None):
    """Once an hour next to the passes (a pass takes hours): counts and conversion lengths. Never ends on an error."""
    stop = stop or MEDIA_STOP
    while not stop.wait(every):
        if not ffconfig.CUR.on("waechter"):
            return
        try:
            watchdog_once()
        except Exception as e:
            err("Wächter", "Prüfung abgebrochen", e)


GUARD_KEYS = {"Playlist-Alben": "mixplaylists", "Aufräumen": "aufraeumen", "Playlists": "mixplaylists"}
GUARDS = {"Playlist-Alben": (SPLIT_FLAG,), "Aufräumen": (TIDY_FLAG,),
          "Playlists": (PLAYLIST_FLAG,)}


def guard_on(what):
    """The feature behind a flag-file step is switched on (an unknown step: yes)."""
    key = GUARD_KEYS.get(what)
    return not key or ffconfig.CUR.active(key)


def guarded(what, flags, fn):
    """Steps that move or rename library files run only while mediafix converts nothing (it then also starts nothing).
    With no flag file there is nothing to do and nothing to log (and nothing wanted any more); a skipped step keeps its
    flag for the next pass and stays wanted: the running conversion is the last one until the step has run."""
    if guard_on(what) and any(os.path.exists(f) for f in flags):
        with mediafix.exclusive(what, log) as ok:
            if ok:
                fn()
    else:
        mediafix.unwant(what)


def film_folders():
    """Loose films get their own folder. Not while mediafix converts: then new_titles() tries again a few minutes later."""
    c = ffconfig.CUR
    if not any(os.path.isdir(m) for m in c.roots["filme"]) or not c.active("filmordner"):
        mediafix.unwant("Filmordner")
        return
    try:
        plans = [(m, movie_folders.plan(m)[0]) for m in c.roots["filme"] if os.path.isdir(m)]
        plans = [(m, p) for m, p in plans if p]
        if not plans or c.dry("filmordner"):
            mediafix.unwant("Filmordner")
        for movies, moves in plans:
            if c.dry("filmordner"):
                log(f"Filmordner (Probelauf): {len(moves)} lose Filme würden in eigene Ordner verschoben, nichts geändert: " + "; ".join(b for b, _ in moves[:10]))
                continue
            with mediafix.exclusive("Filmordner", log) as ok:
                if ok:
                    movie_folders.apply(movies, moves)
                    log(f"✓ Filme: {len(moves)} lose Filme in eigene Ordner verschoben: " + "; ".join(b for b, _ in moves[:10]))
                    api("/Library/Refresh", "POST")  # Jellyfin sees the new paths; their trailers follow in new_titles()
    except Exception as e:
        err("Filmordner", "Schritt abgebrochen", e)


TITLES = None  # paths of the films and series the trailer and theme steps have looked at
TITLE_QUERY = "/Items?Recursive=true&IncludeItemTypes=Movie,Series&CollapseBoxSetItems=false&Fields=Path,RemoteTrailers,LocalTrailerCount,ProductionYear,ProviderIds,OriginalTitle&EnableImages=false"


def new_titles():
    """Between two passes: a film or series that is new in Jellyfin, or was just moved into its folder, gets its trailer and
    theme music within minutes instead of on the next day. One request, the steps see only these titles."""
    global TITLES
    c = ffconfig.CUR
    if not c.dry("filmordner") and not someone_watches():  # a film that plays keeps its path; the trial run logs once per pass
        film_folders()
    if TITLES is None or not (c.on("trailer") or c.on("titelmusik")):
        return
    try:
        new = [i for i in api(TITLE_QUERY)["Items"] if i.get("Path") not in TITLES and target_for(i)]
    except Exception:  # Jellyfin is away: at the next look
        return
    if not new:
        return
    TITLES |= {i["Path"] for i in new}
    KNOWN_TITLES.update({i["Id"]: i.get("Name") or "?" for i in new})
    log(f"▶ Neu in Jellyfin: {len(new)} Titel: " + "; ".join(i.get("Name") or "?" for i in new[:10]))
    got = 0
    for what, key, step in (("Trailer", "trailer", trailers_once), ("Titelmusik", "titelmusik", themes_thread)):
        if c.on(key):
            stage_start(what)
            try:
                n = step(new)
                got += n if isinstance(n, int) else n[0]
                stage_end(what)
            except Exception as e:
                err(what, "Stufe abgebrochen", e)
                stage_end(what, ok=False)
    if got:
        api("/Library/Refresh", "POST")


def run_once(only=None):
    """`only`: one of PASSES (button "Nur das suchen"); None = everything."""
    global TITLES
    reset_stages()
    if ffconfig.POLICY[0] is not None:  # a running service (not a test of one step)
        reload_config()
        ensure_threads()
    c = ffconfig.CUR
    try:
        if c.active("ignore_datei"):
            unhide_libraries() if c.legacy and c.on("ignore_datei") else unhide_libraries(roots=c.all_roots(), dry=c.dry("ignore_datei"))
    except Exception as e:  # not only OSError: nothing here may stop the pass
        log(f"✗ Bibliotheken: .ignore-Prüfung: {e}")
    try:
        if c.on("waechter"):
            watchdog_once()
    except Exception as e:
        err("Wächter", "Prüfung abgebrochen", e)
    try:
        guarded("Playlist-Alben", (SPLIT_FLAG,), split_once)
    except Exception as e:
        err("Playlist-Alben", "Schritt abgebrochen", e)
    try:
        guarded("Aufräumen", (TIDY_FLAG,), tidy_once)
    except Exception as e:
        err("Aufräumen", "Schritt abgebrochen", e)
    try:
        guarded("Playlists", (PLAYLIST_FLAG,), playlists_once)
    except Exception as e:
        err("Playlists", "Schritt abgebrochen", e)
    film_folders()
    if only not in (None, "mixe"):
        pass  # another step was asked for
    elif c.active("mix_erkennen") and c.roots["musik"] and musicfix.have_mutagen():
        stage_start("Mix-Playlists")
        try:
            n = mixfind.run(c.get("mix_erkennen"), c.roots["musik"], c.roots["playlists"], HOME, api, log, load_json, save_json, move_folder, wait_scan)
            if n:
                count("playlists", n)
            stage_end("Mix-Playlists")
        except Exception as e:
            err("Mix-Playlists", "Schritt abgebrochen", e)
            stage_end("Mix-Playlists", ok=False)
    else:
        mixfind.NOTICES.clear()
    mv = bool(c.roots["musikvideos"])
    need = {"trailers": c.on("trailer") or c.active("trailer_schneiden"), "themes": c.on("titelmusik"),
            "videos": mv and any(c.active(k) for k in ("musikvideos", "musikvideos_4k", "musikvideos_vorhandene", "musikvideos_umpacken")),
            "music": (bool(c.music_roots()) and (c.active("musik_tags") or c.active("genres"))) or (mv and c.on("musikvideos_vorhandene"))}
    if only:
        key = {"trailer": "trailers", "titelmusik": "themes", "musikvideos": "videos", "musik": "music"}.get(only)
        need = {k: v and k == key for k, v in need.items()}
    if not any(need.values()):
        log(f"✓ Suchlauf {PASSES[only]} fertig" if only == "mixe" else "✓ Durchlauf fertig: alle Stufen sind aus")
        return
    items = []
    if need["trailers"] or need["themes"]:
        items = api(TITLE_QUERY)["Items"]
        TITLES = {i["Path"] for i in items if target_for(i)}
        KNOWN_TITLES.clear()
        KNOWN_TITLES.update({i["Id"]: i.get("Name") or "?" for i in items if i.get("Id")})
        log(f"▶ Durchlauf: {len(items)} Titel in Jellyfin (Filme und Serien)")
    # Independent stages run side by side; each catches its own errors so one failing stage never kills the others.
    res = {"trailers": (0, 0, False), "themes": 0, "videos": 0}

    labels = {"trailers": "Trailer", "themes": "Titelmusik", "videos": "Musikvideos", "music": "Musik-Reparatur"}

    def stage(name, fn, default):
        stage_start(labels[name])
        try:
            res[name] = fn()
            stage_end(labels[name])
        except Exception as e:
            err(labels[name], "Stufe abgebrochen", e)
            stage_end(labels[name], ok=False)
            res[name] = default

    jobs = [
        ("trailers", lambda: trailers_once(items), (0, 0, False)),
        ("themes", lambda: themes_thread(items), 0),
        ("videos", musicvideos_thread, 0),  # music videos must never stop trailers and themes
        ("music", tags_once, 0),  # tags, lyrics, lyric timing of new/changed tracks
    ]  # the video format conversion runs in its own loop (media_loop): weeks of encoding must not hold up this pass
    threads = [threading.Thread(target=stage, args=job, name=job[0]) for job in jobs if need[job[0]]]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    done, cropped, unlinked = res["trailers"]
    themes, videos, music = res["themes"], res["videos"], res.get("music", 0)
    if done or themes or cropped or videos or unlinked or music:  # also when files are on disk Jellyfin has not linked yet
        api("/Library/Refresh", "POST")
        log(f"✓ Durchlauf fertig: {done} Trailer, {themes} Titelmusiken, {videos} Musikvideos · Bibliotheks-Scan gestartet")
    else:
        log("✓ Durchlauf fertig: nichts Neues")


MEDIA_STOP = threading.Event()  # the service ends (heartbeat, watchdog); never set for a restart attempt
RESTART = threading.Event()  # the media loop ends after its current file: the service restarts itself


def media_loop():
    """Uniform video formats (mediafix.py), one file after the other, next to the passes; idles 10 min when done."""
    while not RESTART.is_set() and ffconfig.CUR.active("umwandeln"):
        try:
            n = mediafix.run(log, AV1_STATE, load_json, save_json, ffmpeg_args(), (UID, GID), api, progress=Progress, count=count)
        except Exception as e:
            err("Umwandlung", "Durchlauf abgebrochen", e)
            stage_end("Umwandlung", ok=False)
            n = 0
        if "Neustart" in mediafix.WANT and not mediafix.CHILDREN:
            WAKE_MAIN.set()  # the running conversion is over and the restart waited for it: do not wait out the interval
        if not n:
            mediafix.WAKE.wait(6 * 3600 if mediafix.DRY[0] else 600)  # also ends when the status page resumes / reorders, or on shutdown
            mediafix.WAKE.clear()


CHECK_HOURS = (3, 6)  # beside a conversion only then; reading alone, hardly any processor


def videocheck_busy():
    """Why no video is read to its end right now, or None. Conversions go first, except at night: with "immer" they may never end."""
    c = ffconfig.CUR
    if not c.on("videos_pruefen"):
        return "ausgeschaltet"
    converts = mediafix.BUSY.locked() or mediafix.CHILDREN or (c.active("umwandeln") and not mediafix.run.idle)
    return takt_busy() or ("Videos warten auf die Umwandlung" if converts and not mediafix.in_window(CHECK_HOURS, mediafix.local_hour()) else None)


def videocheck_loop():
    while ffconfig.CUR.on("videos_pruefen"):
        try:
            mediafix.check_videos((ffmpeg_args() or [None, "ffmpeg"])[1], VIDEO_CHECK, load_json, save_json, log, videocheck_busy, MEDIA_STOP.wait)
        except Exception as e:
            err("Kaputte Videos", "Prüfung abgebrochen", e)
        if MEDIA_STOP.wait(6 * 3600):
            return


def quotes_loop():
    """Only waits while a video plays: reading a file to its end is work for the disks, hardly any for the processor."""
    while ffconfig.CUR.on("zitate"):
        try:
            items = api("/Items?Recursive=true&IncludeItemTypes=Movie,Episode&CollapseBoxSetItems=false&Fields=Path&EnableImages=false&EnableUserData=false")["Items"]
            QUOTES.run([(i["Id"], i["Path"]) for i in items if i.get("Path")], (ffmpeg_args() or [None, "ffmpeg"])[1],
                       lambda: not ffconfig.CUR.on("zitate") or someone_watches(), lambda s: MEDIA_STOP.wait(s) or not ffconfig.CUR.on("zitate"))
        except Exception as e:
            log(f"✗ Zitate: Einlesen abgebrochen ({type(e).__name__})")  # never the text: it could name a title
        if MEDIA_STOP.wait(3600):
            return


# ---------- Jellyfin sichern (Jellyfins eigene Sicherung, einmal pro Woche) ----------
BACKUP_EVERY, BACKUP_RETRY = 7 * 86400, 86400
BACKUP_WHAT = {"Metadata": False, "Trickplay": False, "Subtitles": False, "Database": True}  # accounts, play states, playlists: about 100 MB. Pictures and subtitles can be loaded again


def backup_list(ask):
    """Times of the backups Jellyfin has that hold the database (also those made by hand)."""
    return [calendar.timegm(time.strptime(b["DateCreated"][:19], "%Y-%m-%dT%H:%M:%S")) for b in ask("/Backup") or [] if (b.get("Options") or {}).get("Database") is not False]


def backup_quiet(ask):
    """Nobody watches (a paused film counts) and no library scan runs (Jellyfin refuses then). No answer raises: nothing is started."""
    return (not any((s.get("NowPlayingItem") or {}).get("MediaType") == "Video" for s in ask("/Sessions") or [])
            and not any(t.get("Key") == "RefreshLibrary" and t.get("State") == "Running" for t in ask("/ScheduledTasks") or []))


def backup_once(ask=None, clock=time.time):
    """Looks what is there and makes a new backup when the last one is a week old. Never deletes one: Jellyfin has no call for it."""
    ask, now = ask or api_raw, int(clock())
    st = load_json(BACKUP_STATE, {})
    try:
        have = backup_list(ask)
        if have and max(have) >= st.get("versuch", 0):
            st["fehler"] = ""  # also one that was finished after our time was up
        if now - max([st.get("ok", 0), *have]) >= BACKUP_EVERY and now - st.get("versuch", 0) >= BACKUP_RETRY and backup_quiet(ask):
            st["versuch"] = now
            save_json(BACKUP_STATE, st)  # before the start: a restart meanwhile does not begin a second one
            log("▶ Sicherung: Jellyfin sichert Konten, Wiedergabestand und Playlists")
            why, before = "", max(have, default=0)
            try:
                ask("/Backup/Create", "POST", BACKUP_WHAT, 3600)
            except Exception as e:
                why = backup_why(e)
            have = backup_list(ask)
            if max(have, default=0) > before:
                st.update(ok=now, fehler="")
                log(f"✓ Sicherung fertig ({len(have)} vorhanden)")
            else:
                raise RuntimeError(why or "Jellyfin meldet keinen Fehler, zeigt aber keine neue Sicherung")
    except Exception as e:
        what, why = ("fehler", str(e)) if type(e) is RuntimeError else ("kontakt", backup_why(e))  # kontakt: over as soon as Jellyfin answers again
        if why != st.get(what):
            err("Sicherung", "Jellyfin", why)
        st[what] = why
    else:
        st.update(kontakt="", zuletzt=max(have, default=None), anzahl=len(have))
    save_json(BACKUP_STATE, st)


def backup_why(e):
    code = getattr(e, "code", None)
    return {401: "der API-Schlüssel ist ungültig", 403: "der API-Schlüssel darf keine Sicherung anlegen", 404: "dieses Jellyfin kennt keine Sicherung (erst ab 10.11)",
            500: "Jellyfin meldet einen Fehler (weniger als 5 GB frei?)"}.get(code) or (f"Jellyfin antwortet mit Fehler {code}" if code else "Jellyfin antwortet nicht")


def backup_loop():
    if MEDIA_STOP.wait(300):
        return
    while ffconfig.CUR.on("sicherung"):
        try:
            backup_once()
        except Exception as e:  # e.g. the own disk is full
            err("Sicherung", "Stand nicht gespeichert", e)
        if MEDIA_STOP.wait(3600):
            return


def backup_view():
    st = load_json(BACKUP_STATE, {})
    return {"an": ffconfig.CUR.on("sicherung"), "zuletzt": st.get("zuletzt"), "anzahl": st.get("anzahl", 0), "fehler": st.get("fehler") or st.get("kontakt") or ""}


def backup_text():
    """For the help line of the switch, so that every app shows it without knowing about backups."""
    v = backup_view()
    if not v["an"]:
        return ""
    last = time.strftime("Zuletzt gesichert: %d.%m.%Y %H:%M", time.localtime(v["zuletzt"])) + f" ({v['anzahl']} vorhanden)." if v["zuletzt"] else "Noch keine Sicherung."
    return f" {last}" + (f" Letzter Versuch fehlgeschlagen: {v['fehler']}." if v["fehler"] else "")


def on_term(*_, leave=os._exit):
    """SIGTERM (docker stop): end ffmpeg first (also a stopped one), then say so without waiting for LOG_LOCK, then leave."""
    try:
        mediafix.kill_children()
    finally:
        try:
            KARAOKE.terminate()
            TAKT.terminate()
            VOICE.end()
            lyrics_terminate(3)  # the word-alignment child must not outlive the service
        finally:
            try:
                log_nowait("■ Dienst wird beendet")
            finally:
                leave(0)


def lyrics_checks():
    """Word-lyrics delivery and the supervisor: temp folders, fake Jellyfin, fake child process (no packages needed)."""
    import tempfile, shutil, http.client
    g = globals()
    keep = {k: g[k] for k in ("LYRIC_HOME", "LYRIC_ROOTS", "api", "LYRICS_MIN_MEM", "LYRICS_EVERY", "mem_available")}
    td = tempfile.mkdtemp(prefix="wordsck-")
    tdp = td.replace("\\", "/")
    _PROG_CACHE[0] = None
    LYRICS_STOP.clear()
    try:
        g["LYRIC_HOME"] = tdp + "/lyr"
        g["LYRIC_ROOTS"] = (tdp + "/data/Musik", tdp + "/data/Musik-Playlists")
        A = {}  # fake Jellyfin: id -> path
        calls = []

        def fake_api(path, method="GET", body=None):
            calls.append(path)
            ident = path.split("Ids=")[1].split("&")[0]
            return {"Items": [{"Path": A[ident]}] if ident in A else []}
        g["api"] = fake_api
        ids = {n: ("%032x" % (i + 1)) for i, n in enumerate("abcdefghij")}
        audio = tdp + "/data/Musik/Alb/Song.flac"
        os.makedirs(tdp + "/data/Musik/Alb")
        open(audio, "wb").write(b"x")
        open(tdp + "/data/Musik/Alb/Song.lrc", "w").write("[00:01.00]Hi\n")
        ls = os.stat(tdp + "/data/Musik/Alb/Song.lrc")
        wd = tdp + "/lyr/words"
        os.makedirs(wd + "/Musik/Alb")
        doc = {"version": 1, "audio": "Alb/Song.flac", "lrc": {"size": ls.st_size, "mtime_ns": ls.st_mtime_ns},
               "lines": [{"t": 1.0, "text": "Hi", "words": [{"w": "Hi", "s": 1.0, "e": 1.2}]}]}
        json.dump(doc, open(wd + "/Musik/Alb/Song.flac.words.json", "w", encoding="utf-8"), ensure_ascii=False)
        A[ids["a"]] = audio
        code, body = words_for(ids["a"])
        assert code == 200 and json.loads(body) == {"lines": doc["lines"]}, (code, body)
        n = len(calls)
        assert words_for(ids["a"].upper())[0] == 200  # id case does not matter
        assert len(calls) == n  # cached for 10 minutes
        # bad ids: never reach Jellyfin
        n = len(calls)
        for bad in ("", "abc", "g" * 32, ids["a"] + "0", "../" + ids["a"], ids["a"][:-1] + "/", "%2e%2e" * 8, None):
            assert words_for(bad)[0] == 404, bad
        assert len(calls) == n
        # unknown item
        assert words_for(ids["j"])[0] == 404
        # traversal and foreign paths from "Jellyfin"
        os.makedirs(tdp + "/data/other")
        for name, pth in (("b", tdp + "/data/Musik/../other/x.flac"), ("c", tdp + "/data/other/x.flac"), ("d", tdp + "/data/Musik/Alb/../Alb/Song.flac"),
                          ("e", tdp + "/data/Musik//Alb/Song.flac"), ("f", tdp + "/data/MusikX/Alb/Song.flac"), ("g", "relative/Song.flac"),
                          ("h", tdp + "/data/Musik/")):
            A[ids[name]] = pth
            assert words_for(ids[name])[0] == 404, pth
        # a result file that is a link out of the words folder
        if hasattr(os, "symlink"):
            try:
                outside = tdp + "/secret.json"
                open(outside, "w").write(json.dumps(doc))
                os.makedirs(tdp + "/data/Musik/Lnk")
                open(tdp + "/data/Musik/Lnk/S.flac", "wb").write(b"x")
                shutil.copy(tdp + "/data/Musik/Alb/Song.lrc", tdp + "/data/Musik/Lnk/S.lrc")
                os.makedirs(wd + "/Musik/Lnk")
                os.symlink(outside, wd + "/Musik/Lnk/S.flac.words.json")
                A[ids["i"]] = tdp + "/data/Musik/Lnk/S.flac"
                assert words_for(ids["i"])[0] == 404
            except OSError:
                pass  # no symlink right on this machine
        # stale lrc: changed size, changed mtime, vanished
        lrc = tdp + "/data/Musik/Alb/Song.lrc"
        os.utime(lrc, ns=(ls.st_atime_ns, ls.st_mtime_ns + 5_000_000_000))
        assert words_for(ids["a"])[0] == 404
        os.utime(lrc, ns=(ls.st_atime_ns, ls.st_mtime_ns))
        assert words_for(ids["a"])[0] == 200
        open(lrc, "a").write("[00:02.00]more\n")
        assert words_for(ids["a"])[0] == 404
        os.remove(lrc)
        assert words_for(ids["a"])[0] == 404
        open(lrc, "w").write("[00:01.00]Hi\n")
        os.utime(lrc, ns=(ls.st_atime_ns, ls.st_mtime_ns))
        assert words_for(ids["a"])[0] == 200
        # size cap and broken files
        big = dict(doc, lines=[{"t": 0, "text": "x" * 1000, "words": None}] * 2500)
        json.dump(big, open(wd + "/Musik/Alb/Song.flac.words.json", "w"))
        assert os.path.getsize(wd + "/Musik/Alb/Song.flac.words.json") > WORDS_MAX and words_for(ids["a"])[0] == 404
        open(wd + "/Musik/Alb/Song.flac.words.json", "w").write("{kaputt")
        assert words_for(ids["a"])[0] == 404
        json.dump({k: v for k, v in doc.items() if k != "lrc"}, open(wd + "/Musik/Alb/Song.flac.words.json", "w"))
        assert words_for(ids["a"])[0] == 404  # not verifiable -> not served
        json.dump(doc, open(wd + "/Musik/Alb/Song.flac.words.json", "w", encoding="utf-8"), ensure_ascii=False)
        # Jellyfin down: 404, nothing cached
        def down(*a, **k):
            raise OSError("down")
        g["api"] = down
        _WORDS_IDS.clear()
        assert words_for(ids["a"])[0] == 404 and not _WORDS_IDS
        g["api"] = fake_api
        # cache stays bounded
        for i in range(WORDS_IDS_MAX + 50):
            words_for("%032x" % (10_000 + i))
        assert len(_WORDS_IDS) <= WORDS_IDS_MAX
        # over HTTP: 200 / 404, same headers as the other GETs
        _WORDS_IDS.clear()
        srv = StatusServer(("127.0.0.1", 0), StatusHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            c.request("GET", "/words/" + ids["a"])
            r = c.getresponse()
            assert r.status == 200 and json.loads(r.read())["lines"][0]["words"][0]["w"] == "Hi" and r.getheader("X-Content-Type-Options") == "nosniff"
            for u in ("/words/", "/words/zz", "/words/../status.json", "/words/" + ids["j"], "/words/" + "0" * 32 + "?x=1"):
                c.request("GET", u)
                r = c.getresponse()
                r.read()
                assert r.status == 404, u
            c.close()
        finally:
            srv.shutdown()
            srv.server_close()
        # progress entry from the run's state
        assert lyrics_progress() is None
        now = time.time()
        sj = wd + "/state.json"
        json.dump({"songs": {}, "run": {"running": True, "phase": "läuft", "total": 200, "done": 50, "eta_s": 7500, "started": int(now) - 600,
                                        "updated": int(now)}}, open(sj, "w", encoding="utf-8"))
        pr = lyrics_progress(now)
        assert pr["name"] == "Wortgenaue Texte" and pr["cur"] == 50 and pr["total"] == 200 and pr["prozent"] == 25.0 and pr["eta_s"] == 7500 and pr["status"] == "läuft"
        assert lyrics_progress(now + 3 * 3600)["status"] == "angehalten"
        assert "s.wort" in PAGE and set(status_snapshot()) >= {"stufen"} and any(x.get("wort") for x in status_snapshot()["stufen"])
        # supervisor: needs models + packages + no stop file; memory guard; one child; back-off; 6 h rule; stop terminates
        assert not lyrics_ready()
        os.makedirs(tdp + "/lyr/site/onnxruntime")
        os.makedirs(tdp + "/lyr/models")
        assert not lyrics_ready()
        open(tdp + "/lyr/models/m.onnx", "wb").write(b"x")
        assert lyrics_ready()
        open(tdp + "/lyr/stop", "w").close()
        assert not lyrics_ready()
        os.remove(tdp + "/lyr/stop")
        mi = tdp + "/meminfo"
        open(mi, "w").write("MemTotal: 33000000 kB\nMemAvailable:    2097152 kB\n")
        assert mem_available(mi) == 2 * 1024 ** 3 and mem_available(tdp + "/nope") is None
        cmd, env = lyrics_command(), lyrics_env()
        assert cmd[:2] == [sys.executable, "-u"] and cmd[3] == "run" and cmd.count("--root") == 2 and "--nice" in cmd and cmd[cmd.index("--threads") + 1] == str(LYRICS_THREADS)
        assert os.path.normpath(env["PYTHONPATH"].split(os.pathsep)[0]) == os.path.normpath(tdp + "/lyr/site") and env["LYRICALIGN_HOME"] == tdp + "/lyr"

        class FakeProc:
            def __init__(self, rcs):
                self.rcs, self.n, self.returncode, self.killed = rcs, 0, None, False

            def poll(self):
                self.n += 1
                if self.n > 2:
                    self.returncode = self.rcs
                return self.returncode

            def send_signal(self, n):
                self.signals = getattr(self, "signals", []) + [n]

            def terminate(self):
                self.killed = True
                self.returncode = -15

            def wait(self, t=None):
                return self.returncode

            def kill(self):
                self.killed = True
        started, waits = [], []

        def run_loop(procs, stop_after, mem=None, clock=None):
            started.clear()
            waits.clear()
            LYRICS_STOP.clear()
            it = iter(procs)
            g["mem_available"] = lambda *a: mem

            def popen(c, **k):
                p = next(it)
                started.append(p)
                return p

            def waitf(sec):
                waits.append(sec)
                if len(waits) >= stop_after:
                    LYRICS_STOP.set()
                return LYRICS_STOP.is_set()
            lyrics_loop(popen=popen, waitf=waitf, clock=clock or time.time, first_wait=0, auto=lambda: True)
        run_loop([FakeProc(0), FakeProc(0)], 4)
        assert len(started) == 1 and waits[-1] > LYRICS_EVERY - 100, waits  # finished: wait out the 6 h, only then the next
        run_loop([FakeProc(1), FakeProc(1), FakeProc(0)], 6)
        assert len(started) >= 2 and 60 <= [w for w in waits if w > 100][0] <= 3600  # crash: back-off, not 6 h
        run_loop([FakeProc(0)], 2, mem=1 * 1024 ** 3)
        assert not started and waits == [0, 600]  # too little memory: nothing started, main loop untouched
        # a playing video holds the background work, a paused one or music does not; no answer = go on
        v = lambda kind, still: [{"NowPlayingItem": {"MediaType": kind}, "PlayState": {"IsPaused": still}}, {}]
        for t_, (ans, want) in enumerate(((v("Video", False), True), (v("Video", True), False), (v("Audio", False), False), (None, False))):
            assert someone_watches(lambda path: ans, lambda: 1e12 + 10 * t_) is want
        assert someone_watches(lambda path: 1 / 0, lambda: 1e12 + 90) is False
        _WATCH[0] = 0.0
        if hasattr(signal, "SIGSTOP"):
            pr_ = FakeProc(0)
            assert lyrics_hold(pr_, False, True) and lyrics_hold(pr_, True, True) and not lyrics_hold(pr_, True, False)
            assert pr_.signals == [signal.SIGSTOP, signal.SIGCONT]
        # stop while the child runs: it is terminated
        LYRICS_STOP.clear()
        pr_ = FakeProc(0)
        pr_.poll = lambda: None
        LYRICS_PROC[0] = pr_
        lyrics_terminate(0.1)
        assert pr_.killed and LYRICS_STOP.is_set()
    finally:
        for k, v in keep.items():
            g[k] = v
        LYRICS_PROC[0] = None
        LYRICS_STOP.clear()
        _WORDS_IDS.clear()
        _PROG_CACHE[0] = None
        shutil.rmtree(td, ignore_errors=True)
    print("lyrics checks OK", flush=True)


def settings_checks(post):
    """The settings part of the page: same protection as /aktion, allow-list, two-step for risky switches, folders only from the list."""
    import tempfile
    g = globals()
    td = os.path.realpath(tempfile.mkdtemp(prefix="ffset-"))
    home, media = os.path.join(td, "home"), os.path.join(td, "media")
    for d in (home, os.path.join(media, "Filme"), os.path.join(media, "Anderes")):
        os.makedirs(d)
    keep = (ffconfig.HOME, ffconfig.CUR, os.environ.get("MEDIA_MOUNTS"), list(_SAVED))
    ffconfig.HOME, os.environ["MEDIA_MOUNTS"] = home, media
    S = lambda b, **k: post(b, path="/einstellungen", **k)  # noqa: E731
    try:
        ffconfig.CUR = ffconfig.bootstrap(lambda m: None, home, {}, [media])
        os.environ["FF_WAECHTER"] = "an"
        assert S({"aktion": "funktion", "id": "titelmusik", "wert": "aus"}, auth="falsch")[0] == 401 and S({"aktion": "funktion", "id": "titelmusik", "wert": "aus"}, hdr=None)[0] == 403
        assert S({"aktion": "funktion", "id": "titelmusik", "wert": "aus"})[0] == 200 and saved_config().get("titelmusik") == "aus" and ffconfig.CUR.on("titelmusik")  # later
        assert [x["spaeter"] for x in settings_view() if x["key"] == "titelmusik"] == [True]
        assert S({"aktion": "funktion", "id": "waechter", "wert": "aus"})[0] == 409  # fixed by the environment
        for bad in ({"id": "x", "wert": "an"}, {"id": "titelmusik", "wert": "probelauf"}, {"id": ["a"], "wert": "an"}, {"id": "titelmusik", "wert": ["an"]}, {"id": "titelmusik"}):
            assert S(dict(bad, aktion="funktion"))[0] == 400, bad
        assert S({"aktion": "funktion", "id": "filmordner", "wert": "an", "bestaetigt": True})[0] == 409  # never straight to an
        assert S({"aktion": "funktion", "id": "filmordner", "wert": "probelauf"})[0] == 200
        assert S({"aktion": "funktion", "id": "filmordner", "wert": "an", "bestaetigt": True})[0] == 409  # the trial has not run yet
        ffconfig.CUR = ffconfig.load()
        assert S({"aktion": "funktion", "id": "filmordner", "wert": "an"})[0] == 428 and not saved_config().on("filmordner")
        assert S({"aktion": "funktion", "id": "filmordner", "wert": "an", "bestaetigt": True})[0] == 200 and saved_config().on("filmordner")
        assert S({"aktion": "funktion", "id": "wortgenau_laden", "wert": "an"})[0] == 428
        g["GEMINI_FILE"], old_key = os.path.join(home, "gemini.key"), g["GEMINI_FILE"]
        STORIES.start(os.path.join(home, "g.db"))
        probe = "AIza" + "x" * 35
        assert S({"aktion": "gemini_schluessel", "wert": "kurz"})[0] == 400 and S({"aktion": "gemini_schluessel", "wert": probe}, auth=None)[0] == 401 and not stories_view()["schluessel"]
        code, j = S({"aktion": "gemini_schluessel", "wert": probe})
        assert code == 200 and gemini_key() == probe and stories_view()["schluessel"] and probe not in json.dumps([j, status_snapshot()]) and probe not in scrub("Fehler " + probe)
        assert S({"aktion": "gemini_schluessel", "wert": ""})[0] == 200 and gemini_key() == "" and not os.path.exists(GEMINI_FILE)
        g["HOUSE"], old_house = homeassistant.Home(home, log, api, lambda key: saved_config().on(key), load_json, save_json, turn_switch), HOUSE
        try:
            probe = "eyJhbGciOiJIUzI1NiJ9.nur-ein-test.0123456789"
            access = {"aktion": "ha_zugang", "wert": {"adresse": "http://127.0.0.1:9", "schluessel": probe}}
            assert S(access, auth=None)[0] == 401 and S({"aktion": "ha_liste"}, auth="falsch")[0] == 401 and not HOUSE.view()["schluessel"]
            code, j = S(access)
            assert code == 200 and HOUSE.view()["schluessel"] and not any(x in json.dumps([j, status_snapshot()]) for x in (probe, "127.0.0.1:9")) and probe not in scrub("Fehler " + probe)
            assert probe not in "".join(map(str, [*EVENTS, *ERRORS])) and S({"aktion": "ha_loeschen"})[0] == 200 and not HOUSE.view()["schluessel"]
            assert turn_switch("ha_filmlicht", "an")[0] == 200 and HOUSE.on("ha_filmlicht") and HOUSE.turn("ha_filmlicht", "aus")[0] == 200 and not HOUSE.on("ha_filmlicht")
        finally:
            g["HOUSE"] = old_house
        assert S({"aktion": "geschichten_grenze", "wert": "501"})[0] == 400 and S({"aktion": "geschichten_grenze", "wert": "25"})[0] == 200 and STORIES.limit() == 25
        assert S({"aktion": "stimme_grenze", "wert": "0"})[0] == 400 and S({"aktion": "stimme_grenze", "wert": "5"})[0] == 200 and VOICE.limit() == 5 * 10 ** 9
        box = os.path.join(d, "cgroup")
        os.makedirs(box)
        for name, text in (("memory.max", "2000"), ("memory.current", "1500"), ("memory.stat", "anon 5\ninactive_file 300\n")):
            with open(os.path.join(box, name), "w") as f:
                f.write(text)
        assert box_memory(box) == 800 and box_memory(os.path.join(d, "x")) is None
        g["GEMINI_FILE"], STORIES.file = old_key, None
        code, j = S({"aktion": "ordner_liste"})
        assert code == 200 and os.path.join(media, "Anderes") in [x["pfad"] for x in j["daten"]["ordner"]] and home not in [x["pfad"] for x in j["daten"]["ordner"]]
        f = os.path.join(media, "Filme")
        assert S({"aktion": "ordner", "id": "filme", "wert": [f]})[0] == 428 and S({"aktion": "ordner", "id": "filme", "wert": [f], "bestaetigt": True})[0] == 200
        assert saved_config().folders["filme"] == [f]
        for bad in (["/etc"], [td], [os.path.join(f, "..", "Anderes")], "x", [1], [f + "\nserien = /"]):
            assert S({"aktion": "ordner", "id": "filme", "wert": bad, "bestaetigt": True})[0] == 400, bad
        assert S({"aktion": "ordner", "id": "nicht_anfassen", "wert": [os.path.join(media, "Anderes")], "bestaetigt": True})[0] == 200 and saved_config().exclude
        assert S({"aktion": "ordner", "id": "quatsch", "wert": [], "bestaetigt": True})[0] == 400 and S({"aktion": "mix_ja", "id": "x"})[0] == 404 and S({"aktion": "weg"})[0] == 400
        assert post(None, path="/einstellungen", raw="x" * 40000)[0] == 413
        ffconfig.set_key("funktionen", "steuerung", "aus")
        ffconfig.CUR = ffconfig.load()
        assert S({"aktion": "ordner_liste"})[0] == 403 and not controls_on()
    finally:
        os.environ.pop("FF_WAECHTER", None)
        ffconfig.HOME, ffconfig.CUR = keep[0], keep[1]
        _SAVED[:] = keep[3]
        os.environ.pop("MEDIA_MOUNTS", None) if keep[2] is None else os.environ.__setitem__("MEDIA_MOUNTS", keep[2])
        WAKE_MAIN.clear()
        shutil.rmtree(td, ignore_errors=True)
    # a model file is taken only with the right checksum
    import io, hashlib
    td = tempfile.mkdtemp()
    get = lambda url, timeout=0: io.BytesIO(b"modell")  # noqa: E731
    p = os.path.join(td, "m.onnx")
    try:
        fetch_checked("u", p, "0" * 64, get)
        assert False
    except RuntimeError:
        assert not os.listdir(td)
    fetch_checked("u", p, hashlib.sha256(b"modell").hexdigest(), get)
    assert open(p, "rb").read() == b"modell" and os.listdir(td) == ["m.onnx"]
    # a trailer that was just downloaded is finished with the function that exists (it was missing for a while)
    assert callable(g.get("finalize"))


def new_titles_check():
    """A film that was moved or is new gets its trailer and theme between two passes: once, and only this one."""
    import tempfile
    g = globals()
    names = ("api", "log", "someone_watches", "trailers_once", "themes_thread", "TITLES", "stage_start", "stage_end")
    keep, cur, plan, calls, refreshed = {k: g[k] for k in names}, ffconfig.CUR, movie_folders.plan, [], []
    with tempfile.TemporaryDirectory() as d:
        try:
            old, moved = os.path.join(d, "A.mkv"), os.path.join(d, "A", "A.mkv")
            os.mkdir(os.path.join(d, "A"))
            open(moved, "w").close()
            items, on = [{"Id": "1", "Name": "A", "Type": "Movie", "Path": old}], {"trailer", "titelmusik", "filmordner"}
            ffconfig.CUR = type("C", (), {"on": lambda s, k: k in on, "active": lambda s, k: k in on, "dry": lambda s, k: False,
                                          "video_roots": lambda s: [d], "roots": {"filme": [d]}})()
            g.update(api=lambda path, method="GET": refreshed.append(path) if method == "POST" else {"Items": list(items)}, log=lambda m: None, TITLES=set(), someone_watches=lambda: False,
                     trailers_once=lambda i: calls.append(("t", i[0]["Path"], len(i))) or (1, 0, False),
                     themes_thread=lambda i: calls.append(("m", i[0]["Path"], len(i))) or 0, stage_start=lambda n: None, stage_end=lambda n, ok=True: None)
            movie_folders.plan = lambda m: ([], [])
            new_titles()
            assert not calls  # Jellyfin still names the old path
            items[0] = dict(items[0], Path=moved)
            new_titles()
            assert calls == [("t", moved, 1), ("m", moved, 1)] and refreshed == ["/Library/Refresh"]
            new_titles()
            assert len(calls) == 2  # a second look does nothing
            on -= {"trailer", "titelmusik"}
            g["TITLES"] = set()
            new_titles()
            assert len(calls) == 2 and not g["TITLES"]
            on.add("trailer")
            g["TITLES"] = None  # no pass has looked yet: not every title is "new"
            new_titles()
            assert len(calls) == 2
            # films wait for the running conversion and are moved at the next look; until then no new conversion starts
            did = []
            movie_folders.plan, apply = lambda m: ([("B", ["B.mkv"])], []), movie_folders.apply
            movie_folders.apply = lambda *a: did.append(a)
            try:
                with mediafix.BUSY:
                    new_titles()
                    assert not did and mediafix.holding()
                g["someone_watches"] = lambda: True
                new_titles()
                assert not did
                g["someone_watches"] = lambda: False
                new_titles()
                assert did and not mediafix.holding()
            finally:
                movie_folders.apply = apply
        finally:
            movie_folders.plan, ffconfig.CUR = plan, cur
            mediafix.unwant("Filmordner")
            g.update(keep)


def playlog_settings_check():
    """The administrator's choice through do_settings(), and the one-heavy-job rule between alignment and karaoke."""
    import tempfile
    g = globals()
    keep = {k: g[k] for k in ("api", "karaoke_wants", "lyrics_ready", "lyrics_env", "mem_available", "someone_watches", "auto_on", "LYRIC_HOME", "LYRICS_NOW", "karaoke_setup_problem")}
    old, cur = playlog.PATH[0], ffconfig.CUR
    u = "a" * 32
    with tempfile.TemporaryDirectory() as d:
        try:
            playlog.start(os.path.join(d, "p.db"))
            g["api"] = lambda path: [{"Id": u, "Name": "Anna"}]
            listed = lambda: do_settings({"aktion": "protokoll_liste"})[2]["benutzer"]
            assert listed() == [{"id": u, "name": "Anna", "an": False, "eintraege": 0}]  # nobody at first
            assert do_settings({"aktion": "protokoll", "id": "b" * 32, "wert": "an"})[0] == 404
            assert do_settings({"aktion": "protokoll", "id": u, "wert": "an"})[0] == 200 and listed()[0]["an"]
            playlog.poll([{"Id": "s", "UserId": u, "NowPlayingItem": {"Id": "x", "Type": "Audio"}, "PlayState": {}}], time.time())
            assert do_settings({"aktion": "protokoll_loeschen", "id": u})[0] == 428
            assert do_settings({"aktion": "protokoll_loeschen", "id": u, "bestaetigt": True})[0] == 409 and listed()[0]["eintraege"] == 1
            do_settings({"aktion": "protokoll", "id": u, "wert": "aus"})
            assert do_settings({"aktion": "protokoll_loeschen", "id": u, "bestaetigt": True})[0] == 200 and listed()[0]["eintraege"] == 0

            # karaoke wants to run while the alignment child runs: the child is ended, the supervisor goes on and waits
            ended, asked = [], []

            class Child:
                returncode = None

                def __init__(self, *a, **k): pass
                def poll(self): return self.returncode
                def send_signal(self, s): pass
                def wait(self, t): pass
                def kill(self): pass

                def terminate(self):
                    self.returncode = -15
                    ended.append(1)

            # the real rule, with a queued song
            g.update(LYRIC_HOME=d, LYRICS_NOW=os.path.join(d, "jetzt"), karaoke_setup_problem=lambda: None, someone_watches=lambda: False)
            KARAOKE.min_free = 0
            os.makedirs(os.path.join(d, "karaoke"))
            KARAOKE.save(os.path.join(d, "karaoke", "queue.json"), [{"id": "c" * 32, "src": "x"}])
            assert karaoke_wants() is True
            g["someone_watches"] = lambda: True
            assert karaoke_wants() is False
            g["someone_watches"] = lambda: False
            KARAOKE.retry["c" * 32] = time.time() + 60
            assert karaoke_wants() is False
            KARAOKE.retry.clear()
            os.remove(os.path.join(d, "karaoke", "queue.json"))
            g["karaoke_wants"] = keep["karaoke_wants"]

            wants = iter([False, True, True])
            g.update(karaoke_wants=lambda: next(wants), lyrics_ready=lambda: True, lyrics_env=lambda: {}, mem_available=lambda: None,
                     someone_watches=lambda: False, LYRIC_HOME=d)
            ffconfig.CUR = type("C", (), {"on": lambda self, k: True})()
            LYRICS_STOP.clear()
            lyrics_loop(popen=Child, waitf=lambda s: asked.append(s) or s == 30, first_wait=0, auto=lambda: True)
            assert ended == [1] and asked[-1] == 30 and not LYRICS_STOP.is_set(), (ended, asked)
            LYRICS_PROC[0] = type("P", (), {"poll": lambda self: None})()
            assert karaoke_problem() == "wortgenaue Texte werden gerade beendet"
            # beside a conversion that never ends: tempo yes, video check only at night; one heavy job at a time
            hour, idle, which, f = mediafix.local_hour, mediafix.run.idle, shutil.which, TAKT.file
            try:
                g.update(karaoke_wants=lambda: False, auto_on=lambda: True)
                ffconfig.CUR = type("C", (), {"on": lambda self, k: True, "active": lambda self, k: False})()
                assert "wortgenaue" in takt_busy() and "wortgenaue" in voice_busy()
                LYRICS_PROC[0], mediafix.local_hour, mediafix.run.idle = None, lambda now=None: 12, True
                assert takt_busy() is voice_busy() is videocheck_busy() is None
                mediafix.CHILDREN.add(1)
                assert takt_busy() is None and "Umwandlung" in videocheck_busy()
                mediafix.CHILDREN.discard(1)
                with mediafix.BUSY:
                    assert takt_busy() is None and "Umwandlung" in videocheck_busy()
                    mediafix.local_hour = lambda now=None: 3
                    assert videocheck_busy() is None
                    g["someone_watches"] = lambda: True
                    assert "geschaut" in takt_busy() and "geschaut" in videocheck_busy()
                shutil.which = lambda name: name
                assert takt_command("x")[:6] == ["nice", "-n", "19", "ionice", "-c", "3"] and takt_command("x")[-1] == "x"
                TAKT.file = os.path.join(d, "takt.db")
                assert takt_text().startswith(" Wartet gerade: es fehlen Pakete") and "takt.db" in os.listdir(d)
                os.makedirs(os.path.join(d, "site", "numpy"))
                assert not TAKT.step() and takt_text() == " Wartet gerade: es wird ein Video geschaut."
                TAKT.sql("INSERT INTO lieder (path, id) VALUES ('p', 'i')")
                assert takt_text() == " Gemessen: 0 von 1 Liedern. Wartet gerade: es wird ein Video geschaut."
                TAKT.sql("UPDATE lieder SET data = '{}'")
                assert takt_text() == " Gemessen: 1 von 1 Liedern."
                ffconfig.CUR = type("C", (), {"on": lambda self, k: False})()
                assert takt_text() == ""
                arc = os.path.join(d, "arc")
                open(arc, "w").write("c_min 4 100\nsize 4 500\n")
                assert arc_spare(arc) == 300 and arc_spare(d + "/nope") == 0
            finally:
                mediafix.CHILDREN.discard(1)
                if TAKT.db:
                    TAKT.db.close()
                TAKT.db, TAKT.file, TAKT.waiting = None, f, None
                mediafix.local_hour, mediafix.run.idle, shutil.which = hour, idle, which
        finally:
            LYRICS_PROC[0], KARAOKE.min_free = None, karaoke.MIN_FREE
            KARAOKE.retry.clear()
            g.update(keep)
            ffconfig.CUR, playlog.PATH[0] = cur, old


def backup_check():
    """The weekly backup against a made-up Jellyfin."""
    import tempfile
    g, td = globals(), tempfile.mkdtemp()
    keep, g["BACKUP_STATE"] = BACKUP_STATE, os.path.join(td, "s.json")
    now, made, posts, sessions, tasks, fail = [1.8e9], [], [], [], [], [None]

    def ask(path, method="GET", body=None, timeout=60):
        if path == "/Sessions" and sessions == ["down"]:
            raise OSError("down")
        if method == "POST":
            posts.append((path, body["Database"], body["Metadata"], timeout))
            if fail[0] != "quiet":
                if fail[0] != 500:
                    made.append({"DateCreated": time.strftime("%Y-%m-%dT%H:%M:%S.1234567Z", time.gmtime(now[0])), "Path": "/geheim/x.zip", "Options": {"Database": True}})
                if fail[0]:
                    raise urllib.error.HTTPError("u", 500, "x", {}, None) if fail[0] == 500 else TimeoutError()
            return None
        return {"/Backup": made, "/Sessions": sessions, "/ScheduledTasks": tasks}[path]
    go = lambda days=0: (now.__setitem__(0, now[0] + days * 86400), backup_once(ask, lambda: now[0]), backup_view())[2]  # noqa: E731
    try:
        for busy in ([{"NowPlayingItem": {"MediaType": "Video"}, "PlayState": {"IsPaused": True}}], ["down"]):
            sessions[:] = busy
            v = go()
            assert v["zuletzt"] is None and not posts and bool(v["fehler"]) == (busy == ["down"])  # somebody watches, or nobody knows
        sessions[:] = [{"NowPlayingItem": {"MediaType": "Audio"}}]
        tasks[:] = [{"Key": "RefreshLibrary", "State": "Running"}]
        assert not go()["fehler"] and not posts
        tasks.clear()
        v = go()
        assert posts == [("/Backup/Create", True, False, 3600)] and v["zuletzt"] == 1.8e9 and v["anzahl"] == 1 and not v["fehler"]
        assert "Zuletzt gesichert: " in backup_text() or not v["an"]
        assert "geheim" not in json.dumps(v)
        go(6.9), go()
        assert len(posts) == 1
        fail[0] = 500
        assert "5 GB" in go(.2)["fehler"] and len(posts) == 2 and go()["zuletzt"] == 1.8e9 and len(posts) == 2  # not again and again
        fail[0] = "timeout"  # our time is up, but the backup is there
        assert not go(1.1)["fehler"] and len(posts) == 3 and backup_view()["anzahl"] == 2
        fail[0] = "quiet"
        assert "keine neue" in go(8)["fehler"] and go(.5)["fehler"] and len(posts) == 4
        made.append({"DateCreated": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now[0])), "Options": None})  # made by hand: counts
        assert not go()["fehler"] and backup_view()["anzahl"] == 3 and go(6)["zuletzt"] and len(posts) == 4
    finally:
        g["BACKUP_STATE"] = keep
        shutil.rmtree(td, ignore_errors=True)


def api_http_check():
    """/api/ through the real request handler on a free port, with a fake Jellyfin and no status password."""
    global APP
    import io
    import tempfile
    real, password = APP, os.environ.pop("STATUS_PASSWORD", None)
    with tempfile.TemporaryDirectory() as d:
        song = os.path.join(d, "s.m4a")
        with open(song, "wb") as f:
            f.write(b"0123456789")

        class Maker:
            def done(self, i, s): return True
            def path(self, i): return song
            def request(self, i, s, user): return {"status": "wartet"}

        me = lambda req, timeout: io.BytesIO(json.dumps({"Id": "a" * 32, "Type": "Audio", "RunTimeTicks": 10 ** 9,
                                                         "Policy": {"IsAdministrator": "boss" in req.get_header("Authorization")}}).encode())

        class Rooms:
            def answer(self, method, what, q, body, uid, admin, device): return (200, ("image/png", b"bild")) if what == ["bild"] else (200, [method, what, q, uid, admin])
        saved = []
        APP = appapi.Api(lambda: "http://jf", lambda i: song, {}, Maker(), lambda k: True, me,
                         settings=(lambda: ["schalter"], lambda b: (saved.append(b), (428, "sicher?", None))[1]), home=Rooms())
        srv = StatusServer(("127.0.0.1", 0), StatusHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def call(method, path, **headers):
            headers = {k.replace("_", "-"): v for k, v in headers.items()}
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}{path}", data=b"{}" if method == "POST" else None, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, r.headers, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.headers, e.read()

        try:
            one, ok = "/api/karaoke/" + "c" * 32, 'MediaBrowser Token="t"'
            code, head, _ = call("GET", one + ".m4a")
            assert code == 401 and head["Access-Control-Allow-Origin"] == "*", code
            code, head, _ = call("OPTIONS", one)
            assert code == 204 and "Authorization" in head["Access-Control-Allow-Headers"], code
            code, _, body = call("POST", one, Authorization=ok)
            assert (code, json.loads(body)) == (200, {"status": "wartet"}), (code, body)
            boss, own = 'MediaBrowser Token="boss"', "/api/einstellungen"
            assert call("GET", own)[0] == 401 and call("GET", own, Authorization=ok)[0] == call("POST", own, Authorization=ok)[0] == 403 and not saved
            code, _, body = call("GET", own, Authorization=boss)
            assert (code, json.loads(body)) == (200, {"funktionen": ["schalter"]}), (code, body)
            code, _, body = call("POST", own, Authorization=boss)
            assert (code, json.loads(body)) == (428, {"text": "sicher?"}), (code, body)
            assert saved == [{"aktion": "funktion", "id": None, "wert": None, "bestaetigt": False}], saved  # nothing but switches gets through
            assert call("POST", "/aktion", Authorization=ok)[0] in (401, 403)  # a Jellyfin sign-in opens none of the status page's buttons
            assert call("GET", "/api/zuhause")[0] == 401 and json.loads(call("GET", "/api/zuhause/meldungen?seit=5", Authorization=ok)[2]) == ["GET", ["meldungen"], {"seit": "5"}, "a" * 32, False]
            code, head, body = call("GET", "/api/zuhause/bild?nr=1", Authorization=ok)
            assert (code, body, head["Content-Type"], head["Cache-Control"]) == (200, b"bild", "image/png", "no-store"), (code, body)
            code, head, body = call("GET", one + ".m4a", Authorization=ok)
            assert (code, body, head["Content-Type"]) == (200, b"0123456789", "audio/mp4"), (code, body)
            code, head, body = call("GET", one + ".m4a", Authorization=ok, Range="bytes=2-5")
            assert (code, body, head["Content-Range"]) == (206, b"2345", "bytes 2-5/10"), (code, body)
            assert call("GET", one + ".m4a", Authorization=ok, Range="bytes=20-")[0] == 416
            held = 0
            while held < 4 and appapi.STREAMS.acquire(timeout=5):  # the answer before may still be closing
                held += 1
            try:
                assert held == 4 and call("GET", one + ".m4a", Authorization=ok)[0] == 503
                assert call("GET", "/health")[0] == 200  # the port itself stays usable
            finally:
                for _ in range(held):
                    appapi.STREAMS.release()
        finally:
            srv.shutdown()
            srv.server_close()
            APP = real
            if password is not None:
                os.environ["STATUS_PASSWORD"] = password


def self_check():
    """All module tests, with every feature on and the folders of the existing installation (nothing real is touched)."""
    keep = ffconfig.CUR
    c = ffconfig.Config(True)
    c.values, c.roots = ffconfig.defaults(True), {a: list(v) for a, v in ffconfig.LEGACY_FOLDERS.items()}
    ffconfig.CUR = c
    _JA_SETUP_AT[0] = time.time()  # the self check never loads packages
    try:
        ffconfig.self_check()
        mixfind.self_check()
        freemusic.self_check()
        playlog.self_check()
        platz.self_check()
        libcheck.self_check()
        homeassistant.self_check()
        quotes.self_check()
        karaoke.self_check()
        beats.self_check()
        voice.self_check()
        stories.self_check()
        appapi.self_check()
        api_http_check()
        new_titles_check()
        playlog_settings_check()
        backup_check()
        _self_check()
    finally:
        ffconfig.CUR = keep


def _self_check():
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
    mvremux.self_check()
    import tempfile as _t
    td = _t.mkdtemp()
    os.makedirs(os.path.join(td, "Musikvideos", ".fft-work"))
    open(os.path.join(td, "Musikvideos", ".ignore"), "w").close()
    open(os.path.join(td, "Musikvideos", ".fft-work", ".ignore"), "w").close()
    unhide_libraries(td)
    assert not os.path.exists(os.path.join(td, "Musikvideos", ".ignore")), "root .ignore must go"
    assert os.path.exists(os.path.join(td, "Musikvideos", ".fft-work", ".ignore")), "work-folder .ignore stays"
    ms = [("/d/F/a/a.mp4", "/d/F/a/A (1).mp4"), ("/d/F/a/a-trailer.mp4", "/d/F/a/A (1)-trailer.mp4"), ("/d/F/a", "/d/F/A (1)")]
    assert moved("/d/F/a/a-trailer.mp4", ms) == "/d/F/A (1)/A (1)-trailer.mp4" and moved("/d/F/ab/x", ms) == "/d/F/ab/x"
    # steps that move files wait while mediafix converts: the flag stays, the step is not run, one log line
    flag, ran = os.path.join(td, "flag"), []
    guarded("Test", (flag,), lambda: ran.append(1))
    assert not ran  # no flag: nothing to do, nothing logged
    open(flag, "w").close()
    with mediafix.BUSY:
        guarded("Test", (flag,), lambda: ran.append(2))
    assert not ran and os.path.exists(flag) and not mediafix.HOLD.is_set()
    assert "Test" in mediafix.WANT and mediafix.holding()  # waiting: no new conversion starts after the running one
    guarded("Test", (flag,), lambda: ran.append(3))
    assert ran == [3] and not mediafix.HOLD.is_set() and "Test" not in mediafix.WANT and not mediafix.holding()
    with mediafix.BUSY:
        guarded("Test", (flag,), lambda: ran.append(4))
    os.remove(flag)  # the flag vanishes while the step waits: released, no deadlock
    guarded("Test", (flag,), lambda: ran.append(5))
    assert ran == [3] and not mediafix.WANT
    open(flag, "w").close()
    try:
        guarded("Test", (flag,), lambda: 1 / 0)  # a raising step does not stay wanted either
        assert False
    except ZeroDivisionError:
        pass
    assert not mediafix.WANT and not mediafix.HOLD.is_set()
    os.remove(flag)
    mediafix.WAKE.clear()
    # save_json: unique temp name, no temp file left, an unwritable value leaves the old file
    sj = os.path.join(td, "s.json")
    save_json(sj, {"a": 1})
    try:
        save_json(sj, {"a": object()})
        assert False
    except TypeError:
        pass
    assert load_json(sj, None) == {"a": 1} and os.listdir(td).count("s.json") == 1 and not [n for n in os.listdir(td) if n.endswith(".tmp")]
    # folder move: a rename when possible; across datasets (EXDEV) copy -> compare -> rename -> journal -> delete source;
    # a failing copy leaves the source and no half folder; other errors are raised as they are
    src, dst = os.path.join(td, "A"), os.path.join(td, "dest", "A")
    os.makedirs(os.path.join(src, "cd1"))
    os.makedirs(os.path.dirname(dst))
    for n in ("x.flac", "cd1/y.flac"):
        open(os.path.join(src, n), "w").write(n)
    real_rename, jl = os.rename, []

    def ren_exdev(a, b):
        if os.path.abspath(a) == os.path.abspath(src):
            raise OSError(errno.EXDEV, "cross-device")
        return real_rename(a, b)
    os.rename = ren_exdev
    real_copytree = shutil.copytree
    try:
        def bad_copy(a, b):
            os.makedirs(b)
            shutil.copyfile(os.path.join(a, "x.flac"), os.path.join(b, "x.flac"))  # half copy
        shutil.copytree = bad_copy
        try:
            move_folder(src, dst, lambda: jl.append(1))
            assert False
        except RuntimeError:
            pass
        shutil.copytree = real_copytree
        assert os.path.isdir(src) and not os.path.exists(dst) and not jl and not os.path.exists(os.path.join(td, "dest", ".fft-work"))
        move_folder(src, dst, lambda: jl.append(1))
        assert jl == [1] and not os.path.exists(src) and sorted(os.listdir(dst)) == ["cd1", "x.flac"] and not os.path.exists(os.path.join(td, "dest", ".fft-work"))
        os.rename = lambda a, b: (_ for _ in ()).throw(OSError(errno.EACCES, "nope"))
        os.makedirs(src)
        try:
            move_folder(src, dst + "2", lambda: jl.append(2))
            assert False
        except OSError as e:
            assert e.errno == errno.EACCES
        assert os.path.isdir(src) and jl == [1] and not os.path.exists(dst + "2")
    finally:
        os.rename, shutil.copytree = real_rename, real_copytree
    musicvideos.self_check()
    mediafix.self_check()
    musicfix.self_check()
    # sources_for: every Jellyfin link first (deduplicated), searches last; no TMDB id -> no KinoCheck call
    assert re.search(title_rx({"Name": "Der Pianist", "OriginalTitle": "The Pianist"}), "The Pianist - Trailer", re.I)
    assert not re.search(title_rx({"Name": "Der Pianist", "OriginalTitle": "The Pianist"}), "The Pitt | Offizieller Trailer | HBO Max", re.I)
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
    # Progress: format, rate-based ETA, throttling to one line per minute (fake clock, nothing written to the real log)
    t, lines = [1000.0], []
    pr = Progress("Test", 1944, "Probe", clock=lambda: t[0], logf=lines.append, track=False)
    assert lines == ["▶ Test: Probe (1944)"], lines
    t[0] += 30
    pr.step("A", 100)
    assert len(lines) == 1  # under a minute since the start: silent
    t[0] += 30
    pr.step("B", 712)  # 812 items in 60 s -> 1132 left at 13.5 items/s = ~84 s
    assert lines[-1] == "… Test 812/1944 (41 %) · B · noch ca. 1 Min.", lines[-1]
    t[0] += 20
    pr.step("C")
    assert len(lines) == 2  # throttled
    t[0] = 1000.0 + 6600
    pr2 = Progress("Test2", 1944, clock=lambda: t[0], logf=lines.append, track=False)
    t[0] += 3600
    pr2.step("X", 972)  # half in an hour -> another hour left
    assert lines[-1] == "… Test2 972/1944 (50 %) · X · noch ca. 1 Std.", lines[-1]
    pr2.done("972 geladen")
    assert lines[-1] == "✓ Test2 fertig: 972 geladen · Dauer 1 Std.", lines[-1]
    assert fmt_eta(6600) == "1 Std. 50 Min." and fmt_eta(20) == "unter 1 Min." and fmt_eta(60 * 60 * 60) == "2 Tage 12 Std." and fmt_dur(12 * 60) == "12 Min."
    fr = Progress("Umwandlung", 3, clock=lambda: t[0], logf=lines.append, track=False)
    fr.begin("x.mkv")
    t[0] += 600
    fr.fraction(0.25)
    assert lines[-1] == "… Umwandlung x.mkv: 25 % · noch ca. 30 Min.", lines[-1]
    snap = fr.snapshot(t[0])
    assert snap["prozent"] == 25.0 and snap["eta_s"] == 1800 and snap["name"] == "Umwandlung" and snap["status"] == "läuft"
    assert "/data/Filme/x" in scrub("/data/Filme/x") and "/root/secret/" not in scrub("lies /root/secret/f.txt")
    # status JSON shape (what the page reads)
    _saved_at[0] = time.time() + 3600  # no status.json from the test
    count("trailers")
    Progress("Test3", 10, logf=lambda m: None).step("Y")
    snapshot = status_snapshot()
    assert set(snapshot) == {"zeit", "gestartet", "stufen", "zaehler", "ereignisse", "fehler", "waechter", "steuerung", "einstellungen", "pruefungen", "hinweise", "mix", "geschichten", "stimme", "sicherung", "zuhause"}, snapshot.keys()
    assert {"name", "status", "cur", "total", "prozent", "eta_s", "item", "seit", "aktualisiert"} <= set(snapshot["stufen"][0])
    assert {z["key"] for z in snapshot["zaehler"]} >= {"trailers", "themes", "videos", "gb"} and json.dumps(snapshot)
    assert "Test3 1/10" in heartbeat_text() and heartbeat_text().startswith("♥ läuft: ")
    STAGES.clear()
    SESSION.clear()
    TOTAL.clear()
    _saved_at[0] = 0.0
    # status page controls: off without STATUS_PASSWORD (every POST 403), with it Basic auth + JSON + custom header + allow-list
    import http.client, tempfile as _tf
    td = _tf.mkdtemp()
    g = globals()
    old = {k: g[k] for k in ("RENEWED", "FAILED", "PAUSE_FILE", "WATCHDOG_STATE", "RUN_NOW", "LYRICS_NOW")}
    g.update(RENEWED=os.path.join(td, "r.json"), FAILED=os.path.join(td, "f.json"), PAUSE_FILE=os.path.join(td, "paused"), WATCHDOG_STATE=os.path.join(td, "w.json"),
             RUN_NOW=os.path.join(td, "jetzt"), LYRICS_NOW=os.path.join(td, "jetzt-w"))
    old_pw, old_pf, old_titles = os.environ.pop("STATUS_PASSWORD", None), mediafix.PAUSE_FILE, dict(KNOWN_TITLES)
    mediafix.PAUSE_FILE = PAUSE_FILE
    KNOWN_TITLES.clear()
    KNOWN_TITLES["abc123"] = "Alien"
    save_json(RENEWED, ["abc123", "zzz"])
    srv = StatusServer(("127.0.0.1", 0), StatusHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def post(body, auth="geheim", ctype="application/json", hdr="1", path="/aktion", raw=None, tries=5):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        h = {"Content-Type": ctype}
        if hdr:
            h["X-Fire-Free"] = hdr
        if auth is not None:
            h["Authorization"] = "Basic " + base64.b64encode(b"x:" + auth.encode()).decode()
        try:
            c.request("POST", path, raw if raw is not None else json.dumps(body), h)
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"{}")
        except ConnectionError:  # refused before the body was read: the reset may overtake the answer (seen on Windows)
            if tries:
                return post(body, auth, ctype, hdr, path, raw, tries - 1)
            raise
        finally:
            c.close()
    try:
        g_pw, g_st = g["PW_FILE"], g["STARTED"]
        g["PW_FILE"], g["STARTED"] = os.path.join(td, "passwort.json"), time.time() - 2 * SETUP_SECONDS
        assert post({"aktion": "pausieren"})[0] == 403 and not os.path.exists(PAUSE_FILE)  # no password set: nothing works
        assert post({"neu": "langgenug1"}, auth=None, path="/passwort")[0] == 403 and not os.path.exists(g["PW_FILE"])  # too long after the start
        g["STARTED"] = time.time()
        assert control_state().get("einrichten") and post({"neu": "kurz"}, auth=None, path="/passwort")[0] == 400
        assert post({"neu": "langgenug1"}, auth=None, hdr=None, path="/passwort")[0] == 403  # no header: another web page
        assert post({"neu": "langgenug1"}, auth=None, path="/passwort")[0] == 200 and "langgenug1" not in open(g["PW_FILE"]).read()
        assert post({"neu": "andereswort"}, auth="langgenug1", path="/passwort")[0] == 404  # only once
        assert post({"aktion": "pausieren"}, auth="falsches1")[0] == 401 and post({"aktion": "pausieren"}, auth="langgenug1")[0] == 200
        assert post({"aktion": "fortsetzen"}, auth="langgenug1")[0] == 200
        with open(g["PW_FILE"], "w") as f_:
            f_.write("{}")
        assert not password_ok("Basic " + base64.b64encode(b"x:langgenug1").decode())  # a broken file lets nobody in
        os.remove(g["PW_FILE"])
        assert not control_state()["aktiv"] and set(status_snapshot()["steuerung"]) <= {"aktiv", "einrichten"}
        os.environ["STATUS_PASSWORD"] = "geheim"
        assert post({"aktion": "pausieren"}, auth=None)[0] == 401 and post({"aktion": "pausieren"}, auth="falsch")[0] == 401
        assert post({"aktion": "pausieren"}, hdr=None)[0] == 403 and post({"aktion": "pausieren"}, ctype="text/plain")[0] == 415
        assert post({"aktion": "pausieren"}, path="/x")[0] == 404 and post(None, raw="x" * 5000)[0] == 413 and post(None, raw="{kaputt")[0] == 400
        real_json = json  # deep nesting: json.loads raises RecursionError -> 400, not a dead handler thread
        class _J:
            dumps = staticmethod(real_json.dumps)
            JSONDecodeError = real_json.JSONDecodeError
            @staticmethod
            def loads(x, *a, **k):
                if isinstance(x, str):
                    raise RecursionError()
                return real_json.loads(x, *a, **k)
        g["json"] = _J
        try:
            assert post({"aktion": "pausieren"})[0] == 400
        finally:
            g["json"] = real_json
        assert StatusHandler.timeout == 15
        old_delay = AUTH_DELAY
        g["AUTH_DELAY"] = 0.3  # a wrong password waits for ALL connections together: three at once need >= 0.8 s
        try:
            t0 = time.time()
            ths = [threading.Thread(target=post, args=({"aktion": "pausieren"},), kwargs={"auth": "falsch"}) for _ in range(3)]
            [t.start() for t in ths]
            [t.join() for t in ths]
            assert time.time() - t0 >= 0.8, time.time() - t0
        finally:
            g["AUTH_DELAY"] = old_delay
        assert post({"aktion": "rm -rf"})[0] == 400 and post({"aktion": "zuerst"})[0] == 400 and post({"aktion": "zuerst", "id": "/etc/passwd"})[0] == 404
        assert post({"aktion": "neu_suchen", "id": "nicht-bekannt"})[0] == 404 and post(["pausieren"])[0] == 400
        assert post({"aktion": "pausieren"})[0] == 200 and mediafix.paused() and control_state()["pausiert"]
        assert post({"aktion": "fortsetzen"})[0] == 200 and not mediafix.paused()
        WAKE_MAIN.clear()
        assert post({"aktion": "starten"}, auth="falsch")[0] == 401 and not os.path.exists(RUN_NOW)
        assert post({"aktion": "starten"})[0] == 200 and WAKE_MAIN.is_set() and control_state()["angefordert"]
        assert wanted_pass() is None and take_flag(RUN_NOW) and not take_flag(RUN_NOW) and not control_state()["angefordert"]  # one pass per press
        assert post({"aktion": "starten", "stufe": "../x"})[0] == 400 and post({"aktion": "starten", "stufe": "mixe"})[0] == 200
        assert wanted_pass() == "mixe" and take_flag(RUN_NOW) and wanted_pass() is None
        assert control_state(False)["protokoll"] == []  # nobody signed in: no titles
        waits_ = []  # automatic off: the word-lyrics gate opens only for the button (the flag), once
        assert lyrics_gate(lambda s_: waits_.append(s_) or False, 5, lambda: False) is False and waits_ == [3600]
        assert not os.path.exists(LYRICS_NOW)
        assert lyrics_gate(lambda s_: waits_.append(s_) or len(waits_) > 3, 5, lambda: False) is True  # no flag: waits on
        assert lyrics_gate(lambda s_: False, 5, lambda: True) is False  # automatic on: the time alone ends it
        assert post({"aktion": "neu_suchen", "id": "abc123"})[0] == 200 and load_json(RENEWED, []) == ["zzz"] and drain_renew() == {"abc123"} and not drain_renew()
        mediafix.QUEUE[:] = [{"id": "q1", "name": "A.avi", "art": "neu kodieren"}]
        assert post({"aktion": "zuerst", "id": "q1"})[0] == 200 and mediafix.PRIORITY == ["q1"]
        assert post({"aktion": "annehmen", "id": "Filme"})[0] == 404
        st = control_state()
        STAGES["Leck"] = Progress("Leck", None, logf=lambda m: None)
        STAGES["Leck"].item = "Alien (1979)"
        EVENTS.append({"text": "Alien fertig"}), ERRORS.append({"text": "Alien defekt"})
        watchdog.NOTICES.append({"art": "test", "id": "x", "text": "Alien fehlt"})
        assert json.dumps(status_snapshot()).count("Alien") >= 4
        shut = status_snapshot(full=False)
        STAGES.pop("Leck"), EVENTS.pop(), ERRORS.pop(), watchdog.NOTICES.pop()
        assert shut["steuerung"]["gesperrt"] and "Alien" not in json.dumps(shut) and not shut["steuerung"]["warteschlange"] and not shut["mix"]
        assert st["aktiv"] and st["titel"] == [["abc123", "Alien"]] and st["warteschlange"][0]["name"] == "A.avi"
        settings_checks(post)
        g["api"], real_api = (lambda *a: (_ for _ in ()).throw(urllib.error.URLError("weg"))), api
        try:
            assert post({"aktion": "starten", "stufe": "bibliothek"})[0] == 502  # Jellyfin is away: an answer, not a closed connection
        finally:
            g["api"] = real_api
        assert basic_ok("Basic " + base64.b64encode(b"u:pa:ss").decode(), "pa:ss") and not basic_ok("Basic !!!", "x") and not basic_ok(None, "x") and not basic_ok("Bearer x", "x")
    finally:
        srv.shutdown()
        g["PW_FILE"], g["STARTED"] = g_pw, g_st
        os.environ.pop("STATUS_PASSWORD", None)
        if old_pw is not None:
            os.environ["STATUS_PASSWORD"] = old_pw
        g.update(old)
        mediafix.PAUSE_FILE = old_pf
        mediafix.QUEUE.clear()
        mediafix.PRIORITY.clear()
        mediafix.WAKE.clear()
        WAKE_MAIN.clear()
        KNOWN_TITLES.clear()
        KNOWN_TITLES.update(old_titles)
    # at most MAX_CONNECTIONS requests at a time: two idle connections fill a server of two, the third is closed at once
    import socket
    g["MAX_CONNECTIONS"] = 2
    try:
        srv2 = StatusServer(("127.0.0.1", 0), StatusHandler)
    finally:
        g["MAX_CONNECTIONS"] = 32
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    idle = [socket.create_connection(("127.0.0.1", srv2.server_address[1])) for _ in range(2)]
    time.sleep(0.3)
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv2.server_address[1], timeout=5)
        try:
            c.request("GET", "/health")
            c.getresponse()
            assert False, "third connection must be refused"
        except (ConnectionError, http.client.HTTPException, OSError):
            pass
        finally:
            c.close()
        for x in idle:
            x.close()
        time.sleep(0.5)
        c = http.client.HTTPConnection("127.0.0.1", srv2.server_address[1], timeout=5)
        c.request("GET", "/health")
        assert c.getresponse().read() == b"ok"  # slots were released
        c.close()
    finally:
        srv2.shutdown()
        srv2.server_close()
    # SIGTERM: ffmpeg is ended first and the handler does not wait for LOG_LOCK (a thread may be writing)
    import contextlib, io
    killed, left = [], []
    old_kc, old_logp = mediafix.kill_children, g["LOG"]
    mediafix.kill_children = lambda: killed.append(1)
    g["LOG"] = os.path.join(td, "term.log")
    LOG_LOCK.acquire()
    try:
        t0 = time.time()
        with contextlib.redirect_stdout(io.StringIO()):
            on_term(15, None, leave=left.append)
        assert killed == [1] and left == [0] and time.time() - t0 < 2
    finally:
        LOG_LOCK.release()
        mediafix.kill_children, g["LOG"] = old_kc, old_logp
    # run_once: whatever unhide_libraries raises, the pass goes on (the sentinel comes from the next step)
    class _Next(Exception):
        pass
    def _boom(*a, **k):
        raise _Next()
    def _bad(*a, **k):
        raise ValueError("unhide")
    keep = {k: g[k] for k in ("unhide_libraries", "watchdog_once", "guarded", "api")}
    g.update(unhide_libraries=_bad, watchdog_once=lambda: None, guarded=lambda *a: None, api=_boom)
    old_roots, ffconfig.CUR.roots = ffconfig.CUR.roots, {a: [os.path.join(td, "nix")] for a in ffconfig.AREA_KEYS}
    try:
        run_once()
        assert False
    except _Next:
        pass
    finally:
        g.update(keep)
        ffconfig.CUR.roots = old_roots
        reset_stages()
    # heartbeat/watchdog live on: a restart attempt (RESTART) must not end them, only the end of the service does
    beats, loops = [], []
    keep_hb = g["heartbeat_text"]
    g["heartbeat_text"] = lambda: beats.append(1) or "x"
    th = threading.Thread(target=heartbeat_loop, args=(0.05,), daemon=True)
    th2 = threading.Thread(target=watchdog_loop, args=(0.05,), daemon=True)
    g["watchdog_once"] = lambda: loops.append(1)
    th.start()
    th2.start()
    RESTART.set()
    time.sleep(0.4)
    try:
        assert th.is_alive() and th2.is_alive() and len(beats) >= 2 and len(loops) >= 2, (beats, loops)
    finally:
        RESTART.clear()
        MEDIA_STOP.set()
        th.join(2)
        th2.join(2)
        MEDIA_STOP.clear()
        g["heartbeat_text"], g["watchdog_once"] = keep_hb, keep["watchdog_once"]
    assert not th.is_alive() and not th2.is_alive() and not mediafix.WANT and not mediafix.HOLD.is_set()
    watchdog.self_check()
    lyrics_checks()
    # a half-written state file must not stop the script
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as t:
        t.write('{"broken": ')
    assert load_json(t.name, {}) == {}
    os.remove(t.name)


MIX_SEEN = [None]


def quick_mix():
    """Between two passes: a new, completely copied folder becomes a playlist within minutes instead of on the next day."""
    c = ffconfig.CUR
    if not c.active("mix_erkennen") or not c.roots["musik"] or not musicfix.have_mutagen():
        return
    now = mixfind.settled(c.roots["musik"])
    if now == MIX_SEEN[0]:
        return
    MIX_SEEN[0] = now
    try:
        n = mixfind.run(c.get("mix_erkennen"), c.roots["musik"], c.roots["playlists"], HOME, api, log, load_json, save_json, move_folder, wait_scan)
        if n:
            count("playlists", n)
    except Exception as e:
        err("Mix-Playlists", "Schritt abgebrochen", e)


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        TESTING[0] = True
        self_check()
        sys.exit()
    try:  # own process: a failed (or timing-sensitive) test is reported, it never keeps the service from starting
        _test = subprocess.run([sys.executable, "-u", os.path.abspath(__file__), "--self-check"], capture_output=True, text=True, timeout=600)
        _why = (_test.stderr or "").strip().splitlines()[-1:] or ["Fehler"] if _test.returncode else []
    except (OSError, subprocess.TimeoutExpired) as e:
        _why = [type(e).__name__]
    # yt-dlp needs the JS runtime (deno, installed in the venv) for YouTube's HD formats; without it on PATH
    # YouTube only hands out low-resolution streams.
    os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")
    signal.signal(signal.SIGTERM, on_term)
    load_status()
    if _why:
        err("Selbsttest", "fehlgeschlagen, der Dienst läuft trotzdem", _why[0][:200])
    reload_config(first=True)
    lyricsearch.refresh(LYRIC_ROOTS)
    if ffconfig.CUR.on("statusseite"):
        start_status_server()
    if not URL or not KEY:  # the status page says what is missing; nothing else runs until the container is started again
        log("✗ JELLYFIN_URL und JELLYFIN_API_KEY müssen gesetzt sein, der Dienst wartet")
        MEDIA_STOP.wait()
    threading.Thread(target=heartbeat_loop, name="heartbeat", daemon=True).start()
    threading.Thread(target=freemusic.orders, args=(api, log), daemon=True).start()
    threading.Thread(target=freemusic.worker, args=(lambda pl: next(iter((ffconfig.CUR.roots["playlists"] if pl else []) or ffconfig.CUR.roots["musik"]), None), log, lambda: api("/Library/Refresh", "POST"), (UID, GID), api),
                     name="freemusic", daemon=True).start()
    try:
        playlog.start(os.path.join(HOME, "playlog.db"))
        threading.Thread(target=playlog.loop, args=(lambda: api_raw("/Sessions"), MEDIA_STOP, log, time.time),
                         name="playlog", daemon=True).start()
    except Exception as e:  # a full or read-only disk must not stop the rest
        err("Hörprotokoll", "startet nicht", e)
    threading.Thread(target=KARAOKE.loop, name="karaoke", daemon=True).start()
    TAKT.file = os.path.join(HOME, "takt.db")
    threading.Thread(target=TAKT.loop, name="takt", daemon=True).start()
    try:
        STORIES.start(os.path.join(HOME, "geschichten.db"))
        threading.Thread(target=STORIES.loop, name="geschichten", daemon=True).start()
    except Exception as e:  # as above
        err("Hintergründe zu Liedern", "starten nicht", e)
    threading.Thread(target=VOICE.loop, args=(lambda: ffconfig.CUR.on("dj_stimme"), fetch_checked), name="stimme", daemon=True).start()
    for _what, _flags in GUARDS.items():  # a flag from before the restart: no new conversion until its step has run
        if guard_on(_what) and any(os.path.exists(f) for f in _flags):
            mediafix.want(_what)
    ensure_threads()
    told = False
    while True:
        WAKE_MAIN.clear()
        NEXT_PASS[0] = None
        only = wanted_pass()
        if not take_flag(RUN_NOW) and not auto_on():  # automatic off: only the button starts a pass
            if not told:
                log("Durchläufe automatisch: aus. Start über „Jetzt kompletten Durchlauf starten“ auf der Status-Seite")
                told = True
            WAKE_MAIN.wait()
            continue
        told = False
        try:
            if any(ffconfig.CUR.on(k) for k in ("trailer", "titelmusik", "musikvideos", "musikvideos_4k")):
                update_ytdlp()
            run_once(only)
            lyricsearch.refresh(LYRIC_ROOTS)  # new .lrc files of this pass
            wait = INTERVAL
        except Exception as e:
            err("Durchlauf", "abgebrochen (neuer Versuch in 10 Min.)", e)
            wait = 600
        end = time.time() + wait if auto_on() or wait == 600 else float("inf")
        NEXT_PASS[0] = None if end == float("inf") else int(end)
        while (left := end - time.time()) > 0 and not WAKE_MAIN.wait(min(MIX_EVERY, left)):
            if wait != 600 and auto_on():
                quick_mix()
                new_titles()
        # Restart only between two conversions: one can take days (it sleeps outside CONVERT_HOURS), and waiting for it
        # here would stop all passes. Busy -> next pass with the code already loaded.
        mediafix.want("Neustart")  # no NEW conversion from now on, else back-to-back ones would never leave a gap
        mediafix.WAKE.set()
        media = THREADS.get("media")
        if media is None or not media.is_alive():
            break  # nothing converts
        media.join(5)  # idle: ends at once
        time.sleep(5)  # a file just being started shows up in CHILDREN by now
        if not mediafix.CHILDREN:
            RESTART.set()
            mediafix.WAKE.set()
            media.join(900)  # at most the final check and swap of a file
        if not media.is_alive():
            break
        RESTART.clear()  # still converting: it stays the last one (Neustart stays wanted), media_loop wakes us when it is over
    # restart this file for the next run, so an updated script takes effect without restarting the app
    MEDIA_STOP.set()
    mediafix.stop_reading()  # a process outlives execv
    KARAOKE.terminate()
    TAKT.terminate()
    VOICE.end()
    lyrics_terminate()  # else the old child runs on next to the one the new process starts
    os.execv(sys.executable, [sys.executable, "-u", os.path.abspath(__file__)])
