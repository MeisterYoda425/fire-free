"""
Library check, read only: missing covers, songs without lyrics, possible duplicates, episodes in the wrong season, broken videos.
"""
import os
import re
import tempfile

import library_tidy  # next to this file (season folder names)
from platz import pages  # next to this file

MAX = 500  # entries listed per problem; "anzahl" always counts all
EPISODE = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,2})[ ._-]?e\d{1,3}(?!\d)")


def norm(s):
    return re.sub(r"[\W_]+", "", (s or "").casefold())


def entry(i):
    out = {"id": i["Id"], "art": i.get("Type"), "name": i.get("Name") or ""}
    extra = i.get("SeriesName") or i.get("AlbumArtist") or ", ".join(i.get("Artists") or [])
    if extra:
        out["von"] = extra
    if i.get("Path"):
        out["pfad"] = i["Path"]
    return out


def has_lyrics(path, folders):
    """True / False by the files next to the song; True too when the folder cannot be read (no false alarms)."""
    d, f = os.path.split(path)
    if d not in folders:
        try:
            folders[d] = {x.lower() for x in os.listdir(d)}
        except OSError:
            folders[d] = None
    stem = os.path.splitext(f)[0].lower()
    return folders[d] is None or stem + ".lrc" in folders[d] or stem + ".txt" in folders[d]


def build(api, music_roots, broken=None):
    """broken: ({path: what is wrong}, number of checked files) of the video check (mediafix.broken)."""
    cover, words, season, dups, folders, bad = [], [], [], {}, {}, []
    faults, checked = broken or ({}, 0)
    for i in pages(api, {"includeItemTypes": "Movie,Series,MusicAlbum,Audio,Episode", "fields": "Path,MediaSources", "enableImages": "true"}):
        kind, path = i.get("Type"), i.get("Path") or ""
        root = next((r for r in music_roots if path.startswith(r.rstrip("/\\") + "/") or path.startswith(r.rstrip("/\\") + os.sep)), "")
        if i.get("LocationType") == "Virtual" or (kind == "Audio" and not root):  # theme.mp3 next to a film is no song
            continue
        if not (i.get("ImageTags") or {}).get("Primary"):
            if kind in ("Movie", "Series", "MusicAlbum") or (kind == "Audio" and not i.get("AlbumPrimaryImageTag")):
                cover.append(entry(i))
        if path in faults:
            bad.append(dict(entry(i), grund=faults[path]))
        key = None
        if kind == "Audio":
            if path and not i.get("HasLyrics") and not has_lyrics(path, folders):
                words.append(entry(i))
            # only inside one library: the playlist library holds copies on purpose
            artist = norm((i.get("Artists") or [i.get("AlbumArtist")])[0])
            # "Doppelt - …" folders: copies the service itself set aside (mixfind), not news
            if artist and norm(i.get("Name")) and not re.search(r"[/\\]Doppelt - [^/\\]*[/\\]", path):
                key = (kind, root, artist, norm(i.get("Name")), round((i.get("RunTimeTicks") or 0) / 1e7 / 4))  # about the same length
        elif kind == "Movie":
            key = (kind, norm(i.get("Name")), i.get("ProductionYear"))
        elif kind == "Episode":
            have = i.get("ParentIndexNumber")
            if i.get("IndexNumber") is not None and have is not None:
                key = (kind, i.get("SeriesId"), have, i.get("IndexNumber"))
            parts = re.split(r"[/\\]", path)
            found = EPISODE.search(parts[-1])
            named = int(found.group(1)) if found else None
            folder = library_tidy.season_from_dirname(parts[-2]) if len(parts) > 1 else None
            wrong = [(n, src) for n, src in ((named, "Dateiname"), (folder, "Ordner")) if n and have and n != have]  # 0 = specials
            if wrong or (named and folder and named != folder):
                season.append(dict(entry(i), staffel=have, dateiname=named, ordner=folder))
        if key:
            dups.setdefault(key, []).append(dict(entry(i), bytes=sum(m.get("Size") or 0 for m in i.get("MediaSources") or [])))
    groups = [g for g in dups.values() if len(g) > 1]
    part = lambda xs: {"anzahl": len(xs), "liste": xs[:MAX]}
    return {"ohne_cover": part(cover), "ohne_liedtext": part(words), "dubletten": part(groups), "falsche_staffel": part(season),
            "kaputte_videos": dict(part(bad), geprueft=checked)}


def self_check():
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "Musik", "A"))
        os.makedirs(os.path.join(d, "PL", "A"))
        open(os.path.join(d, "Musik", "A", "eins.LRC"), "w").close()
        song = lambda n, f, root="Musik", **k: dict({"Id": n + root, "Type": "Audio", "Name": n, "Artists": ["K"], "Path": f"{d}/{root}/A/{f}",
                                                    "RunTimeTicks": 10 ** 9, "AlbumPrimaryImageTag": "x"}, **k)
        ep = lambda n, have, path: {"Id": n, "Type": "Episode", "SeriesId": "s", "ParentIndexNumber": have, "IndexNumber": 1, "Path": path, "ImageTags": {}}
        items = [song("Titelmusik", "theme.mp3", "Filme"), song("Zwei", "zwei.flac", "PL/Doppelt - x", HasLyrics=True),
                 song("Zwei", "zwei.flac", "PL", HasLyrics=True), song("Eins", "eins.flac"), song("Zwei", "zwei.flac"), song("Zwei!", "zwei (1).flac", AlbumPrimaryImageTag=None),
                 song("Eins", "eins.flac", "PL", HasLyrics=True), {"Id": "m", "Type": "Movie", "Name": "F", "ImageTags": {"Primary": "1"}},
                 ep("ok", 2, "/x/Season 02/X S02E01.mkv"), ep("no", 1, "/x/Season 02/X S02E01.mkv"), ep("sp", 0, "/x/Specials/X S00E01.mkv")]
        r = build(lambda p: {"Items": items if "startIndex=0" in p else []}, [d + "/Musik", d + "/PL"], ({"/x/Season 02/X S02E01.mkv": "Lässt sich nicht öffnen", "/weg.mkv": "x"}, 7))
        assert r["kaputte_videos"]["anzahl"] == 2 and r["kaputte_videos"]["geprueft"] == 7 and r["kaputte_videos"]["liste"][0]["grund"] == "Lässt sich nicht öffnen", r
        assert [e["name"] for e in r["ohne_liedtext"]["liste"]] == ["Zwei", "Zwei!"], r["ohne_liedtext"]
        assert [e["name"] for e in r["ohne_cover"]["liste"]] == ["Zwei!"], r["ohne_cover"]  # episodes are not checked for covers
        assert [[e["name"] for e in g] for g in r["dubletten"]["liste"]] == [["Zwei", "Zwei!"]], r["dubletten"]
        assert [(e["id"], e["staffel"], e["ordner"]) for e in r["falsche_staffel"]["liste"]] == [("no", 1, 2)], r["falsche_staffel"]


if __name__ == "__main__":
    self_check()
    print("libcheck ok")
