"""Self check of homeassistant.py against a small imitation of Home Assistant (REST and WebSocket) on 127.0.0.1."""
import base64
import concurrent.futures
import gzip
import hashlib
import http.server
import json
import math
import os
import shutil
import tempfile
import threading
import time

import homeassistant as H

KEY = "eyJhbGciOiJIUzI1NiJ9.testschluessel-nur-hier.0123456789"


HLS = "abcdef0123456789" * 4  # Home Assistant's secret name of a stream


def picture(path):
    """A made-up picture, different for every camera (nobody here decodes it)."""
    return b"\xff\xd8" + hashlib.sha256(path.encode()).digest()


def state(eid, value, **a):
    return {"entity_id": eid, "state": value, "attributes": a, "last_changed": "2026-01-01T00:00:00"}


class Fake:
    """Accepts one key; services change the states and tell every open WebSocket, like the real one."""

    def __init__(self):
        self.key, self.states, self.calls, self.lines, self.logins, self.mode, self.pings = KEY, {}, [], [], 0, "", 0
        self.lock, self.got, self.slow, self.stream = threading.Lock(), [], None, f"/api/hls/{HLS}/master_playlist.m3u8"
        self.video = {"master_playlist.m3u8": b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900000,CODECS="avc1.64001f"\nplaylist.m3u8\n',
                      "playlist.m3u8": b'#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXT-X-PART:DURATION=1,URI="./segment/7.0.m4s"\n#EXTINF:2,\n./segment/6.m4s\n#EXT-X-PRELOAD-HINT:TYPE=PART,URI="./segment/7.1.m4s"\n',
                      "init.mp4": b"ftyp", "segment/6.m4s": b"m" * 1000, "segment/7.0.m4s": b"part"}
        for s in (state("light.sofa", "on", friendly_name="Sofa", supported_features=32, brightness=204, supported_color_modes=["hs", "color_temp"], color_mode="hs", hs_color=[32, 100], rgb_color=[255, 136, 0]),
                  state("light.regal", "on", friendly_name="Regal", brightness=128, supported_color_modes=["rgb", "color_temp"], color_mode="color_temp", color_temp_kelvin=2700, rgb_color=[255, 167, 87]),
                  state("light.flur", "on", friendly_name="Flur Haustür", supported_color_modes=["onoff"]),
                  state("light.aus", "off", friendly_name="Ecke", supported_features=32, supported_color_modes=["brightness"]),
                  state("switch.kaffee", "off", friendly_name="Kaffee"), state("switch.fern", "unavailable", friendly_name="Fern"),
                  state("climate.bad", "heat", friendly_name="Bad", temperature=21, current_temperature=19.5, min_temp=5, max_temp=30, supported_features=1),
                  state("cover.rollo", "open", friendly_name="Rollo", current_position=100, supported_features=15),
                  state("cover.auto", "closed", friendly_name="Auto", device_class="garage", supported_features=15),
                  state("lock.haus", "unlocked", friendly_name="Haus"), state("alarm_control_panel.a", "disarmed", friendly_name="Anlage"),
                  state("scene.nacht", "unknown", friendly_name="Gute Nacht", entity_id=["light.sofa", "cover.rollo"]), state("event.ding", "unknown", friendly_name="Haustür", device_class="doorbell"),
                  state("binary_sensor.fenster", "off", friendly_name="Fenster", device_class="window"),
                  state("sensor.temp", "21.5", friendly_name="Temperatur", unit_of_measurement="°C"),
                  state("camera.tuer", "idle", friendly_name="Türkamera", access_token="kameratoken", entity_picture="/api/camera_proxy/camera.tuer?token=kameratoken"),
                  state("sensor.intern", "1", friendly_name="Diagnose"), state("person.x", "home", friendly_name="Person")):
            self.states[s["entity_id"]] = s
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def out(self, code, data, kind="application/json", **head):
                self.send_response(code)
                for k, v in dict(head, **{"Content-Type": kind, "Content-Length": str(len(data))}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/api/websocket":
                    return self.websocket()
                if self.path.startswith("/fremd"):
                    fake.calls.append(("FREMD", self.headers.get("Authorization")))
                    return self.out(200, b"", "image/jpeg")
                if self.headers.get("Authorization") != "Bearer " + fake.key:
                    return self.out(401, b"401: " + (self.headers.get("Authorization") or "").encode())
                if fake.mode == "umleitung":
                    return self.out(302, b"", Location="/fremd")
                path, _, query = self.path.partition("?")
                fake.got.append((path, query))
                if path.startswith("/api/hls/"):
                    name = path.removeprefix(f"/api/hls/{HLS}/")
                    data = fake.video.get(name)
                    if data and name.endswith(".m3u8"):  # as the real one does, asked or not
                        return self.out(200, gzip.compress(data), "application/vnd.apple.mpegurl", **{"Content-Encoding": "gzip"})
                    return self.out(200 if data else 404, data or b"", "video/iso.segment")
                if fake.slow:
                    fake.slow.wait(5)
                self.out(200, picture(path) if query else b"\xff\xd8bild", "text/html" if fake.mode == "html" else "image/jpeg")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if fake.mode == "echo" or self.headers.get("Authorization") != "Bearer " + fake.key:
                    return self.out(401 if fake.mode != "echo" else 500, str(self.headers).encode())
                service = self.path.removeprefix("/api/services/")
                fake.calls.append((service, body))
                if fake.mode != "taub":
                    fake.serve(service.split("/")[1], body)
                self.out(200, b"[]")

            def websocket(self):
                sign = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                self.close_connection = True
                self.wfile.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {sign}\r\n\r\n".encode())
                fake.logins += 1
                try:
                    self.frame({"type": "auth_required"})
                    ok = self.read().get("access_token") == fake.key
                    self.frame({"type": "auth_ok" if ok else "auth_invalid", "message": "Invalid password"})
                    while ok:
                        m = self.read()
                        r = {"id": m["id"], "type": "result", "success": True, "result": None}
                        if m["type"] == "subscribe_events":
                            assert m["event_type"] == "state_changed"
                            with fake.lock:
                                fake.lines.append(self)
                        elif m["type"] == "camera/stream":
                            r.update({"result": {"url": fake.stream}} if fake.stream else {"success": False, "error": {"code": "start_stream_failed", "message": "rtsp://geheim:kamerapasswort@10.0.0.9"}})
                        elif m["type"] == "get_states":
                            r["result"] = list(fake.states.values())
                        elif m["type"] == "config/area_registry/list":
                            r["result"] = [{"area_id": "wz", "name": "Wohnzimmer"}]
                        elif m["type"] == "config/device_registry/list":
                            r["result"] = [{"id": "d1", "area_id": "wz"}]
                        elif m["type"] == "config/entity_registry/list":
                            r["result"] = [{"entity_id": "light.sofa", "device_id": "d1", "area_id": None}, {"entity_id": "sensor.intern", "entity_category": "diagnostic"}]
                        self.frame(r)
                except (OSError, ValueError):
                    pass

            def frame(self, obj):
                data = json.dumps(obj).encode()
                with fake.lock:  # split in two with a ping in between: allowed by the RFC
                    for first, part in ((1, data[:7]), (0x89, b"p"), (0x80, data[7:])):
                        n = len(part)
                        self.wfile.write(bytes([first]) + (bytes([n]) if n < 126 else b"\x7e" + n.to_bytes(2, "big") if n < 65536 else b"\x7f" + n.to_bytes(8, "big")) + part)

            def read(self):
                while True:
                    a, b = self.rfile.read(2) or (0, 0)
                    if not b:
                        raise OSError
                    assert b & 128  # a client has to mask
                    n = b & 127
                    n = int.from_bytes(self.rfile.read({126: 2, 127: 8}[n]), "big") if n > 125 else n
                    mask, data = self.rfile.read(4), self.rfile.read(n)
                    if a & 15 == 10:
                        fake.pings += 1
                    if a & 15 == 1:
                        return json.loads(bytes(x ^ mask[i & 3] for i, x in enumerate(data)))
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def serve(self, service, body):
        if isinstance(body["entity_id"], list):
            for e in body["entity_id"]:
                self.serve(service, dict(body, entity_id=e))
            return
        eid = body["entity_id"]
        old, a = self.states[eid], {}
        if "brightness_pct" in body:
            a["brightness"] = round(body["brightness_pct"] * 2.55)
        if "rgb_color" in body:  # reports a little off, like real lamps
            a.update(color_mode="hs", hs_color=body["rgb_color"][:2], rgb_color=[min(255, x + 5) for x in body["rgb_color"]])
        if "hs_color" in body:
            a.update(color_mode="hs", hs_color=body["hs_color"], rgb_color=[255, 136, 0])
        if "color_temp_kelvin" in body:
            a.update(color_mode="color_temp", color_temp_kelvin=body["color_temp_kelvin"], rgb_color=[255, 167, 87])
        self.set(eid, {"turn_on": "on", "turn_off": "off", "toggle": "off" if old["state"] == "on" else "on"}.get(service, old["state"]), **a)

    def set(self, eid, value, **a):
        old = self.states.get(eid)
        self.states[eid] = new = dict(old, state=value, attributes=dict(old["attributes"], **a))
        for line in list(self.lines):
            try:
                line.frame({"id": 1, "type": "event", "event": {"event_type": "state_changed", "data": {"entity_id": eid, "old_state": old, "new_state": new}}})
            except OSError:
                self.lines.remove(line)


def told(calls):
    """One entry for each lamp, also when several were named in one call."""
    return [(s, dict(b, entity_id=e)) for s, b in calls for e in (b["entity_id"] if isinstance(b["entity_id"], list) else [b["entity_id"]])]


def until(check, seconds=10):
    end = time.time() + seconds
    while not check():
        assert time.time() < end, "zu lange gewartet"
        time.sleep(0.02)


def run():
    assert H.number(True, 0, 9) is None and H.number(math.nan, 0, 9) is None and H.number("5", 0, 9) is None and H.number(5, 0, 9) == 5
    td = tempfile.mkdtemp(prefix="ffha-")
    fake, logs, on, sessions, answers = Fake(), [], {"homeassistant"}, [], []

    def load(p, default):
        try:
            with open(p) as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def save(p, obj):
        with open(p, "w") as f:
            json.dump(obj, f)

    def ask(path):
        if path == "/Users":
            return [{"Id": "a" * 32, "Name": "Chef", "Policy": {"IsAdministrator": True}}, {"Id": "b" * 32, "Name": "Kind"}]
        if path == "/Devices":
            return {"Items": [{"Id": "tv", "Name": "Fernseher", "AppName": "Fire Free Player"}]}
        if path.startswith("/Items?Ids="):
            return {"Items": [{"Type": "Trailer" if "Ids=f" in path else "Movie"}]}
        if sessions == ["weg"]:
            raise OSError("weg")
        return sessions
    home = H.Home(td, logs.append, ask, lambda k: k in on, load, save)

    def S(act, key=None, wert=None, **more):
        out = home.settings(act, key, dict({"wert": wert}, **more))
        answers.append(out)
        return out

    def A(method, what, q=None, body=None, uid="a" * 32, admin=True):
        out = home.answer(method, what.split("/") if what else [], q or {}, json.dumps(body).encode(), uid, admin)
        answers.append(out)
        return out
    do = lambda eid, act, wert=None, **k: A("POST", "geraet", body={"id": eid, "aktion": act, "wert": wert, **k})
    try:
        # address and key
        for bad in (None, {}, {"adresse": fake.url}, {"adresse": fake.url, "schluessel": KEY + "\nX: y"}, {"adresse": "ftp://x", "schluessel": KEY}, {"adresse": "http://a@b", "schluessel": KEY},
                    {"adresse": fake.url + "/pfad", "schluessel": KEY}, {"adresse": "http://x:99999", "schluessel": KEY}, {"adresse": "http://x\r\ny", "schluessel": KEY}):
            assert S("ha_zugang", wert=bad)[0] == 400, bad
        assert home.view() == {"an": True, "schluessel": False, "verbunden": False, "fehler": ""} and A("GET", "")[1]["bereit"] is False
        assert S("ha_zugang", wert={"adresse": fake.url + "/", "schluessel": "x" * 40})[0] == 200  # wrong key
        if os.name == "posix":
            assert os.stat(home.key_file).st_mode & 0o777 == 0o600
        threading.Thread(target=home.run, daemon=True).start()
        until(lambda: home.refused)
        until(lambda: home.fault == H.REFUSED)
        home.wake.set()
        time.sleep(0.3)
        assert fake.logins == 1, "ein falscher Schlüssel wird nicht dauernd probiert"
        assert A("GET", "")[0] == 200 and A("GET", "")[1]["fehler"] == H.REFUSED and do("light.sofa", "an")[0] == 503
        assert S("ha_zugang", wert={"adresse": fake.url, "schluessel": KEY})[0] == 200
        until(lambda: home.connected and home.rooms)
        assert fake.pings > 0 and home.fault == ""

        # nothing is ticked at the start; the page lists, the apps do not
        code, _, d = S("ha_liste")
        rows = {r["id"]: r for r in d["geraete"]}
        assert code == 200 and not any(r["an"] for r in rows.values()) and rows["light.sofa"]["raum"] == "Wohnzimmer" and "sensor.intern" not in rows and "person.x" not in rows
        assert {k for k, r in rows.items() if r["heikel"]} == {"cover.auto", "lock.haus", "alarm_control_panel.a"} and [c["id"] for c in d["kameras"]] == ["camera.tuer"]
        assert A("GET", "")[1] == {"an": True, "bereit": True, "gutenacht": 0, "musiklicht": False, "fehler": "", "kameras": [], "geraete": [], "szenen": []}
        assert do("light.sofa", "an") == do("light.erfunden", "an") == do(None, "an") == do("camera.tuer", "an") and do("light.sofa", "an")[0] == 404 and not fake.calls
        # everything at once: asks first with numbers, saves once, never takes a delicate one along, keeps what was chosen
        fake.states["switch.tor"] = home.states["switch.tor"] = state("switch.tor", "off", friendly_name="Hoftor")  # delicate only by its name
        assert S("ha_geraet", "light.sofa", "an")[0] == S("ha_film", "light.sofa", "an")[0] == 200
        code, text, _ = S("ha_alle", wert="an")
        assert code == 428 and text.startswith("11 Geräte freigeben? 4 heikle bleiben aus.") and "Szenen" in text and len(home.devices) == 1, text
        saves = []
        home.save = lambda p, obj: (saves.append(p), save(p, obj))
        assert S("ha_alle", wert="an", bestaetigt=True)[1] == "11 Geräte freigegeben. 4 heikle bleiben aus." and len(saves) == 1
        assert not {"switch.tor", "cover.auto", "lock.haus", "alarm_control_panel.a", "sensor.intern", "camera.tuer"} & set(home.devices) and len(home.devices) == 12
        assert home.devices["light.sofa"] == {"film": True} and all(not p for e, p in home.devices.items() if e != "light.sofa") and S("ha_alle", wert="an")[0] == 200
        code, text, _ = S("ha_alle", wert="aus")
        assert code == 428 and text == "12 Geräte abwählen? Auch weg ist dann die Auswahl: 1 Lampe fürs Filmlicht." and len(home.devices) == 12, text
        assert S("ha_alle", wert="aus", bestaetigt=True)[0] == 200 and not home.devices and len(saves) == 2 and S("ha_alle", wert="x")[0] == 400
        home.save, home.connected = save, False
        assert S("ha_alle", wert="an", bestaetigt=True)[0] == 409 and S("ha_liste")[2]["verbunden"] is False
        home.connected = True
        del fake.states["switch.tor"], home.states["switch.tor"]
        for e in ("light.sofa", "light.flur", "light.aus", "switch.kaffee", "switch.fern", "climate.bad", "cover.rollo", "scene.nacht", "event.ding", "binary_sensor.fenster", "sensor.temp"):
            assert S("ha_geraet", e, "an")[0] == 200, e
        for e in ("cover.auto", "lock.haus", "alarm_control_panel.a"):
            assert S("ha_geraet", e, "an")[0] == 428 and e not in home.devices and S("ha_geraet", e, "an", bestaetigt=True)[0] == 200
        assert S("ha_geraet", "camera.tuer", "an")[0] == S("ha_geraet", "light.erfunden", "an")[0] == 404 and S("ha_unfug", "light.sofa", "an")[0] == 400
        assert H.Home(td, logs.append, ask, lambda k: True, load, save).devices == home.devices  # survives a restart

        # what the apps see
        view = A("GET", "")[1]
        g = {x["id"]: x for x in view["geraete"]}
        assert view["szenen"] == [{"id": "scene.nacht", "name": "Gute Nacht", "raum": "", "heikel": False}] and "scene.nacht" not in g
        assert g["light.sofa"] == {"id": "light.sofa", "name": "Sofa", "raum": "Wohnzimmer", "art": "lampe", "heikel": False, "erreichbar": True, "an": True, "zustand": "an",
                                   "aktionen": ["an", "aus", "umschalten", "helligkeit", "farbe"], "helligkeit": 80, "farbe": "#ff8800"}, g["light.sofa"]
        assert g["climate.bad"]["soll"] == 21 and g["climate.bad"]["zustand"] == "heizt" and g["sensor.temp"]["zustand"] == "21,5 °C" and g["binary_sensor.fenster"]["zustand"] == "geschlossen"
        assert g["cover.auto"]["aktionen"] == ["zu", "stopp"] and g["lock.haus"]["aktionen"] == ["abschliessen"] and not g["alarm_control_panel.a"]["aktionen"] and not g["switch.fern"]["erreichbar"]

        # only fixed actions with checked values
        assert do("light.sofa", "helligkeit", 40, dauer=2)[0] == 200 and fake.calls[-1] == ("light/turn_on", {"entity_id": "light.sofa", "brightness_pct": 40, "transition": 2})
        assert do("light.sofa", "farbe", "#0010ff")[0] == 200 and fake.calls[-1][1]["rgb_color"] == [0, 16, 255]
        assert do("climate.bad", "soll", 22.5)[0] == 200 and fake.calls[-1] == ("climate/set_temperature", {"entity_id": "climate.bad", "temperature": 22.5})
        assert do("cover.rollo", "position", 30)[0] == 200 and fake.calls[-1] == ("cover/set_cover_position", {"entity_id": "cover.rollo", "position": 30})
        assert do("scene.nacht", "starten")[0] == 200 and fake.calls[-1][0] == "scene/turn_on" and do("lock.haus", "abschliessen")[0] == 200 and fake.calls[-1][0] == "lock/lock"
        n = len(fake.calls)
        for bad in (("light.sofa", "helligkeit", 0), ("light.sofa", "helligkeit", 101), ("light.sofa", "helligkeit", True), ("light.sofa", "helligkeit", math.nan), ("light.sofa", "helligkeit", "5"),
                    ("light.sofa", "farbe", "rot"), ("light.sofa", "farbe", "#ff8800\n"), ("light.flur", "helligkeit", 5), ("climate.bad", "soll", 31), ("climate.bad", "an"), ("cover.auto", "auf"),
                    ("cover.auto", "position", 100), ("lock.haus", "aufschliessen"), ("alarm_control_panel.a", "aus"), ("sensor.temp", "an"), ("light.sofa", ["an"]), ("light.sofa", "turn_on")):
            assert do(*bad)[0] == 400, bad
        assert do("light.sofa", "an", dauer=99)[0] == do("switch.kaffee", "an", dauer=1)[0] == 400 and do("switch.fern", "an")[0] == 409 and len(fake.calls) == n
        assert home.answer("POST", ["geraet"], {}, b"[", "a" * 32, True)[0] == home.answer("POST", ["geraet"], {}, b"[]", "a" * 32, True)[0] == 400

        # who may: administrators, others only when ticked; reading and pictures too
        for args in (("GET", ""), ("GET", "meldungen"), ("GET", "bild"), ("POST", "geraet")):
            assert A(*args, body={"id": "light.sofa", "aktion": "an"}, uid="b" * 32, admin=False)[0] == 403
        assert S("ha_nutzer", "b" * 32, "an")[0] == 200 and A("GET", "", uid="b" * 32, admin=False)[0] == 200
        assert S("ha_nutzer", "b" * 32, "aus")[0] == 200 and A("GET", "", uid="b" * 32, admin=False)[0] == 403 and S("ha_nutzer", "x", "an")[0] == 400

        # messages and the picture at the door
        assert S("ha_melden", "event.ding", "klingel")[0] == S("ha_kamera", "event.ding", "camera.tuer")[0] == S("ha_melden", "binary_sensor.fenster", "ja")[0] == 200
        assert S("ha_melden", "sensor.temp", "ja")[0] == S("ha_kamera", "event.ding", "light.sofa")[0] == S("ha_kamera", "event.ding", "camera.x/../../states")[0] == 400
        start = A("GET", "meldungen")[1]
        assert start["stand"] > 10 ** 12 and start["meldungen"] == []
        fake.set("light.sofa", "on")
        fake.set("event.ding", "2026-01-01T10:00:00", event_type="ring")
        fake.set("binary_sensor.fenster", "unavailable")
        fake.set("binary_sensor.fenster", "on")  # came back, did not open
        fake.set("binary_sensor.fenster", "off")
        until(lambda: len(home.news) == 2)
        m = A("GET", "meldungen", {"seit": "0"})[1]
        ring, window = m["meldungen"]
        assert ring["art"] == "klingel" and ring["text"] == "Es klingelt" and ring["bild"] and window["text"] == "geschlossen" and m["stand"] == window["nr"] > ring["nr"], m
        assert A("GET", "meldungen", {"seit": str(ring["nr"])})[1]["meldungen"] == [window] and A("GET", "meldungen", {"seit": "x"})[1]["meldungen"] == []
        assert A("GET", "bild", {"nr": str(ring["nr"])}) == (200, ("image/jpeg", b"\xff\xd8bild")) and A("GET", "bild", {"nr": "1"})[0] == 404 and A("GET", "bild", {"id": "camera.tuer"})[0] == 404
        for mode in ("html", "umleitung"):  # not a picture; a redirect must not take the key along
            fake.mode, slot = mode, {"da": threading.Event(), "bild": None}
            home.snap(slot, "camera.tuer")
            assert slot["da"].is_set() and slot["bild"] is None
        assert not [c for c in fake.calls if c[0] == "FREMD"]
        fake.mode = "echo"  # answers an error that quotes the request
        assert do("light.sofa", "an") == (503, {"text": "Home Assistant hat das abgelehnt (500)."})
        fake.mode = ""

        settled(home, fake, S, A)
        rooms(home, fake, S, A)
        cameras(home, fake, S, A, logs, td)
        film(home, fake, on, sessions, S, load)
        music(home, fake, on, sessions, S, load)
        night(home, fake, on, sessions, S, A)
        film_app(home, fake, on, sessions, S, load)
        gate(home, fake, on, sessions, S, A)

        # the line breaks and comes back; switched off means off
        for line in fake.lines:
            line.connection.shutdown(2)
        until(lambda: not home.connected)
        home.wake.set()
        until(lambda: home.connected)
        on.clear()
        until(lambda: not home.connected)
        assert A("GET", "")[1] == {"an": False, "bereit": False, "gutenacht": 0, "musiklicht": False, "fehler": "", "kameras": [], "geraete": [], "szenen": []} and do("light.sofa", "an")[0] == A("GET", "meldungen")[0] == 503
        assert S("ha_loeschen")[0] == 200 and not os.path.exists(home.key_file)
        save(home.key_file, {"adresse": "http://127.0.0.1:9", "schluessel": KEY})  # nobody there
        try:
            home.session(home.access())
            raise AssertionError("verbunden?")
        except H.Down as e:
            assert str(e) == H.FAR and not isinstance(e, H.Refused)
        os.remove(home.key_file)
        files = "".join(open(os.path.join(td, n), encoding="utf-8").read() for n in os.listdir(td))
        for secret in (KEY, "x" * 40, "kameratoken", HLS, "kamerapasswort"):
            assert secret not in repr(answers) and secret not in "\n".join(logs) and secret not in files and secret not in repr(home.view()) and secret not in repr(list(home.news))
        assert fake.url not in "\n".join(logs) + repr(home.view())
    finally:
        on.clear()
        fake.server.shutdown()
        fake.server.server_close()
        shutil.rmtree(td, ignore_errors=True)
    print("homeassistant: ok")


def settled(home, fake, S, A):
    """The new state comes along when an app asks for it; a deaf lamp is told apart; nobody else waits."""
    go = lambda eid, act, wert=None, **k: A("POST", "geraet", body={"id": eid, "aktion": act, "wert": wert, "warten": True, **k})
    code, d = go("light.sofa", "helligkeit", 55)
    assert code == 200 and d["bestaetigt"] is True and d["geraet"]["helligkeit"] == 55 and d["text"] == "Erledigt.", d
    assert go("light.sofa", "farbe", "#102030")[1]["bestaetigt"] and go("light.sofa", "umschalten")[1]["geraet"]["an"] is False and go("light.sofa", "an")[1]["bestaetigt"]
    home.SURE, fake.mode = 0.2, "taub"
    code, d = go("light.sofa", "aus")
    assert code == 200 and d["bestaetigt"] is False and d["geraet"]["an"] is True
    for x in (("climate.bad", "soll", 23), ("cover.rollo", "position", 10), ("cover.rollo", "zu"), ("lock.haus", "abschliessen"), ("scene.nacht", "starten")):
        assert go(*x)[1]["bestaetigt"] is False, x
    assert go("cover.rollo", "stopp")[1]["bestaetigt"] and go("cover.rollo", "position", 98)[1]["bestaetigt"]
    fake.mode = ""
    assert go("light.erfunden", "an") == (404, {"text": "Dieses Gerät ist nicht freigegeben."}) and set(go("light.sofa", "helligkeit", 0)[1]) == {"text"}
    assert set(A("POST", "geraet", body={"id": "light.sofa", "aktion": "an"})[1]) == {"text"}
    window = next(d for d in A("GET", "")[1]["geraete"] if d["id"] == "binary_sensor.fenster")
    assert window["klasse"] == "window"


def rooms(home, fake, S, A):
    """A room releases what is easy to judge; scenes only when Home Assistant names harmless parts."""
    home.registries = lambda r: None  # a late answer of the fake, which does not know this kitchen, would take the rooms away again
    for s in (state("light.k1", "on", friendly_name="Küche 1"), state("switch.k2", "on", friendly_name="Relais 7"), state("binary_sensor.k3", "off", friendly_name="Fenster K", device_class="window"),
              state("cover.k4", "closed", friendly_name="Tor K", device_class="gate", supported_features=15), state("sensor.k5", "3", friendly_name="Signal", unit_of_measurement="dB"),
              state("scene.k6", "x", friendly_name="Essen", entity_id=["light.k1"]), state("scene.k7", "x", friendly_name="Brücke"), state("scene.k8", "x", friendly_name="Kommen", entity_id=["light.k1", "cover.k4"]),
              state("scene.k9", "x", friendly_name="Skript", entity_id=["script.alles"])):
        fake.states[s["entity_id"]] = home.states[s["entity_id"]] = s
        home.rooms[s["entity_id"]] = "Küche"
    room = lambda: next(r for r in S("ha_liste")[2]["raeume"] if r["name"] == "Küche")
    before = set(home.devices)
    assert room() == {"name": "Küche", "von": 3, "an": 0} and S("ha_raum", "Küche", "an")[1] == "3 Geräte freigegeben. 6 bleiben aus und lassen sich einzeln freigeben."
    assert set(home.devices) - before == {"light.k1", "binary_sensor.k3", "scene.k6"} and room()["an"] == 3
    assert S("ha_geraet", "scene.k7", "an")[:2] == (428, "Home Assistant sagt nicht, was die Szene Brücke schaltet. Trotzdem freigeben?") and "heikel" in S("ha_geraet", "scene.k8", "an")[1] and S("ha_geraet", "scene.k9", "an")[0] == 428
    assert S("ha_geraet", "scene.k7", "an", bestaetigt=True)[0] == 200
    shown = lambda: {x["id"]: x["heikel"] for x in A("GET", "")[1]["szenen"]}
    assert shown()["scene.k6"] is shown()["scene.k7"] is False
    home.states["scene.k6"] = dict(home.states["scene.k6"], attributes={"friendly_name": "Essen", "entity_id": ["cover.k4"]})  # the owner puts the gate into it later: the apps ask from now on
    assert shown()["scene.k6"] is True
    assert S("ha_film", "light.k1", "an")[0] == 200 and S("ha_raum", "Küche", "aus")[0] == 428 and S("ha_raum", "Küche", "aus", bestaetigt=True)[1] == "4 Geräte abgewählt." and set(home.devices) == before
    assert S("ha_raum", "", "an")[0] == S("ha_raum", None, "an")[0] == S("ha_raum", "Küche", "x")[0] == 400 and S("ha_raum", "Mond", "an")[1] == "0 Geräte freigegeben."
    for e in [e for e in fake.states if e[-2:-1] == "k" and e[-1].isdigit()]:
        del fake.states[e], home.states[e]
    del home.registries


def cameras(home, fake, S, A, logs, td):
    """Off at first, one by one, only for chosen users; stills are shared, videos go through under our own number and end with the permission."""
    chef, kind, cam = "a" * 32, "b" * 32, "camera.tuer"
    get = lambda what, uid=chef, **q: A("GET", what, {k: str(v) for k, v in q.items()}, uid=uid, admin=uid == chef)
    live = lambda uid=chef, eid=cam: A("POST", "live", body={"id": eid}, uid=uid, admin=uid == chef)
    fake.states[cam] = home.states[cam] = state(cam, "idle", friendly_name="Türkamera", supported_features=2, access_token="kameratoken")
    fake.states["camera.hof"] = home.states["camera.hof"] = state("camera.hof", "idle", friendly_name="Hofkamera", access_token="kameratoken")
    fake.got.clear()
    ring = lambda: [m for m in get("meldungen", seit=0)[1]["meldungen"] if m["art"] == "klingel"][0]
    assert cam not in home.devices and get("")[1]["kameras"] == [] and get("kamera", id=cam)[0] == get("kamera")[0] == live()[0] == live(eid=None)[0] == live(eid=["x"])[0] == 404 and not fake.got and "kamera" not in ring()
    assert S("ha_kam_nutzer", cam, {"nutzer": chef, "an": True})[0] == 409 and S("ha_kam", "camera.erfunden", "an")[0] == S("ha_kam", "light.sofa", "an")[0] == S("ha_kam", None, "aus")[0] == 404
    assert S("ha_kam", cam, "an")[0] == S("ha_kam", "camera.hof", "an")[0] == 200 and get("kamera", id=cam)[0] == 404, "auch Administratoren erst nach Auswahl"
    for bad in (None, {"nutzer": chef}, {"nutzer": "x", "an": True}, {"nutzer": chef, "an": 1.5}):
        assert S("ha_kam_nutzer", cam, bad)[0] == 400, bad
    assert S("ha_nutzer", kind, "an")[0] == 200
    for c, u in ((cam, chef), ("camera.hof", chef), (cam, kind)):
        assert S("ha_kam_nutzer", c, {"nutzer": u, "an": True})[0] == 200
    assert [k["name"] for k in get("")[1]["kameras"]] == ["Hofkamera", "Türkamera"] and get("", kind)[1]["kameras"] == [{"id": cam, "name": "Türkamera", "raum": "", "erreichbar": True}] and get("kamera", kind, id="camera.hof")[0] == 404
    assert ring()["kamera"] == cam and H.Home(td, logs.append, None, lambda k: True, home.load, home.save).cams == home.cams

    # stills: one question for all who look at once
    out = []
    many = [threading.Thread(target=lambda: out.append(get("kamera", id=cam))) for _ in range(6)]
    [t.start() for t in many], [t.join() for t in many]
    assert out == [(200, ("image/jpeg", picture("/api/camera_proxy/" + cam)))] * 6 and fake.got == [("/api/camera_proxy/" + cam, "width=640&height=360")], fake.got
    assert get("kamera", id=cam, live=1)[0] == 200 and fake.got[-1][1] == "width=1280&height=720"
    home.stills.clear()
    fake.mode = "html"
    n = len(fake.got)
    assert get("kamera", id=cam)[0] == get("kamera", id=cam)[0] == 503 and len(fake.got) == n + 1, "eine stumme Kamera wird kurz in Ruhe gelassen"
    fake.mode = ""
    home.stills.clear()
    fake.slow, held = threading.Event(), home.eyes  # hanging cameras do not keep the lamps waiting
    home.eyes = threading.BoundedSemaphore(1)
    hang = threading.Thread(target=lambda: get("kamera", id=cam))
    hang.start()
    until(lambda: home.eyes._value == 0)
    assert A("POST", "geraet", body={"id": "light.sofa", "aktion": "an"})[0] == 200
    fake.slow.set()
    hang.join()
    fake.slow, home.eyes = None, held

    # video
    assert live(eid="camera.hof") == (200, {"art": "bilder", "takt": 1})
    code, v = live()
    assert code == 200 and v["art"] == "video" and v["liste"] == f"/api/zuhause/live/{v['nr']}/master_playlist.m3u8" and v["sekunden"] == 600
    part = lambda name, uid=chef, nr=None, **q: get(f"live/{nr or v['nr']}/{name}", uid, **q)
    assert part("master_playlist.m3u8")[1][0] == "application/vnd.apple.mpegurl" and b"init.mp4" in part("playlist.m3u8", _HLS_msn=7, _HLS_part=1, token="x")[1][1] and fake.got[-1][1] == "_HLS_msn=7&_HLS_part=1"
    assert H.shape(b"#EXTM3U\n#EXT-X-KEY:URI=\"http://a.b/c\"\nhttp://10.0.0.9/abcdefabcdefabcdef\n") == "#EXTM3U #EXT-X-KEY http://x.x.x.x/x"
    assert part("init.mp4") == (200, ("video/mp4", b"ftyp")) and part("segment/6.m4s")[1][1] == b"m" * 1000 and part("segment/7.0.m4s")[0] == 200 and part("segment/9.m4s")[0] == 503
    n = len(fake.got)
    for bad in ("../states", "segment/../../../states", "segment/6.m4s?x", "segment/x.m4s", "init.mp4/x", "%2e%2e/init.mp4", ""):
        assert part(bad)[0] == 404, bad
    assert part("init.mp4", kind)[0] == part("init.mp4", nr="0" * 32)[0] == 404 and len(fake.got) == n
    good = fake.video["playlist.m3u8"]
    for bad in (b"#EXTM3U\nhttp://10.0.0.9/x.m4s\n", b'#EXTM3U\n#EXT-X-MAP:URI="/api/states"\n', b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="http://x/k"\n', b"\xff\xfe", b"<html>"):
        fake.video["playlist.m3u8"] = bad
        assert part("playlist.m3u8")[0] == 503, bad
    fake.video["playlist.m3u8"] = good
    second = live()[1]["nr"]
    third = live()[1]["nr"]
    assert set(home.live) == {second, third} and part("init.mp4")[0] == 404, "das älteste eigene macht Platz"
    home.LIVE_ALL = 2
    assert live(kind)[0] == 429
    assert A("POST", f"live/{third}/ende", body={}, uid=kind, admin=False)[0] == 200 and third in home.live, "nur das eigene"
    assert A("POST", f"live/{third}/ende", body={})[0] == 200 and third not in home.live
    code, theirs = live(kind)
    assert code == 200 and part("init.mp4", kind, theirs["nr"])[0] == 200
    S("ha_kam_nutzer", cam, {"nutzer": kind, "an": False})
    assert part("init.mp4", kind, theirs["nr"])[0] == 404 and theirs["nr"] not in home.live, "Haken weg: das laufende Bild endet"
    for field, value in (("bis", 0), ("zuletzt", 0), ("bytes", home.LIVE_BYTES)):
        nr = live()[1]["nr"]
        assert part("init.mp4", nr=nr)[0] == 200
        home.live[nr][field] = value
        assert part("init.mp4", nr=nr)[0] == 404, field
    for url in (None, "http://10.0.0.9/api/hls/" + HLS + "/master_playlist.m3u8", "/api/hls/../states", 5):
        fake.stream = url
        assert live() == (200, {"art": "bilder", "takt": 1}), url
    assert any("kein Livebild" in x for x in logs) and not [x for x in logs if "amera." in x or "Türkamera" in x or "Hofkamera" in x]
    S("ha_kam_nutzer", cam, {"nutzer": kind, "an": True})
    S("ha_nutzer", kind, "aus")
    assert home.cams[cam] == [chef] and get("kamera", kind, id=cam)[0] == 403
    assert S("ha_kam", cam, "aus")[0] == 200 and get("kamera", id=cam)[0] == 404 and not [k for k in home.stills if k[0] == cam] and "kamera" not in ring()
    assert not [f for f in os.listdir(td) if open(os.path.join(td, f), "rb").read(2) == b"\xff\xd8"], "keine Bilder auf der Platte"


def film(home, fake, on, sessions, S, load):
    """Start, pause, on, end; hands off what somebody else switched; restart, outages and yesterday's state."""
    now = [time.time()]
    lamp = lambda e="light.sofa": H.level(home.states[e])

    def tick(seconds=3):
        now[0] += seconds
        n = len(fake.calls)
        home.stir.clear()
        home.film_tick(now[0])
        concurrent.futures.wait([f for l in list(home.flying.values()) for f in l])
        for c in told(fake.calls[n:]):  # the change comes back over the WebSocket
            if fake.mode != "taub":
                e = c[1]["entity_id"]
                until(lambda e=e: home.states[e] is not None and home.states[e]["state"] == fake.states[e]["state"] and H.level(home.states[e]) == H.level(fake.states[e]))
        return len(told(fake.calls[n:]))

    def user(e, value, **a):
        fake.set(e, value, **a)
        until(lambda: (home.states[e] or {}).get("attributes") == fake.states[e]["attributes"] and home.states[e]["state"] == value)

    def play(kind="Movie", paused=False, device="tv", item="1"):
        sessions[:] = [{"DeviceId": device, "NowPlayingItem": {"Type": kind, "Id": item}, "PlayState": {"IsPaused": paused}}]
    user("light.sofa", "on", brightness=204)
    user("light.flur", "on")
    for e in ("light.sofa", "light.flur", "light.aus"):
        assert S("ha_film", e, "an")[0] == 200, (e, S("ha_film", e, "an"))
    assert S("ha_film", "climate.bad", "an")[0] == S("ha_film_werte", None, {"geraet": "tv", "hell": -1, "pause": 40})[0] == 400
    assert S("ha_film_werte", None, {"geraet": "tv", "hell": 10, "pause": 40})[0] == 200
    play()
    assert tick() == 0, "Schalter aus: nichts passiert"
    on.add("ha_filmlicht")
    for other in (("Audio",), ("Trailer",), ("Movie", False, "handy"), ("Movie", True)):
        play(*other)
        assert tick() == 0 and not home.running
    play()
    assert tick() == 3 and lamp() == lamp("light.aus") == 10 and lamp("light.flur") == 0, "auch die ausgeschaltete geht an"
    assert load(home.film_file, {})["lampen"]["light.aus"]["vorher"] == 0 and load(home.film_file, {})["lampen"]["light.sofa"]["vorher"] == 80 and tick() == 0
    play(paused=True)
    assert tick() == 3 and lamp() == lamp("light.aus") == 40 and lamp("light.flur") == 100
    play()
    tick()
    assert lamp() == 10 and tick() == 0
    sessions[:] = ["weg"]  # Jellyfin does not answer: no end
    assert tick(60) == 0 and home.running
    play()
    tick()
    home.running = load(home.film_file, None)  # the service starts again in the middle of the film
    assert tick() == 0 and home.running["lampen"]["light.sofa"]["vorher"] == 80
    sessions[:] = []
    assert tick() == 0 and lamp() == 10, "kurze Lücke zwischen zwei Folgen"
    play("Episode", item="2")
    assert tick() == 0
    sessions[:] = []
    tick()
    tick(20)
    assert lamp() == 80 and lamp("light.flur") == 100 and lamp("light.aus") == 0
    tick()
    assert not home.running and not os.path.exists(home.film_file)

    user("light.flur", "off")  # what cannot be dimmed does not come on, neither in the film nor in the pause; 0 % stays dark
    home.film["hell"] = 0
    play()
    assert tick() == 1 and lamp() == lamp("light.aus") == lamp("light.flur") == 0 and tick() == 0
    play(paused=True)
    tick(), tick()
    assert lamp("light.aus") == 40 and lamp("light.flur") == 0
    user("light.aus", "off")  # switched off by hand: stays off
    tick()
    play()
    tick()
    play(paused=True)
    tick()
    assert lamp("light.aus") == 0 and "light.aus" not in home.running["lampen"]
    sessions[:] = []
    tick(), tick(20), tick()
    assert lamp() == 80 and lamp("light.aus") == 0 and not home.running
    home.film["hell"] = 10
    user("light.flur", "on")
    S("ha_film", "light.aus", "aus")

    play()  # somebody makes it brighter during the film: theirs from now on
    tick(), tick()
    user("light.sofa", "on", brightness=153)
    tick()
    play(paused=True)
    tick()
    assert lamp() == 60 and lamp("light.flur") == 100
    sessions[:] = []
    tick(), tick(20), tick()
    assert lamp() == 60 and not home.running

    play()  # a lamp without power is not a change; one that cannot go that low is fine as it is
    tick(), tick()
    user("light.sofa", "unavailable")
    assert tick() == 0 and "light.sofa" in home.running["lampen"]
    user("light.sofa", "on", brightness=26)
    fake.mode = "taub"
    play(paused=True)
    assert tick() == 2 and tick() == 0 and tick(9) == 2, "verlorener Befehl wird wiederholt"
    fake.mode = ""
    on.discard("ha_filmlicht")  # switched off in the middle: the light comes back
    tick(9), tick(), tick()
    assert lamp() == 60 and lamp("light.flur") == 100 and not home.running, (lamp(), home.running)
    on.add("ha_filmlicht")

    film_fade(home, fake, sessions, tick, user, play, now, S)

    play(item="3")
    tick(), tick()
    sessions[:] = []
    assert tick(3 * 3600) == 0 and lamp() == 10 and not home.running, "alter Stand: nachts geht kein Licht an"


def film_fade(home, fake, sessions, tick, user, play, now, S):
    """Its own word goes before Jellyfin; all start together in one colour; steps for lamps that cannot fade; nobody's hand where there was none."""
    def cue(stand, item="7", device="tv", **more):
        code, out = home.answer("POST", ["filmlicht", "zuruf"], {}, json.dumps(dict({"stand": stand, "film": item}, **more)).encode(), "a" * 32, True, device)
        if home.cue:
            home.cue["um"] = now[0]  # the clock of this test
        return code, out

    def since(n):
        return fake.calls[n:]
    level = lambda e: H.level(fake.states[e])  # noqa: E731
    both = ("light.sofa", "light.regal")
    modes = dict(supported_color_modes=["hs", "color_temp"], supported_features=0, min_color_temp_kelvin=2000, max_color_temp_kelvin=6500)
    user("light.sofa", "on", brightness=204, color_mode="hs", hs_color=[32, 100], rgb_color=[255, 136, 0], **modes)
    user("light.regal", "unavailable", **modes)
    user("light.aus", "off", supported_color_modes=["rgb"], supported_features=32)
    home.devices.setdefault("light.regal", {})
    for e in ("light.regal", "light.aus"):
        assert S("ha_film", e, "an")[0] == 200, (e, S("ha_film", e, "an"))
    sessions[:] = []
    assert cue("film", device="handy") == (200, {"dabei": False}) and not home.cue, "nur das gewählte Gerät"
    assert cue("film", item="../x")[0] == cue("los")[0] == home.answer("POST", ["filmlicht", "zuruf"], {}, b"[]", "a" * 32, True, "tv")[0] == 400
    home.stir.clear()
    assert cue("film", item="f1")[0] == 200 and not home.cue and not home.stir.is_set(), "ein Trailer ist kein Film"
    assert cue("film") == (200, {"dabei": True}) and home.stir.is_set()
    home.stir.clear()
    n = len(fake.calls)
    tick()  # Jellyfin does not know of a film yet
    sofa = [b for _, b in since(n) if b["entity_id"] == "light.sofa"]
    assert home.running and level("light.sofa") == 10 and 2 < len(sofa) <= 6 and sofa[0]["color_temp_kelvin"] == 2700 and "transition" not in sofa[0], sofa
    assert [b["brightness_pct"] for b in sofa] == sorted((b["brightness_pct"] for b in sofa), reverse=True) and all("color_temp_kelvin" not in b for b in sofa[1:])
    aus = [b for _, b in since(n) if b["entity_id"] == "light.aus"]
    assert aus == [{"entity_id": "light.aus", "brightness_pct": 10, "rgb_color": [255, 167, 87], "transition": 1.5}], "Farbe und Helligkeit in einem Aufruf"
    play(item="7", paused=True)  # Jellyfin is late in both directions
    cue("film")
    assert tick(1) == 0 and home.running["phase"] == "film"
    play(item="7")
    user("light.regal", "on", brightness=128, color_mode="color_temp", color_temp_kelvin=4000)  # has power again: comes in
    tick()
    assert level("light.regal") == 10 and fake.states["light.regal"]["attributes"]["color_temp_kelvin"] == 2700
    user("light.regal", "on", brightness=255)  # flashes up as it was: not a hand, it is told again
    tick(2), tick(3)
    user("light.regal", "on", brightness=26)
    tick(), tick()
    assert "light.regal" in home.running["lampen"]

    n = len(fake.calls)
    cue("pause")
    tick()
    assert any(b["entity_id"] == list(both) for _, b in since(n)) and level("light.sofa") == level("light.regal") == level("light.aus") == 40, "gleiche Ziele in einem Aufruf"
    play(item="7", paused=True)
    tick(9)
    threading.Timer(.3, lambda: cue("film")).start()  # the next press in the middle of a fade
    home.stir.clear()
    play(item="7")
    home.cue = None
    home.film["hell"] = 1
    n, t = len(fake.calls), time.monotonic()
    home.film_tick(now[0])
    assert time.monotonic() - t < 1 and home.running["lampen"]["light.sofa"]["mal"] == 0, "bricht sofort ab"
    until(lambda: home.cue)
    home.stir.clear()
    was = home.running["lampen"]["light.sofa"]["jetzt"]
    n = len(fake.calls)
    tick(.1)
    way = [b["brightness_pct"] for _, b in since(n) if "light.sofa" in b["entity_id"]]
    assert 1 < was < 40 and way[0] < was and way[-1] == 1, (was, way)
    home.film["hell"] = 10
    tick(9), tick(9)

    serve, when, free = fake.serve, [], threading.Event()  # one lamp answers late: neither the others nor the next press wait for it

    def slow(service, body):
        for e in body["entity_id"] if isinstance(body["entity_id"], list) else [body["entity_id"]]:
            if e == "light.regal":
                free.wait(5)
            when.append((e, body.get("brightness_pct"), time.monotonic()))
            serve(service, dict(body, entity_id=e))
    fake.serve = slow
    home.stir.clear()
    threading.Timer(.5, lambda: cue("film")).start()
    now[0] += 30
    cue("pause"), home.stir.clear()
    play(item="7")
    home.film_tick(now[0])
    until(lambda: home.cue["stand"] == "film")
    pressed = time.monotonic()
    home.stir.clear()
    threading.Thread(target=home.film_tick, args=(now[0],)).start()
    until(lambda: any(e == "light.aus" and v == 10 and x >= pressed for e, v, x in when))
    assert time.monotonic() - pressed < .3 and not free.is_set() and len(home.flying["light.regal"]) <= 4, "eine träge Lampe hält die anderen auf"
    free.set()
    time.sleep(1.8)
    fake.serve = serve
    tick(9), tick(9), tick(9)
    assert level("light.sofa") == level("light.regal") == level("light.aus") == 10, [fake.states[e] for e in both]

    assert home.answer("POST", ["filmlicht"], {}, b'{"farbe": "rot"}', "a" * 32, True, "tv")[0] == 400
    assert home.answer("POST", ["filmlicht"], {}, b'{"farbe": "#5fd38a"}', "a" * 32, True, "tv")[1]["farbe"] == "#5fd38a" and home.film["hell"] == 10
    n = len(fake.calls)
    tick()
    assert all(b["rgb_color"] == [0x5f, 0xd3, 0x8a] for _, b in since(n) if "rgb_color" in b) and len({e for _, b in told(since(n)) for e in [b["entity_id"]]}) == 3
    home.film["farbe"] = "warm"
    tick(9), tick(9)
    home.running = json.loads(json.dumps(home.running))  # a restart
    cue("ende")
    play(item="7")  # Jellyfin still shows it
    tick()
    a = [fake.states[e]["attributes"] for e in both]
    assert level("light.sofa") == 80 and a[0]["hs_color"] == [32, 100] and level("light.regal") == 50 and a[1]["color_temp_kelvin"] == 4000 and level("light.aus") == 0, "Farbe und Helligkeit wie vorher"
    assert tick(5) == 0 and tick(9) == 0 and not home.running
    sessions[:] = []
    assert tick(61) == 0

    cue("film", item="8")  # somebody gives it another colour by hand: theirs
    tick()
    play(item="8")
    tick(9)
    tick()
    user("light.sofa", "on", rgb_color=[0, 0, 255], hs_color=[240, 100], color_mode="hs")
    tick()
    assert "light.sofa" not in home.running["lampen"]
    cue("ende", item="8")
    sessions[:] = []
    tick(), tick(5)
    assert fake.states["light.sofa"]["attributes"]["rgb_color"] == [0, 0, 255] and not home.running
    home.cue, home.film["farbe"] = None, "warm"
    for e in ("light.regal", "light.aus"):
        S("ha_film", e, "aus")
    del home.devices["light.regal"]
    user("light.aus", "off", supported_color_modes=["brightness"])
    user("light.regal", "on", brightness=128, supported_color_modes=["rgb", "color_temp"], color_mode="color_temp", color_temp_kelvin=2700, rgb_color=[255, 167, 87])
    user("light.sofa", "on", brightness=153, color_mode="hs", hs_color=[32, 100], rgb_color=[255, 136, 0], supported_features=32)


def film_app(home, fake, on, sessions, S, load):
    """GET/POST /api/zuhause/filmlicht, and a change in the middle of a film."""
    now, kid = [time.time() + 90000], "b" * 32

    def P(device="tv", uid="a" * 32, admin=True, **d):
        return home.answer("POST", ["filmlicht"], {}, json.dumps(d).encode(), uid, admin, device)

    def G(device="tv", uid="a" * 32, admin=True):
        return home.answer("GET", ["filmlicht"], {}, b"", uid, admin, device)
    lamp = lambda e="light.sofa": H.level(fake.states[e])  # noqa: E731

    def tick(seconds=3):
        now[0] += seconds
        n = len(fake.calls)
        home.stir.clear()
        home.film_tick(now[0])
        concurrent.futures.wait([f for l in list(home.flying.values()) for f in l])
        for c in told(fake.calls[n:]):
            if fake.mode != "taub":
                until(lambda e=c[1]["entity_id"]: H.level(home.states[e]) == H.level(fake.states[e]))
        return [(c[1]["entity_id"], c[1].get("brightness_pct", 0)) for c in told(fake.calls[n:])]

    def user(e, value, **a):
        fake.set(e, value, **a)
        until(lambda: H.level(home.states[e]) == H.level(fake.states[e]))
    fake.mode, home.running, sessions[:] = "", None, []
    for e in [e for e, p in home.devices.items() if p.get("film")]:
        S("ha_film", e, "aus")
    for e in ("light.sofa", "light.flur"):
        S("ha_geraet", e, "an")
    home.film, home.turn = {"geraet": "", "hell": 10, "pause": 40, "farbe": "warm"}, lambda k, v: ((on.add if v == "an" else on.discard)(k), (200, v))[1]
    on.discard("ha_filmlicht")
    home.users = []
    assert G(uid=kid, admin=False)[0] == P(uid=kid, admin=False, an=True)[0] == 403
    S("ha_nutzer", kid, "an")
    v = G(uid=kid, admin=False)[1]
    assert (v["an"], v["geraet"], v["hier"], v["hell"], v["pause"], v["geraete"]) == (False, "", False, 10, 40, []) and not any(d["an"] for d in v["lampen"])
    assert {d["id"] for d in v["lampen"]} <= set(home.devices) and all(H.filmable(d["id"], home.shown(d["id"])["heikel"]) for d in v["lampen"]) and set(v["lampen"][0]) == {"id", "name", "raum", "erreichbar", "an"}
    assert G("handy")[1]["geraete"] == [{"id": "tv", "name": "Fernseher · Fire Free Player"}] and G()[1]["geraete"] == []
    free = next(e for e in home.states if e not in home.devices)
    assert P(lampe=free, dabei=True) == P(lampe="light.gibtsnicht", dabei=True) == (404, {"text": "Dieses Gerät ist nicht freigegeben."})
    fake.states["switch.hoftor9"] = home.states["switch.hoftor9"] = state("switch.hoftor9", "off", friendly_name="Hoftor")
    home.devices["switch.hoftor9"] = {}
    assert P(lampe="switch.hoftor9", dabei=True)[0] == 400 and "switch.hoftor9" not in {d["id"] for d in G()[1]["lampen"]}
    before = json.dumps([home.film, home.devices])
    for bad in ({}, {"x": 1}, {"an": 1}, {"an": "an"}, {"lampe": "light.sofa"}, {"dabei": True}, {"lampe": ["light.sofa"], "dabei": True}, {"hell": True}, {"hell": 101}, {"pause": -1}, {"hell": "5"}, {"geraet": "fremd"}, {"geraet": 5}, {"geraet": []}, {"lampe": "light.sofa", "dabei": True, "hell": 999}):
        assert P(**bad)[0] in (400, 404), bad
    assert home.answer("POST", ["filmlicht"], {}, b"[1]", "a" * 32, True, "tv")[0] == home.answer("POST", ["filmlicht"], {}, b"{", "a" * 32, True, "tv")[0] == 400
    assert P(an=True)[0] == 409 and json.dumps([home.film, home.devices]) == before and "ha_filmlicht" not in on
    code, v = P(uid=kid, admin=False, an=True, geraet="")
    assert v["hinweis"] == "Geht an, sobald ein Film läuft." and code == 200 and v["an"] and v["hier"] and home.film["geraet"] == "tv" and "geraete" not in v
    assert G("handy", kid, False)[1]["geraete"] == [{"id": "tv", "name": "Fernseher · Fire Free Player"}] and not G("handy")[1]["hier"]
    assert P("handy", geraet="")[1]["hier"] and home.film["geraet"] == "handy" and P("handy", geraet="tv")[1]["geraet"] == "tv"
    assert P(lampe="light.sofa", dabei=True)[1]["text"] == "Gespeichert." and [d["id"] for d in G()[1]["lampen"] if d["an"]] == ["light.sofa"]
    assert [r["id"] for r in home.listing()[2]["geraete"] if r["film"]] == ["light.sofa"] and load(home.choice_file, {})["film"] == home.film
    assert (P(hell=60)[1]["pause"], P(pause=30)[1]["hell"], P(hell=10)[1]["pause"], P(pause=40)[1]["hell"]) == (60, 30, 30, 10)

    user("light.sofa", "on", brightness=204)
    user("light.flur", "on")
    sessions[:] = [{"DeviceId": "tv", "NowPlayingItem": {"Type": "Movie", "Id": "1"}, "PlayState": {}}]
    assert tick() == [("light.sofa", 10)] and tick() == []
    P(hell=30)
    assert tick() == [("light.sofa", 30)]  # at once
    assert tick() == []
    P(pause=50)
    assert tick() == [], "Regler Pause ändert den laufenden Film nicht"
    P(lampe="light.flur", dabei=True)
    assert tick() == [("light.flur", 0)] and tick() == []
    P(lampe="light.sofa", dabei=False)
    assert tick() == [("light.sofa", 80)] and tick() == [] and set(home.running["lampen"]) == {"light.flur"}, "abgewählt: wie vorher"
    P(lampe="light.sofa", dabei=True)
    assert tick() == [("light.sofa", 30)] and tick() == []

    fake.mode = "taub"  # two changes in one fade: late reports of the first way are nobody's hand
    P(hell=70)
    assert tick() == [("light.sofa", 70)]
    P(hell=5)
    assert tick(1) == [("light.sofa", 5)]
    user("light.sofa", "on", brightness=round(70 * 2.55))
    assert tick(1) == [] and "light.sofa" in home.running["lampen"]
    user("light.sofa", "on", brightness=round(5 * 2.55))
    assert tick(1) == [] and tick(9) == [] and home.running["lampen"]["light.sofa"]["da"]
    P(hell=70)
    assert tick() == [("light.sofa", 70)]
    user("light.sofa", "on", brightness=round(40 * 2.55))  # on its way, just where the slider goes next
    P(hell=40)
    assert tick(1) == [("light.sofa", 40)], "sonst läuft sie weiter bis 70"
    user("light.sofa", "on", brightness=round(40 * 2.55))
    tick(9)
    for v in (5, 30, 50):  # three in a row, and the lamp tells of the first one late
        P(hell=v)
        assert tick(1) == [("light.sofa", v)]
    user("light.sofa", "on", brightness=round(5 * 2.55))
    tick(1)
    assert "light.sofa" in home.running["lampen"], "der eigene Weg ist keine fremde Hand"
    user("light.sofa", "on", brightness=round(50 * 2.55))
    tick(9), tick(9)
    P(hell=10)
    tick()
    user("light.sofa", "on", brightness=26)  # says "there" at once, really it is still on its way
    tick(4)
    P(hell=20)
    tick(1)
    user("light.sofa", "on", brightness=round(35 * 2.55))
    tick(1)
    assert "light.sofa" in home.running["lampen"]
    user("light.sofa", "on", brightness=51)
    tick(9), tick(9)
    fake.mode = ""

    user("light.sofa", "on", brightness=128)  # by hand: no slider brings it back into the film
    tick()
    P(hell=15)
    assert tick() == [] and "light.sofa" not in home.running["lampen"]
    home.running["lampen"].clear()  # as "Gute Nacht" does
    P(hell=25)
    assert tick() == []
    sessions[:] = []
    tick(20), tick(), tick()
    assert not home.running and lamp() == 50

    user("light.sofa", "on", brightness=204)  # a run from before this version goes on
    P(lampe="light.flur", dabei=False)
    sessions[:] = [{"DeviceId": "tv", "NowPlayingItem": {"Type": "Movie", "Id": "1"}, "PlayState": {}}]
    home.running = {"phase": "film", "zuletzt": now[0], "gesichert": now[0], "film": "1", "seit": now[0], "lampen": {"light.sofa": {"vorher": 90, "dimmbar": True, "von": 90, "ziel": 80, "da": True, "mal": 1, "um": 0}}}
    assert tick() == []
    P(an=False)
    assert tick() == [("light.sofa", 90)] and "ha_filmlicht" not in on
    tick(9), tick()
    assert not home.running
    sessions[:] = ["weg"]
    assert G("handy")[0] == 200
    home.turn = None
    assert P(an=True)[0] == 409
    home.stir.clear()
    P(hell=12)
    assert home.stir.is_set()
    del home.devices["switch.hoftor9"]
    S("ha_film_werte", None, {"geraet": "tv", "hell": 10, "pause": 40})
    on.add("ha_filmlicht")


def music(home, fake, on, sessions, S, load):
    """Colours in, old colours back; who switches wins; the film goes first."""
    now, rgb = [time.time()], lambda e: H.rgb(home.states[e])
    both = ("light.sofa", "light.regal")

    def send(*c, device="tv"):
        code = home.answer("POST", ["musiklicht"], {}, json.dumps({"farben": list(c)}).encode(), "a" * 32, True, device)[0]
        home.colored = now[0]
        return code

    def tick(seconds=3):
        now[0] += seconds
        n = len(fake.calls)
        home.stir.clear()
        home.film_tick(now[0])
        concurrent.futures.wait([f for l in list(home.flying.values()) for f in l])
        home.music_tick(now[0])
        until(lambda: all(home.states[e] == fake.states[e] for e in home.states))
        return fake.calls[n:]

    def user(e, value, **a):
        fake.set(e, value, **a)
        until(lambda: home.states[e] == fake.states[e])

    def play(kind="Audio", paused=False, device="tv"):
        sessions[:] = [{"DeviceId": device, "NowPlayingItem": {"Type": kind, "Id": "m"}, "PlayState": {"IsPaused": paused}}]
    for e in ("light.regal", "light.aus"):
        S("ha_geraet", e, "an")
    assert S("ha_musik", "light.aus", "an")[0] == S("ha_musik", "climate.bad", "an")[0] == S("ha_musik_geraet", None, 5)[0] == 400
    assert S("ha_musik", "light.sofa", "an")[0] == S("ha_musik", "light.regal", "an")[0] == S("ha_musik_geraet", None, "tv")[0] == 200
    play()
    assert send("#ff0000") == 409 and not tick(), "Schalter aus"
    on.add("ha_musiklicht")
    assert send("#ff0000", device="handy") == send("#ff0000", device="") == 409 and home.apps("tv")["musiklicht"] and not home.apps("handy")["musiklicht"]
    for bad in (["rot"], ["#ff0000"] * 4, [5], [["#ff0000"]]):
        assert send(*bad) == 400
    for bad in (b"[", b"[]", b"{}", b'{"farben": "#ff0000"}'):
        assert home.answer("POST", ["musiklicht"], {}, bad, "a" * 32, True, "tv")[0] == 400
    assert home.answer("POST", ["musiklicht"], {}, b"{}", "b" * 32, False, "tv")[0] == home.answer("POST", ["gutenacht"], {}, b"{}", "b" * 32, False, "tv")[0] == 403
    user("light.sofa", "on", brightness=204, color_mode="hs", hs_color=[32, 100], rgb_color=[255, 136, 0])
    before = {e: dict(fake.states[e]["attributes"]) for e in both}
    assert send("#800000", "#0000ff") == 200
    calls = tick()
    assert calls == [("light/turn_on", {"entity_id": e, "rgb_color": c, "transition": 2}) for e, c in zip(sorted(both, reverse=True), ([255, 0, 0], [0, 0, 255]))], calls
    assert load(home.tune_file, {})["lampen"]["light.regal"]["vorher"] == {"color_temp_kelvin": 2700} and "brightness" not in repr(calls)
    send("#00ff00")
    assert not tick(1) and not tick(1) and len(tick(4)) == 2 and rgb("light.sofa") == [5, 255, 5], "höchstens alle 5 Sekunden"
    assert not tick(9) and not tick()
    home.tune = load(home.tune_file, None)  # the daily restart in the middle of a song: at most the same colour again
    assert all(c[1]["rgb_color"] == [0, 255, 0] for c in tick(9)) and not tick(9)
    play(paused=True)
    assert not tick() and len(tick(20)) == 2 and not home.tune and not os.path.exists(home.tune_file)
    assert all(fake.states[e]["attributes"][k] == before[e][k] for e in both for k in ("color_mode", "rgb_color", "brightness"))
    play()  # goes on after the pause with the last colours
    assert len(tick()) == 2
    tick(9)
    user("light.regal", "on", rgb_color=[250, 250, 0])  # theirs now
    user("light.sofa", "off")
    send("#ff00ff")
    assert not tick(9) and "light.regal" not in home.tune["lampen"]
    user("light.sofa", "on")  # comes back in its own colour
    assert [c[1].get("hs_color") for c in tick()] == [[32, 100]]
    send()
    tick()
    assert not home.tune and rgb("light.regal") == [250, 250, 0]
    send("#ff0000")
    assert len(tick()) == 2
    sessions[:] = ["weg"]
    assert not tick(60) and home.tune, "Jellyfin weg ist kein Ende"
    play("Movie")  # first the colours back, then the dimming
    calls = tick()
    assert len(calls) == 2 and not any("brightness_pct" in c[1] or "rgb_color" in c[1] and c[1]["rgb_color"] == [255, 0, 0] for c in calls) and not home.running, calls
    calls = tick()
    assert home.running and any(c[1].get("brightness_pct") == 10 for c in calls)
    play()
    send("#ff0000")
    assert not [c for c in tick() if "rgb_color" in c[1]], "Filmlicht läuft noch"
    sessions[:] = []
    tick(20), tick(), tick(9)
    assert not home.running and not home.tune
    tick(40)
    play()
    assert not tick() and home.colors == [], "alte Farben gelten nicht für die nächste Musik"


def night(home, fake, on, sessions, S, A):
    """Only turn_off, only what was chosen and is on; neither film nor music brings it back."""
    go = lambda: A("POST", "gutenacht")
    assert go()[0] == 409
    assert S("ha_nacht", "climate.bad", "an")[0] == S("ha_nacht", "cover.auto", "an")[0] == S("ha_nacht", "lock.haus", "an")[0] == 400
    for e in ("light.sofa", "light.regal", "light.aus", "switch.fern"):
        assert S("ha_nacht", e, "an")[0] == 200
    for e in ("light.sofa", "light.regal", "light.flur"):
        fake.set(e, "on")
    until(lambda: all(home.states[e]["state"] == "on" for e in ("light.sofa", "light.regal", "light.flur")))
    colour, now = fake.states["light.regal"]["attributes"]["rgb_color"], time.time()
    sessions[:] = [{"DeviceId": "tv", "NowPlayingItem": {"Type": "Audio"}}]
    assert home.answer("POST", ["musiklicht"], {}, b'{"farben": ["#0000ff"]}', "a" * 32, True, "tv")[0] == 200
    home.music_tick(now)
    until(lambda: H.rgb(home.states["light.regal"]) == [5, 5, 255])
    n = len(fake.calls)
    assert go() == (200, {"text": "2 Geräte ausgeschaltet. 1 Gerät hat nicht reagiert.", "aus": 2, "fehlt": 1}) and home.apps()["gutenacht"] == 4
    assert {(c[0], c[1]["entity_id"]) for c in fake.calls[n:] if c[0].endswith("turn_off")} == {("light/turn_off", "light.sofa"), ("light/turn_off", "light.regal")}
    assert fake.states["light.flur"]["state"] == "on" and fake.states["light.regal"]["attributes"]["rgb_color"] == colour and not home.tune["lampen"]
    until(lambda: home.states["light.sofa"]["state"] == home.states["light.regal"]["state"] == "off")
    assert go()[1]["aus"] == 0
    sessions[:] = []
    home.music_tick(now + 60)
    fake.set("light.sofa", "on", brightness=204)
    until(lambda: H.level(home.states["light.sofa"]) == 80)
    S("ha_film_werte", None, {"geraet": "tv", "hell": 0, "pause": 40})
    sessions[:] = [{"DeviceId": "tv", "NowPlayingItem": {"Type": "Movie", "Id": "9"}}]
    home.film_tick(now)
    until(lambda: H.level(home.states["light.sofa"]) == H.level(home.states["light.flur"]) == 0)
    assert go()[1]["aus"] == 0  # already dark for the film, and now it stays so
    sessions[:] = []
    home.film_tick(now + 20)
    home.film_tick(now + 23)
    assert fake.states["light.sofa"]["state"] == "off" and fake.states["light.flur"]["state"] == "off", "das Filmende macht nach Gute Nacht nichts mehr an"
    assert S("ha_nacht", "light.sofa", "aus")[0] == 200
    S("ha_film_werte", None, {"geraet": "tv", "hell": 10, "pause": 40})
    fake.set("light.sofa", "on", brightness=204)
    until(lambda: H.level(home.states["light.sofa"]) == 80)
    sessions[:] = [{"DeviceId": "tv", "NowPlayingItem": {"Type": "Movie", "Id": "9"}}]
    home.film_tick(now + 30)
    until(lambda: H.level(home.states["light.sofa"]) == 10)
    go()
    sessions[:] = []
    home.film_tick(now + 50)
    home.film_tick(now + 53)
    assert H.level(fake.states["light.sofa"]) == 10 and not home.running, "nur fürs Filmlicht gewählt: bleibt gedimmt"
    assert S("ha_nacht", "light.sofa", "an")[0] == 200
    fake.mode = "echo"
    fake.set("light.regal", "on")
    until(lambda: home.states["light.regal"]["state"] == "on")
    assert go()[1] == {"text": "3 Geräte haben nicht reagiert.", "aus": 0, "fehlt": 3}
    fake.mode = ""


def gate(home, fake, on, sessions, S, A):
    """A released switch "Garagentor" moves only when somebody presses its own button: no collective action touches it."""
    gate, now = "switch.relais", time.time()
    fake.states[gate] = home.states[gate] = state(gate, "on", friendly_name="Relais")
    assert S("ha_geraet", gate, "an")[0] == S("ha_film", gate, "an")[0] == S("ha_nacht", gate, "an")[0] == 200
    sessions[:] = [{"DeviceId": "tv", "NowPlayingItem": {"Type": "Movie", "Id": "g"}}]
    home.film_tick(now)  # still harmless by its name: goes off with the film
    until(lambda: home.states[gate]["state"] == "off")
    fake.set(gate, "off", friendly_name="Garagentor")  # renamed in the middle of the film, everything already chosen
    until(lambda: H.risky(gate, home.states[gate]["attributes"]))
    n = len(fake.calls)
    sessions[:] = []
    home.film_tick(now + 20)
    home.film_tick(now + 100)
    fake.set(gate, "on")
    until(lambda: home.states[gate]["state"] == "on")
    sessions[:] = [{"DeviceId": "tv", "NowPlayingItem": {"Type": "Movie", "Id": "h"}}]
    home.film_tick(now + 200)
    sessions[:] = [{"DeviceId": "tv", "NowPlayingItem": {"Type": "Audio"}}]
    home.devices[gate]["musik"] = True  # not possible on the page, but a file can say anything
    assert home.answer("POST", ["musiklicht"], {}, b'{"farben": ["#0000ff"]}', "a" * 32, True, "tv")[0] == 200
    home.film_tick(now + 300)
    home.film_tick(now + 400)
    home.music_tick(now + 400)
    A("POST", "gutenacht")
    sessions[:] = []
    home.music_tick(now + 500)
    home.music_tick(now + 600)
    assert not home.running and not home.tune
    assert gate not in [c[1]["entity_id"] for c in fake.calls[n:]] and fake.states[gate]["state"] == "on" and gate not in home.night()
    assert S("ha_film", gate, "an")[0] == S("ha_nacht", gate, "an")[0] == S("ha_musik", gate, "an")[0] == 400
    assert A("POST", "geraet", body={"id": gate, "aktion": "aus"})[0] == 200 and fake.calls[-1] == ("switch/turn_off", {"entity_id": gate})  # its own button still works
    assert next(d for d in home.apps()["geraete"] if d["id"] == gate)["heikel"]
    for name in ("Rolltor", "Hoftor", "Haustür", "Tor", "Alarm", "Schloss"):
        assert H.risky("switch.x", {"friendly_name": name}), name
    for name in ("Motor", "Ventilator", "Monitor", "Natur"):
        assert not H.risky("switch.x", {"friendly_name": name}), name
