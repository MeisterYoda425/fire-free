"""
"Platz schaffen": the biggest films and series with size and last time anyone watched them. Reads Jellyfin, changes nothing.

Every failed query fails the whole report: a wrong "never watched" would lead to deleting the wrong film.
"""
import urllib.parse

TOP = 100


def pages(api, query, size=1000):
    start = 0
    while True:
        d = api("/Items?" + urllib.parse.urlencode({"recursive": "true", "enableImages": "false", "startIndex": start, "limit": size, **query}))
        items = d["Items"]
        yield from items
        start += len(items)
        if len(items) < size:
            return


def build(api):
    films, series, owner = {}, {}, {}  # owner: item id -> the entry it belongs to
    for i in pages(api, {"includeItemTypes": "Movie,Episode", "fields": "MediaSources"}):
        size = sum(m.get("Size") or 0 for m in i.get("MediaSources") or [])
        if not size:
            continue  # missing / virtual episode
        if i.get("Type") == "Episode":
            sid = i.get("SeriesId")
            if not sid:
                continue
            e = series.setdefault(sid, {"id": sid, "name": i.get("SeriesName") or "", "bytes": 0, "folgen": 0, "zuletzt": None, "gesehen": False})
            e["folgen"] += 1
        else:
            e = films.setdefault(i["Id"], {"id": i["Id"], "name": i.get("Name") or "", "jahr": i.get("ProductionYear"), "bytes": 0, "zuletzt": None, "gesehen": False})
        e["bytes"] += size
        owner[i["Id"]] = e
    for u in api("/Users"):
        for i in pages(api, {"userId": u["Id"], "includeItemTypes": "Movie,Episode", "enableUserData": "true"}):
            e, data = owner.get(i["Id"]), i.get("UserData") or {}
            if not e:
                continue
            when = data.get("LastPlayedDate")
            if when or data.get("Played") or data.get("PlaybackPositionTicks"):
                e["gesehen"] = True  # "gesehen" without "zuletzt": watched, date unknown
            if when and when > (e["zuletzt"] or ""):
                e["zuletzt"] = when
    big = lambda d: sorted(d.values(), key=lambda e: -e["bytes"])[:TOP]
    return {"filme": big(films), "serien": big(series), "filme_bytes": sum(e["bytes"] for e in films.values()),
            "serien_bytes": sum(e["bytes"] for e in series.values())}


def self_check():
    gb = lambda n: [{"Size": n}]
    items = [{"Id": "f", "Type": "Movie", "Name": "Klein", "MediaSources": gb(1)}, {"Id": "g", "Type": "Movie", "Name": "Groß", "MediaSources": gb(9)},
             {"Id": "e1", "Type": "Episode", "SeriesId": "s", "SeriesName": "S", "MediaSources": gb(2)},
             {"Id": "e2", "Type": "Episode", "SeriesId": "s", "SeriesName": "S", "MediaSources": gb(3)},
             {"Id": "v", "Type": "Episode", "SeriesId": "s", "SeriesName": "S"}]
    seen = {"a": {"e1": {"LastPlayedDate": "2026-01-01T00:00:00Z"}, "f": {"Played": True}},
            "b": {"e2": {"LastPlayedDate": "2026-05-01T00:00:00Z", "PlaybackPositionTicks": 5}}}

    def api(path):
        if path == "/Users":
            return [{"Id": "a"}, {"Id": "b"}]
        q = dict(urllib.parse.parse_qsl(path.partition("?")[2]))
        out = items if "userId" not in q else [dict(i, UserData=seen[q["userId"]].get(i["Id"], {})) for i in items]
        return {"Items": out[int(q["startIndex"]):][:2]}

    assert [i["Id"] for i in pages(api, {}, size=2)] == ["f", "g", "e1", "e2", "v"]  # the fake answers in pages of two
    whole = lambda p: api(p) if p == "/Users" else {"Items": api(p)["Items"] + api(p.replace("startIndex=0", "startIndex=2"))["Items"]
                                                    + api(p.replace("startIndex=0", "startIndex=4"))["Items"] if "startIndex=0" in p else []}
    r = build(whole)
    assert [e["name"] for e in r["filme"]] == ["Groß", "Klein"] and r["filme"][0]["gesehen"] is False and r["filme"][1] == dict(r["filme"][1], gesehen=True, zuletzt=None)
    assert r["serien"] == [{"id": "s", "name": "S", "bytes": 5, "folgen": 2, "zuletzt": "2026-05-01T00:00:00Z", "gesehen": True}] and r["filme_bytes"] == 10


if __name__ == "__main__":
    self_check()
    print("platz ok")
