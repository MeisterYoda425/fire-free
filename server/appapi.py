"""
/api/... on the status port, for the Fire Free apps. Every request needs the Jellyfin sign-in of its user: the app's
Authorization header goes unchanged to Jellyfin's /Users/Me. History is only ever the caller's own; "platz" and "check"
are for administrators. "takt" and "lauf" only name songs the caller's own song list contains. "stimme" speaks the text it is given.
"""
import datetime
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import karaoke  # next to this file
import party  # next to this file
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
    def __init__(self, url, song_path, reports, maker, on, opener=urllib.request.urlopen, takt=None, voice=None, stories=None, settings=None, home=None, quotes=None):
        """url() -> Jellyfin; song_path(id) -> file of an audio item; reports {"platz": Report, "check": Report}; on(switch)."""
        self.url, self.song_path, self.reports, self.maker, self.on, self.opener = url, song_path, reports, maker, on, opener
        self.users, self.lock, self.slots = {}, threading.Lock(), threading.BoundedSemaphore(4)
        self.takt, self.songs, self.voice, self.stories, self.settings = takt, {}, voice, stories, settings  # settings: (list, save)
        self.quotes = quotes  # quotes.Quotes, answers /api/zitat
        self.home = home  # homeassistant.Home, answers /api/zuhause
        self.party, self.names = party.Party(), {}

    def ask(self, path, authorization, timeout=10):
        """GET at Jellyfin with the caller's own sign-in -> (200, answer), (refusal code, None) or (503, None) when unreachable."""
        if not self.slots.acquire(timeout=5):
            return 503, None
        try:
            with self.opener(urllib.request.Request(self.url() + path, headers={"Authorization": authorization, "Accept": "application/json"}), timeout=timeout) as r:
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
                self.names.clear()
            self.users[key] = (now + 60, who)
            self.names[me["Id"]] = str(me.get("Name") or "")[:40]
        return who

    def answer(self, method, target, authorization, body=b"", peer=""):
        """-> (code, JSON object), (200, path of an audio file) or (200, (type, bytes))."""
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
        if method == "GET" and parts == ["zitat"]:
            return self.quote(uid, q, authorization)
        if parts[:1] == ["zuhause"] and self.home:
            return self.home.answer(method, parts[1:], q, body, uid, admin, (re.search(r'\bDeviceId="([^"]{1,200})"', authorization) or ("", ""))[1])
        if parts[:1] == ["party"]:
            return self.party.answer(method, parts[1:], uid, self.names.get(uid) or "Gast", body, lambda: self.visible(uid, authorization), peer)
        if parts == ["einstellungen"] and self.settings:
            return self.switches(method, admin, body)
        if method == "GET" and parts in (["takt"], ["lauf"]):
            return self.tempo(uid, parts[0], q, authorization)
        if parts == ["stimme"]:
            return self.speak(method, uid, body)
        if method == "POST" and parts in (["geschichten"], ["geschichten", "antwort"]):
            return self.tell(uid, authorization, body, len(parts) == 2)
        if len(parts) == 2 and parts[0] == "karaoke":
            return self.song(method, uid, parts[1], authorization)
        return 404, {"text": "nicht gefunden"}

    def switches(self, method, admin, body):
        """The switches of the status page for Jellyfin administrators; only these, never folders, keys or passwords."""
        if not admin:
            return 403, {"text": "nur für Administratoren"}
        if method == "GET":
            return 200, {"funktionen": self.settings[0]()}
        try:
            d = json.loads(body)
        except ValueError:
            d = None
        if not isinstance(d, dict):
            return 400, {"text": "unbekannte Einstellung"}
        code, text, _ = self.settings[1]({"aktion": "funktion", "id": d.get("id"), "wert": d.get("wert"), "bestaetigt": d.get("bestaetigt") is True})
        return code, {"text": text}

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
        elif what == "liste":
            art = q.get("art")
            out = playlog.liste(uid, num("vor", 0, 1 << 62) if "vor" in q else 0, art if art in playlog.KINDS else None, num("limit", 100, 200))
        elif what == "gesamt":
            out = playlog.gesamt(uid)
        elif what == "monat":
            try:
                out = playlog.monat(uid, q.get("monat") or time.strftime("%Y-%m"))
            except (ValueError, OverflowError):
                return 400, {"text": "monat=JJJJ-MM"}
        else:
            return 404, {"text": "nicht gefunden"}
        return 200, dict(out, aktiv=uid in playlog.chosen())

    def quote(self, uid, q, authorization):
        if not self.quotes or not self.on("zitate"):
            return 503, {"text": "Die Zitatsuche ist ausgeschaltet."}
        text, limit = q.get("q", "").strip(), q.get("limit", "20")
        if not (2 if any(c > "\u3000" for c in text) else 3) <= len(text) <= 200:
            return 400, {"text": "Bitte 3 bis 200 Zeichen eingeben."}
        seen = self.visible(uid, authorization, "Movie,Episode")
        if seen is None:
            return 503, {"text": "Jellyfin antwortet nicht"}
        return self.quotes.answer(text, max(1, min(50, int(limit))) if limit.isascii() and limit.isdigit() else 20, seen)

    def visible(self, uid, authorization, kinds="Audio"):
        """Ids of every song (or film and episode) this user may see, cached 10 min; None when Jellyfin cannot be asked.
        The whole list, not Ids=...: a query for given ids may skip the user's library restrictions."""
        with self.lock:
            hit = self.songs.get((uid, kinds))
        if hit and hit[0] > time.time():
            return hit[1]
        code, out = self.ask(f"/Items?userId={uid}&IncludeItemTypes={kinds}&CollapseBoxSetItems=false&Recursive=true&EnableImages=false&EnableUserData=false", authorization, 60)
        if code != 200 or not isinstance(out, dict):
            return None
        ids = {i.get("Id") for i in out.get("Items") or []}
        with self.lock:
            if len(self.songs) >= 32:
                self.songs.clear()
            self.songs[uid, kinds] = (time.time() + 600, ids)
        return ids

    def tempo(self, uid, what, q, authorization):
        if not self.on("takt"):
            return 403, {"text": "Messen ist ausgeschaltet"}
        if not self.takt or not self.takt.file:
            return 503, {"text": "Messung ist nicht bereit"}
        if what == "takt":
            ids = q.get("ids", "").split(",")
            if len(ids) > 100 or not all(map(ID.match, ids)):
                return 400, {"text": "ids: 1 bis 100 IDs, durch Komma getrennt"}
        else:
            try:
                bpm, span, limit = float(q.get("bpm", "")), float(q.get("spanne", 6)), int(q.get("limit", 100))
            except ValueError:
                bpm = span = limit = math.nan
            if not (40 <= bpm <= 250 and 0 <= span <= 30 and 1 <= limit <= 500):
                return 400, {"text": "bpm=40..250, spanne=0..30, limit=1..500"}
        seen = self.visible(uid, authorization)
        if seen is None:
            return 503, {"text": "Jellyfin antwortet nicht"}
        if what == "takt":
            got = self.takt.get([i for i in ids if i in seen])
            return 200, {"lieder": {i: got.get(i, {"status": "nicht gefunden"}) for i in ids}, **self.takt.progress()}
        return 200, {"lieder": self.takt.lauf(seen, bpm, span, limit), **self.takt.progress()}

    def speak(self, method, uid, body):
        """GET: is there a voice, which, and what it can say at once. POST {"text": ...}: the text as a WAV file, or 202 while it is being spoken."""
        if not self.voice or not self.on("dj_stimme"):
            return 403, {"text": "Die eigene DJ-Stimme ist ausgeschaltet"}
        if method != "POST":
            return 200, self.voice.status()
        try:
            text = json.loads(body)["text"]
        except (ValueError, KeyError, TypeError):
            return 400, {"text": "JSON mit text erwartet"}
        return self.voice.say(uid, text)

    def tell(self, uid, authorization, body, answer):
        """{"ids": [...]} -> {"lieder": {id: {"art", "text"}}, "offen": [ids]}: the next text about each song. A POST: it is remembered as told.
        "frei": the app may ask Gemini with its own key, see Stories.ask_for; `answer`: what came of that. "anfragen": how often the app asked Gemini since the last time."""
        if not self.stories or not self.on("dj_geschichten"):
            return 403, {"text": "Hintergründe zu Liedern sind ausgeschaltet"}
        try:
            job = json.loads(body)
        except (ValueError, RecursionError):
            job = None
        if not isinstance(job, dict):
            return 400, {"text": "JSON erwartet"}
        ids, asked = job.get("ids"), job.get("anfragen")
        asked = min(40, max(0, asked)) if type(asked) is int else 0
        if answer:
            text = job.get("antwort")
            if text is not None and (not isinstance(text, str) or len(text) > 40000):
                return 400, {"text": "Antwort zu lang"}
            got = self.stories.answered(uid, job.get("auftrag"), text, job.get("verweigert") is True, asked)
            return (409, {"text": "Kein offener Auftrag"}) if got is None else (200, {"lieder": got})
        if not isinstance(ids, list) or not 0 < len(ids) <= 50 or not all(isinstance(i, str) and ID.match(i) for i in ids):
            return 400, {"text": "JSON mit 1 bis 50 ids erwartet"}
        seen = self.visible(uid, authorization)
        if seen is None:
            return 503, {"text": "Jellyfin antwortet nicht"}
        return 200, self.stories.ask_for(uid, [i for i in dict.fromkeys(ids) if i in seen], job.get("frei") is True, job.get("jetzt") is True, asked)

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
        body = b""
        if method == "POST":  # unread bytes would reset the connection
            n = h.headers.get("Content-Length") or "0"
            body = h.rfile.read(min(int(n), 160000 if h.path == "/api/geschichten/antwort" else 4096) if n.isdigit() else 0)
        try:
            code, out = self.answer(method, h.path, h.headers.get("Authorization"), body, h.client_address[0])
        except Exception as e:  # never the details to the outside
            code, out = 500, {"text": f"Fehler ({type(e).__name__})"}
        if isinstance(out, str):
            return send_file(h, out)
        kind, data = out if isinstance(out, tuple) else ("application/json; charset=utf-8", json.dumps(out, ensure_ascii=False).encode("utf-8"))
        h.send_response(code)
        for k, v in dict(AUTH, **{"Content-Type": kind, "Content-Length": str(len(data)),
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
        for k, v in dict(AUTH, **{"Content-Type": "audio/wav" if path.endswith(".wav") else "audio/mp4", "Content-Length": str(last - first + 1), "Accept-Ranges": "bytes",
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
    party.self_check()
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
            assert [t["name"] for t in api.answer("GET", "/api/verlauf/liste?art=Audio&vor=x", a)[1]["titel"]] == ["Meins"]
            assert api.answer("GET", f"/api/verlauf/liste?userId={'a' * 32}", boss)[1] == {"titel": [], "aktiv": False}
            assert api.answer("GET", "/api/verlauf/gesamt", a)[1]["arten"] and api.answer("GET", f"/api/verlauf/gesamt?userId={'a' * 32}", boss)[1] == {"arten": {}, "tage": {}, "aktiv": False}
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
            # two accounts at a party: the name and what each may see come from Jellyfin, whatever the app writes
            both, mine, lists = "1" * 32, "2" * 32, []
            me[a]["Name"], me[boss]["Name"] = "Gast", "Chefin"
            api.users.clear()
            def library(req, timeout):
                auth = req.get_header("Authorization")
                if "/Items?" not in req.full_url:
                    return opener(req, timeout)
                lists.append(req.full_url)
                return io.BytesIO(json.dumps({"Items": [{"Id": both}] + [{"Id": mine}] * (auth == boss)}).encode())
            api.opener = library
            fest = lambda auth, what, d: api.answer("POST", "/api/party" + what, auth, json.dumps(d).encode())  # noqa: E731
            assert api.answer("GET", "/api/party", None)[0] == fest(None, "", {"an": True})[0] == 401
            nr = fest(boss, "", {"an": True, "von": "Falsch"})[1]["nr"]
            assert api.answer("GET", "/api/party", a)[1] == {"partys": [{"nr": nr, "von": "Chefin"}]}
            assert fest(a, "/lied", {"nr": nr, "id": mine, "uid": "b" * 32})[0] == 403 and fest(a, "/lied", {"nr": nr, "id": both})[0] == 200
            assert fest(a, "/stand", {"nr": nr, "bis": 0, "offen": []})[0] == 410
            assert fest(boss, "/stand", {"nr": nr, "bis": 0, "offen": []})[1] == {"neu": [{"nr": 1, "id": both, "von": "Gast"}]}
            assert len(lists) == 2 and not any("Ids=" in u for u in lists)
            api.opener = opener
            api.songs.clear()
            class FakeVoice:
                def status(self): return {"bereit": True}
                def say(self, uid, text): return 200, [uid, text]
            assert api.answer("GET", "/api/stimme", a)[0] == 403  # a service without one
            api.voice = FakeVoice()
            assert api.answer("GET", "/api/stimme", a) == (200, {"bereit": True}) and api.answer("POST", "/api/stimme", None, b'{"text": "x"}')[0] == 401
            assert api.answer("POST", "/api/stimme", a, '{"text": "Schön"}'.encode()) == (200, ["a" * 32, "Schön"])
            for bad in (b"", b"[]", b"5", b"{}", b"\xff", b'{"text": "abge'):
                assert api.answer("POST", "/api/stimme", a, bad)[0] == 400, bad
            api.on = lambda k: k != "dj_stimme"
            assert api.answer("POST", "/api/stimme", a, b'{"text": "x"}')[0] == 403
            api.on = lambda k: True

            class FakeTakt:
                file = "x"
                def get(self, ids): return {i: {"status": "fertig"} for i in ids}
                def lauf(self, seen, bpm, span, limit): return [bpm, span, limit, sorted(seen)]
                def progress(self): return {"gemessen": 1, "gesamt": 2}
            api.takt = FakeTakt()
            api.songs["a" * 32, "Audio"] = (time.time() + 60, {"c" * 32})
            assert api.answer("GET", f"/api/takt?ids={'c' * 32},{'d' * 32}", a)[1]["lieder"] == {"c" * 32: {"status": "fertig"}, "d" * 32: {"status": "nicht gefunden"}}
            class FakeStories:
                def ask_for(self, uid, ids, free, now, asked): return {"lieder": {i: {"art": "jahr", "text": uid} for i in ids}, "offen": [free, now, asked]}
                def answered(self, uid, key, text, refused, asked): return {key: text} if key == "k" else None
            tell = lambda ids, auth=a: api.answer("POST", "/api/geschichten", auth, json.dumps({"ids": ids}).encode())  # noqa: E731
            assert tell(["c" * 32])[0] == 403
            api.stories = FakeStories()
            assert tell(["c" * 32, "d" * 32, "c" * 32]) == (200, {"lieder": {"c" * 32: {"art": "jahr", "text": "a" * 32}}, "offen": [False, False, 0]}) and tell(["c" * 32], None)[0] == 401
            assert [tell(x)[0] for x in ([], "c" * 32, ["x"], [5], ["c" * 32] * 51)] == [400] * 5 and api.answer("GET", "/api/geschichten", a)[0] == 404
            back = lambda o: api.answer("POST", "/api/geschichten/antwort", a, json.dumps(o).encode())  # noqa: E731
            assert back({"auftrag": "k", "antwort": "x"}) == (200, {"lieder": {"k": "x"}}) and back({"auftrag": "z"})[0] == 409 and back({"auftrag": "k", "antwort": "x" * 40001})[0] == 400 and back([])[0] == 400
            assert api.answer("POST", "/api/geschichten", a, json.dumps({"ids": ["c" * 32], "frei": True, "anfragen": 10 ** 9}).encode())[1]["offen"] == [True, False, 40]
            for bad in ("takt", "takt?ids=x", "takt?ids=" + ",".join(["c" * 32] * 101), "lauf", "lauf?bpm=nan", "lauf?bpm=160&spanne=inf", "lauf?bpm=160&limit=0"):
                assert api.answer("GET", "/api/" + bad, a)[0] == 400, bad
            assert api.answer("GET", "/api/lauf?bpm=160", a) == (200, {"lieder": [160.0, 6.0, 100, ["c" * 32]], "gemessen": 1, "gesamt": 2})
            assert api.answer("GET", "/api/lauf?bpm=160", None)[0] == 401

            class FakeQuotes:
                def answer(self, q, limit, ids): return 200, [q, limit, sorted(ids)]
            on = [False]
            film = Api(lambda: "http://jf", str, {}, FakeKaraoke(), lambda k: on[0], opener, quotes=FakeQuotes())
            ask = lambda q, who='MediaBrowser Token="a"': film.answer("GET", "/api/zitat?" + q, who)  # noqa: E731
            assert ask("q=roter+Schirm")[0] == 503 and ask("q=roter+Schirm", "")[0] == 401
            on[0] = True
            film.songs["a" * 32, "Movie,Episode"], film.songs["a" * 32, "Audio"] = (time.time() + 60, {"f" * 32}), (time.time() + 60, {"c" * 32})
            assert ask("q=roter+Schirm&limit=999") == (200, ["roter Schirm", 50, ["f" * 32]]) and ask("q=%E9%9D%92%E5%82%98&limit=x")[1][:2] == ["青傘", 20]  # films, not songs
            assert ask("q=ab")[0] == ask("")[0] == ask("q=" + "a" * 201)[0] == 400
            down.append(1)
            assert ask("q=roter+Schirm")[0] == 200  # who may see what is remembered for ten minutes
            film.songs.clear()
            assert ask("q=roter+Schirm") == (503, {"text": "Jellyfin antwortet nicht"})  # then nothing rather than too much
            assert "Movie,Episode" in seen[-1] and "CollapseBoxSetItems=false" in seen[-1]  # or films in collections would be missing
            down.clear()
            api.songs.clear()
            assert api.answer("GET", "/api/lauf?bpm=160", boss)[0] == 200 and api.songs["b" * 32, "Audio"][1] == set()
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
