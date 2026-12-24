"""
/api/... on the status port, for the Fire Free apps. Every request needs the Jellyfin sign-in of its user: the app's
Authorization header goes unchanged to Jellyfin's /Users/Me. History is only ever the caller's own; "platz" and "check"
are for administrators.
"""
import datetime
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import karaoke  # next to this file
import playlog  # next to this file

ID = re.compile(r"[0-9a-f]{32}\Z")
KEEP = 3600  # s a report stays
STREAMS = threading.BoundedSemaphore(4)  # a player may sit on a download for minutes: never all of the status port's slots
AUTH = {"Access-Control-Allow-Origin": "*"}  # safe: nothing works without a token a foreign page does not have (no cookies)


class Report:
    """A slow report, built in the background and kept for an hour."""

    def __init__(self, build, log):
        self.build, self.log, self.lock, self.busy, self.value, self.failed = build, log, threading.Lock(), False, None, False

    def get(self, fresh=False):
        with self.lock:
            old = self.value is None or time.time() - self.value["stand"] > KEEP
            if (old or fresh) and not self.busy:
                if self.failed and not fresh:
                    self.failed = False  # said once; the next request tries again
                    return {"status": "fehler"}
                self.busy, self.value, self.failed = True, None, False
                threading.Thread(target=self.run, daemon=True, name="report").start()
            return {"status": "läuft"} if self.value is None else dict(self.value, status="fertig")

    def run(self):
        value = None
        try:
            value = dict(self.build(), stand=int(time.time()))
        except Exception as e:
            self.log(f"Bericht fehlgeschlagen ({type(e).__name__})")
        with self.lock:
            self.value, self.busy, self.failed = value, False, value is None


class Api:
    def __init__(self, url, song_path, reports, maker, on, opener=urllib.request.urlopen):
        """url() -> Jellyfin; song_path(id) -> file of an audio item; reports {"platz": Report, "check": Report}; on(switch)."""
        self.url, self.song_path, self.reports, self.maker, self.on, self.opener = url, song_path, reports, maker, on, opener
        self.users, self.lock, self.slots = {}, threading.Lock(), threading.BoundedSemaphore(4)

    def ask(self, path, authorization):
        """GET at Jellyfin with the caller's own sign-in -> (200, answer), (refusal code, None) or (503, None) when unreachable."""
        if not self.slots.acquire(timeout=5):
            return 503, None
        try:
            with self.opener(urllib.request.Request(self.url() + path, headers={"Authorization": authorization, "Accept": "application/json"}), timeout=10) as r:
                return 200, json.load(r)
        except urllib.error.HTTPError as e:
            return (e.code if e.code in (400, 401, 403, 404) else 503), None
        except (OSError, ValueError):
            return 503, None
        finally:
            self.slots.release()

    def user(self, authorization):
        """(user id, is administrator), None when refused, 503 when Jellyfin cannot be asked."""
        if not authorization or len(authorization) > 1000 or 'Token="' not in authorization:
            return None
        key, now = hashlib.sha256(authorization.encode()).hexdigest(), time.time()
        with self.lock:
            hit = self.users.get(key)
        if hit and hit[0] > now:
            return hit[1]
        code, me = self.ask("/Users/Me", authorization)
        if code == 503:
            return 503
        if not isinstance(me, dict) or not ID.match(str(me.get("Id"))):
            return None
        who = (me["Id"], (me.get("Policy") or {}).get("IsAdministrator") is True)
        with self.lock:
            if len(self.users) >= 256:
                self.users.clear()
            self.users[key] = (now + 60, who)
        return who

    def answer(self, method, target, authorization):
        """-> (code, JSON object) or (200, path of an audio file)."""
        path, _, query = target.partition("?")
        who = self.user(authorization)
        if not who:
            return 401, {"text": "Anmeldung nötig"}
        if who == 503:
            return 503, {"text": "Jellyfin antwortet nicht"}
        uid, admin = who
        q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        parts = path.split("/")[2:]
        if method == "GET" and len(parts) == 2 and parts[0] == "verlauf":
            return self.history(uid, parts[1], q)
        if method == "GET" and len(parts) == 1 and parts[0] in self.reports:
            if not admin:
                return 403, {"text": "nur für Administratoren"}
            return 200, self.reports[parts[0]].get(q.get("neu") == "1")
        if len(parts) == 2 and parts[0] == "karaoke":
            return self.song(method, uid, parts[1], authorization)
        return 404, {"text": "nicht gefunden"}

    def history(self, uid, what, q):
        def num(key, default, top):
            try:
                return max(1, min(top, int(q.get(key, default))))
            except ValueError:
                return default
        if not playlog.PATH[0]:
            return 503, {"text": "Hörprotokoll ist nicht bereit"}
        now = time.time()
        if what == "meist":
            art = q.get("art")
            out = playlog.meist(uid, now, num("tage", 30, 3660), art if art in playlog.KINDS else None, num("limit", 50, 200))
        elif what == "uebersprungen":
            out = playlog.uebersprungen(uid, now, num("tage", 90, 3660), num("limit", 50, 200))
        elif what == "tageszeit":
            out = playlog.tageszeit(uid, now, num("tage", 90, 3660), num("limit", 10, 50))
        elif what == "heute-vor-einem-jahr":
            out = playlog.vor_einem_jahr(uid, datetime.date.today())
        elif what == "monat":
            try:
                out = playlog.monat(uid, q.get("monat") or time.strftime("%Y-%m"))
            except (ValueError, OverflowError):
                return 400, {"text": "monat=JJJJ-MM"}
        else:
            return 404, {"text": "nicht gefunden"}
        return 200, dict(out, aktiv=uid in playlog.chosen())

    def song(self, method, uid, name, authorization):
        ident, audio = name.removesuffix(".m4a"), name.endswith(".m4a")
        if not ID.match(ident):
            return 404, {"text": "nicht gefunden"}
        if not self.on("karaoke"):
            return 403, {"text": "Karaoke ist ausgeschaltet"}
        code, item = self.ask(f"/Items/{ident}?userId={uid}", authorization)  # as the user: only what that user may see
        if code == 503:
            return 503, {"text": "Jellyfin antwortet nicht"}
        src = self.song_path(ident) if isinstance(item, dict) and item.get("Type") == "Audio" else None
        if not src or not os.path.isfile(src):
            return 404, {"text": "Lied nicht gefunden"}
        if audio:
            if method != "GET" or not self.maker.done(ident, src):
                return 404, {"text": "noch nicht erzeugt"}
            return 200, self.maker.path(ident)
        if method == "POST":
            seconds = (item.get("RunTimeTicks") or 0) / 1e7
            if not 0 < seconds <= karaoke.MAX_SECONDS:
                return 413, {"text": "Lied ist zu lang" if seconds > 0 else "Länge des Liedes ist unbekannt"}
            return 200, self.maker.request(ident, src, uid)
        return 200, self.maker.status(ident, src)

    def serve(self, h, method):
        """Writes the answer on the BaseHTTPRequestHandler `h`."""
        if method == "OPTIONS":
            h.send_response(204)
            for k, v in dict(AUTH, **{"Access-Control-Allow-Methods": "GET, POST", "Access-Control-Allow-Headers": "Authorization, Content-Type, Range",
                                      "Access-Control-Max-Age": "600"}).items():
                h.send_header(k, v)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        if method == "POST":  # nothing in the body counts; unread bytes would reset the connection
            n = h.headers.get("Content-Length") or "0"
            h.rfile.read(min(int(n), 4096) if n.isdigit() else 0)
        try:
            code, out = self.answer(method, h.path, h.headers.get("Authorization"))
        except Exception as e:  # never the details to the outside
            code, out = 500, {"text": f"Fehler ({type(e).__name__})"}
        if isinstance(out, str):
            return send_file(h, out)
        data = json.dumps(out, ensure_ascii=False).encode("utf-8")
        h.send_response(code)
        for k, v in dict(AUTH, **{"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(data)),
                                  "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}).items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(data)


def byte_range(header, size):
    """(first, last) of a Range header, the whole file without one; None when it cannot be met."""
    m = re.fullmatch(r"bytes=(\d{0,15})-(\d{0,15})", header or "")
    if not m or not any(m.groups()):
        return 0, size - 1
    a, b = m.groups()
    first, last = (int(a), min(int(b or size - 1), size - 1)) if a else (max(0, size - int(b)), size - 1)
    return (first, last) if first <= last else None


def send_file(h, path):
    if not STREAMS.acquire(blocking=False):
        h.send_response(503)
        for k, v in dict(AUTH, **{"Content-Length": "0", "Retry-After": "5"}).items():
            h.send_header(k, v)
        h.end_headers()
        return
    try:
        stream(h, path)
    finally:
        STREAMS.release()


def stream(h, path):
    try:
        f = open(path, "rb")
    except OSError:
        h.send_error(404)
        return
    with f:
        size = os.fstat(f.fileno()).st_size
        span = byte_range(h.headers.get("Range"), size)
        h.send_response(416 if span is None else 206 if h.headers.get("Range") else 200)
        first, last = span or (0, -1)
        for k, v in dict(AUTH, **{"Content-Type": "audio/mp4", "Content-Length": str(last - first + 1), "Accept-Ranges": "bytes",
                                  "Cache-Control": "private, no-cache", "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges"}).items():
            h.send_header(k, v)
        if h.headers.get("Range"):
            h.send_header("Content-Range", f"bytes {first}-{last}/{size}" if span else f"bytes */{size}")
        h.end_headers()
        try:
            os.utime(path)  # recently used: the last one to be removed
            h.connection.settimeout(600)  # a player that has buffered enough pauses reading
            f.seek(first)
            left = last - first + 1
            while left > 0 and (chunk := f.read(min(65536, left))):
                h.wfile.write(chunk)
                left -= len(chunk)
        except OSError:
            pass  # the player jumped or closed


def self_check():
    import io
    me = {'MediaBrowser Token="a"': {"Id": "a" * 32}, 'MediaBrowser Token="boss"': {"Id": "b" * 32, "Policy": {"IsAdministrator": True}}}
    seen, down, ticks = [], [], [10 ** 9]

    def opener(req, timeout):
        auth, url = req.get_header("Authorization"), req.full_url
        seen.append(url)
        if down:
            raise OSError("down")
        if auth not in me:
            raise urllib.error.HTTPError(url, 401, "no", None, None)
        return io.BytesIO(json.dumps(me[auth] if url.endswith("/Users/Me") else {"Type": "Audio", "RunTimeTicks": ticks[0]}).encode())

    class FakeKaraoke:
        def request(self, i, s, user): return {"status": "wartet"}
        def status(self, i, s): return {"status": "fehlt"}
        def done(self, i, s): return False

    old = playlog.PATH[0]
    with tempfile.TemporaryDirectory() as d:
        try:
            playlog.start(os.path.join(d, "p.db"))
            playlog.choose("a" * 32, True)
            playlog.poll([{"Id": "s", "UserId": "a" * 32, "NowPlayingItem": {"Id": "x", "Type": "Audio", "Name": "Meins", "RunTimeTicks": 10 ** 9},
                           "PlayState": {}}], time.time())
            song = os.path.join(d, "s.flac")
            open(song, "w").close()
            api = Api(lambda: "http://jf", lambda i: song, {"platz": Report(lambda: {"filme": []}, lambda m: None)}, FakeKaraoke(), lambda k: True, opener)
            a, boss = 'MediaBrowser Token="a"', 'MediaBrowser Token="boss"'
            for bad in (None, "", "Basic eDp5", 'MediaBrowser Token="falsch"'):
                for target in ("/api/verlauf/meist", "/api/platz", "/api/karaoke/" + "c" * 32):
                    assert api.answer("GET", target, bad)[0] == 401, (bad, target)
            assert [t["name"] for t in api.answer("GET", "/api/verlauf/meist", a)[1]["titel"]] == ["Meins"]
            assert api.answer("GET", "/api/verlauf/meist", a)[1]["aktiv"] is True and api.answer("GET", "/api/verlauf/meist", boss)[1]["aktiv"] is False
            for length in (0, None, 10 ** 11):
                ticks[0] = length
                assert api.answer("POST", "/api/karaoke/" + "c" * 32, a)[0] == 413, length
            ticks[0] = 10 ** 9
            assert api.answer("GET", f"/api/verlauf/meist?userId={'a' * 32}", boss)[1]["titel"] == []  # nobody reads another user's history
            assert api.answer("GET", "/api/platz", a)[0] == 403 and api.answer("GET", "/api/platz", boss)[1]["status"] in ("läuft", "fertig")
            for _ in range(100):
                if api.reports["platz"].get()["status"] == "fertig":
                    break
                time.sleep(0.01)
            assert api.reports["platz"].get()["filme"] == []
            assert api.answer("POST", "/api/karaoke/" + "c" * 32, a) == (200, {"status": "wartet"}) and any("/Items/" + "c" * 32 in u for u in seen)
            assert api.answer("GET", "/api/karaoke/" + "c" * 32 + ".m4a", a)[0] == 404 and api.answer("GET", "/api/karaoke/../x", a)[0] == 404
            down.append(1)
            assert api.answer("GET", "/api/karaoke/" + "c" * 32, a)[0] == 503  # signed in (cached), Jellyfin gone
            api.users.clear()
            assert api.answer("GET", "/api/verlauf/meist", a)[0] == 503
            down.clear()
            assert api.answer("GET", "/api/verlauf/monat?monat=quatsch", a)[0] == 400 and api.answer("GET", "/api/verlauf/tageszeit?tage=x", a)[0] == 200
        finally:
            playlog.PATH[0] = old
    assert byte_range(None, 10) == (0, 9) and byte_range("bytes=2-", 10) == (2, 9) and byte_range("bytes=-3", 10) == (7, 9) and byte_range("bytes=20-", 10) is None


if __name__ == "__main__":
    self_check()
    print("appapi ok")
