"""Self check of homeassistant.py against a small imitation of Home Assistant (REST and WebSocket) on 127.0.0.1."""
import base64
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


def state(eid, value, **a):
    return {"entity_id": eid, "state": value, "attributes": a, "last_changed": "2026-01-01T00:00:00"}


class Fake:
    """Accepts one key; services change the states and tell every open WebSocket, like the real one."""

    def __init__(self):
        self.key, self.states, self.calls, self.lines, self.logins, self.mode, self.pings = KEY, {}, [], [], 0, "", 0
        self.lock = threading.Lock()
        for s in (state("light.sofa", "on", friendly_name="Sofa", brightness=204, supported_color_modes=["hs", "color_temp"], color_mode="hs", hs_color=[32, 100], rgb_color=[255, 136, 0]),
                  state("light.regal", "on", friendly_name="Regal", brightness=128, supported_color_modes=["rgb", "color_temp"], color_mode="color_temp", color_temp_kelvin=2700, rgb_color=[255, 167, 87]),
                  state("light.flur", "on", friendly_name="Flur Haustür", supported_color_modes=["onoff"]),
                  state("light.aus", "off", friendly_name="Ecke", supported_color_modes=["brightness"]),
                  state("switch.kaffee", "off", friendly_name="Kaffee"), state("switch.fern", "unavailable", friendly_name="Fern"),
                  state("climate.bad", "heat", friendly_name="Bad", temperature=21, current_temperature=19.5, min_temp=5, max_temp=30, supported_features=1),
                  state("cover.rollo", "open", friendly_name="Rollo", current_position=100, supported_features=15),
                  state("cover.auto", "closed", friendly_name="Auto", device_class="garage", supported_features=15),
                  state("lock.haus", "unlocked", friendly_name="Haus"), state("alarm_control_panel.a", "disarmed", friendly_name="Anlage"),
                  state("scene.nacht", "unknown", friendly_name="Gute Nacht"), state("event.ding", "unknown", friendly_name="Haustür", device_class="doorbell"),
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
                self.out(200, b"\xff\xd8bild", "text/html" if fake.mode == "html" else "image/jpeg")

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
        assert A("GET", "")[1] == {"an": True, "bereit": True, "gutenacht": 0, "musiklicht": False, "fehler": "", "geraete": [], "szenen": []}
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

        film(home, fake, on, sessions, S, load)
        music(home, fake, on, sessions, S, load)
        night(home, fake, on, sessions, S, A)
        gate(home, fake, on, sessions, S, A)

        # the line breaks and comes back; switched off means off
        for line in fake.lines:
            line.connection.shutdown(2)
        until(lambda: not home.connected)
        home.wake.set()
        until(lambda: home.connected)
        on.clear()
        until(lambda: not home.connected)
        assert A("GET", "")[1] == {"an": False, "bereit": False, "gutenacht": 0, "musiklicht": False, "fehler": "", "geraete": [], "szenen": []} and do("light.sofa", "an")[0] == A("GET", "meldungen")[0] == 503
        assert S("ha_loeschen")[0] == 200 and not os.path.exists(home.key_file)
        save(home.key_file, {"adresse": "http://127.0.0.1:9", "schluessel": KEY})  # nobody there
        try:
            home.session(home.access())
            raise AssertionError("verbunden?")
        except H.Down as e:
            assert str(e) == H.FAR and not isinstance(e, H.Refused)
        os.remove(home.key_file)
        files = "".join(open(os.path.join(td, n), encoding="utf-8").read() for n in os.listdir(td))
        for secret in (KEY, "x" * 40, "kameratoken"):
            assert secret not in repr(answers) and secret not in "\n".join(logs) and secret not in files and secret not in repr(home.view()) and secret not in repr(list(home.news))
        assert fake.url not in "\n".join(logs) + repr(home.view())
    finally:
        on.clear()
        fake.server.shutdown()
        fake.server.server_close()
        shutil.rmtree(td, ignore_errors=True)
    print("homeassistant: ok")


def film(home, fake, on, sessions, S, load):
    """Start, pause, on, end; hands off what somebody else switched; restart, outages and yesterday's state."""
    now = [time.time()]
    lamp = lambda e="light.sofa": H.level(home.states[e])

    def tick(seconds=3):
        now[0] += seconds
        n = len(fake.calls)
        home.film_tick(now[0])
        for c in fake.calls[n:]:  # the change comes back over the WebSocket
            if fake.mode != "taub":
                e = c[1]["entity_id"]
                until(lambda e=e: home.states[e] is not None and home.states[e]["state"] == fake.states[e]["state"] and H.level(home.states[e]) == H.level(fake.states[e]))
        return len(fake.calls) - n

    def user(e, value, **a):
        fake.set(e, value, **a)
        until(lambda: H.level(home.states[e]) == H.level(fake.states[e]))

    def play(kind="Movie", paused=False, device="tv", item="1"):
        sessions[:] = [{"DeviceId": device, "NowPlayingItem": {"Type": kind, "Id": item}, "PlayState": {"IsPaused": paused}}]
    user("light.sofa", "on", brightness=204)
    user("light.flur", "on")
    for e in ("light.sofa", "light.flur", "light.aus"):
        assert S("ha_film", e, "an")[0] == 200
    assert S("ha_film", "climate.bad", "an")[0] == S("ha_film_werte", None, {"geraet": "tv", "hell": -1, "pause": 40})[0] == 400
    assert S("ha_film_werte", None, {"geraet": "tv", "hell": 10, "pause": 40})[0] == 200
    play()
    assert tick() == 0, "Schalter aus: nichts passiert"
    on.add("ha_filmlicht")
    for other in (("Audio",), ("Trailer",), ("Movie", False, "handy"), ("Movie", True)):
        play(*other)
        assert tick() == 0 and not home.running
    play()
    assert tick() == 2 and lamp() == 10 and lamp("light.flur") == 0 and lamp("light.aus") == 0
    assert load(home.film_file, {})["lampen"]["light.sofa"]["vorher"] == 80 and tick() == 0
    play(paused=True)
    assert tick() == 2 and lamp() == 40 and lamp("light.flur") == 100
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

    play(item="3")
    tick(), tick()
    sessions[:] = []
    assert tick(3 * 3600) == 0 and lamp() == 10 and not home.running, "alter Stand: nachts geht kein Licht an"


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
        home.film_tick(now[0])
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
