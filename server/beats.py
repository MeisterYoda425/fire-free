"""
Tempo, beats, bars, key, loudness and the audible part of every song, for transitions and the running mix.

The service (class Takt) keeps the results in an SQLite file of its own and starts one short child per song
(`beats.py --in <file>`, prints JSON, writes nothing). numpy is only imported by the child; it comes with the packages
of the word times. Songs are only read. Results belong to path + size + modification time.

    python beats.py                 self-check (no numpy needed)
    python beats.py --bench         accuracy on generated sounds (needs numpy and ffmpeg)
    python beats.py --in <file>     measure one file
"""
import json
import math
import os
import random
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

VERSION = 1  # of the measurement: a higher number measures every song again
SR = 22050
HOP = 256
FPS = SR / HOP
MAX_SECONDS = 20 * 60  # longer files (mixes, audio books) are not measured
MAX_RUN = 900  # s for one song, then it is given up
LIST_EVERY = 6 * 3600  # s between two looks for new or changed songs
ONSET_DELAY = 0.029  # s from the start of a frame to the attack it reports (measured with clicks, --bench)
MIN_TEMPO, MIN_BAR, MIN_KEY = 0.35, 0.25, 0.30  # below this confidence: unknown
NAMES = ("C", "Cis", "D", "Es", "E", "F", "Fis", "G", "As", "A", "B", "H")
MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)  # Krumhansl-Kessler
MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)


# ============================================================ measurement (child process, numpy)

def decode(path):
    """(mono samples at SR, integrated loudness in LUFS or None)."""
    import numpy as np
    import lyricsalign  # next to this file (finds ffmpeg)
    cmd = [lyricsalign._ffmpeg(), "-v", "info", "-nostats", "-hide_banner", "-nostdin", "-threads", "1", "-i", path, "-map", "0:a:0",
           "-af", "ebur128=framelog=verbose", "-t", str(MAX_SECONDS + 1), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("ffmpeg kann die Datei nicht lesen")
    found = re.findall(r"^\s*I:\s+(-?[\d.]+) LUFS", r.stderr.decode("utf-8", "replace"), re.M)
    lufs = float(found[-1]) if found else None
    return np.frombuffer(r.stdout, dtype=np.float32), lufs if lufs is None or lufs > -69 else None


def audible(y):
    """(start, end) in seconds of what can be heard, None for silence."""
    import numpy as np
    n = SR // 100
    frames = y[:len(y) // n * n].reshape(-1, n)
    if not len(frames):
        return None
    db = 10 * np.log10((frames.astype(np.float64) ** 2).mean(axis=1) + 1e-12)
    on = np.nonzero(db > max(-55.0, np.percentile(db, 98) - 45))[0]
    return (on[0] * n / SR, (on[-1] + 1) * n / SR) if len(on) else None


def onsets(y):
    """Spectral flux per frame: (all frequencies, below 150 Hz)."""
    import numpy as np
    n, size = 1024, 1 + (len(y) - 1024) // HOP
    full, low, before = np.zeros(size), np.zeros(size), None
    window, cut = np.hanning(n).astype(np.float32), int(150 * n / SR) + 1
    for a in range(0, size, 2000):
        b = min(size, a + 2000)
        frames = np.lib.stride_tricks.sliding_window_view(y[a * HOP:(b - 1) * HOP + n], n)[::HOP]
        mag = np.log1p(30 * np.abs(np.fft.rfft(frames * window, axis=1)))
        rise = np.maximum(np.diff(mag, axis=0, prepend=mag[:1] * 0 if before is None else before), 0)
        full[a:b], low[a:b], before = rise.sum(axis=1), rise[:, :cut].sum(axis=1), mag[-1:]
    return full, low


def autocorrelation(x):
    import numpy as np
    x = x - x.mean()
    n = 1 << (2 * len(x)).bit_length()
    f = np.fft.rfft(x, n)
    ac = np.fft.irfft(f * np.conj(f), n)[:len(x) // 2]
    return ac / (ac[0] + 1e-12) * (len(x) / (len(x) - np.arange(len(ac))))


def period_of(env, low):
    """(beat period in frames, strength 0..1) from the autocorrelation; None when the song is too short."""
    import numpy as np
    ac = autocorrelation(env)
    if len(ac) < int(FPS * 4):
        return None
    lags = np.arange(len(ac))

    def at(p):
        return max(float(np.interp(p + d, lags, ac)) for d in (-1, -0.5, 0, 0.5, 1))

    def score(p):
        bpm = 60 * FPS / p
        return (at(p) + 0.5 * at(p / 2) + 0.5 * at(2 * p) + 0.25 * at(4 * p)) * math.exp(-0.5 * (math.log2(bpm / 115) / 0.9) ** 2)

    def between(p):
        """How strong the attacks half way between the beats of period p are, compared with those on the beats (1: the same)."""
        beats = track(env, p)
        if len(beats) < 4:
            return 0.0
        ratios = []
        for x in (env, low):
            on = np.mean([x[max(0, t - 3):t + 4].max() for t in beats])
            off = np.mean([x[(a + b) // 2 - 3:(a + b) // 2 + 4].max() for a, b in zip(beats[:-1], beats[1:])])
            if on > 0.05 * x.max():
                ratios.append(min(2.0, off / on))
        return float(np.mean(ratios)) if ratios else 0.0

    p = float(max(np.arange(60 * FPS / 190, 60 * FPS / 60, 0.25), key=score))
    bass = autocorrelation(low) if low.max() > 0 else ac

    def deep(q):
        return max(float(np.interp(q + d, lags, bass)) for d in (-1, -0.5, 0, 0.5, 1))

    if deep(p) < 0.15 and deep(p * 2 / 3) > 0.4:  # the bass does not repeat at p but at two thirds of it: dotted-note mistake
        p *= 2 / 3
    if 60 * FPS / p * 2 <= 195 and between(p) > 0.75:  # just as strong in between: that is a beat too
        p /= 2
    elif 60 * FPS / p / 2 >= 65 and between(2 * p) < 0.6:  # every other one is weak: eighth notes, not beats
        p *= 2
    return p, max(0.0, min(1.0, (at(p) + at(2 * p)) / 2))


def track(env, period):
    """Beat frames (Ellis: dynamic programming around the period)."""
    import numpy as np
    lo, hi = int(round(period * 0.8)), int(round(period * 1.25))
    penalty = -100 * np.log(np.arange(hi, lo - 1, -1) / period) ** 2
    x = env / (env.std() + 1e-12)
    score, back = x.copy(), np.full(len(x), -1)
    for t in range(hi, len(x)):
        options = score[t - hi:t - lo + 1] + penalty
        i = int(options.argmax())
        if options[i] > 0:
            score[t] += options[i]
            back[t] = t - hi + i
    t = len(x) - hi + int(score[-hi:].argmax())
    beats = []
    while t >= 0:
        beats.append(t)
        t = back[t]
    return np.array(beats[::-1])


def sharpen(env, beats):
    """Frame positions to fractions of a frame (parabola around the nearest peak)."""
    out = []
    for b in beats:
        a = max(1, b - 2)
        i = a + int(env[a:min(len(env) - 1, b + 3)].argmax()) if a < len(env) - 1 else b
        shift = 0.0
        if 0 < i < len(env) - 1:
            left, mid, right = env[i - 1], env[i], env[i + 1]
            if left - 2 * mid + right < 0:
                shift = max(-0.5, min(0.5, 0.5 * (left - right) / (left - 2 * mid + right)))
        out.append(i + shift)
    return out


def tempo(env, low):
    """(bpm or None, confidence, beat times in s, beat frames)."""
    import numpy as np
    found = period_of(env, low) if env.max() > 8 else None  # a flat pad has no attacks at all
    if not found:
        return None, 0.0, [], []
    period, strength = found
    beats = track(env, period)
    if len(beats) < 8:
        return None, 0.0, [], []
    # no beats in a silent or unrhythmic intro and outro
    power = np.array([env[max(0, b - 2):b + 3].max() for b in beats])
    real = np.nonzero(power > 0.25 * np.median(power))[0]
    beats = beats[real[0]:real[-1] + 1]
    if len(beats) < 8:
        return None, 0.0, [], []
    pos = np.array(sharpen(env, beats))
    step = np.diff(pos)
    mid = np.median(step)
    steady = float((np.abs(step - mid) < 0.04 * mid).mean())
    index = np.concatenate([[0], np.cumsum(np.maximum(1, np.round(step / mid)))])
    bpm = 60 * FPS / np.polyfit(index, pos, 1)[0]
    confidence = min(1.0, strength * 1.6) * steady ** 2
    times = [float(p) / FPS + ONSET_DELAY for p in pos]
    return (round(float(bpm), 2) if confidence >= MIN_TEMPO else None), round(float(confidence), 2), times, beats


def marks(env, low, beats, chroma, chroma_times, times):
    """How much each beat looks like beat 1 of a bar: bass attacks and chord changes."""
    import numpy as np

    def peak(x):
        v = np.array([x[max(0, b - 2):b + 3].max() for b in beats])
        return v / (v.mean() + 1e-12)

    change = np.zeros(len(beats))
    parts = []
    for a, b in zip(times, times[1:] + [times[-1] + 1]):
        sel = chroma[(chroma_times >= a) & (chroma_times < b)]
        v = sel.sum(axis=0) if len(sel) else np.zeros(12)
        parts.append(v / (np.linalg.norm(v) + 1e-12))
    for i in range(1, len(parts)):
        change[i] = 1 - float(parts[i] @ parts[i - 1])
    change = change / (change.mean() + 1e-12) if change.mean() > 0.02 else change * 0
    return peak(low) + change + 0.3 * peak(env)


def downbeat(mark):
    """(beats per bar, index of the first downbeat in mark, confidence)."""
    import numpy as np
    results = []
    for meter in (4, 3):
        means = np.array([mark[i::meter].mean() for i in range(meter)])
        order = np.argsort(means)[::-1]
        # how much beat 1 stands out, and how often it does within single bars
        margin = (means[order[0]] - means[order[1]]) / (means[order[0]] + 1e-12)
        whole = mark[:len(mark) // meter * meter].reshape(-1, meter)
        hits = float((whole.argmax(axis=1) == order[0]).mean())
        results.append((float(max(0, min(1, margin * 3)) * max(0, (hits - 1 / meter) / (1 - 1 / meter))), meter, int(order[0])))
    confidence, meter, phase = max(results)
    if confidence < MIN_BAR:
        return None, 0, round(confidence, 2)
    return meter, phase, round(confidence, 2)


def chromagram(y):
    """(frames x 12, frame times). Spectral peaks 65 to 2000 Hz, corrected for the tuning of the recording."""
    import numpy as np
    n, hop = 8192, 2048
    size = max(0, 1 + (len(y) - n) // hop)
    window = np.hanning(n).astype(np.float32)
    where, pitch, weight = [], [], []
    for i in range(size):
        mag = np.abs(np.fft.rfft(y[i * hop:i * hop + n] * window))[20:760]
        top = np.nonzero((mag[1:-1] > mag[:-2]) & (mag[1:-1] >= mag[2:]) & (mag[1:-1] > max(1.0, 0.1 * mag.max())))[0] + 1
        if not len(top):
            continue
        a, b, c = np.log(mag[top - 1] + 1e-9), np.log(mag[top] + 1e-9), np.log(mag[top + 1] + 1e-9)
        freq = (20 + top + 0.5 * (a - c) / (a - 2 * b + c - 1e-12)) * SR / n
        where.append(np.full(len(top), i))
        pitch.append(69 + 12 * np.log2(freq / 440))
        weight.append(np.sqrt(mag[top]))
    chroma = np.zeros((size, 12))
    if where:
        where, pitch, weight = map(np.concatenate, (where, pitch, weight))
        tune = np.angle((weight * np.exp(2j * np.pi * pitch)).sum()) / (2 * np.pi)
        np.add.at(chroma, (where, np.round(pitch - tune).astype(int) % 12), weight)
    return chroma, (np.arange(size) * hop + n / 2) / SR


def key_of(chroma):
    """(key or None, confidence)."""
    import numpy as np
    v = (chroma / (np.linalg.norm(chroma, axis=1, keepdims=True) + 1e-12)).sum(axis=0) if len(chroma) else np.zeros(12)
    if v.std() < 1e-9:
        return None, 0.0
    ranked = sorted(((float(np.corrcoef(v, np.roll(profile, root))[0, 1]), root, mode)
                     for mode, profile in (("dur", MAJOR), ("moll", MINOR)) for root in range(12)), reverse=True)
    (r, root, mode), second = ranked[0], ranked[1][0]
    confidence = max(0.0, min(1.0, (r - second) / 0.12)) ** 0.5 * max(0.0, min(1.0, (r - 0.45) / 0.3))
    return (key_name(root, mode) if confidence >= MIN_KEY else None), round(confidence, 2)


def key_name(root, mode):
    major = root if mode == "dur" else (root + 3) % 12
    return {"name": f"{NAMES[root]}-{mode.capitalize()}", "grundton": root, "geschlecht": mode,
            "camelot": f"{(major * 7 + 7) % 12 + 1}{'B' if mode == 'dur' else 'A'}"}


def analyse(y, lufs=None):
    out = {"dauer": round(len(y) / SR, 2), "lautheit": lufs, "ton_anfang": None, "ton_ende": None, "bpm": None, "bpm_alt": None,
           "beats_anfang": [], "beats_ende": [], "takt": None, "takte_anfang": [], "takte_ende": [], "tonart": None,
           "vertrauen": {"tempo": 0.0, "takt": 0.0, "takt_ende": 0.0, "tonart": 0.0}}
    span = audible(y)
    if not span or len(y) < SR * 2:
        return out
    out["ton_anfang"], out["ton_ende"] = round(float(span[0]), 2), round(float(span[1]), 2)
    env, low = onsets(y)
    chroma, chroma_times = chromagram(y)
    out["tonart"], out["vertrauen"]["tonart"] = key_of(chroma)
    bpm, confidence, times, beats = tempo(env, low)
    out["vertrauen"]["tempo"] = confidence
    if bpm is None:
        return out
    out["bpm"], out["bpm_alt"] = bpm, round(bpm * 2 if bpm < 110 else bpm / 2, 2)
    out["beats_anfang"], out["beats_ende"] = [round(t, 3) for t in times[:8]], [round(t, 3) for t in times[-8:]]
    if len(beats) < 16:
        return out
    mark = marks(env, low, beats, chroma, chroma_times, times)
    first, last = downbeat(mark[:64]), downbeat(mark[-64:])
    out["vertrauen"]["takt"] = first[2]
    out["vertrauen"]["takt_ende"] = last[2]
    if first[0]:
        out["takt"], out["takte_anfang"] = first[0], [round(t, 3) for t in times[first[1]::first[0]][:4]]
    if last[0] and first[0] in (None, last[0]):
        out["takt"], out["takte_ende"] = last[0], [round(t, 3) for t in times[-64:][last[1]::last[0]][-4:]]
    return out


def measure(path):
    y, lufs = decode(path)
    if len(y) > MAX_SECONDS * SR:
        raise RuntimeError("zu lang")
    return analyse(y, lufs)


# ============================================================ service side (no numpy)

class Takt:
    def __init__(self, command, env, songs, problem, busy, log, popen=subprocess.Popen):
        """command(src)/env() for the child; songs() -> [(id, path)] or raises; problem() -> why measuring is impossible here,
        or None; busy() -> why not now, or None."""
        self.command, self.env, self.songs, self.problem, self.busy, self.log, self.popen = command, env, songs, problem, busy, log, popen
        self.db, self.file, self.lock, self.stop = None, None, threading.RLock(), threading.Event()
        self.todo, self.listed, self.proc, self.waiting = [], 0.0, None, None

    def open(self):
        """The database, created at the first use: a switch that is off leaves no file behind."""
        with self.lock:
            if self.db:
                return self.db
            db = sqlite3.connect(self.file, check_same_thread=False)
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS lieder (path TEXT PRIMARY KEY, id TEXT, size INTEGER, mtime INTEGER, ver INTEGER, data TEXT, bpm REAL)")
                db.execute("CREATE INDEX IF NOT EXISTS lieder_id ON lieder (id)")
            self.db = db
            return db

    def sql(self, text, args=()):
        with self.lock, self.open() as db:
            return db.execute(text, args).fetchall()

    @staticmethod
    def sig(path):
        st = os.stat(path)
        return st.st_size, st.st_mtime_ns

    def current(self, path, size, mtime, ver):
        try:
            return ver == VERSION and self.sig(path) == (size, mtime)
        except OSError:
            return False

    def refresh(self):
        """New list of songs from Jellyfin; rows are never removed (a failed or partial listing must not cost results)."""
        found = self.songs()
        with self.lock, self.open() as db:
            db.executemany("INSERT INTO lieder (path, id) VALUES (?, ?) ON CONFLICT(path) DO UPDATE SET id = excluded.id",
                                [(p, i) for i, p in found])
        have = {r[0]: r[1:] for r in self.sql("SELECT path, size, mtime, ver FROM lieder")}
        self.todo = [p for _, p in found if not self.current(p, *have[p])]
        self.listed = time.time()

    def step(self):
        """Measures one song. False: nothing to do, or not now."""
        self.waiting = self.problem() or self.busy()
        if self.waiting or self.stop.is_set():
            return False
        if not self.todo:
            if time.time() - self.listed < LIST_EVERY:
                return False
            self.refresh()
            if self.todo:
                self.log(f"Takt: {len(self.todo)} Lieder zu messen")
            return bool(self.todo)
        src = self.todo[-1]
        try:
            sig = self.sig(src)
        except OSError:
            self.todo.pop()
            return True
        try:
            data = self.run(src)
        except RuntimeError:
            self.todo.pop()  # it comes back with the next list; nothing is written
            raise
        if data is None:  # interrupted: the song stays in the list, nothing is written
            return False
        self.todo.pop()
        self.sql("UPDATE lieder SET size = ?, mtime = ?, ver = ?, data = ?, bpm = ? WHERE path = ?",
                 (*sig, VERSION, json.dumps(data), data.get("bpm"), src))
        if not self.todo:
            self.log("Takt: alle Lieder gemessen")
        return True

    def run(self, src):
        """The child's answer ({"fehler": ...}: this file cannot be measured), None when it was interrupted.
        RuntimeError when the child itself broke."""
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as errors:
            self.proc = self.popen(self.command(src), env=self.env(), stdout=out, stderr=errors, stdin=subprocess.DEVNULL,
                                   start_new_session=True)
            began = time.time()
            try:
                while self.proc.poll() is None:
                    if self.stop.wait(1) or self.busy():
                        self.end_child()
                        return None
                    if time.time() - began > MAX_RUN:
                        self.end_child()
                        return {"fehler": "Zeit überschritten"}
                out.seek(0)
                try:
                    data = json.loads(out.read() or b"null") if self.proc.returncode == 0 else None
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    return data
                errors.seek(0)
                last = (errors.read().decode("utf-8", "replace").strip().splitlines() or [""])[-1]
                self.log(f"Takt: Messung abgebrochen (Code {self.proc.returncode}) {last.replace(src, '…')[:200]}")
                raise RuntimeError("child")
            finally:
                self.proc = None

    def end_child(self):
        """The child and its ffmpeg; never raises."""
        p = self.proc
        if p is None:
            return
        try:
            if hasattr(os, "killpg"):
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
            p.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def terminate(self):
        """Service stop or restart."""
        self.stop.set()
        self.end_child()

    def loop(self):
        while not self.stop.is_set():
            try:
                busy = self.step()
            except Exception as e:  # Jellyfin away, disk full: try again later
                self.log(f"Takt: {type(e).__name__}")
                busy = False
                self.stop.wait(600)
            if not busy:
                self.stop.wait(60)

    def progress(self):
        total, done = self.sql("SELECT COUNT(*), COUNT(data) FROM lieder")[0]
        return {"gemessen": done, "gesamt": total, **({"pause": self.waiting} if self.waiting else {})}

    def get(self, ids):
        """{id: result} for ids the caller may see."""
        out = {}
        for i in ids:
            rows = self.sql("SELECT path, size, mtime, ver, data FROM lieder WHERE id = ?", (i,))
            row = next((r for r in rows if r[4] and self.current(*r[:4])), None)
            if not row:
                out[i] = {"status": "nicht gemessen"}
                continue
            data = json.loads(row[4])
            out[i] = {"status": "fehler", "text": data["fehler"]} if "fehler" in data else dict(data, status="fertig")
        return out

    def lauf(self, visible, bpm, span, limit):
        """Random songs of `visible` ids whose tempo, or half or double of it, is within span of bpm."""
        rows = self.sql("SELECT id, path, size, mtime, ver, bpm FROM lieder WHERE " +
                        " OR ".join(["bpm BETWEEN ? AND ?"] * 3),
                        [v for f in (1, 2, 0.5) for v in ((bpm - span) / f, (bpm + span) / f)])
        random.shuffle(rows)
        out = []
        for ident, path, size, mtime, ver, own in rows:
            if len(out) >= limit:
                break
            if ident not in visible or not self.current(path, size, mtime, ver):
                continue
            factor = min((1, 2, 0.5), key=lambda f: abs(own * f - bpm))
            out.append({"id": ident, "bpm": own, "faktor": factor})
        return out


# ============================================================ self-check and accuracy bench

def self_check():
    """Without numpy and ffmpeg: storage, resuming, pausing, answers."""
    class Child:
        pid, returncode = -1, 0

        def __init__(self, cmd, stdout, **kw):
            stdout.write(json.dumps({"bpm": bpms.get(os.path.basename(cmd[-1]))}).encode())
            self.hang = bool(hang)

        def poll(self):
            return None if self.hang else 0

        def kill(self):
            self.hang = False

        def wait(self, t):
            return 0

    bpms, hang, why = {"a.mp3": 160.0, "b.mp3": 80.0, "c.mp3": 100.0}, [], []
    with tempfile.TemporaryDirectory() as d:
        songs = []
        for i, name in enumerate(bpms):
            p = os.path.join(d, name)
            with open(p, "w") as f:
                f.write("x")
            songs.append((str(i) * 32, p))
        t = Takt(lambda src: ["x", src], dict, lambda: songs, lambda: None, lambda: why[0] if why else None, lambda m: None, Child)
        t.file = os.path.join(d, "t.db")
        try:
            why.append("Video")
            assert not t.step() and t.progress()["gesamt"] == 0
            why.clear()
            assert t.step()  # the list
            if not hasattr(os, "killpg"):  # an interrupted song writes nothing and stays in the list
                hang.append(1)
                t.stop.wait = lambda s: why.append("Video") or False
                assert not t.step() and len(t.todo) == 3 and t.progress()["gemessen"] == 0
                del t.stop.wait
                hang.clear()
                why.clear()
            while t.step():
                pass
            assert t.progress() == {"gemessen": 3, "gesamt": 3}
            every = {i for i, _ in songs}
            got = sorted((x["bpm"], x["faktor"]) for x in t.lauf(every, 160, 6, 10))
            assert got == [(80.0, 2), (160.0, 1)], got
            assert t.lauf({"1" * 32}, 160, 6, 10)[0]["bpm"] == 80.0 and len(t.lauf(every, 160, 6, 1)) == 1
            assert t.get(["0" * 32, "f" * 32]) == {"0" * 32: {"bpm": 160.0, "status": "fertig"}, "f" * 32: {"status": "nicht gemessen"}}
            with open(songs[0][1], "w") as f:
                f.write("changed")
            assert t.get(["0" * 32])["0" * 32] == {"status": "nicht gemessen"} and len(t.lauf(every, 160, 6, 10)) == 1
            t.listed = 0
            assert t.step() and t.todo == [songs[0][1]]
            Child.returncode = 1  # a broken installation: no row, and the loop backs off
            try:
                t.step()
                raise AssertionError("no error")
            except RuntimeError:
                pass
            assert t.todo == [] and t.get(["0" * 32])["0" * 32] == {"status": "nicht gemessen"}
        finally:
            t.db.close()
    assert key_name(0, "dur")["camelot"] == "8B" and key_name(9, "moll") == {"name": "A-Moll", "grundton": 9, "geschlecht": "moll", "camelot": "8A"}


if __name__ == "__main__":
    if "--in" in sys.argv:
        import lyricsalign  # next to this file
        lyricsalign.lower_priority()
        try:
            result = measure(sys.argv[sys.argv.index("--in") + 1])
        except RuntimeError as e:  # this file; anything else is the installation and ends with an error
            result = {"fehler": str(e)}
        print(json.dumps(result))
    elif "--bench" in sys.argv:
        import beats_bench  # next to this file (not shipped)
        beats_bench.main()
    else:
        self_check()
        print("beats ok")
