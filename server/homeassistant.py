"""Home Assistant for the apps: the only place that holds its address and key.

One thread keeps a WebSocket open (states, rooms, changes), actions and camera pictures go over REST. The apps see only
what the owner ticked on the status page and may only do what do() lists; there is no free service call. Everything
that can end up in a log or an answer is a text of this file, never one of Home Assistant or of an exception: those can
contain the key."""
import base64
import collections
import concurrent.futures
import contextlib
import hashlib
import http.client
import json
import math
import os
import re
import secrets
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

ADDRESS = re.compile(r"https?://([A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?|\[[0-9A-Fa-f:]+\])(?::(\d{1,5}))?", re.A)
TOKEN = re.compile(r"[\w.\-]{20,1000}", re.A)
ENTITY = re.compile(r"[a-z0-9_]{1,64}\.[a-z0-9_]{1,200}", re.A)
COLOR = re.compile(r"#[0-9a-fA-F]{6}", re.A)
GONE = ("unavailable", "unknown", None)
KINDS = {"light": "lampe", "switch": "schalter", "input_boolean": "schalter", "climate": "heizung", "cover": "rollladen", "scene": "szene",
         "sensor": "sensor", "binary_sensor": "sensor", "event": "sensor", "lock": "schloss", "alarm_control_panel": "alarm"}
GATES = ("garage", "door", "gate")  # device classes of covers that let somebody in: from the sofa they can only be closed
RISKY_NAME = re.compile(r"t(?:ü|ue)r|garage|\btor\b|(?:hof|einfahrts?|roll|schiebe|schwing|garten|sektional)tor|schlo(?:ss|ß)|alarm|\b(?:door|gate|lock)\b", re.I)
COLOR_MODES = {"hs", "xy", "rgb", "rgbw", "rgbww"}
COLOR_KEYS = dict({m: m + "_color" for m in COLOR_MODES}, color_temp="color_temp_kelvin")  # color_mode -> what gives the same colour back
WORDS = {"door": ("offen", "geschlossen"), "window": ("offen", "geschlossen"), "garage_door": ("offen", "geschlossen"), "opening": ("offen", "geschlossen"),
         "lock": ("offen", "verriegelt"), "motion": ("Bewegung", "keine Bewegung"), "occupancy": ("jemand da", "niemand da"),
         "presence": ("anwesend", "abwesend"), "smoke": ("Rauch erkannt", "kein Rauch"), "gas": ("Gas erkannt", "kein Gas"),
         "carbon_monoxide": ("Kohlenmonoxid erkannt", "kein Kohlenmonoxid"), "moisture": ("Wasser erkannt", "trocken"),
         "battery": ("Batterie schwach", "Batterie in Ordnung"), "running": ("läuft", "fertig")}
STATES = {"on": "an", "off": "aus", "open": "offen", "closed": "geschlossen", "opening": "öffnet", "closing": "schließt", "heat": "heizt", "cool": "kühlt",
          "heat_cool": "automatisch", "auto": "automatisch", "dry": "trocknet", "fan_only": "lüftet", "locked": "verriegelt", "unlocked": "offen",
          "locking": "verriegelt gerade", "unlocking": "öffnet", "jammed": "klemmt", "disarmed": "unscharf", "armed_home": "scharf (zuhause)",
          "armed_away": "scharf (abwesend)", "armed_night": "scharf (Nacht)", "armed_vacation": "scharf (Urlaub)", "arming": "wird scharf",
          "pending": "wartet", "triggered": "ausgelöst"}
PICTURES = ("image/jpeg", "image/png", "image/webp")
MAX_PICTURE, MAX_FRAME = 4 << 20, 32 << 20
MAX_PART = 24 << 20  # one piece of a live picture, a few seconds of 4K at most
EASY = {"light", "climate", "cover", "scene"}  # what a whole room releases, besides sensors of these classes. A switch may drive anything: one by one
EASY_CLASSES = {"temperature", "humidity", "window", "door", "opening", "garage_door"}
SCENE_PARTS = {"light", "switch", "input_boolean", "climate", "cover", "fan", "media_player"}  # anything else in a scene: nobody can say what it does
LIVE_FILE = re.compile(r"(?:master_playlist|playlist)\.m3u8|init\.mp4|segment/\d{1,9}(?:\.\d{1,5})?\.m4s", re.A)
LIVE_URL = re.compile(r"(/api/hls/[a-f0-9]{16,128}/)master_playlist\.m3u8", re.A)
FAR, REFUSED = "Home Assistant ist nicht erreichbar. Stimmt die Adresse? Namen mit .local gehen hier meist nicht, nimm die IP-Adresse.", "Home Assistant lehnt den Schlüssel ab. Bitte einen neuen eintragen."
NO_CERT = "Das Zertifikat von Home Assistant wird nicht anerkannt. Im Heimnetz hilft meist die Adresse mit http://."


class Down(Exception):
    """Carries one of this file's own texts."""


class Refused(Down):
    pass


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # following one would hand the key to another host
        return None


OPENER = urllib.request.build_opener(_Stay, urllib.request.ProxyHandler({}))


class Socket:
    """The few parts of RFC 6455 a client needs. Reads keep their half-read bytes when they time out."""

    def __init__(self, address, timeout=10):
        u = urllib.parse.urlsplit(address)
        self.buf, self.parts, self.sock = bytearray(), bytearray(), None
        try:
            self.sock = socket.create_connection((u.hostname, u.port or (443 if u.scheme == "https" else 80)), timeout)
            if u.scheme == "https":
                self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=u.hostname)
            key = base64.b64encode(os.urandom(16)).decode()
            self.sock.sendall((f"GET /api/websocket HTTP/1.1\r\nHost: {u.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            while b"\r\n\r\n" not in self.buf:
                self._more(16384)
            head, _, rest = bytes(self.buf).partition(b"\r\n\r\n")
            want = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            if head.split(b" ", 2)[1:2] != [b"101"] or want not in head:
                raise Down(FAR)
            self.buf = bytearray(rest)
        except ssl.SSLCertVerificationError:
            self.close()
            raise Down(NO_CERT) from None
        except (OSError, ValueError):
            self.close()
            raise Down(FAR) from None
        except Down:
            self.close()
            raise

    def close(self):
        if self.sock:
            with contextlib.suppress(OSError):
                self.sock.close()

    def _more(self, limit):
        if len(self.buf) > limit:
            raise Down(FAR)
        data = self.sock.recv(65536)
        if not data:
            raise Down("Home Assistant hat die Verbindung beendet.")
        self.buf += data

    def _write(self, op, data):
        n, mask = len(data), os.urandom(4)
        size = bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536 else b"\xff" + struct.pack(">Q", n)
        self.sock.sendall(bytes([0x80 | op]) + size + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))

    def send(self, obj):
        self._write(1, json.dumps(obj).encode())

    def ping(self):
        self._write(9, b"")

    def _frame(self):
        need = 2
        while True:
            if len(self.buf) >= need:
                n, at = self.buf[1] & 127, 2
                wide = {126: 2, 127: 8}.get(n, 0)
                need = at + wide
                if len(self.buf) >= need:
                    if wide:
                        n, at = int.from_bytes(self.buf[2:2 + wide], "big"), 2 + wide
                    if n > MAX_FRAME or self.buf[1] & 128:
                        raise Down(FAR)
                    need = at + n
                    if len(self.buf) >= need:
                        first, data = self.buf[0], bytes(self.buf[at:need])
                        del self.buf[:need]
                        return first, data
            self._more(MAX_FRAME + 65536)

    def read(self):
        """The next JSON message, {} for a mere sign of life; TimeoutError when nothing came."""
        first, data = self._frame()
        op = first & 15
        if op == 8:
            raise Down("Home Assistant hat die Verbindung beendet.")
        if op == 9:
            self._write(10, data)
        if op > 2:
            return {}
        self.parts += data
        if len(self.parts) > MAX_FRAME:
            raise Down(FAR)
        if not first & 128:
            return {}
        text, self.parts = bytes(self.parts), bytearray()
        try:
            out = json.loads(text)
        except ValueError:
            raise Down("Home Assistant antwortet unverständlich.") from None
        return out if isinstance(out, dict) else {}


def signed_in(access, timeout=10):
    """An open connection Home Assistant has accepted the key on."""
    ws = Socket(access[0], timeout)
    try:
        word = lambda: next(m for m in iter(ws.read, None) if m).get("type")  # noqa: E731  (a ping may come in between)
        if word() != "auth_required":
            raise Down(FAR)
        ws.send({"type": "auth", "access_token": access[1]})
        answer = word()
        if answer == "auth_invalid":
            raise Refused(REFUSED)
        if answer != "auth_ok":
            raise Down(FAR)
        return ws
    except OSError:
        ws.close()
        raise Down(FAR) from None
    except Down:
        ws.close()
        raise


def number(v, low, high):
    """`v` when it is a real number in the range (JSON knows true and NaN too), else None."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and low <= v <= high else None


def words_of(eid, name):
    return name + " " + re.sub(r"[._]", " ", eid)


class Home:
    SURE = 2  # seconds an app that asks for it waits for the new state
    STILL, FRESH = 10, 1  # seconds a camera picture is good for: on the page / of an opened camera
    LIVE, IDLE, LIVE_ALL, LIVE_EACH, LIVE_BYTES = 600, 45, 4, 2, 600 << 20  # per live picture: seconds, seconds unused; at a time: all, one user; bytes
    CUE, CHECK, STEP = 6, 4, 0.25  # seconds: what the player says itself goes before Jellyfin / until a lamp must have arrived, before that every report is our own doing / between two steps of a fade
    FADE = {"film": 1.5, "pause": 0.8, "ende": 1.5}
    SETTLE, END, STALE = 8, 15, 600  # seconds: a fade is over / the film is over / a remembered state is worth nothing any more

    def __init__(self, folder, log, ask, on, load, save, turn=None):
        """ask(path) -> Jellyfin's JSON; on(key) -> is the switch on now; load/save: the service's JSON state files; turn(key, "an"/"aus") sets a switch -> (code, text)."""
        self.log, self.ask, self.on, self.load, self.save, self.turn = log, ask, on, load, save, turn
        self.stir = threading.Event()  # a choice changed: the film light looks at once
        self.key_file, self.choice_file, self.film_file = (os.path.join(folder, n) for n in ("homeassistant.key", "homeassistant.json", "homeassistant_film.json"))
        self.lock, self.wake, self.slots = threading.RLock(), threading.Event(), threading.BoundedSemaphore(6)
        self.states, self.rooms, self.hidden = {}, {}, set()
        self.connected, self.fault, self.refused, self.look = False, "", None, False
        # numbers are milliseconds, so they keep growing over a restart and an app can simply go on asking
        self.news, self.last, self.rang, self.pictures = collections.deque(maxlen=100), int(time.time() * 1000), {}, collections.OrderedDict()
        d = load(self.choice_file, {})
        d = d if isinstance(d, dict) else {}
        self.devices, self.users = dict(d.get("geraete") or {}), list(d.get("nutzer") or [])
        # apart from the devices, so nothing that works on "all devices" ever releases one; camera -> who may see it, administrators too only when ticked
        self.cams = {e: list(u) for e, u in (d.get("kameras") or {}).items()}
        self.eyes, self.stills, self.live = threading.BoundedSemaphore(8), {}, {}  # own places: a hanging camera must not block the lamps
        self.film = dict({"geraet": "", "hell": 10, "pause": 40, "farbe": "warm"}, **(d.get("film") or {}))
        self.cue, self.title = None, ""  # the last word of the player itself; the title it was about
        self.running = load(self.film_file, None) or None  # the film light in progress; survives the daily restart
        self.music, self.tune_file = dict({"geraet": ""}, **(d.get("musik") or {})), os.path.join(folder, "homeassistant_musik.json")
        self.tune = load(self.tune_file, None) or None  # the music light in progress
        self.colors, self.colored, self.heard, self.film_waits = (self.tune or {}).get("farben") or [], 0, 0, False
        self.fader, self.flying, self.lamp_slots = concurrent.futures.ThreadPoolExecutor(12, "ha-filmlicht"), {}, threading.BoundedSemaphore(12)  # a slow lamp holds up neither the others nor the next press
        self.hand = threading.Lock()  # one command of the two lights at a time: whoever switches waits for it and then has the last word

    # ---- address and key
    def access(self):
        d = self.load(self.key_file, {})
        return (d["adresse"], d["schluessel"]) if isinstance(d, dict) and d.get("adresse") and d.get("schluessel") else None

    def set_access(self, v):
        """Both together: a changed address alone would send the stored key to a new host."""
        address, key = ((v.get("adresse"), v.get("schluessel")) if isinstance(v, dict) else (None, None))
        m = ADDRESS.fullmatch(address.strip().rstrip("/")) if isinstance(address, str) else None
        if not m or not 0 < int(m[2] or 1) < 65536:
            return 400, "Bitte die Adresse so eingeben, wie du Home Assistant im Browser öffnest, am besten mit IP-Adresse: http://IP-Adresse:8123."
        if not isinstance(key, str) or not TOKEN.fullmatch(key.strip()):
            return 400, "Bitte auch den Zugangsschlüssel aus Home Assistant einfügen."
        tmp = self.key_file + ".tmp"
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump({"adresse": m[0], "schluessel": key.strip()}, f)
        os.replace(tmp, self.key_file)
        self.log("Einstellungen: Zugang zu Home Assistant gespeichert")
        self.refused, self.look = None, True
        self.wake.set()
        return 200, "Gespeichert. Der Dienst verbindet sich, sobald „Home Assistant“ eingeschaltet ist."

    def drop_access(self):
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.key_file)
        self.log("Einstellungen: Zugang zu Home Assistant gelöscht")
        self.look = True
        self.wake.set()
        return 200, "Zugang gelöscht. Lösche den Schlüssel auch in Home Assistant, dann ist er ganz ungültig."

    def view(self):
        """For /status.json: open to the home network, so neither address nor names."""
        return {"an": self.on("homeassistant"), "schluessel": self.access() is not None, "verbunden": self.connected, "fehler": self.fault}

    # ---- connection
    def wanted(self):
        return self.on("homeassistant") or bool(self.running or self.tune)  # a dimmed room gets its light back before the line is cut

    def run(self):
        wait = 5
        while True:
            access = self.access()
            if not self.wanted() or not access or access == self.refused:
                if access != self.refused or not access:
                    self.fault = ""
                self.wake.wait(5)
                self.wake.clear()
                continue
            started = time.time()
            try:
                self.session(access)
                wait = 5
                continue
            except Refused as e:  # trying again would look like somebody guessing
                self.refused, text = access, str(e)
            except Down as e:
                text = str(e)
            except Exception as e:  # only the kind: the message could quote what was sent
                text = f"Unerwarteter Fehler ({type(e).__name__})"
            finally:
                self.connected = False
            if text != self.fault:
                self.log(f"✗ Home Assistant: {text}")
            self.fault = text
            wait = 5 if time.time() - started > 120 else min(300, wait * 2)
            self.wake.wait(wait)
            self.wake.clear()

    def session(self, access):
        """One connection, until it breaks (Down) or is no longer wanted (returns)."""
        ws = signed_in(access)
        try:
            ids, asked = {}, 0

            def send(kind, **more):
                nonlocal asked
                asked += 1
                ids[asked] = kind
                ws.send(dict({"id": asked, "type": kind}, **more))

            def rooms():
                for what in ("area", "device", "entity"):
                    send(f"config/{what}_registry/list")
            lists = {}
            send("subscribe_events", event_type="state_changed")  # before get_states, so no change falls in between
            send("get_states")
            rooms()
            self.look = False
            ws.sock.settimeout(2)
            heard, pinged = time.time(), False
            while self.wanted():
                if self.look:  # the page was opened or the access changed
                    self.look = False
                    if self.access() != access:
                        return
                    rooms()
                try:
                    m = ws.read()
                    heard, pinged = time.time(), False
                except TimeoutError:
                    if time.time() - heard > 60:
                        raise Down("Home Assistant antwortet nicht mehr.") from None
                    if time.time() - heard > 30 and not pinged:
                        ws.ping()
                        pinged = True
                    continue
                if m.get("type") == "event":
                    self.changed(((m.get("event") or {}).get("data")) or {})
                elif m.get("type") == "result":
                    kind = ids.pop(m.get("id"), None)
                    if kind in ("subscribe_events", "get_states") and m.get("success") is not True:
                        raise Down("Home Assistant gibt die Geräte nicht heraus.")
                    if kind == "get_states":
                        with self.lock:
                            self.states = {s["entity_id"]: s for s in m["result"] if isinstance(s, dict) and isinstance(s.get("entity_id"), str)}
                        self.connected, self.fault = True, ""
                        self.log("Home Assistant: verbunden")
                    elif kind and kind.startswith("config/") and m.get("success") is True:
                        lists[kind.split("/")[1]] = m.get("result") or []
                        if len(lists) == 3:
                            with contextlib.suppress(KeyError, TypeError, AttributeError):  # rooms are nice to have
                                self.registries(lists)
                            lists = {}
        except OSError:
            raise Down("Die Verbindung zu Home Assistant ist abgerissen.") from None
        finally:
            ws.close()

    def registries(self, r):
        areas = {a["area_id"]: a.get("name") or "" for a in r["area_registry"]}
        by_device = {d["id"]: d.get("area_id") for d in r["device_registry"]}
        rooms = {e["entity_id"]: areas.get(e.get("area_id") or by_device.get(e.get("device_id")), "") for e in r["entity_registry"]}
        with self.lock:
            self.rooms = rooms
            self.hidden = {e["entity_id"] for e in r["entity_registry"] if e.get("hidden_by") or e.get("disabled_by") or e.get("entity_category")}

    def changed(self, d):
        eid, old, new = d.get("entity_id"), d.get("old_state"), d.get("new_state")
        if not isinstance(eid, str):
            return
        with self.lock:
            if not isinstance(new, dict):
                self.states.pop(eid, None)
                return
            self.states[eid] = new
            pick = self.devices.get(eid)
        if not pick or pick.get("melden") not in ("ja", "klingel") or not isinstance(old, dict) or old.get("state") == new.get("state") or new.get("state") in GONE:
            return
        # after a restart of Home Assistant everything "changes" from unavailable; an event that never happened yet is "unknown"
        if old.get("state") in GONE and not (eid.startswith("event.") and old.get("state") == "unknown"):
            return
        ring, now = pick["melden"] == "klingel", time.time()
        still = (new.get("attributes") or {}).get("device_class") in ("motion", "occupancy", "presence")
        if eid.startswith("binary_sensor.") and new["state"] != "on" and (ring or still):
            return
        if ring and now - self.rang.get(eid, 0) < 5:  # contacts bounce
            return
        self.rang[eid] = now
        self.tell(eid, ring, now, pick.get("kamera"))

    def tell(self, eid, ring, now, camera):
        with self.lock:
            v = self.shown(eid)
            self.last = nr = max(self.last + 1, int(now * 1000))
            text = "Es klingelt" if ring else "ausgelöst" if eid.startswith("event.") else v["zustand"]
            if camera:
                self.pictures[nr] = {"da": threading.Event(), "bild": None}
                while len(self.pictures) > 8:
                    self.pictures.popitem(last=False)
            self.news.append({"nr": nr, "zeit": int(now), "art": "klingel" if ring else "meldung", "id": eid, "name": v["name"], "raum": v["raum"],
                              "text": text, "bild": bool(camera)})
        if camera:  # own thread: a slow camera must not stop the reading
            threading.Thread(target=self.snap, args=(self.pictures.get(nr), camera), daemon=True).start()

    def snap(self, slot, camera):
        try:
            kind, data = self.rest("GET", "/api/camera_proxy/" + camera, raw=True)
            if slot and kind in PICTURES and data:
                slot["bild"] = (kind, data)
        except Down as e:
            self.log(f"✗ Home Assistant: kein Klingelbild: {e}")
        finally:
            if slot:
                slot["da"].set()

    def rest(self, method, path, body=None, raw=False, slots=None, timeout=10, limit=MAX_PICTURE):
        access = self.access()
        if not access:
            raise Down("Es ist kein Zugang zu Home Assistant hinterlegt.")
        head = {"Authorization": "Bearer " + access[1], "Content-Type": "application/json"}
        slots = slots or self.slots
        if not slots.acquire(timeout=5):
            raise Down("Home Assistant ist gerade beschäftigt.")
        try:
            req = urllib.request.Request(access[0] + path, data=None if body is None else json.dumps(body).encode(), method=method, headers=head)
            with OPENER.open(req, timeout=timeout) as r:
                data = r.read(limit + 1)
                if r.headers.get("Content-Encoding") == "gzip":  # Home Assistant packs its playlists without being asked
                    data = zlib.decompressobj(31).decompress(data, limit + 1)
                if raw and len(data) > limit:
                    raise Down("Das Kamerabild ist zu groß.")
                return (r.headers.get_content_type(), data) if raw else None
        except urllib.error.HTTPError as e:
            e.close()
            raise Down(f"Home Assistant hat das abgelehnt ({int(e.code)}).") from None
        except (OSError, ValueError, http.client.HTTPException, zlib.error):
            raise Down("Home Assistant antwortet gerade nicht.") from None
        finally:
            slots.release()

    # ---- cameras: every request asks again whether this user may, so a tick taken away also ends a running picture
    def sees(self, eid, uid):
        with self.lock:
            return uid in self.cams.get(eid, ()) and eid in self.states

    def cameras(self, uid):
        with self.lock:
            out = [{"id": d["id"], "name": d["name"], "raum": d["raum"], "erreichbar": d["erreichbar"]} for d in (self.shown(e) for e in self.cams if self.sees(e, uid))]
        return sorted(out, key=lambda d: (d["raum"] == "", d["raum"].lower(), d["name"].lower()))

    def still(self, eid, live):
        """One picture for everybody who asks within STILL (small, for the page) or FRESH (large, camera is open) seconds. Memory only."""
        with self.lock:
            slot = self.stills.setdefault((eid, live), {"lock": threading.Lock(), "zeit": 0, "bild": None})
        if not slot["lock"].acquire(timeout=12):
            return 503, {"text": "Die Kamera antwortet gerade nicht."}
        try:
            if time.time() - slot["zeit"] > (5 if not slot["bild"] else self.FRESH if live else self.STILL):  # one that does not answer is left alone for a moment
                slot["bild"] = None
                try:  # Home Assistant scales only when both are given
                    kind, data = self.rest("GET", f"/api/camera_proxy/{eid}?" + ("width=1280&height=720" if live else "width=640&height=360"), raw=True, slots=self.eyes, limit=2 * MAX_PICTURE)
                    if kind in PICTURES and data:
                        slot["bild"] = (kind, data)
                except Down:
                    pass
                slot["zeit"] = time.time()
            return (200, slot["bild"]) if slot["bild"] else (503, {"text": "Die Kamera antwortet gerade nicht."})
        finally:
            slot["lock"].release()

    def sweep(self):
        """Forgets live pictures nobody watches any more and old stills. Home Assistant itself stops a stream 30 s after the last request."""
        now = time.time()
        with self.lock:
            self.live = {k: v for k, v in self.live.items() if v["bis"] > now and v["zuletzt"] > now - self.IDLE and v["bytes"] < self.LIVE_BYTES and self.sees(v["id"], v["nutzer"])}
            self.stills = {k: v for k, v in self.stills.items() if v["lock"].locked() or v["zeit"] > now - 60 and k[0] in self.cams}

    def watch(self, eid, uid):
        """-> {"art": "video", ...} with a playlist of ours, or {"art": "bilder"}: ask for stills instead."""
        stills = {"art": "bilder", "takt": self.FRESH}
        with self.lock:
            feat, name = ((self.states.get(eid) or {}).get("attributes") or {}).get("supported_features"), secrets.token_hex(16)
            if not isinstance(feat, int) or not feat & 2:
                return 200, stills
            self.sweep()
            mine = [k for k, v in self.live.items() if v["nutzer"] == uid]
            for k in mine[:max(0, len(mine) + 1 - self.LIVE_EACH)]:  # the oldest: most likely left over from an app that was killed
                del self.live[k]
            if len(self.live) >= self.LIVE_ALL:
                return 429, {"text": "Es laufen schon zu viele Livebilder."}
            now = time.time()
            self.live[name] = {"id": eid, "nutzer": uid, "bis": now + self.LIVE, "zuletzt": now, "bytes": 0, "pfad": ""}
        path = ""
        try:
            path = self.stream_path(eid)
        except Down as e:
            self.log(f"✗ Home Assistant: kein Livebild: {e}")
        with self.lock:
            v = self.live.get(name)
            if not path or not v:
                self.live.pop(name, None)
                return 200, stills
            v["pfad"] = path
        return 200, {"art": "video", "nr": name, "liste": f"/api/zuhause/live/{name}/master_playlist.m3u8", "sekunden": self.LIVE}

    def stream_path(self, eid):
        """Where Home Assistant serves this camera's video. An own short connection: writing on the long one from here would mix with its reader."""
        access = self.access()
        if not access:
            raise Down("Es ist kein Zugang zu Home Assistant hinterlegt.")
        ws = signed_in(access)
        try:
            ws.sock.settimeout(20)  # it asks the camera first
            ws.send({"id": 1, "type": "camera/stream", "entity_id": eid, "format": "hls"})
            m = next(m for m in iter(ws.read, None) if m.get("id") == 1)
        except OSError:
            raise Down("Home Assistant antwortet gerade nicht.") from None
        finally:
            ws.close()
        url = (m.get("result") or {}).get("url") if m.get("success") is True else None
        found = LIVE_URL.fullmatch(url) if isinstance(url, str) else None
        if not found:
            raise Down("Die Kamera liefert kein Video.")
        return found[1]

    def live_part(self, name, file, q, uid):
        """A playlist or piece of the video. The app only ever knows our number, never Home Assistant's path."""
        self.sweep()
        with self.lock:
            v = self.live.get(name)
            if not v or v["nutzer"] != uid or not v["pfad"] or not LIVE_FILE.fullmatch(file):
                return 404, {"text": "Das Livebild ist beendet."}
            v["zuletzt"], path = time.time(), v["pfad"] + file
        wait = {k: q[k] for k in ("_HLS_msn", "_HLS_part") if re.fullmatch(r"\d{1,9}", q.get(k, ""), re.A)}  # low latency: the answer waits for the next piece
        text = file.endswith(".m3u8")
        begun = time.time()
        try:
            data = self.rest("GET", path + ("?" + urllib.parse.urlencode(wait) if wait and text else ""), raw=True, slots=self.eyes, timeout=25 if text else 10, limit=MAX_PART)[1]
            if text and not own_files_only(data):
                raise Down(f"Die Kamera liefert kein Video ({len(data)} Byte, {shape(data)}).")
        except Down as e:
            if not v.get("klage"):  # once per picture, without the camera's name
                v["klage"] = True
                self.log(f"✗ Home Assistant: Livebild bricht ab bei {file} nach {v['bytes'] >> 10} KB, {time.time() - begun:.1f} s: {e}")
            return 503, {"text": str(e)}
        with self.lock:
            v["bytes"] += len(data)
        return 200, ("application/vnd.apple.mpegurl" if text else "video/mp4", data)

    # ---- what a device is and can do
    def shown(self, eid):
        """A device the way the apps get it: own fields only (attributes hold camera tokens and much more)."""
        with self.lock:
            s, pick, room = self.states.get(eid) or {}, self.devices.get(eid) or {}, self.rooms.get(eid, "")
        a, state, domain = s.get("attributes") or {}, s.get("state"), eid.split(".")[0]
        gone = state == "unavailable" or not s or (state == "unknown" and domain not in ("scene", "event"))
        out = {"id": eid, "name": str(a.get("friendly_name") or eid), "raum": room, "art": "klingel" if pick.get("melden") == "klingel" else KINDS.get(domain, "sensor"),
               "heikel": risky(eid, a) or domain == "scene" and self.scene(eid) == "heikel", "erreichbar": not gone, "an": None, "zustand": "nicht erreichbar" if gone else STATES.get(state, str(state)), "aktionen": []}
        if isinstance(a.get("device_class"), str):
            out["klasse"] = a["device_class"]  # Home Assistant's own word: window, door, temperature ...
        if gone:
            return out
        acts, feat = out["aktionen"], a.get("supported_features")
        feat = feat if isinstance(feat, int) else 0
        if domain in ("light", "switch", "input_boolean"):
            out["an"] = state == "on"
            acts += ["an", "aus", "umschalten"]
        if domain == "light":
            modes = set(a.get("supported_color_modes") or [])
            if modes - {"onoff", "unknown"}:
                acts.append("helligkeit")
                out["helligkeit"] = level(s)
            if modes & COLOR_MODES:
                acts.append("farbe")
                out["farbe"] = "#%02x%02x%02x" % tuple(int(x) for x in rgb(s)) if rgb(s) else None
        elif domain == "climate":
            out["an"] = state != "off"
            out.update(soll=a.get("temperature"), ist=a.get("current_temperature"), soll_min=a.get("min_temp", 7), soll_max=a.get("max_temp", 35), schritt=a.get("target_temp_step") or 0.5)
            if feat & 1:
                acts.append("soll")
        elif domain == "cover":
            out["position"] = a.get("current_position")
            gate = a.get("device_class") in GATES
            acts += [n for bit, n in ((1, "auf"), (2, "zu"), (8, "stopp"), (4, "position")) if feat & bit and not (gate and n in ("auf", "position"))]
        elif domain == "lock":
            acts.append("abschliessen")
        elif domain == "scene":
            out["zustand"] = ""
            acts.append("starten")
        elif domain == "binary_sensor":
            out["an"] = state == "on"
            out["zustand"] = WORDS.get(a.get("device_class"), ("an", "aus"))[state != "on"]
        elif domain == "sensor":
            out.update(wert=state, einheit=a.get("unit_of_measurement") or "")
            out["zustand"] = f"{state.replace('.', ',') if number_text(state) else state} {out['einheit']}".strip()
        elif domain == "event":
            out["zustand"] = "" if state == "unknown" else "zuletzt ausgelöst"
        return out

    def scene(self, eid):
        """What a scene would switch: "" harmless, "heikel" a door or the like is in it, "unbekannt" Home Assistant does not say (scenes of a bridge)."""
        with self.lock:
            parts = ((self.states.get(eid) or {}).get("attributes") or {}).get("entity_id")
            if not isinstance(parts, list) or not parts:
                return "unbekannt"
            parts = [e for e in parts if isinstance(e, str)]
            if any(risky(e, (self.states.get(e) or {}).get("attributes") or {}) for e in parts):
                return "heikel"
            return "" if all(e in self.states and e.split(".")[0] in SCENE_PARTS for e in parts) else "unbekannt"

    def careful(self, eid):
        """Needs its own yes before it is released."""
        return self.shown(eid)["heikel"] or eid.startswith("scene.") and self.scene(eid) != ""

    def easy(self, eid):
        """Part of "the whole room"."""
        a = (self.states.get(eid) or {}).get("attributes") or {}
        return not self.careful(eid) and (eid.split(".")[0] in EASY or eid.startswith(("sensor.", "binary_sensor.")) and a.get("device_class") in EASY_CLASSES)

    def apps(self, device="", uid=""):
        """GET /api/zuhause."""
        on = self.on("homeassistant")
        ready = on and self.connected
        with self.lock:
            all_ = sorted((self.shown(e) for e in self.devices if e in self.states), key=lambda d: (d["raum"] == "", d["raum"].lower(), d["name"].lower())) if ready else []
        return {"an": on, "bereit": ready, "gutenacht": len(self.night()) if on else 0, "musiklicht": self.follows(device), "fehler": "" if ready or not on else self.fault or ("Home Assistant wird verbunden." if self.access() else "Es ist kein Zugang zu Home Assistant hinterlegt."),
                "kameras": self.cameras(uid) if ready else [],
                "geraete": [d for d in all_ if d["art"] != "szene"], "szenen": [{"id": d["id"], "name": d["name"], "raum": d["raum"], "heikel": d["heikel"]} for d in all_ if d["art"] == "szene"]}

    def allowed(self, uid, admin):
        return admin or uid in self.users

    def answer(self, method, what, q, body, uid, admin, device=""):
        """/api/zuhause... for a signed-in Jellyfin user -> (code, JSON object or (type, bytes))."""
        if not self.allowed(uid, admin):
            return 403, {"text": "Dieser Benutzer darf das Zuhause nicht steuern."}
        if method == "GET" and not what:
            return 200, self.apps(device, uid)
        if not self.on("homeassistant"):
            return 503, {"text": "Home Assistant ist in Fire Free ausgeschaltet."}
        if method == "GET" and what == ["meldungen"]:
            since = q.get("seit", "")
            with self.lock:  # without a number: only where to start, not what happened before
                new = [n for n in self.news if n["nr"] > int(since)] if re.fullmatch(r"\d{1,16}", since, re.A) else []
                cam = lambda n: (self.devices.get(n["id"]) or {}).get("kamera") or ""  # noqa: E731
                return 200, {"stand": self.last, "meldungen": [dict(n, kamera=cam(n)) if self.sees(cam(n), uid) else n for n in new]}
        if method == "GET" and what == ["bild"]:
            nr = q.get("nr", "")
            slot = self.pictures.get(int(nr)) if re.fullmatch(r"\d{1,16}", nr, re.A) else None
            if slot:
                slot["da"].wait(12)
            return (200, slot["bild"]) if slot and slot["bild"] else (404, {"text": "Kein Bild vorhanden."})
        if what[:1] in (["kamera"], ["live"]) and not self.connected:
            return 503, {"text": self.fault or "Home Assistant ist noch nicht verbunden."}
        if method == "GET" and what == ["kamera"]:
            return self.still(q["id"], q.get("live") == "1") if self.sees(q.get("id"), uid) else (404, {"text": "Diese Kamera ist nicht freigegeben."})
        if method == "GET" and len(what) in (3, 4) and what[0] == "live":
            return self.live_part(what[1], "/".join(what[2:]), q, uid)
        if method == "POST" and len(what) == 3 and what[0] == "live" and what[2] == "ende":
            with self.lock:
                if (self.live.get(what[1]) or {}).get("nutzer") == uid:
                    del self.live[what[1]]
            return 200, {"text": "Beendet."}
        if method == "POST" and what in (["geraet"], ["live"]):
            try:
                d = json.loads(body)
            except ValueError:
                d = None
            if not isinstance(d, dict):
                return 400, {"text": "Unbekannte Aktion."}
            if what == ["live"]:
                return self.watch(d["id"], uid) if isinstance(d.get("id"), str) and self.sees(d["id"], uid) else (404, {"text": "Diese Kamera ist nicht freigegeben."})
            sure = d.get("warten") is True and isinstance(d.get("id"), str)  # older apps do not ask and get the short answer at once
            before = (self.shown(d["id"]), (self.states.get(d["id"]) or {}).get("state")) if sure else None
            code, text = self.do(d.get("id"), d.get("aktion"), d.get("wert"), d.get("dauer"))
            if not sure or code != 200:
                return code, {"text": text}
            fade = d.get("dauer") or 0
            return code, dict({"text": text}, **self.settled(d["id"], d["aktion"], d.get("wert"), *before, self.SURE + min(fade, 2)))
        if method == "POST" and what == ["filmlicht", "zuruf"]:
            return self.film_cue(body, device)
        if what == ["filmlicht"] and method in ("GET", "POST"):
            return self.film_view(uid, admin, device) if method == "GET" else self.film_set(body, uid, admin, device)
        if method == "POST" and what == ["gutenacht"]:
            return self.good_night()
        if method == "POST" and what == ["musiklicht"]:
            return self.colours(body, device)
        return 404, {"text": "nicht gefunden"}

    def do(self, eid, act, v=None, fade=None):
        if not self.connected:
            return 503, self.fault or "Home Assistant ist noch nicht verbunden."
        with self.lock:
            known = isinstance(eid, str) and eid in self.devices and eid in self.states
            d = self.shown(eid) if known else None
        if not d:  # the same answer for "not ticked" and "does not exist"
            return 404, "Dieses Gerät ist nicht freigegeben."
        if not d["erreichbar"]:
            return 409, f"{d['name']} ist gerade nicht erreichbar."
        if not isinstance(act, str) or act not in d["aktionen"]:
            return 400, "Das geht mit diesem Gerät nicht."
        domain, data = eid.split(".")[0], {"entity_id": eid}
        if act == "helligkeit":
            if number(v, 1, 100) is None:
                return 400, "Die Helligkeit geht von 1 bis 100."
            service, data["brightness_pct"] = "turn_on", round(v)
        elif act == "farbe":
            if not isinstance(v, str) or not COLOR.fullmatch(v):
                return 400, "Die Farbe muss wie #ff8800 aussehen."
            service, data["rgb_color"] = "turn_on", [int(v[i:i + 2], 16) for i in (1, 3, 5)]
        elif act == "soll":
            if number(v, d["soll_min"], d["soll_max"]) is None:
                return 400, f"Die Temperatur geht von {d['soll_min']} bis {d['soll_max']} Grad."
            service, data["temperature"] = "set_temperature", v
        elif act == "position":
            if number(v, 0, 100) is None:
                return 400, "Die Position geht von 0 (zu) bis 100 (offen)."
            service, data["position"] = "set_cover_position", round(v)
        else:
            service = {"an": "turn_on", "aus": "turn_off", "umschalten": "toggle", "auf": "open_cover", "zu": "close_cover", "stopp": "stop_cover",
                       "abschliessen": "lock", "starten": "turn_on"}[act]
        if fade is not None:
            if domain != "light" or number(fade, 0, 10) is None:
                return 400, "Die Dauer geht nur bei Lampen, von 0 bis 10 Sekunden."
            data["transition"] = fade
        self.let_go(eid, act == "farbe")
        try:
            self.rest("POST", f"/api/services/{domain}/{service}", data)
        except Down as e:
            return 503, str(e)
        return 200, "Erledigt."

    def settled(self, eid, act, v, was, state, seconds):
        """Waits until Home Assistant reports what was asked for. Not confirmed is no failure: a thermostat with a battery answers late."""
        end = time.time() + seconds
        while True:
            with self.lock:
                d, now = self.shown(eid), (self.states.get(eid) or {}).get("state")
            ok = {"an": d["an"] is True, "aus": d["an"] is False, "umschalten": d["an"] != was["an"], "helligkeit": d["an"] is True and abs((d.get("helligkeit") or 0) - (v if act == "helligkeit" else 0)) <= 5,
                  "farbe": d.get("farbe") is not None and (d["farbe"] != was.get("farbe") or d["farbe"] == str(v).lower()), "soll": d.get("soll") == v,
                  "position": now in ("opening", "closing") or abs((-99 if d.get("position") is None else d["position"]) - (v if act == "position" else 0)) <= 5,
                  "auf": now in ("opening", "open"), "zu": now in ("closing", "closed"), "stopp": now not in ("opening", "closing"),
                  "abschliessen": now in ("locking", "locked"), "starten": now != state}[act]
            if ok or time.time() >= end:
                return {"bestaetigt": ok, "geraet": d}
            time.sleep(0.05)

    def let_go(self, eid, colour):
        """Switched by hand in an app: that light no longer belongs to the film, and for its colour not to the music either. Gives what the music knew of it."""
        with self.hand:
            lamp = None
            for run, path in ((self.running, self.film_file),) + (((self.tune, self.tune_file),) if colour else ()):
                lamp = run["lampen"].pop(eid, None) if run else None
                if lamp:
                    with contextlib.suppress(OSError):
                        self.save(path, run)
            flying = self.flying.get(eid, ())
        concurrent.futures.wait(flying, timeout=10)  # what the film light sent before has arrived: the hand has the last word
        return lamp

    def harmless(self, e):
        """Asked again before every command nobody pressed a button for: a switch may be renamed to "Garagentor" after it was chosen."""
        return filmable(e, risky(e, (self.states.get(e) or {}).get("attributes") or {}))

    def night(self):
        return [e for e, p in list(self.devices.items()) if p.get("nacht") and self.harmless(e)]

    def good_night(self):
        """Only ever turn_off, and only what is on. Film and music light must not bring these lamps back afterwards."""
        picks = self.night()
        if not picks:
            return 409, {"text": "Für „Gute Nacht“ ist noch nichts ausgewählt."}
        if not self.connected:
            return 503, {"text": self.fault or "Home Assistant ist noch nicht verbunden."}
        with self.hand:  # all of them, also those not chosen here: the end of the film must not light up the bedroom
            if self.running:
                self.running["lampen"].clear()
                self.running["gewaehlt"] = [e for e, p in list(self.devices.items()) if p.get("film")]  # also one that gets power only later
                with contextlib.suppress(OSError):
                    self.save(self.film_file, self.running)

        def off(e):
            tuned, state = self.let_go(e, True), (self.states.get(e) or {}).get("state")
            if state != "on":
                return 0 if state == "off" else -1
            if tuned:  # otherwise it would come on in the colour of the last song tomorrow
                with contextlib.suppress(Down):
                    self.rest("POST", "/api/services/light/turn_on", dict(tuned["vorher"], entity_id=e))
            try:
                self.rest("POST", f"/api/services/{e.split('.')[0]}/turn_off", {"entity_id": e})
                return 1
            except Down:
                return -1
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            out = list(pool.map(off, picks))
        done, lost = out.count(1), out.count(-1)
        text = f"{amount(done, 'Gerät', 'Geräte')} ausgeschaltet." if done else "" if lost else "Es war schon alles aus."
        return 200, {"text": (text + (f" {amount(lost, 'Gerät hat', 'Geräte haben')} nicht reagiert." if lost else "")).strip(), "aus": done, "fehlt": lost}

    def follows(self, device):
        return bool(device) and device == self.music["geraet"] and self.on("homeassistant") and self.on("ha_musiklicht") and any(p.get("musik") for p in list(self.devices.values()))

    def colours(self, body, device):
        try:
            v = json.loads(body)["farben"]
        except (ValueError, TypeError, KeyError):
            v = None
        if not isinstance(v, list) or len(v) > 3 or not all(isinstance(c, str) and COLOR.fullmatch(c) for c in v):
            return 400, {"text": "Es gehen höchstens drei Farben, jede wie #ff8800."}
        if not self.follows(device):
            return 409, {"text": "Das Musiklicht ist für dieses Gerät nicht eingeschaltet."}
        self.colors, self.colored = [bright([int(c[i:i + 2], 16) for i in (1, 3, 5)]) for c in v], time.time()
        return 200, {"text": "Erledigt."}

    # ---- the film light in the apps: the same choices as on the status page, but only among what is released already
    def film_players(self, uid, admin, device):
        """Id and name only, the newest first. Others than administrators see this device, their own and the chosen one."""
        try:
            rows = sorted((self.ask("/Devices") or {}).get("Items") or [], key=lambda d: d.get("DateLastActivity") or "", reverse=True)
        except Exception:
            rows = []
        now, bare = self.film["geraet"], lambda u: str(u or "").replace("-", "")  # noqa: E731
        out = [{"id": d["Id"], "name": " · ".join(x for x in (d.get("CustomName") or d.get("Name"), d.get("AppName")) if x)} for d in rows
               if d.get("Id") and d["Id"] != device and d.get("AppName") != "Fire Free" and (admin or bare(d.get("LastUserId")) == bare(uid) or d["Id"] == now)]  # "Fire Free" is the launcher, it plays no films
        out = [d for i, d in enumerate(out) if i < 8 or d["id"] == now]
        return out + [{"id": now, "name": "Anderes Gerät"}] * bool(now and now != device and all(d["id"] != now for d in out))

    def film_view(self, uid, admin, device, text=None):
        """`hier`: the film light belongs to the device that asks. The players only for GET, that is a question to Jellyfin."""
        with self.lock:
            lamps = [dict({k: self.shown(e)[k] for k in ("id", "name", "raum", "erreichbar")}, an=bool(p.get("film"))) for e, p in self.devices.items() if e in self.states and self.harmless(e)]
            out = {"an": self.on("ha_filmlicht"), "geraet": self.film["geraet"], "hier": bool(device) and device == self.film["geraet"], "hell": self.film["hell"], "pause": self.film["pause"], "farbe": self.film["farbe"],
                   "lampen": sorted(lamps, key=lambda d: (d["raum"] == "", d["raum"].lower(), d["name"].lower()))}
        return 200, dict(out, geraete=self.film_players(uid, admin, device)) if text is None else dict(out, text=text)

    def film_set(self, body, uid, admin, device):
        """Only what is named changes: {"lampe", "dabei"}, {"hell", "pause"}, {"farbe"}, {"geraet"} ("" = the one that asks), {"an"}. Everything is checked before anything is kept."""
        try:
            d = json.loads(body)
        except ValueError:
            d = None
        if not isinstance(d, dict) or not d or set(d) - {"lampe", "dabei", "hell", "pause", "farbe", "geraet", "an"} or ("lampe" in d) != ("dabei" in d) or not all(isinstance(d.get(k, True), bool) for k in ("dabei", "an")):
            return 400, {"text": "Unbekannte Einstellung."}
        player = d.get("geraet", self.film["geraet"])
        player = device if "geraet" in d and player == "" else player
        if "geraet" in d and player != self.film["geraet"]:
            if not isinstance(player, str) or not player or player != device and all(x["id"] != player for x in self.film_players(uid, admin, device)):
                return 400, {"text": "Dieses Abspielgerät gibt es nicht."}
        if d.get("an") and not player:
            return 409, {"text": "Bitte zuerst das Abspielgerät wählen."}
        if any(k in d and number(d[k], 0, 100) is None for k in ("hell", "pause")):
            return 400, {"text": "Die Helligkeit geht von 0 bis 100."}
        if "farbe" in d and not film_color(d["farbe"]):
            return 400, {"text": "Diese Farbe gibt es nicht."}
        code, text = 200, "Gespeichert."
        if "lampe" in d:
            with self.lock:
                if not isinstance(d["lampe"], str) or d["lampe"] not in self.devices or d["lampe"] not in self.states:  # the same answer for "not ticked" and "does not exist"
                    return 404, {"text": "Dieses Gerät ist nicht freigegeben."}
                code, text, _ = self.settings("ha_film", d["lampe"], {"wert": "an" if d["dabei"] else "aus"})
        if code == 200 and {"hell", "pause", "farbe", "geraet"} & set(d):
            with self.lock:
                code, text, _ = self.settings("ha_film_werte", None, {"wert": {"geraet": player, "hell": d.get("hell", min(self.film["hell"], d.get("pause", 100))), "pause": d.get("pause", self.film["pause"]), "farbe": d.get("farbe", self.film["farbe"])}})
        if code == 200 and "an" in d and d["an"] != self.on("ha_filmlicht"):
            code, text = self.turn("ha_filmlicht", "an" if d["an"] else "aus") if self.turn else (409, "Das geht nur auf der Dienstseite.")
            self.stir.set()
            with contextlib.suppress(Exception):  # only a hint
                if code == 200 and d["an"] and not self.plays(player):
                    return 200, dict(self.film_view(uid, admin, device, text)[1], hinweis="Geht an, sobald ein Film läuft.")
        return self.film_view(uid, admin, device, text) if code == 200 else (code, {"text": text})

    # ---- choices of the owner (status page, administrator)
    def keep(self):
        self.stir.set()
        self.save(self.choice_file, {"geraete": self.devices, "nutzer": self.users, "film": self.film, "musik": self.music, "kameras": self.cams})

    def offered(self):
        """What the page lists: everything of a kind the apps can show, without what Home Assistant itself hides."""
        return [e for e in self.states if e.split(".")[0] in KINDS and ENTITY.fullmatch(e) and (e not in self.hidden or e in self.devices)]

    def tick_all(self, on, sure, room=None):
        """All at once, or what is easy to judge in one room, but never a delicate one: those need their own confirmation each."""
        with self.lock:
            if on:
                if not self.connected:
                    return 409, "Home Assistant ist noch nicht verbunden."
                rest = [e for e in self.offered() if e not in self.devices and (room is None or self.rooms.get(e) == room)]
                if room is not None:
                    new = [e for e in rest if self.easy(e)]
                    self.devices.update((e, {}) for e in new)
                    self.keep()
                    left = len(rest) - len(new)
                    return 200, f"{amount(len(new), 'Gerät', 'Geräte')} freigegeben." + (f" {left} {'bleibt' if left == 1 else 'bleiben'} aus und {'lässt' if left == 1 else 'lassen'} sich einzeln freigeben." if left else "")
                new = [e for e in rest if not self.careful(e)]
                left = len(rest) - len(new)
                stay = f" {left} {'heikles bleibt' if left == 1 else 'heikle bleiben'} aus." if left else ""
                if not new:
                    return 200, "Es ist schon alles freigegeben." + stay
                if not sure:
                    return 428, (f"{amount(len(new), 'Gerät', 'Geräte')} freigeben?{stay} Szenen schalten alles, was in ihnen steckt. "
                                 "Schalter für Tore oder Türen, die anders heißen, bitte danach abwählen.")
                self.devices.update((e, {}) for e in new)
                self.keep()
                return 200, f"{amount(len(new), 'Gerät', 'Geräte')} freigegeben.{stay}"
            gone = [e for e in self.devices if room is None or self.rooms.get(e) == room]
            if not gone:
                return 200, "Es ist nichts freigegeben."
            picks, n = [self.devices[e] for e in gone], len(gone)
            if not sure:
                lost = [amount(k, *w) for k, w in ((sum(bool(p.get("film")) for p in picks), ("Lampe fürs Filmlicht", "Lampen fürs Filmlicht")),
                                                   (sum(bool(p.get("musik")) for p in picks), ("Lampe fürs Musiklicht", "Lampen fürs Musiklicht")),
                                                   (sum(bool(p.get("nacht")) for p in picks), ("Gerät für Gute Nacht", "Geräte für Gute Nacht")),
                                                   (sum(p.get("melden") == "ja" for p in picks), ("Meldung", "Meldungen")),
                                                   (sum(p.get("melden") == "klingel" for p in picks), ("Klingel", "Klingeln")),
                                                   (sum(bool(p.get("kamera")) for p in picks), ("Kamera", "Kameras"))) if k]
                return 428, f"{amount(n, 'Gerät', 'Geräte')} abwählen?" + (f" Auch weg ist dann die Auswahl: {', '.join(lost)}." if lost else "")
            for e in gone:
                del self.devices[e]
            self.keep()
            return 200, f"{amount(n, 'Gerät', 'Geräte')} abgewählt."

    def listing(self):
        try:
            users = [{"id": u["Id"], "name": u.get("Name") or "", "admin": (u.get("Policy") or {}).get("IsAdministrator") is True, "an": u["Id"] in self.users} for u in self.ask("/Users") or []]
            players = [{"id": d["Id"], "name": " · ".join(x for x in (d.get("CustomName") or d.get("Name"), d.get("AppName")) if x)}
                       for d in sorted((self.ask("/Devices") or {}).get("Items") or [], key=lambda d: d.get("DateLastActivity") or "", reverse=True) if d.get("Id")][:60]
        except Exception:
            return 502, "Jellyfin antwortet gerade nicht.", None
        self.look = True
        access = self.access()
        with self.lock:
            rows = []
            for eid in [*self.offered(), *(e for e in self.devices if e not in self.states)]:  # a vanished one can still be taken off
                pick = self.devices.get(eid)
                d = self.shown(eid)
                rows.append({"id": eid, "name": d["name"], "raum": d["raum"], "art": KINDS[eid.split(".")[0]], "heikel": d["heikel"], "an": pick is not None, "meldbar": tellable(eid, self.states.get(eid) or {}),
                             "melden": (pick or {}).get("melden") or "nein", "kamera": (pick or {}).get("kamera") or "", "filmbar": filmable(eid, d["heikel"]), "film": bool((pick or {}).get("film")),
                             "nacht": bool((pick or {}).get("nacht")), "musikbar": colourful(eid, self.states.get(eid)), "musik": bool((pick or {}).get("musik"))})
            cams = [{"id": e, "name": self.shown(e)["name"], "raum": self.rooms.get(e, ""), "an": e in self.cams, "nutzer": self.cams.get(e, [])}
                    for e in dict.fromkeys([*self.states, *self.cams]) if e.startswith("camera.") and ENTITY.fullmatch(e)]
            easy = [(self.rooms.get(e), e in self.devices) for e in self.offered() if self.rooms.get(e) and self.easy(e)]
        rows.sort(key=lambda d: (d["raum"] == "", d["raum"].lower(), d["name"].lower()))
        return 200, "", {"verbunden": self.connected, "adresse": access[0] if access else "", "geraete": rows, "kameras": cams,
                         "raeume": [{"name": n, "von": sum(x == n for x, _ in easy), "an": sum(on for x, on in easy if x == n)} for n in sorted({x for x, _ in easy}, key=str.lower)], "nutzer": users, "abspieler": players, "film": self.film, "musik": self.music}

    def settings(self, act, key, body):
        """The ha_... actions of POST /einstellungen -> (code, text, data)."""
        v = body.get("wert")
        if act == "ha_zugang":
            return (*self.set_access(v), None)
        if act == "ha_loeschen":
            return (*self.drop_access(), None)
        if act == "ha_liste":
            return self.listing()
        if act == "ha_alle":
            return (*self.tick_all(v == "an", body.get("bestaetigt") is True), None) if v in ("an", "aus") else (400, "unbekannte Einstellung", None)
        if act == "ha_raum":
            return (*self.tick_all(v == "an", body.get("bestaetigt") is True, key), None) if v in ("an", "aus") and key and isinstance(key, str) else (400, "unbekannte Einstellung", None)
        if act == "ha_kam":
            with self.lock:
                if v == "aus" and key in self.cams if isinstance(key, str) else False:
                    del self.cams[key]
                    text = "Nicht mehr zu sehen."
                elif v == "an" and isinstance(key, str) and key.startswith("camera.") and ENTITY.fullmatch(key) and key in self.states:
                    self.cams.setdefault(key, [])
                    text = "Freigegeben. Wähle jetzt, wer sie sehen darf."
                else:
                    return 404, "Diese Kamera gibt es in Home Assistant nicht.", None
                self.keep()
            self.sweep()
            return 200, text, None
        if act == "ha_kam_nutzer":
            who = v.get("nutzer") if isinstance(v, dict) else None
            if not isinstance(who, str) or not re.fullmatch(r"[0-9a-f-]{32,36}", who, re.A) or v.get("an") not in (True, False):
                return 400, "unbekannter Benutzer", None
            with self.lock:
                if not isinstance(key, str) or key not in self.cams:
                    return 409, "Bitte zuerst die Kamera anhaken.", None
                self.cams[key] = [u for u in self.cams[key] if u != who] + [who] * v["an"]
                self.keep()
            self.sweep()
            return 200, "Darf die Kamera jetzt sehen." if v["an"] else "Darf die Kamera nicht mehr sehen.", None
        if act == "ha_film_werte":
            if not isinstance(v, dict) or not isinstance(v.get("geraet"), str) or len(v["geraet"]) > 200 or number(v.get("hell"), 0, 100) is None or number(v.get("pause"), 0, 100) is None or not film_color(v.get("farbe", "warm")):
                return 400, "Bitte Werte von 0 bis 100 eingeben.", None
            with self.lock:
                self.film = {"geraet": v["geraet"], "hell": round(v["hell"]), "pause": max(round(v["pause"]), round(v["hell"])), "farbe": v.get("farbe", self.film["farbe"])}
                self.keep()
            return 200, "Gespeichert.", None
        if act == "ha_musik_geraet":
            if not isinstance(v, str) or len(v) > 200:
                return 400, "unbekanntes Gerät", None
            with self.lock:
                self.music = {"geraet": v}
                self.keep()
            return 200, "Gespeichert.", None
        if act == "ha_nutzer":
            if v not in ("an", "aus") or not isinstance(key, str) or not re.fullmatch(r"[0-9a-f-]{32,36}", key, re.A):
                return 400, "unbekannter Benutzer", None
            with self.lock:
                self.users = [u for u in self.users if u != key] + [key] * (v == "an")
                if v == "aus":  # ticked again later must not bring the cameras back
                    self.cams = {e: [u for u in who if u != key] for e, who in self.cams.items()}
                self.keep()
            return 200, "Darf jetzt schalten." if v == "an" else "Darf nicht mehr schalten.", None
        with self.lock:
            s, pick = self.states.get(key) if isinstance(key, str) else None, self.devices.get(key) if isinstance(key, str) else None
            if act == "ha_geraet" and v == "aus" and pick is not None:  # also for one that is gone from Home Assistant
                del self.devices[key]
                self.keep()
                return 200, "Nicht mehr freigegeben.", None
            if not s or key.split(".")[0] not in KINDS or not ENTITY.fullmatch(key):
                return 404, "Dieses Gerät gibt es in Home Assistant nicht.", None
            if act == "ha_geraet" and v == "an":
                if self.careful(key) and body.get("bestaetigt") is not True:
                    if not self.shown(key)["heikel"]:
                        return 428, f"Home Assistant sagt nicht, was die Szene {self.shown(key)['name']} schaltet. Trotzdem freigeben?", None
                    return 428, f"{self.shown(key)['name']} ist heikel (Tür, Tor, Schloss oder Alarm). Bitte ein zweites Mal bestätigen.", None
                self.devices.setdefault(key, {})
                text = "Freigegeben."
            elif pick is None:
                return 409, "Bitte zuerst das Gerät anhaken.", None
            elif act == "ha_melden" and v in ("nein", "ja", "klingel") and (v == "nein" or tellable(key, s)):
                pick["melden"], text = v, "Gespeichert."
            elif act == "ha_kamera" and isinstance(v, str) and (v == "" or (v.startswith("camera.") and v in self.states and ENTITY.fullmatch(v))):
                pick["kamera"], text = v, "Gespeichert."
            elif act in ("ha_film", "ha_nacht", "ha_musik") and v in ("an", "aus") and (
                    v == "aus" or (colourful(key, s) if act == "ha_musik" else filmable(key, risky(key, s.get("attributes") or {})))):
                pick[act[3:]], text = v == "an", "Gespeichert."
            else:
                return 400, "unbekannte Einstellung", None
            self.keep()
            return 200, text, None

    # ---- light follows the film
    def film_loop(self):
        while True:
            try:
                self.film_tick(time.time())
                self.music_tick(time.time())
            except Exception as e:
                self.log(f"✗ Licht zu Film und Musik: Unerwarteter Fehler ({type(e).__name__})")
                time.sleep(60)
            self.stir.wait(1 if any(not l["da"] for l in list((self.running or {"lampen": {}})["lampen"].values())) else 3)
            self.stir.clear()

    def film_cue(self, body, device):
        """The player itself says what it does, so that the light does not wait for the next look at Jellyfin. Only the chosen device counts."""
        try:
            d = json.loads(body)
        except ValueError:
            d = None
        if not isinstance(d, dict) or d.get("stand") not in ("film", "pause", "ende") or not isinstance(d.get("film"), str) or not re.fullmatch(r"[0-9a-fA-F-]{1,40}", d["film"], re.A):
            return 400, {"text": "Unbekannte Meldung."}
        mine = bool(device) and device == self.film["geraet"]
        if mine and self.on("ha_filmlicht") and self.is_film(d["film"]):
            self.cue = {"stand": d["stand"], "film": d["film"], "um": time.time(), "neu": True}
            self.stir.set()
        return 200, {"dabei": mine}

    def is_film(self, item):
        """A film or an episode; music videos, trailers and television leave the light alone. Asked once for each title, a pause costs nothing."""
        if plain(item) != self.title:
            try:
                if ((self.ask(f"/Items?Ids={item}&EnableImages=false") or {}).get("Items") or [{}])[0].get("Type") not in ("Movie", "Episode"):
                    return False
            except Exception:
                return False  # then the light follows what Jellyfin says of the session
            self.title = plain(item)
        return True

    def film_now(self, now):
        """What the chosen device does: (None, "film" or "pause"; id of the film). Its own word goes first: for some seconds Jellyfin may still tell the old state, and at the end until it knows."""
        c = self.cue
        if c and c["stand"] != "ende" and now - c["um"] < self.CUE:
            return c["stand"], c["film"]
        s = self.plays(self.film["geraet"])
        film = s and s["NowPlayingItem"].get("Id")
        if c and c["stand"] == "ende" and now - c["um"] < 60 and (not s or plain(film) == plain(c["film"])):
            return None, None
        return s and ("pause" if (s.get("PlayState") or {}).get("IsPaused") else "film"), film

    def aim(self, lamp, phase):
        """A chosen lamp goes to the brightness that was set, also from off. What cannot be dimmed is off in the film and never comes on for the pause alone."""
        if phase == "ende":
            return lamp["vorher"]
        want = self.film["hell" if phase == "film" else "pause"]
        return want if lamp["dimmbar"] else lamp["vorher"] if want and phase == "pause" else 0

    def plays(self, device):
        """The session in which this device has a film or an episode open, None = none."""
        return next((s for s in self.ask("/Sessions") or [] if s.get("DeviceId") == device and (s.get("NowPlayingItem") or {}).get("Type") in ("Movie", "Episode")), None)

    def film_tick(self, now):
        """Start: the chosen lamps go to the brightness of the film. Pause: gently up. End: back to before, also to off. A lamp somebody else changed
        meanwhile is theirs from then on. No answer from Jellyfin or Home Assistant is neither an end nor a change."""
        self.film_waits = False
        run, on = self.running, self.on("ha_filmlicht") and self.on("homeassistant") and bool(self.film["geraet"])
        lamps = [e for e, p in list(self.devices.items()) if p.get("film") and self.harmless(e)]
        if not run and not (on and lamps):
            return
        old = run and now - run["zuletzt"] > self.STALE
        if old and not on:
            return self.film_done()
        if not self.connected:
            return
        seen = None
        if on:
            try:
                seen, film = self.film_now(now)
            except Exception:
                return
        cue = self.cue if on else None
        if old and not (seen and plain(run["film"]) == plain(film)):  # nobody wants yesterday's light tonight
            self.film_done()
            run = None
            if not seen:
                return
        if seen:
            if not run:
                if seen == "pause":
                    return
                self.film_waits = bool(self.tune) and any(e in self.tune["lampen"] for e in lamps)
                if self.film_waits:  # music_tick gives the colours back first; two fades at once cancel each other
                    return
                run = {"phase": "", "zuletzt": now, "gesichert": now, "lampen": {}, "gewaehlt": []}
                self.running = run
            run.update(zuletzt=now, film=film)
            if now - run["gesichert"] > 60:
                run["gesichert"] = now
                self.save(self.film_file, run)
            phase = seen
        elif not run:
            return
        elif run["phase"] != "ende" and on and now - run["zuletzt"] < self.END and not (cue and cue["stand"] == "ende"):
            phase = run["phase"]  # the gap between two episodes
        else:
            phase = "ende"
        if phase != "ende":
            known = run.setdefault("gewaehlt", list(lamps))
            for e in lamps:  # all at the start, later only the newly chosen: one that was switched by hand does not come back
                lamp = self.states.get(e) or {}
                if e not in known and level(lamp) is not None:  # one without power comes in when it is back
                    run["lampen"].setdefault(e, {"vorher": level(lamp), "zurueck": colour(lamp) if level(lamp) else None, "dimmbar": can_dim(e, lamp), "ziel": level(lamp), "da": True, "soll": None})
                    known.append(e)
            run["gewaehlt"] = [e for e in known if e in lamps]
        moving, told = [], None
        for e, l in list(run["lampen"].items()):
            if not self.harmless(e):
                run["lampen"].pop(e, None)
                continue
            goes, cur = phase if e in lamps else "ende", level(self.states.get(e))  # no longer chosen: back to before
            want = self.aim(l, goes)
            soll = [want, self.tint(e, l, goes) if want else None]
            fresh = l.get("soll", soll) != soll or phase != run["phase"] and l["ziel"] != want
            if cur is None:
                if fresh:
                    l.update(soll=soll, ziel=want, da=False, mal=0, um=0)
                continue
            own = now - l.get("um", 0) < self.CHECK  # a lamp may still tell of the way, or flash up as it was: not somebody's hand
            if l["da"] and not own:
                if not near(cur, l["ziel"]) or cur and l.get("ist") and rgb(self.states[e]) and max(abs(a - b) for a, b in zip(rgb(self.states[e]), l["ist"])) > 12:
                    self.film_drop(run, e, "von Hand geändert")
                    continue
                l["ist"] = l.get("ist") or rgb(self.states[e])  # lamps report their colour a little different
            at = l["jetzt"] if own and l.get("jetzt") is not None else cur  # broken off: from where it was told to be, its report comes late
            if fresh:
                l.update(soll=soll, ziel=want, da=not own and near(cur, want) and not soll[1], mal=0, um=0, ist=None)
                if not l["da"]:
                    moving.append((e, l, at))
            elif l["da"]:
                l["soll"] = soll
            elif near(cur, l["ziel"]) and not l.get("offen") and l["mal"]:
                l["da"] = True
            elif own and l["mal"]:
                continue
            elif cur == 0 and l["ziel"] and l["mal"] and l.get("von"):
                self.film_drop(run, e, "von Hand ausgeschaltet")
            elif l["mal"] >= 3:
                self.film_drop(run, e, "reagiert nicht")
            elif l["mal"] == 2 and cur and l["ziel"] and not l.get("offen") and not near(cur, l["von"]):  # twice told, it moved and stopped: it cannot go lower
                l.update(ziel=cur, da=True)
            else:
                moving.append((e, l, at))
        if phase != run["phase"]:
            run.update(phase=phase, seit=now)
            new = cue and cue.pop("neu", None) and cue["um"]
            if moving:  # no names: only how many take part, and whether it is quick enough
                told = lambda: self.log(f"Filmlicht {phase}: {len(moving)} von {len(lamps)} Lampen" + (f", erster Befehl {max(0, round((time.time() - new) * 1000))} ms nach der Meldung" if new else ""))  # noqa: E731
        if moving or len(run["lampen"]) != run.get("zahl"):
            run["zahl"] = len(run["lampen"])
            self.save(self.film_file, run)  # before the first command: the way back must survive a crash
        self.fade(run, moving, phase, now, told)
        for e, l in list(run["lampen"].items()):
            if e not in lamps and l["da"] and phase != "ende":
                run["lampen"].pop(e, None)
                self.save(self.film_file, run)
        if phase == "ende" and (all(l["da"] for l in run["lampen"].values()) or now - run["seit"] > 60):
            self.film_done()

    def film_drop(self, run, e, why):
        run["lampen"].pop(e, None)
        self.log(f"Filmlicht: eine Lampe ist nicht mehr dabei ({why})")

    def tint(self, e, l, phase):
        """One colour for all that can: in the film the chosen one, afterwards the one from before. None = the lamp keeps its own, also where nobody could bring that back."""
        if phase == "ende" or self.film["farbe"] == "vorher":
            return l.get("zurueck")
        if l["vorher"] and not l.get("zurueck"):
            return None
        a = (self.states.get(e) or {}).get("attributes") or {}
        modes, c = set(a.get("supported_color_modes") or []), self.film["farbe"]
        if c != "warm" and modes & COLOR_MODES:
            return {"rgb_color": [int(c[i:i + 2], 16) for i in (1, 3, 5)]}
        if "color_temp" in modes:
            lo, hi = number(a.get("min_color_temp_kelvin"), 1000, 20000) or 2000, number(a.get("max_color_temp_kelvin"), 1000, 20000) or 6500
            return {"color_temp_kelvin": round(max(lo, min(hi, 2700)))}
        return {"rgb_color": [255, 167, 87]} if modes & COLOR_MODES else None

    def fade(self, run, moving, phase, now, told):
        """All lamps start together and arrive together. Who can fade by itself gets one command; for the others the service goes in a few steps. The next
        press of a key breaks it off: what is not there yet starts from where it stands."""
        seconds = self.FADE[phase]
        steps, k, start = max(1, round(seconds / self.STEP)), 0, time.monotonic()
        for e, l, cur in moving:
            a = (self.states.get(e) or {}).get("attributes") or {}
            l.update(von=l["von"] if l["mal"] else cur, offen=True, mal=l["mal"] + 1, um=now, jetzt=None)
            l["sanft"] = not l["dimmbar"] or l["mal"] > 1 or bool(int(number(a.get("supported_features"), 0, 1 << 30) or 0) & 32)
        while k < steps and moving:
            first, k = not k, min(steps, max(k + 1, int((time.monotonic() - start) / self.STEP) + 1))  # a slow lamp gets fewer steps, not a longer fade
            calls = {}
            with self.hand:
                for e, l, cur in moving:
                    self.flying[e] = [f for f in self.flying.get(e, ()) if not f.done()]
                    if run["lampen"].get(e) is not l or l["sanft"] and not first:
                        continue
                    v = l["ziel"] if l["sanft"] or k == steps else max(1, round(cur + (l["ziel"] - cur) * k / steps))
                    if not first and l["jetzt"] == v and not l["offen"] or 0 < k < steps and len(self.flying[e]) > 1:
                        continue  # a lamp that is still busy leaves steps out, never the last one
                    data = {}
                    if v and l["dimmbar"]:
                        data["brightness_pct"] = v
                        if l["offen"] and l["soll"][1]:  # with the first step, so that it never lights up in the old colour
                            data.update(l["soll"][1])
                    if l["sanft"] and l["dimmbar"]:
                        data["transition"] = seconds
                    # all together at the start; afterwards each by itself, or the slowest of them would set the pace
                    key = (f"{e.split('.')[0]}/turn_{'on' if v else 'off'}", json.dumps(data, sort_keys=True), e if l["mal"] > 1 or not first else "")
                    calls.setdefault(key, []).append((e, l))
                    l["jetzt"], l["offen"] = v, False
                for key, group in calls.items():
                    f = self.fader.submit(self.fade_step, key, group)
                    for e, _ in group:
                        self.flying[e].append(f)
            if first and told:
                told()
            if all(l["sanft"] for _, l, _ in moving):
                return
            if k < steps and self.stir.wait(max(0, start + k * self.STEP - time.monotonic())):
                for _, l, _ in moving:
                    if not l["sanft"]:
                        l["mal"] = 0  # on its way: goes on from here at once
                return

    def fade_step(self, key, group):
        try:
            self.rest("POST", "/api/services/" + key[0], dict(json.loads(key[1]), entity_id=[e for e, _ in group] if len(group) > 1 else group[0][0]), slots=self.lamp_slots)
        except Down:  # the next step takes the colour along again; after the last one it is told once more after CHECK
            for _, l in group:
                l["offen"] = True

    # ---- light follows the music
    def music_tick(self, now):
        """Only colours, only lamps that are on. A colour somebody else sets is theirs; a lamp switched off stays off and
        gets its old colour when it comes back on. The film light goes first."""
        run, on, colors = self.tune, self.on("ha_musiklicht") and self.on("homeassistant") and bool(self.music["geraet"]), self.colors
        lamps = [e for e, p in list(self.devices.items()) if p.get("musik") and e.startswith("light.")]
        if not run and not (on and lamps and colors):
            return
        if not self.connected:
            if run and not on and now - run["zuletzt"] > self.STALE:
                self.music_done()
            return
        film, playing = bool(self.running) or self.film_waits, False
        if on and not film:
            try:
                sessions = self.ask("/Sessions") or []
            except Exception:
                return
            s = next((s for s in sessions if s.get("DeviceId") == self.music["geraet"] and (s.get("NowPlayingItem") or {}).get("Type") == "Audio"), None)
            if s:
                self.heard, playing = now, not (s.get("PlayState") or {}).get("IsPaused")
            elif now - max(self.heard, self.colored) > 30 and colors is self.colors:  # not the colours of this evening for tomorrow's music
                self.colors = []
        if playing and colors:
            if not run:
                run = self.tune = {"farben": [], "um": 0, "lampen": {}}
                for e in lamps:
                    lamp = self.states.get(e) or {}
                    if lamp.get("state") == "on" and colour(lamp):
                        run["lampen"][e] = {"vorher": colour(lamp), "ist": rgb(lamp), "da": True, "um": now}
            run.update(zuletzt=now, ende=None)
        elif not run or (colors and on and not film and now - run["zuletzt"] < self.END):  # between two songs
            return
        elif not run.get("ende"):
            run["ende"] = now
        before = len(run["lampen"])
        for e, l in list(run["lampen"].items()):
            s = self.states.get(e) or {}
            if s.get("state") == "off":
                l["aus"] = True
            elif s.get("state") == "on" and rgb(s):
                if l["ist"] and not l.get("aus") and max(abs(a - b) for a, b in zip(rgb(s), l["ist"])) > 12:
                    run["lampen"].pop(e, None)  # changed by somebody else
                elif not l["ist"] and l["da"] and now - l["um"] >= self.SETTLE:  # lamps report their colour a little different
                    l["ist"] = rgb(s)
        fresh = not run["ende"] and colors != run["farben"] and now - run["um"] >= 5
        if fresh:
            run.update(farben=colors, um=now)
            for i, l in enumerate(list(run["lampen"].values())):
                l.update(soll=colors[i % len(colors)], ist=None, da=False, mal=0)
        if fresh or len(run["lampen"]) != before:
            self.save(self.tune_file, run)  # before the first command, like the film light
        for e, l in list(run["lampen"].items()):
            back = bool(run["ende"] or l.get("aus"))
            if (self.states.get(e) or {}).get("state") != "on" or (l["da"] and not back):
                continue
            with self.hand:
                if run["lampen"].get(e) is not l:
                    continue
                try:
                    self.rest("POST", "/api/services/light/turn_on", dict(l["vorher"] if back else {"rgb_color": l["soll"]}, entity_id=e, transition=2))
                except Down:
                    l["mal"] = l.get("mal", 0) + 1
                    l["da"] = l["mal"] >= 3  # until the next song; at the end it is tried for a minute
                    continue
                l.update(da=True, um=now)
                if back:
                    del run["lampen"][e]
        if run["ende"] and (now - run["ende"] > 60 or all((self.states.get(e) or {}).get("state") == "off" for e in list(run["lampen"]))):
            self.music_done()

    def music_done(self):
        self.tune = None
        with contextlib.suppress(OSError):
            os.remove(self.tune_file)

    def film_done(self):
        self.running = None
        with contextlib.suppress(OSError):
            os.remove(self.film_file)


def amount(n, one, many):
    return f"{n} {one if n == 1 else many}"


def shape(playlist):
    """The kind of lines in a playlist for the log: no names, no numbers, no addresses."""
    kinds = []
    for line in playlist[:4000].decode("utf-8", "replace").splitlines():
        m = re.match(r"#EXT[A-Z0-9-]*", line)
        kind = m[0] if m else "leer" if not line.strip() else re.sub(r"[A-Za-z]{13,}|\w*\d\w*", "x", line.strip())[:30]
        if kind not in kinds:
            kinds.append(kind)
    return " ".join(kinds[:8]) or "leer"


def own_files_only(playlist):
    """Whether a playlist names nothing but files of the same video: no other address, no way out of the folder."""
    try:
        lines = playlist.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return False
    names = [x for line in lines if line.startswith("#") for x in re.findall(r'URI="([^"]*)"', line)] + [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    return lines[:1] == ["#EXTM3U"] and all(LIVE_FILE.fullmatch(x.removeprefix("./")) for x in names)


def risky(eid, a):
    domain = eid.split(".")[0]
    if domain in ("lock", "alarm_control_panel"):
        return True
    if domain == "cover" and a.get("device_class") in GATES:
        return True
    return domain in ("cover", "switch", "input_boolean", "scene") and bool(RISKY_NAME.search(words_of(eid, str(a.get("friendly_name") or ""))))


def tellable(eid, s):
    """Things that happen; a thermometer would report all day."""
    return eid.startswith(("binary_sensor.", "event.")) or (eid.startswith("sensor.") and not (s.get("attributes") or {}).get("unit_of_measurement"))


def plain(item):
    """An id of Jellyfin, with and without dashes."""
    return str(item or "").replace("-", "").lower()


def film_color(c):
    return isinstance(c, str) and (c in ("warm", "vorher") or bool(COLOR.fullmatch(c)))


def filmable(eid, delicate):
    return eid.startswith("light.") or (eid.startswith(("switch.", "input_boolean.")) and not delicate)


def can_dim(eid, s):
    return eid.startswith("light.") and bool(set((s.get("attributes") or {}).get("supported_color_modes") or []) - {"onoff", "unknown"})


def level(s):
    """0 off, 1..100 on, None not known at the moment."""
    if not s or s.get("state") not in ("on", "off"):
        return None
    b = (s.get("attributes") or {}).get("brightness")
    return 0 if s["state"] == "off" else 100 if number(b, 0, 255) is None else max(1, round(b / 2.55))


def colourful(eid, s):
    return eid.startswith("light.") and bool(set(((s or {}).get("attributes") or {}).get("supported_color_modes") or []) & COLOR_MODES)


def rgb(s):
    v = (s.get("attributes") or {}).get("rgb_color")
    return list(v) if isinstance(v, (list, tuple)) and len(v) == 3 and all(number(x, 0, 255) is not None for x in v) else None


def colour(s):
    """The service data that brings the present colour back; None: unknown or an effect is running, better hands off."""
    a = s.get("attributes") or {}
    if str(a.get("effect")).lower() not in ("none", "off", "solid"):
        return None
    k = COLOR_KEYS.get(a.get("color_mode"))
    return {k: a[k]} if k and a.get(k) else None


def bright(c):
    """Full strength: some lamps would take a dark colour as less light."""
    top = max(c)
    return [round(x * 255 / top) for x in c] if top else [255, 255, 255]


def near(a, b):
    return (a == 0) == (b == 0) and abs(a - b) <= 3


def number_text(s):
    return bool(re.fullmatch(r"-?\d+\.\d+", str(s), re.A))


def self_check():
    import homeassistant_test  # next to this file (only for tests)
    homeassistant_test.run()


if __name__ == "__main__":
    self_check()
