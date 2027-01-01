"""
Party queue for the Fire Free apps (/api/party, signed in like the rest of appapi.py): somebody starts a party on the device that plays,
others add songs to its queue and can do nothing else. Only in memory; names and songs never go to a log.
"""
import collections
import ipaddress
import json
import re
import secrets
import threading
import time

ID = re.compile(r"[0-9a-f]{32}\Z")
PARTIES, SONGS, OPEN = 8, 100, 5  # parties at once, songs waiting in one, of them from one guest
IDLE = 600  # s without a word from the host: the party is over
CALLS, ADDS = 60, 10  # requests and added songs per account and minute


def outside(peer):
    """True only for a public IPv4 address that talks to the service directly. Behind a proxy everybody has the proxy's address, and a device
    at home may have a public IPv6 one: nothing is concluded from those. Forwarded headers are not read, anybody can write them."""
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.version == 4 and ip.is_global


class Party:
    def __init__(self, clock=time.monotonic):
        self.clock, self.lock, self.parties, self.calls = clock, threading.Lock(), {}, {}

    def often(self, uid, what, most):
        now = self.clock()
        for k in [k for k, t in self.calls.items() if t[-1] < now - 60]:
            del self.calls[k]
        t = self.calls.setdefault((uid, what), collections.deque(maxlen=most))
        if len(t) == most and t[0] > now - 60:
            return True
        t.append(now)
        return False

    def find(self, nr):
        now = self.clock()
        for k in [k for k, p in self.parties.items() if p["da"] < now - IDLE]:
            del self.parties[k]
        return self.parties.get(nr) if isinstance(nr, str) else None

    def answer(self, method, parts, uid, name, body, seen, peer=""):
        """parts: the path behind /api/party; seen(): ids of all songs the caller may see, None when Jellyfin cannot be asked."""
        if outside(peer):
            return 403, {"text": "Die Party geht nur zu Hause."}
        with self.lock:
            if self.often(uid, "", CALLS):
                return 429, {"text": "Zu viele Anfragen. Bitte kurz warten."}
            if method == "GET" and not parts:
                self.find(None)
                return 200, {"partys": [{"nr": k, "von": p["von"]} for k, p in self.parties.items()]}
        try:
            d = json.loads(body)
        except (ValueError, RecursionError):
            d = None
        if method != "POST" or not isinstance(d, dict):
            return 400, {"text": "JSON erwartet"}
        if not parts:
            return self.start(uid, name, seen) if d.get("an") is True else self.end(uid, d.get("nr"))
        if parts == ["lied"]:
            return self.add(uid, name, d, seen)
        if parts == ["stand"]:
            return self.stand(uid, d, seen)
        return 400, {"text": "unbekannte Anfrage"}

    def start(self, uid, name, seen):
        ids = seen()
        if ids is None:
            return 503, {"text": "Jellyfin antwortet nicht"}
        with self.lock:
            self.find(None)
            for k in [k for k, p in self.parties.items() if p["uid"] == uid]:  # one party per host: the newest device plays
                del self.parties[k]
            if len(self.parties) >= PARTIES:
                return 409, {"text": "Gerade laufen schon zu viele Partys."}
            nr = secrets.token_hex(16)
            self.parties[nr] = {"uid": uid, "von": name, "da": self.clock(), "seen": ids, "zahl": 0, "lieder": []}
            return 200, {"nr": nr}

    def end(self, uid, nr):
        with self.lock:
            p = self.find(nr)
            if p and p["uid"] == uid:
                del self.parties[nr]
        return 200, {}

    def add(self, uid, name, d, seen):
        ident = d.get("id")
        if not isinstance(ident, str) or not ID.match(ident):
            return 400, {"text": "Lied erwartet"}
        over = 410, {"text": "Die Party ist zu Ende."}
        with self.lock:
            if not self.find(d.get("nr")):
                return over
            if self.often(uid, "lied", ADDS):
                return 429, {"text": "Das ging zu schnell. Bitte kurz warten."}
        ids = seen()
        if ids is None:
            return 503, {"text": "Jellyfin antwortet nicht"}
        with self.lock:
            p = self.find(d.get("nr"))
            if not p:
                return over
            if ident not in ids or ident not in p["seen"]:
                return 403, {"text": "Dieses Lied ist nicht für alle freigegeben."}
            if any(s["id"] == ident for s in p["lieder"]):
                return 409, {"text": "Das Lied ist schon dabei."}
            if sum(s["uid"] == uid for s in p["lieder"]) >= OPEN:
                return 409, {"text": f"Du hast schon {OPEN} Lieder offen. Warte, bis eines gelaufen ist."}
            if len(p["lieder"]) >= SONGS:
                return 409, {"text": "Die Warteschlange der Party ist voll."}
            p["zahl"] += 1
            p["lieder"].append({"nr": p["zahl"], "id": ident, "uid": uid, "von": name})
            return 200, {"text": "Zur Party hinzugefügt"}

    def stand(self, uid, d, seen):
        """The host: {"nr", "bis": the last song it has, "offen": those of them that have not played yet} -> the songs after that one."""
        bis, still = d.get("bis"), d.get("offen")
        if type(bis) is not int or not isinstance(still, list) or len(still) > SONGS or not all(type(i) is int for i in still):
            return 400, {"text": "bis und offen erwartet"}
        with self.lock:
            p = self.find(d.get("nr"))
            if not p or p["uid"] != uid:
                return 410, {"text": "Die Party ist zu Ende."}
            p["da"] = self.clock()
        ids = seen()  # the host's rights may have changed since the start
        with self.lock:
            p["seen"] = p["seen"] if ids is None else ids
            p["lieder"] = [s for s in p["lieder"] if (s["nr"] in still if s["nr"] <= bis else s["id"] in p["seen"])]
            return 200, {"neu": [{k: s[k] for k in ("nr", "id", "von")} for s in p["lieder"] if s["nr"] > bis]}


def self_check():
    now, song = [1000.0], lambda i: f"{i:032x}"
    p = Party(lambda: now[0])
    allowed = {"anna": {song(i) for i in range(200)}, "ben": {song(i) for i in range(150)}, "kind": {song(i) for i in range(3)} | {song(500)}}

    def do(who, parts, d=None, method="POST", peer="192.168.1.5"):
        now[0] += 7  # nobody here is too fast, except where that is the question
        return p.answer(method, parts, who, who.title(), json.dumps(d).encode(), lambda: allowed[who], peer)

    assert do("ben", [], method="GET") == (200, {"partys": []})  # nothing is open by itself
    assert do("ben", ["lied"], {"nr": "x", "id": song(1)})[0] == 410 and do("ben", ["lied"], {"nr": None, "id": song(1)})[0] == 410
    code, out = do("anna", [], {"an": True})
    nr = out["nr"]
    assert code == 200 and do("ben", [], method="GET")[1] == {"partys": [{"nr": nr, "von": "Anna"}]}
    add = lambda who, i: do(who, ["lied"], {"nr": nr, "id": song(i)})  # noqa: E731
    stand = lambda bis, offen, who="anna": do(who, ["stand"], {"nr": nr, "bis": bis, "offen": offen})  # noqa: E731

    # both must be allowed to see it, whatever the app says
    assert add("ben", 1)[0] == 200 and add("ben", 1)[0] == 409 and add("kind", 1)[0] == 409
    assert add("kind", 7)[0] == 403 and add("kind", 500)[0] == 403 and add("ben", 180)[0] == 403
    assert add("kind", 2)[0] == 200

    # a guest can do nothing but add
    assert stand(0, [], "ben")[0] == 410 and do("ben", [], {"nr": nr})[0] == 200 and do("ben", [], method="GET")[1]["partys"]

    # an answer that got lost is given again; played and removed songs make room
    want = {"neu": [{"nr": 1, "id": song(1), "von": "Ben"}, {"nr": 2, "id": song(2), "von": "Kind"}]}
    assert stand(0, [])[1] == want and stand(0, [])[1] == want and stand(2, [1, 2])[1] == {"neu": []}
    for i in range(10, 14):
        assert add("ben", i)[0] == 200
    assert add("ben", 14)[0] == 409 and "5 Lieder" in add("ben", 14)[1]["text"]
    assert [s["nr"] for s in stand(2, [2])[1]["neu"]] == [3, 4, 5, 6] and add("ben", 14)[0] == 200

    # a song the host may no longer see does not come
    allowed["anna"] = allowed["anna"] - {song(14)}
    assert stand(6, [2, 3, 4, 5, 6])[1] == {"neu": []} and add("ben", 14)[0] == 403

    # limits and nonsense
    for bad in (None, [], "x", {"nr": nr, "id": 5}, {"nr": nr, "id": song(1).upper() + "0"}):
        assert do("ben", ["lied"], bad)[0] == 400, bad
    for bad in ({"nr": nr}, {"nr": nr, "bis": True, "offen": []}, {"nr": nr, "bis": 1, "offen": ["1"]}, {"nr": nr, "bis": 1, "offen": [1] * 101}):
        assert do("anna", ["stand"], bad)[0] == 400, bad
    assert do("ben", ["weg"], {})[0] == 400 and p.answer("POST", [], "ben", "Ben", b"[" * 5000, None)[0] == 400
    now[0] += 100
    assert [p.answer("GET", [], "ben", "Ben", b"", None)[0] for _ in range(CALLS + 1)] == [200] * CALLS + [429]
    now[0] += 100
    fast = [p.answer("POST", ["lied"], "ben", "Ben", json.dumps({"nr": nr, "id": song(3)}).encode(), lambda: None)[0] for _ in range(ADDS + 1)]
    assert fast == [503] * ADDS + [429]
    now[0] += 100
    assert do("anna", [], method="GET")[0] == 200 and len(p.calls) == 1  # nothing is remembered about those who left

    # only directly from a public IPv4 address is it known to be somewhere else
    assert do("ben", [], method="GET", peer="8.8.8.8")[0] == do("ben", [], method="GET", peer="::ffff:8.8.8.8")[0] == 403
    for home in ("10.0.0.2", "172.17.0.1", "127.0.0.1", "100.64.0.3", "::ffff:192.168.0.9", "2001:4860:4860::8888", "fe80::1%3", ""):
        assert do("ben", [], method="GET", peer=home)[0] == 200, home

    # many parties, a second one of the same host, the end and a host that has gone
    for i in range(PARTIES + 1):
        allowed[f"g{i}"] = set()
    assert [do(f"g{i}", [], {"an": True})[0] for i in range(PARTIES + 1)] == [200] * (PARTIES - 1) + [409] * 2
    new = do("anna", [], {"an": True})[1]["nr"]
    assert new != nr and stand(0, [])[0] == 410 and add("ben", 1)[0] == 410
    assert do("anna", [], {"nr": new})[0] == 200 and new not in p.parties
    now[0] += IDLE + 1
    assert do("ben", [], method="GET")[1] == {"partys": []} and not p.parties
    allowed["anna"] = None
    assert do("anna", [], {"an": True})[0] == 503


if __name__ == "__main__":
    self_check()
    print("party ok")
