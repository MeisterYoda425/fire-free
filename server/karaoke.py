"""
Karaoke: the instrumental track of single songs, made on request and kept outside the music library.

One child process at a time (lyricsalign.py karaoke), stopped while somebody watches a video, oldest-used files removed
when the folder grows over its cap. The queue is a file, so a restart of the service does not lose it.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

MAX_QUEUE = 20
MAX_SECONDS = 15 * 60  # the whole song sits in memory while it is separated
MAX_RUN = 3600  # s of computing for one song, then it is given up
PER_USER = 3  # open orders of one user: nobody fills the queue alone
MIN_FREE = 500 * 10 ** 6  # bytes that must be free before a song is started
RETRY = 3600  # s until a failed song may be tried again


class Karaoke:
    def __init__(self, folder, command, env, problem, watching, log, cap, popen=subprocess.Popen):
        """folder() -> where the files go; command(src, dst) / env() for the child; problem() -> why it cannot start now, or None."""
        self.folder, self.command, self.env, self.problem, self.watching, self.log, self.cap, self.popen = folder, command, env, problem, watching, log, cap, popen
        self.lock, self.wake, self.stop = threading.RLock(), threading.Event(), threading.Event()
        self.errors, self.running, self.proc, self.waiting = {}, None, None, None
        self.retry, self.min_free = {}, MIN_FREE  # id -> not before this time

    def path(self, ident, ext=".m4a"):
        return os.path.join(self.folder(), ident + ext)

    def queue(self):
        try:
            with open(os.path.join(self.folder(), "queue.json"), encoding="utf-8") as f:
                return [j for j in json.load(f) if isinstance(j, dict)]
        except (OSError, ValueError):
            return []

    def save(self, path, obj):
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(path + ".tmp", path)

    def sig(self, src):
        st = os.stat(src)
        return [st.st_size, st.st_mtime_ns]

    def done(self, ident, src):
        """True when the file exists and was made from the song as it is now."""
        try:
            with open(self.path(ident, ".json"), encoding="utf-8") as f:
                return json.load(f) == self.sig(src) and os.path.isfile(self.path(ident))
        except (OSError, ValueError):
            return False

    def paused(self):
        """Asks Jellyfin, so never while holding the lock."""
        return self.running is not None and bool(self.watching())

    def full(self):
        d = self.folder()
        while not os.path.isdir(d) and os.path.dirname(d) != d:
            d = os.path.dirname(d)
        try:
            return "zu wenig freier Platz" if shutil.disk_usage(d).free < self.min_free else None
        except OSError:
            return None

    def next_job(self):
        return next((j for j in self.queue() if self.retry.get(j["id"], 0) <= time.time()), None)

    def status(self, ident, src):
        pausing = self.paused()
        with self.lock:
            return self._status(ident, src, pausing)

    def _status(self, ident, src, pausing):
            if self.done(ident, src):
                return {"status": "fertig", "url": f"/api/karaoke/{ident}.m4a"}
            ids = [j["id"] for j in self.queue()]
            if ident == self.running:
                return {"status": "läuft", "pausiert": pausing}
            if ident in ids:
                return {"status": "wartet", "platz": ids.index(ident) + 1, **({"grund": self.waiting} if self.waiting else {})}
            if ident in self.errors:
                return {"status": "fehler", "text": self.errors[ident]}
            return {"status": "fehlt"}

    def request(self, ident, src, user):
        pausing = self.paused()
        with self.lock:
            if self.retry.get(ident, 0) > time.time() and not self.done(ident, src):
                return {"status": "fehler", "text": self.errors.get(ident, "fehlgeschlagen") + " (neuer Versuch frühestens in einer Stunde)"}
            self.errors.pop(ident, None)
            jobs = self.queue()
            if not self.done(ident, src) and ident not in [j["id"] for j in jobs]:
                if len(jobs) >= MAX_QUEUE:
                    return {"status": "fehler", "text": "Warteschlange ist voll"}
                if sum(j.get("user") == user for j in jobs) >= PER_USER:
                    return {"status": "fehler", "text": f"Du hast schon {PER_USER} Lieder in der Warteschlange"}
                os.makedirs(self.folder(), exist_ok=True)
                self.save(os.path.join(self.folder(), "queue.json"), jobs + [{"id": ident, "src": src, "user": user}])
                self.wake.set()
            return self._status(ident, src, pausing)

    def step(self):
        """Makes the first song of the queue. False: nothing to do, or not now."""
        job = self.next_job()
        if not job or self.stop.is_set():
            return False
        self.waiting = ("es wird ein Video geschaut" if self.watching() else None) or self.full() or self.problem()
        if self.waiting:
            return False
        ident, src, error = job["id"], job["src"], None
        if self.done(ident, src):  # made before, only the queue could not be written
            return self.drop(ident)
        try:
            sig = self.sig(src)
            self.running = ident
            with open(os.path.join(self.folder(), "child.log"), "w", encoding="utf-8") as lf:
                self.proc = self.popen(self.command(src, self.path(ident)), env=self.env(), stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
                held, ran = False, 0
                while self.proc.poll() is None:
                    want = bool(self.watching())
                    if want != held and hasattr(signal, "SIGSTOP"):
                        self.proc.send_signal(signal.SIGSTOP if want else signal.SIGCONT)
                        held = want
                    ran += 0 if held else 2
                    if self.stop.wait(2) or ran > MAX_RUN:
                        self.end_child()
                        break
            if self.stop.is_set():
                return False  # the job stays in the queue
            if self.proc.returncode != 0 or not os.path.isfile(self.path(ident)):
                error = "Trennung fehlgeschlagen"
                self.log(f"Karaoke: fehlgeschlagen (Code {self.proc.returncode}), siehe karaoke/child.log")
            else:
                self.save(self.path(ident, ".json"), sig)
                self.log(f"Karaoke: fertig, {os.path.basename(src)}")
                self.evict(ident)
        except OSError as e:
            error = e.strerror or type(e).__name__
            self.log(f"Karaoke: {error}")
        finally:
            self.running = self.proc = None
        if error:
            self.errors[ident], self.retry[ident] = error, time.time() + RETRY
        return self.drop(ident)

    def drop(self, ident):
        with self.lock:
            try:
                self.save(os.path.join(self.folder(), "queue.json"), [j for j in self.queue() if j["id"] != ident])
            except OSError as e:  # full disk: the job stays in the file, but is not computed again and again
                self.retry[ident] = time.time() + RETRY
                self.log(f"Karaoke: Warteschlange nicht speicherbar ({e.strerror or type(e).__name__})")
        return True

    def evict(self, keep):
        """Oldest-used first until the folder is below the cap (serving a file touches it)."""
        files = [os.path.join(self.folder(), f) for f in os.listdir(self.folder()) if f.endswith(".m4a")]
        total = sum(map(os.path.getsize, files))
        for f in sorted(files, key=os.path.getmtime):
            if total <= self.cap:
                return
            if f != self.path(keep):
                total -= os.path.getsize(f)
                os.remove(f)
                if os.path.exists(f[:-4] + ".json"):
                    os.remove(f[:-4] + ".json")

    def loop(self):
        while not self.stop.is_set():
            try:
                busy = self.step()
            except Exception as e:  # a broken job must not end the thread
                self.log(f"Karaoke: {type(e).__name__}")
                busy = False
            if not busy:
                self.wake.wait(30)
                self.wake.clear()

    def end_child(self, wait=3):
        """Also for a stopped child; never raises."""
        p = self.proc
        try:
            if p and p.poll() is None:
                p.terminate()
                if hasattr(signal, "SIGCONT"):
                    p.send_signal(signal.SIGCONT)
                try:
                    p.wait(wait)
                except Exception:
                    p.kill()
        except Exception:
            pass

    def terminate(self):
        self.stop.set()
        self.wake.set()
        self.end_child()


def self_check():
    with tempfile.TemporaryDirectory() as d:
        out, src = os.path.join(d, "k"), os.path.join(d, "song.flac")
        with open(src, "wb") as f:
            f.write(b"x" * 10)
        state = {"watch": True, "problem": None}
        fake = [sys.executable, "-c", "import sys; open(sys.argv[1], 'wb').write(b'y' * 100)"]
        def watching():
            assert not k.lock._is_owned(), "Jellyfin is asked while the lock is held"
            return state["watch"]

        k = Karaoke(lambda: out, lambda s, dst: fake + [dst], lambda: None, lambda: state["problem"], watching, lambda m: None, 150)
        k.min_free = 0
        a, b = "a" * 32, "b" * 32
        assert k.status(a, src) == {"status": "fehlt"} and k.request(a, src, "u")["status"] == "wartet"
        state["problem"] = "anderes"
        assert not k.step() and k.status(a, src)["grund"] == "es wird ein Video geschaut"  # nothing starts, the true reason
        state["problem"] = None
        state["watch"] = False
        assert k.request(a, src, "u")["platz"] == 1 and len(k.queue()) == 1
        k.min_free = 10 ** 18  # full disk: the job waits, nothing is computed
        assert not k.step() and k.status(a, src)["grund"] == "zu wenig freier Platz" and not os.path.exists(k.path(a))
        k.min_free = 0
        assert k.step() and k.status(a, src)["status"] == "fertig" and k.queue() == []
        os.utime(k.path(a), (1, 1))
        k.request(b, src, "u")
        assert k.step() and not os.path.exists(k.path(a)) and os.path.exists(k.path(b))  # over the cap: the older one went
        with open(src, "ab") as f:
            f.write(b"z")
        assert k.status(b, src)["status"] == "fehlt"  # the song changed
        k.command = lambda s, dst: [sys.executable, "-c", "raise SystemExit(1)"]
        k.request(a, src, "u")
        assert k.step() and k.status(a, src)["status"] == "fehler" and k.queue() == []
        assert k.request(a, src, "u")["status"] == "fehler" and k.queue() == []  # not again at once
        real = k.save
        k.retry.clear()
        k.request(a, src, "u")
        k.save = lambda *x: (_ for _ in ()).throw(OSError(28, "No space left"))
        assert k.step() and len(k.queue()) == 1 and not k.step()  # queue not writable: still only one try
        k.save = real
        k.retry.clear()
        assert k.step() and k.queue() == []
        for n in range(PER_USER):
            assert k.request(f"{n:032x}", src, "u")["status"] == "wartet"
        assert "schon" in k.request(f"{9:032x}", src, "u")["text"] and k.request(f"{9:032x}", src, "v")["status"] == "wartet"
        for n in range(10, 10 + MAX_QUEUE):
            k.request(f"{n:032x}", src, f"w{n}")
        assert k.request(f"{99:032x}", src, "z")["text"] == "Warteschlange ist voll"


if __name__ == "__main__":
    self_check()
    print("karaoke ok")
