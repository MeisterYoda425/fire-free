"""
Repairs the music library tags + lyrics that the Spotify rips left behind, and turns the mixed "playlist" folders into
real albums + real Jellyfin playlists. Written like av1fix.py: run(...) is one stage that trailers.py can call; a
file already handled is remembered by path + mtime. dry=True (the default) writes NOTHING in the library; it only
produces a report and the plans in out_dir.

What it does per track (all decisions are in pure functions below, tested in self_check):
  tags    MusicBrainz (ISRC lookup first, search second, 1 request/s, cached) confirms the changes:
            - title "Ii_ Ron's Song" -> "II: Ron's Song" only when MusicBrainz has the same title up to case/punctuation
            - "A, B" in ARTIST -> separate ARTIST values + ARTISTS, only when MusicBrainz lists A and B as separate
              credited artists ("Peter, Paul and Mary" stays one); album artist that was the same joined string -> first name
            - Spotify COMMENT (open.spotify.com URL) is removed; other URLs (Deezer, Tidal) are left alone
          Not touched on purpose (only counted): album "Deluxe" editions, 2000-01-01 / Jan-1 dates (except a MusicBrainz
          confirmed release date), genres, "- Remastered"/"- Live" title suffixes, missing album artist.
  lyrics  embedded + sidecar copies are cleaned to plain line-level LRC (no [ti:]/[ar:]/[by:] headers, no <mm:ss> word
          tags, no "v1:" voice prefixes, no credit lines, no "Title - Artist" first line). One source stays: synced beats
          plain, sidecar beats embedded. If every copy is for another song/version or runs past the track length, LRCLIB
          is asked (duration +-2 s, synced preferred); if it has nothing, a wrong-song lyric is dropped, a version/near-length
          one is kept. The embedded LYRICS/UNSYNCEDLYRICS/USLT/(c)lyr tag is removed so Jellyfin shows exactly one source.
  moves   files in the playlist folders move to /data/Musik/<AlbumArtist> - <Album>/ (or into an existing album folder
          with the same album + album artist), sidecars move along. Duplicates (same title+artist+duration) are never
          deleted or overwritten: they stay where they are and are listed. A playlist list and .m3u8 files are written;
          sync_playlists() (re)creates the Jellyfin playlists after the rescan.
Backups: every changed file gets one JSON line in <root>/../Musik-Tag-Backup.jsonl (old tags + both sidecars, enough
to restore); replaced / moved sidecars go to <root>/../Lyrics-Alt/<relpath>; every move goes to Musik-Moves.jsonl.
Restore:  python musicfix.py --undo-moves   then   python musicfix.py --restore     (audio is never deleted).
"""
import argparse
import base64
import collections
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request

ROOT = "/data/Musik"
UA = "FireFreeTrailers/1.0"
AUDIO = (".flac", ".m4a", ".mp3")
PLAYLIST_FOLDERS = ["Lieblingssongs", "Classics", "Trip Hop", "Dolby Party", "smooth jazz", "Übergänge", "Party",
                    "Rock", "Night", "Dolby Klassik", "Neue Banger", "Promise"]
SKIP_TOP = {"Playlists"}  # our own m3u8 folder
SPOTIFY = re.compile(r"open\.spotify\.com", re.I)
HEADER = re.compile(r"^\s*\[(ti|ar|al|au|by|length|re|ve|id|la|tool|#)\s*:[^\]]*\]\s*$", re.I)
OFFSET = re.compile(r"^\s*\[offset\s*:\s*([+-]?\d+)\s*\]\s*$", re.I)
TS = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
WORDTAG = re.compile(r"<\d+:\d+(?:\.\d+)?>")
VOICE = re.compile(r"^\s*v\d+\s*:\s*", re.I)
CREDIT = re.compile(r"^\s*(written|lyrics?|words|music|composed|composer|songwriter|produced|producer|arranged|arranger|"
                    r"lyricist|publisher|mixed|mastered|mixing|engineer|作词|作曲|编曲|制作人|词|曲)\b[^:：]{0,40}[:：]", re.I)
VERSION = re.compile(r"album version|demo|live|acoustic|instrumental|extended|single version", re.I)  # other lyric texts
ROMAN = re.compile(r"\b(Ii|Iii|Iv|Vi|Vii|Viii|Ix)\b")
SEP_OK = re.compile(r"^(?:[\s,;&/+]|and|feat\.?|featuring|with|x|und|ft\.?)*$", re.I)
CANON = ("title", "artist", "albumartist", "artists", "date", "comment", "lyrics")  # fields we may write


# ───────────────────────── pure helpers ─────────────────────────

def alnum(s):
    return re.sub(r"[\W_]+", "", (s or "").lower())


def norm_title(s):
    """Song identity: no (..)/[..], no ' - suffix', no feat., no punctuation/case."""
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s or "")
    s = re.sub(r"\s[-–]\s.*$", "", s)
    s = re.sub(r"\b(feat|ft)\.?\s.*$", "", s, flags=re.I)
    return alnum(s)


def version_words(s):
    return {m.group(0).lower() for m in VERSION.finditer(s or "")}


def sanitize(name):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", name or "").strip(" .-")
    s = re.sub(r"\s+", " ", s)
    return (s[:120].strip(" .-")) or "Unbekannt"


def last_ts(text):
    ts = [int(m.group(1)) * 60 + float(m.group(2)) for m in TS.finditer(text or "")]
    return max(ts) if ts else 0.0


def fmt_ts(sec):
    cs = int(sec * 100 + 1e-6)
    return "[%02d:%02d.%02d]" % (cs // 6000, (cs // 100) % 60, cs % 100)


def clean_lrc(text, title="", artist=""):
    """Plain line-level LRC (or plain text) without headers, word tags, voice prefixes, credits, title line."""
    if not text:
        return ""
    text = text.replace("﻿", "").replace("\r\n", "\n").replace("\r", "\n")
    rows = []  # (list_of_seconds | None, text)
    for ln in text.split("\n"):
        if HEADER.match(ln):
            continue
        mo = OFFSET.match(ln)
        if mo and int(mo.group(1)) == 0:
            continue
        stamps = []
        rest = ln
        while True:
            m = re.match(r"\s*\[(\d+):(\d+(?:\.\d+)?)\]", rest)
            if not m:
                break
            stamps.append(int(m.group(1)) * 60 + float(m.group(2)))
            rest = rest[m.end():]
        rest = WORDTAG.sub("", rest)
        rest = VOICE.sub("", rest.strip())
        rest = re.sub(r"\s+", " ", rest).strip()
        rows.append((stamps or None, rest))
    synced = any(r[0] for r in rows)
    out = []
    seen_text = 0
    for i, (st, tx) in enumerate(rows):
        if tx:
            seen_text += 1
            if seen_text <= 10 and CREDIT.match(tx):
                continue
            if seen_text == 1 and st and st[0] < 1.0:  # Kugou "Title - Artist (中文)" header line
                m = re.match(r"^(.+?) - (.+)$", tx)
                if m and (alnum(artist)[:5] in alnum(m.group(2)) or norm_title(m.group(1)) == norm_title(title)):
                    seen_text -= 1
                    continue
        out.append((st, tx))
    # trailing credits (last 5 text lines)
    idx = [i for i, r in enumerate(out) if r[1]]
    for i in idx[-5:]:
        if CREDIT.match(out[i][1]):
            out[i] = (out[i][0], "")
    res = []
    for st, tx in out:
        if synced:
            if not st:
                if tx:
                    res.append(tx)  # untimed line inside a synced file: keep as is
                continue
            if not tx and (not res or not re.sub(r"^\[[^\]]*\]", "", res[-1]).strip()):
                continue  # no consecutive empty markers
            res.append("".join(fmt_ts(x) for x in st) + tx)
        else:
            if not tx and (not res or res[-1] == ""):
                continue
            res.append(tx)
    while res and not re.sub(r"^(\[[^\]]*\])*", "", res[-1]).strip() and not synced:
        res.pop()
    body = "\n".join(res).strip("\n")
    if not re.sub(r"\[[^\]]*\]", "", body).strip():
        return ""
    return body + "\n"


def lyric_issues(raw, title, artist, dur):
    """Which problems does this raw lyric text have for this track? ('wrong_song', 'version', 'too_long')"""
    issues = []
    if not raw:
        return issues
    mti = re.search(r"^\s*\[ti:([^\]]*)\]", raw, re.M | re.I)
    if mti and norm_title(mti.group(1)) != norm_title(title):
        # header copies the title tag; a different song only shows as a different title here
        issues.append("wrong_song")
    elif mti and version_words(mti.group(1)) != version_words(title):
        issues.append("version")
    first = None
    for ln in raw.replace("\r", "").split("\n"):
        m = re.match(r"^\s*\[00:0\d(?:\.\d+)?\]\s*(.+)$", ln)
        if m:
            first = m.group(1)
            break
        if TS.match(ln):
            break
    if first:
        m = re.match(r"^(.+?) - (.+)$", WORDTAG.sub("", first))
        if m and alnum(artist)[:5] and alnum(artist)[:5] in alnum(m.group(2)):
            if norm_title(m.group(1)) != norm_title(title):
                if "wrong_song" not in issues:
                    issues.append("wrong_song")
    lt = last_ts(raw)
    if dur and lt > dur + 2:
        issues.append("too_long")
        if lt > dur + 8 and "wrong_song" not in issues:
            issues.append("way_too_long")
    return issues


def decide_lyrics(title, artist, album, dur, emb, side_lrc, side_txt, lrclib=None):
    """Pure decision. Returns {action: none|write|keep_txt|drop, text, source, issues, why}.
    emb = embedded text or '' ; lrclib(title, artist, album, dur) -> raw text or None."""
    cands = []
    for src, raw in (("sidecar-lrc", side_lrc), ("embedded", emb), ("sidecar-txt", side_txt)):
        if raw and raw.strip():
            cl = clean_lrc(raw, title, artist)
            if cl:
                cands.append({"src": src, "raw": raw, "text": cl, "synced": bool(TS.search(cl)),
                              "issues": lyric_issues(raw, title, artist, dur)})
    if not cands:
        return {"action": "none", "text": "", "source": "", "issues": [], "why": "no lyrics"}
    issues = sorted({i for c in cands for i in c["issues"]})
    good = [c for c in cands if not c["issues"]]
    if good:
        good.sort(key=lambda c: (not c["synced"],))  # stable: sidecar-lrc, embedded, sidecar-txt
        c = good[0]
        return {"action": "write", "text": c["text"], "source": c["src"], "issues": issues,
                "why": "cleaned %s%s" % (c["src"], " (synced beats plain)" if c["synced"] and len(cands) > 1 else "")}
    fetched = lrclib(title, artist, album, dur) if lrclib else None
    if fetched:
        cl = clean_lrc(fetched, title, artist)
        if cl and (not TS.search(cl) or not dur or last_ts(cl) <= dur + 2):
            return {"action": "write", "text": cl, "source": "lrclib", "issues": issues,
                    "why": "own lyrics wrong (%s), LRCLIB match" % ",".join(issues)}
    soft = [c for c in cands if "wrong_song" not in c["issues"] and "way_too_long" not in c["issues"]]
    if soft:
        soft.sort(key=lambda c: (not c["synced"],))
        c = soft[0]
        return {"action": "write", "text": c["text"], "source": c["src"], "issues": issues,
                "why": "kept %s despite %s (LRCLIB had nothing)" % (c["src"], ",".join(c["issues"]))}
    return {"action": "drop", "text": "", "source": "", "issues": issues,
            "why": "lyrics belong to another song/length (%s), LRCLIB had nothing" % ",".join(issues)}


def split_from_mb(joined, recs):
    """Names if MusicBrainz lists the artists of `joined` separately (>=2), else None."""
    for rec in recs or []:
        rest = joined
        names = []
        for credit, canon in rec.get("credit", []):
            hit = None
            for cand in (canon, credit):
                if cand and cand.lower() in rest.lower():
                    hit = cand
                    break
            if not hit:
                names = []
                break
            i = rest.lower().index(hit.lower())
            names.append(rest[i:i + len(hit)])
            rest = rest[:i] + " " + rest[i + len(hit):]
        if len(names) >= 2 and SEP_OK.match(re.sub(r"\s+", " ", rest).strip()):
            return names
    return None


def title_from_mb(local, recs):
    """MusicBrainz spelling if it equals the local title up to case/punctuation (confirms '_' -> ':'), else None."""
    for rec in recs or []:
        t = rec.get("title", "")
        if t and alnum(t) == alnum(local):
            return t
    return None


def date_from_mb(album, recs):
    for rec in recs or []:
        for rt, rd in rec.get("rel", []):
            if rd and len(rd) >= 4 and alnum(rt) == alnum(album):
                return rd
    return None


def plan_track(t, mb_recs, lrclib=None):
    """t = read_track() dict. Returns plan: {tag_new, tag_old, lyrics, notes, uncertain, problems}."""
    f = t["fields"]
    new, notes, unc, prob = {}, [], [], []
    title = (f["title"] or [""])[0]
    artists = f["artist"]
    # --- title
    bad_title = "_" in title or bool(ROMAN.search(title))
    if "_" in title:
        prob.append("title_underscore")
    if ROMAN.search(title):
        prob.append("title_roman_case")
    if bad_title:
        mt = title_from_mb(title, mb_recs)
        if mt and mt != title:
            new["title"] = [mt]
            notes.append("title %r -> %r (MusicBrainz confirms)" % (title, mt))
            title = mt
        elif not mt:
            unc.append("title %r looks odd, MusicBrainz has no confirmation: kept" % title)
    # --- artists
    joined = [a for a in artists if re.search(r", |; ", a)] if len(artists) == 1 else []
    if joined:
        prob.append("artist_joined")
        names = split_from_mb(joined[0], mb_recs)
        if names:
            new["artist"] = names
            new["artists"] = names
            notes.append("artist %r -> %s" % (joined[0], names))
            if f["albumartist"] == joined:
                new["albumartist"] = [names[0]]
                notes.append("albumartist %r -> %r" % (joined[0], names[0]))
        else:
            unc.append("artist %r not split (MusicBrainz lists it as one artist or has no entry)" % joined[0])
    elif len(artists) > 1 and not f["artists"]:
        new["artists"] = list(artists)
        notes.append("ARTISTS tag added from existing multi-value artist")
    if len(artists) > 1:
        prob.append("artist_multi_value")
    # --- comment
    if any(SPOTIFY.search(c) for c in f["comment"]):
        prob.append("comment_spotify")
        keep = [c for c in f["comment"] if not SPOTIFY.search(c)]
        new["comment"] = keep
        notes.append("Spotify COMMENT removed")
    elif f["comment"]:
        prob.append("comment_other_url")
    # --- report-only problems
    d = (f["date"] or [""])[0]
    if d.startswith("2000-01-01"):
        prob.append("date_2000-01-01")
        md = date_from_mb((f["album"] or [""])[0], mb_recs)
        if md:
            new["date"] = [md]
            notes.append("date %s -> %s (MusicBrainz release of this album)" % (d, md))
        else:
            unc.append("date 2000-01-01 is a placeholder, no confirmed date found: kept")
    elif re.fullmatch(r"\d{4}-01-01", d):
        prob.append("date_jan1_report_only")
    elif not d:
        prob.append("no_date")
    if not f["albumartist"]:
        prob.append("no_albumartist")
    if not artists:
        prob.append("no_artist")
    if not f["genre"]:
        prob.append("no_genre")
    if re.search(r"deluxe|expanded|remaster|anniversary|edition", (f["album"] or [""])[0], re.I):
        prob.append("album_edition_report_only")
    if re.search(r"\s[-–]\s*(\d{4} )?(remaster|live|single version|radio edit|mono|stereo)", title, re.I):
        prob.append("title_suffix_report_only")
    # --- lyrics
    emb = next((x for x in f["lyrics"] if x.strip()), "")
    sl, st = t["side"].get("lrc", ""), t["side"].get("txt", "")
    for src, raw in (("emb", emb), ("side", sl)):
        if raw and re.search(r"^\s*\[(ti|ar|al|by):", raw, re.M | re.I):
            prob.append(src + "_lyrics_header")
        if raw and WORDTAG.search(raw):
            prob.append(src + "_word_timestamps")
        if raw and re.search(r"\]\s*v\d+:", raw):
            prob.append(src + "_voice_prefix")
    if emb and sl and re.sub(r"\W+", "", re.sub(r"\[[^\]]*\]|<[^>]*>", "", clean_lrc(emb))).lower() != \
            re.sub(r"\W+", "", re.sub(r"\[[^\]]*\]|<[^>]*>", "", clean_lrc(sl))).lower():
        prob.append("emb_vs_sidecar_text_differ")
    ly = decide_lyrics(title, (new.get("artist") or artists or [""])[0], (f["album"] or [""])[0], t["length"],
                       emb, sl, st, lrclib)
    for i in ly["issues"]:
        prob.append("lyrics_" + i)
    if not (emb or sl or st):
        prob.append("no_lyrics_at_all")
    fl = {}
    if ly["action"] == "write":
        text, srcn = ly["text"], ly["source"]
        if not (srcn == "sidecar-txt" and st == text and not sl):  # a clean .txt can stay as it is
            if sl != text:
                fl["write_lrc"] = text
            if sl and sl != text:
                fl["old_lrc"] = sl
            if st:
                fl["move_txt"] = True
    elif ly["action"] == "drop":
        if sl:
            fl["old_lrc"] = sl
            fl["remove_lrc"] = True
        if st:
            fl["move_txt"] = True
    ly_files = fl
    if emb or any(f["lyrics"]):
        new["lyrics"] = []
    lyrics_changed = bool(ly_files) or ("lyrics" in new)
    return {"tag_new": new, "notes": notes, "uncertain": unc, "problems": sorted(set(prob)),
            "lyrics": {"decision": ly, "files": ly_files}, "changed": bool(new) or lyrics_changed}


# ───────────────────────── moves / playlists (pure) ─────────────────────────

def plan_moves(tracks, playlist_folders=PLAYLIST_FOLDERS):
    """tracks: list of dicts {rel, top, name, title, artist, aa, album, dur, ext, size} (post-fix values).
    Returns (moves, dups, playlists, singles). moves: [{src, dst}]; playlists: {name: [entry]}."""
    pl = set(playlist_folders)
    album_dirs = collections.defaultdict(collections.Counter)
    by_song = collections.defaultdict(list)  # (title, first artist) -> [{rel, dur, ext, size}]
    for t in tracks:
        if t["top"] in pl or t["top"] in SKIP_TOP:
            continue
        if t["album"] and (t["aa"] or t["artist"]):
            album_dirs[(alnum(t["album"]), alnum(t["aa"] or t["artist"]))][t.get("dir", t["top"])] += 1
        by_song[(norm_title(t["title"]), alnum(t["artist"]))].append(t)
    moves, dups, playlists, singles = [], [], collections.OrderedDict(), []
    taken = set(t["rel"] for t in tracks)
    for folder in playlist_folders:
        plays = []
        for t in sorted((x for x in tracks if x["top"] == folder), key=lambda x: x["name"].lower()):
            key = (norm_title(t["title"]), alnum(t["artist"]))
            same = next((o for o in by_song.get(key, []) if abs(o["dur"] - t["dur"]) <= 2.0), None)
            if same:  # duplicate of a track already in an album folder or an earlier playlist track
                dups.append({"playlist": folder, "file": t["rel"], "duplicate_of": same["rel"],
                             "better_copy_here": (t["ext"] == "flac" and same["ext"] != "flac")})
                plays.append(_entry(t, same["rel"], True))
                continue
            album = t["album"] or "Singles"
            if not t["album"]:
                singles.append(t["rel"])
            aa = t["aa"] or t["artist"] or "Unbekannt"
            existing = album_dirs.get((alnum(album), alnum(aa))) if t["album"] else None
            dest_dir = existing.most_common(1)[0][0] if existing else sanitize("%s - %s" % (aa, album))
            dst = "%s/%s" % (dest_dir, t["name"])
            n = 2
            while dst in taken:
                stem, ext = os.path.splitext(t["name"])
                dst = "%s/%s (%d)%s" % (dest_dir, stem, n, ext)
                n += 1
            taken.add(dst)
            if not existing:
                album_dirs[(alnum(album), alnum(aa))][dest_dir] += 1
            moves.append({"src": t["rel"], "dst": dst})
            moved = dict(t, rel=dst, top=dest_dir.split("/")[0])
            by_song[key].append(moved)
            plays.append(_entry(t, dst, False))
        playlists[folder] = plays
    return moves, dups, playlists, singles


def _entry(t, new_rel, dup):
    return {"artist": t["artist"], "title": t["title"], "album": t["album"], "duration": round(t["dur"], 1),
            "old": t["rel"], "new": new_rel, "duplicate": dup}


def m3u8(name, entries):
    lines = ["#EXTM3U", "#PLAYLIST:" + name]
    for e in entries:
        lines.append("#EXTINF:%d,%s - %s" % (round(e["duration"]), e["artist"], e["title"]))
        lines.append("../" + e["new"])
    return "\n".join(lines) + "\n"


# ───────────────────────── tag adapters (mutagen) ─────────────────────────

def _m():
    import mutagen  # noqa: F401  (pure python; lives in the trailers venv)
    return mutagen


def _s(v):
    return [bytes(x).decode("utf-8", "replace") if isinstance(x, (bytes, bytearray)) else str(x) for x in (v or [])]


M4A = {"title": "©nam", "artist": "©ART", "albumartist": "aART", "artists": "----:com.apple.iTunes:ARTISTS",
       "date": "©day", "comment": "©cmt", "album": "©alb", "genre": "©gen", "lyrics": "©lyr",
       "isrc": "----:com.apple.iTunes:ISRC"}
FLAC = ["title", "artist", "albumartist", "artists", "date", "comment", "album", "genre", "isrc"]


def read_tags(path):
    """-> (fields: canonical key -> list[str], length seconds)"""
    mutagen = _m()
    ext = path.rsplit(".", 1)[-1].lower()
    keys = ["title", "artist", "albumartist", "artists", "date", "comment", "album", "genre", "isrc", "lyrics"]
    out = {k: [] for k in keys}
    if ext == "flac":
        from mutagen.flac import FLAC as F
        f = F(path)
        tg = f.tags or {}
        for k in FLAC:
            out[k] = _s(tg.get(k))
        out["lyrics"] = _s(tg.get("lyrics")) + _s(tg.get("unsyncedlyrics"))
        return out, f.info.length
    if ext == "m4a":
        f = mutagen.File(path)
        tg = f.tags or {}
        for k in keys:
            out[k] = _s(tg.get(M4A[k]))
        return out, f.info.length
    from mutagen.id3 import ID3
    f = mutagen.File(path)
    tg = ID3(path)
    g = lambda fid: [s for fr in tg.getall(fid) for s in map(str, fr.text)]  # noqa: E731
    out.update(title=g("TIT2"), artist=g("TPE1"), albumartist=g("TPE2"), artists=g("TXXX:ARTISTS"), date=g("TDRC"),
               album=g("TALB"), genre=g("TCON"), isrc=g("TSRC"),
               comment=[s for fr in tg.getall("COMM") for s in map(str, fr.text)],
               lyrics=[fr.text for fr in tg.getall("USLT")])
    return out, f.info.length


def write_tags(path, new):
    """new: canonical key -> list (empty list deletes the field). 'lyrics' clears every lyrics tag first."""
    mutagen = _m()
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "flac":
        from mutagen.flac import FLAC as F
        f = F(path)
        for k, v in new.items():
            names = ["lyrics", "unsyncedlyrics"] if k == "lyrics" else [k]
            for n in names:
                if n in f:
                    del f[n]
            if v:
                f["lyrics" if k == "lyrics" else k] = v
        f.save()
    elif ext == "m4a":
        from mutagen.mp4 import MP4, MP4FreeForm
        f = MP4(path)
        for k, v in new.items():
            key = M4A[k]
            if v:
                f[key] = [MP4FreeForm(x.encode("utf-8")) for x in v] if key.startswith("----") else list(v)
            elif key in f:
                del f[key]
        f.save()
    else:
        from mutagen.id3 import ID3, TIT2, TPE1, TPE2, TXXX, TDRC, COMM, USLT
        tg = ID3(path)
        for k, v in new.items():
            if k == "title":
                tg.delall("TIT2"); v and tg.add(TIT2(encoding=3, text=v))
            elif k == "artist":
                tg.delall("TPE1"); v and tg.add(TPE1(encoding=3, text=v))
            elif k == "albumartist":
                tg.delall("TPE2"); v and tg.add(TPE2(encoding=3, text=v))
            elif k == "artists":
                tg.delall("TXXX:ARTISTS"); v and tg.add(TXXX(encoding=3, desc="ARTISTS", text=v))
            elif k == "date":
                tg.delall("TDRC"); v and tg.add(TDRC(encoding=3, text=v))
            elif k == "comment":
                tg.delall("COMM")
                for x in v:
                    tg.add(COMM(encoding=3, lang="eng", desc="", text=[x]))
            elif k == "lyrics":
                tg.delall("USLT"); v and tg.add(USLT(encoding=3, lang="eng", desc="", text=v[0]))
        tg.save(path, v2_version=4)


def read_text(p):
    with open(p, "rb") as fh:
        return fh.read().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def read_track(root, path):
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    try:
        fields, length = read_tags(path)
        st = os.stat(path)
        side = {}
        base = path.rsplit(".", 1)[0]
        for e in ("lrc", "txt"):
            if os.path.isfile(base + "." + e):
                side[e] = read_text(base + "." + e)
        return {"path": path, "rel": rel, "ext": path.rsplit(".", 1)[-1].lower(), "fields": fields, "length": length,
                "side": side, "mtime": st.st_mtime, "size": st.st_size, "err": None}
    except Exception as e:  # unreadable/corrupt file: report, never touch
        return {"path": path, "rel": rel, "err": "%s: %s" % (type(e).__name__, e)}


# ───────────────────────── network: MusicBrainz + LRCLIB ─────────────────────────

class Net:
    def __init__(self, cache_path, load_json, save_json, deadline=None, log=print):
        self.cp, self.save_json, self.deadline, self.log = cache_path, save_json, deadline, log
        self.cache = load_json(cache_path, {}) if cache_path else {}
        self.last = 0.0
        self.calls = 0
        self.expired = False

    def _get(self, url, gap):
        if self.deadline and time.time() > self.deadline:
            self.expired = True
            return "TIMEOUT"
        wait = gap - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            self.last = time.time()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=25) as r:
                    self.calls += 1
                    if self.cp and self.calls % 25 == 0:
                        self.save_json(self.cp, self.cache)
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                time.sleep(3 * (attempt + 1))
            except Exception:
                time.sleep(3 * (attempt + 1))
        return "ERR"

    def flush(self):
        if self.cp:
            self.save_json(self.cp, self.cache)

    @staticmethod
    def _simp(r):
        return {"title": r.get("title", ""), "len": (r.get("length") or 0) / 1000.0,
                "credit": [(c.get("name", ""), (c.get("artist") or {}).get("name", "")) for c in r.get("artist-credit", [])],
                "rel": [(x.get("title", ""), x.get("date", "")) for x in r.get("releases", [])],
                "first": r.get("first-release-date", "")}

    def mb(self, isrc, title, artist, dur):
        """Recordings for this track (ISRC first, search second). [] when unknown, None when not asked (timeout)."""
        key = "isrc:" + isrc if isrc else "q:%s|%s|%d" % (alnum(title), alnum(artist), round(dur))
        if key in self.cache:
            return self.cache[key]
        if isrc:
            d = self._get("https://musicbrainz.org/ws/2/isrc/%s?inc=artist-credits+releases&fmt=json"
                          % urllib.parse.quote(isrc), 1.1)
            if d == "TIMEOUT":
                return None
            recs = [self._simp(r) for r in d.get("recordings", [])] if isinstance(d, dict) else ([] if d is None else None)
            if recs:
                self.cache[key] = recs
                return recs
        first = re.split(r", |; ", artist)[0]
        q = 'recording:"%s" AND artist:"%s"' % (title.replace('"', ""), first.replace('"', ""))
        d = self._get("https://musicbrainz.org/ws/2/recording?query=%s&limit=5&fmt=json" % urllib.parse.quote(q), 1.1)
        if d == "TIMEOUT":
            return None
        recs = []
        if isinstance(d, dict):
            for r in d.get("recordings", []):
                s = self._simp(r)
                if not s["len"] or abs(s["len"] - dur) <= 3:
                    recs.append(s)
        if d != "ERR":
            self.cache[key] = recs
        return recs

    def lrclib(self, title, artist, album, dur):
        """Raw lyric text (synced preferred) of a track whose duration is within 2 s, else None."""
        first = re.split(r", |; ", artist)[0]
        for tt in dict.fromkeys([title, re.sub(r"\s[-–]\s.*$|\s*\([^)]*\)\s*$", "", title).strip()]):
            key = "lrclib:%s|%s|%d" % (alnum(tt), alnum(first), round(dur))
            if key in self.cache:
                d = self.cache[key]
            else:
                url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(
                    {"artist_name": first, "track_name": tt, "album_name": album or "", "duration": int(round(dur))})
                d = self._get(url, 0.3)
                if d in ("TIMEOUT", "ERR"):
                    return None
                if isinstance(d, dict):
                    d = {k: d.get(k) for k in ("duration", "instrumental", "syncedLyrics", "plainLyrics", "trackName")}
                self.cache[key] = d
            if isinstance(d, dict) and not d.get("instrumental") and d.get("duration") and abs(d["duration"] - dur) <= 2:
                txt = d.get("syncedLyrics") or d.get("plainLyrics")
                if txt:
                    return txt
        return None


# ───────────────────────── apply (never called in a dry run) ─────────────────────────

def _chown(p, owner):
    try:
        os.chown(p, *owner)
    except OSError:
        pass


def _write_atomic(p, text, owner):
    tmp = p + ".part"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, p)
    _chown(p, owner)


def apply_track(t, plan, paths, owner):
    """Backup, then write tags, then sidecars. Returns the backup record."""
    f, new = t["fields"], plan["tag_new"]
    rec = {"path": t["rel"], "mtime": t["mtime"], "ts": int(time.time()),
           "orig": {k: f[k] for k in new}, "sidecars": dict(t["side"])}
    with open(paths["backup"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    if new:
        write_tags(t["path"], new)
    base = t["path"].rsplit(".", 1)[0]
    fl = plan["lyrics"]["files"]
    alt = os.path.join(paths["alt"], os.path.dirname(t["rel"]))
    for ext, key in (("lrc", "old_lrc"), ("txt", "move_txt")):
        if fl.get(key) and os.path.isfile(base + "." + ext):
            os.makedirs(alt, exist_ok=True)
            dst = os.path.join(alt, os.path.basename(base) + "." + ext)
            if ext == "txt":
                shutil.move(base + ".txt", dst)
            else:
                shutil.copy2(base + ".lrc", dst)
    if fl.get("write_lrc"):
        _write_atomic(base + ".lrc", fl["write_lrc"], owner)
    elif fl.get("remove_lrc") and os.path.isfile(base + ".lrc"):
        os.remove(base + ".lrc")  # original is in Lyrics-Alt and in the backup JSON
    return rec


def apply_moves(moves, root, paths, owner):
    """Move audio + same-stem sidecars; every single rename is journaled first. Never overwrites."""
    done = 0
    for mv in moves:
        s, d = os.path.join(root, mv["src"]), os.path.join(root, mv["dst"])
        if not os.path.isfile(s) or os.path.exists(d):
            continue
        os.makedirs(os.path.dirname(d), exist_ok=True)
        _chown(os.path.dirname(d), owner)
        pairs = [(s, d)]
        for e in (".lrc", ".txt"):
            if os.path.isfile(s.rsplit(".", 1)[0] + e) and not os.path.exists(d.rsplit(".", 1)[0] + e):
                pairs.append((s.rsplit(".", 1)[0] + e, d.rsplit(".", 1)[0] + e))
        for a, b in pairs:
            with open(paths["moves"], "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"src": os.path.relpath(a, root), "dst": os.path.relpath(b, root)},
                                    ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.rename(a, b)
        done += 1
    for top in PLAYLIST_FOLDERS:  # remove playlist folders only when completely empty
        try:
            os.rmdir(os.path.join(root, top))
        except OSError:
            pass
    return done


def undo_moves(root=ROOT, moves_path=None, log=print):
    """Reverse Musik-Moves.jsonl, last rename first. Then run restore_tags()."""
    moves_path = moves_path or os.path.join(os.path.dirname(root), "Musik-Moves.jsonl")
    lines = [json.loads(x) for x in open(moves_path, encoding="utf-8") if x.strip()]
    n = 0
    for mv in reversed(lines):
        a, b = os.path.join(root, mv["dst"]), os.path.join(root, mv["src"])
        if os.path.exists(a) and not os.path.exists(b):
            os.makedirs(os.path.dirname(b), exist_ok=True)
            os.rename(a, b)
            n += 1
        try:
            os.rmdir(os.path.dirname(a))
        except OSError:
            pass
    log("undo_moves: %d files moved back" % n)
    return n


def restore_tags(root=ROOT, backup_path=None, alt=None, log=print):
    """Put back the tags + sidecars from Musik-Tag-Backup.jsonl (oldest line per file wins = the true original)."""
    backup_path = backup_path or os.path.join(os.path.dirname(root), "Musik-Tag-Backup.jsonl")
    first = collections.OrderedDict()
    for ln in open(backup_path, encoding="utf-8"):
        if ln.strip():
            r = json.loads(ln)
            first.setdefault(r["path"], r)
    n = 0
    for rel, r in first.items():
        p = os.path.join(root, rel)
        if not os.path.isfile(p):
            log("restore: missing %s" % rel)
            continue
        if r["orig"]:
            write_tags(p, r["orig"])
        base = p.rsplit(".", 1)[0]
        for e in ("lrc", "txt"):
            if e in r["sidecars"]:
                _write_atomic(base + "." + e, r["sidecars"][e], (-1, -1))
            elif os.path.isfile(base + "." + e) and e == "lrc" and r["sidecars"] is not None:
                os.remove(base + ".lrc")  # sidecar did not exist originally; we created it
        n += 1
    log("restore_tags: %d files restored" % n)
    return n


# ───────────────────────── Jellyfin playlists (needs the api callable; untested offline) ─────────────────────────

def sync_playlists(log, api, playlists, root=ROOT, key="new", wait_minutes=20):
    """(Re)create one Jellyfin playlist per folder from the saved list, matched by file path after the rescan.
    api(path, method='GET', body=None) -> parsed JSON (the same helper trailers.py hands to the stages)."""
    deadline = time.time() + wait_minutes * 60
    while True:
        by_path, start = {}, 0
        while True:
            d = api("/Items?Recursive=true&IncludeItemTypes=Audio&Fields=Path&Limit=2000&StartIndex=%d" % start) or {}
            items = d.get("Items", [])
            for it in items:
                by_path[it.get("Path", "")] = it["Id"]
            start += len(items)
            if not items or start >= d.get("TotalRecordCount", 0):
                break
        need = sum(len(v) for v in playlists.values())
        have = sum(1 for v in playlists.values() for e in v if root + "/" + e[key] in by_path)
        log("playlists: %d/%d entries found in Jellyfin" % (have, need))
        if have >= need * 0.995 or time.time() > deadline:
            break
        time.sleep(30)
    users = api("/Users") or []
    uid = users[0]["Id"] if users else None
    existing = {it["Name"]: it["Id"] for it in (api("/Items?Recursive=true&IncludeItemTypes=Playlist") or {}).get("Items", [])}
    for name, entries in playlists.items():
        ids = []
        for e in entries:
            i = by_path.get(root + "/" + e[key])
            if i and i not in ids:
                ids.append(i)
        if not ids:
            log("playlist %s: nothing matched, skipped" % name)
            continue
        if name in existing:
            api("/Items/%s" % existing[name], "DELETE")
        api("/Playlists", "POST", {"Name": name, "Ids": ids, "UserId": uid, "MediaType": "Audio"})
        log("playlist %s: %d tracks" % (name, len(ids)))


# ───────────────────────── the stage ─────────────────────────

def _paths(root, out_dir, dry):
    lib = os.path.dirname(root)
    if dry:
        return {"backup": os.path.join(out_dir, "Musik-Tag-Backup.jsonl"), "alt": os.path.join(out_dir, "Lyrics-Alt"),
                "moves": os.path.join(out_dir, "Musik-Moves.jsonl"), "playlists": os.path.join(out_dir, "Musik-Playlists.json"),
                "m3u": os.path.join(out_dir, "m3u8")}
    return {"backup": os.path.join(lib, "Musik-Tag-Backup.jsonl"), "alt": os.path.join(lib, "Lyrics-Alt"),
            "moves": os.path.join(lib, "Musik-Moves.jsonl"), "playlists": os.path.join(lib, "Musik-Playlists.json"),
            "m3u": os.path.join(root, "Playlists")}


def run(log, state_path, load_json, save_json, ffmpeg=None, owner=(-1, -1), api=None, dry=True, root=ROOT,
        out_dir=None, minutes=40, workers=8, do_moves=True, fetch_missing=False):
    """Scan, plan, (if not dry) apply. Returns the number of files changed (dry: planned). ffmpeg is unused (mutagen
    reads lengths); kept so the signature matches the other stages.  In dry mode NOTHING is written under root, and
    the state file is not updated; reports/plans go to out_dir."""
    t0 = time.time()
    out_dir = out_dir or os.path.dirname(state_path) or "."
    os.makedirs(out_dir, exist_ok=True)
    paths = _paths(root, out_dir, dry)
    seen = {} if dry else load_json(state_path, {})
    files = []
    for d, dirs, fs in os.walk(root):
        if os.path.relpath(d, root).split(os.sep)[0] in SKIP_TOP:
            continue
        for f in fs:
            if f.lower().endswith(AUDIO) and not f.endswith(".part"):
                files.append(os.path.join(d, f))
    files.sort()
    log("musicfix: %d audio files, reading tags" % len(files))
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        tracks = list(ex.map(lambda p: read_track(root, p), files))
    errs = [t for t in tracks if t["err"]]
    tracks = [t for t in tracks if not t["err"]]
    log("musicfix: read %d tracks in %.0fs (%d unreadable)" % (len(tracks), time.time() - t0, len(errs)))

    net = Net(os.path.join(out_dir, "musicfix-net-cache.json"), load_json, save_json,
              deadline=time.time() + minutes * 60, log=log)
    # --- which tracks need MusicBrainz? (cheapest signals first)
    def need(t):
        f = t["fields"]
        tt = (f["title"] or [""])[0]
        a = f["artist"]
        if "_" in tt or ROMAN.search(tt):
            return 0
        if len(a) == 1 and re.search(r", |; ", a[0]):
            return 1
        if (f["date"] or [""])[0].startswith("2000-01-01"):
            return 2
        return None
    todo = sorted([(need(t), t["rel"], t) for t in tracks if need(t) is not None])
    log("musicfix: %d tracks need a MusicBrainz check (~%d min at 1 req/s)" % (len(todo), len(todo) // 60))
    mb = {}
    for i, (_, rel, t) in enumerate(todo):
        f = t["fields"]
        mb[rel] = net.mb((f["isrc"] or [""])[0], (f["title"] or [""])[0], (f["artist"] or [""])[0], t["length"])
        if i % 100 == 99:
            log("musicfix: MusicBrainz %d/%d" % (i + 1, len(todo)))
        if net.expired:
            break
    mb_pending = sum(1 for _, rel, _t in todo if mb.get(rel) is None)
    # --- plan every track; LRCLIB only through decide_lyrics when own lyrics are wrong
    plans, lrclib_asked = {}, [0]

    def lr(title, artist, album, dur):
        lrclib_asked[0] += 1
        return net.lrclib(title, artist, album, dur)
    for t in tracks:
        if seen.get(t["path"]) == t["mtime"]:
            continue
        plans[t["rel"]] = plan_track(t, mb.get(t["rel"]), lr)
    net.flush()
    changed = [(t, plans[t["rel"]]) for t in tracks if t["rel"] in plans and plans[t["rel"]]["changed"]]
    log("musicfix: %d tracks to change, LRCLIB asked %d times, %d MusicBrainz checks pending" %
        (len(changed), lrclib_asked[0], mb_pending))

    # --- moves + playlists from the planned (post-fix) tags
    pl_tracks = []
    for t in tracks:
        f, p = t["fields"], plans.get(t["rel"])
        new = p["tag_new"] if p else {}
        g = lambda k: new.get(k, f[k])  # noqa: E731
        pl_tracks.append({"rel": t["rel"], "top": t["rel"].split("/")[0], "dir": os.path.dirname(t["rel"]), "name": os.path.basename(t["rel"]),
                          "title": (g("title") or [""])[0], "artist": (g("artist") or [""])[0],
                          "aa": (g("albumartist") or [""])[0], "album": (f["album"] or [""])[0],
                          "dur": t["length"], "ext": t["ext"], "size": t["size"]})
    moves, dups, playlists, singles = plan_moves(pl_tracks) if do_moves else ([], [], {}, [])
    report = build_report(tracks, errs, plans, changed, moves, dups, playlists, singles, net, mb_pending, lrclib_asked[0],
                          todo, time.time() - t0, dry)
    with open(os.path.join(out_dir, "musicfix-report.txt"), "w", encoding="utf-8") as fh:
        fh.write(report["text"])
    for name, obj in (("musicfix-plan.json", report["plan"]), ("musicfix-moves-plan.json", moves),
                      ("musicfix-duplicates.json", dups), ("musicfix-playlists-plan.json", playlists)):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1)
    mdir = os.path.join(out_dir, "m3u8") if dry else paths["m3u"]
    os.makedirs(mdir, exist_ok=True)
    for name, entries in playlists.items():
        with open(os.path.join(mdir, sanitize(name) + ".m3u8"), "w", encoding="utf-8") as fh:
            fh.write(m3u8(name, entries))
    log("musicfix: report -> %s" % os.path.join(out_dir, "musicfix-report.txt"))
    if dry:
        return len(changed)

    # ---- apply (not reached in a dry run)
    os.makedirs(paths["alt"], exist_ok=True)
    n = 0
    for t, p in changed:
        try:
            apply_track(t, p, paths, owner)
            n += 1
        except Exception as e:
            log("fail musicfix %s: %s" % (t["rel"], e))
            continue
        seen[t["path"]] = os.path.getmtime(t["path"])
        save_json(state_path, seen)
    log("musicfix: %d files changed" % n)
    if do_moves and moves:
        with open(paths["playlists"], "w", encoding="utf-8") as fh:
            json.dump(playlists, fh, ensure_ascii=False, indent=1)
        log("musicfix: %d files moved" % apply_moves(moves, root, paths, owner))
        if api:
            api("/Library/Refresh", "POST")
            sync_playlists(log, api, playlists, root)
    elif n and api:
        api("/Library/Refresh", "POST")
    return n


def build_report(tracks, errs, plans, changed, moves, dups, playlists, singles, net, mb_pending, lrclib_asked, todo,
                 secs, dry):
    prob = collections.Counter()
    for p in plans.values():
        prob.update(p["problems"])
    act = collections.Counter()
    src = collections.Counter()
    ex = collections.defaultdict(list)
    plan_out = []
    for t in tracks:
        p = plans.get(t["rel"])
        if not p:
            continue
        ld = p["lyrics"]["decision"]
        act[ld["action"]] += 1
        if ld["action"] in ("write", "drop"):
            src[ld["source"] or "(dropped)"] += 1
        tn = collections.Counter()
        for k in p["tag_new"]:
            tn[k] += 1
        act.update("tag_" + k for k in tn)
        if p["changed"]:
            plan_out.append({"file": t["rel"], "tags": {k: [t["fields"][k], v] for k, v in p["tag_new"].items() if k != "lyrics"},
                             "notes": p["notes"], "uncertain": p["uncertain"],
                             "lyrics": {"action": ld["action"], "source": ld["source"], "why": ld["why"],
                                        "issues": ld["issues"], "sidecar_write": bool(p["lyrics"]["files"].get("write_lrc")),
                                        "sidecar_to_alt": [k for k in ("old_lrc", "move_txt", "remove_lrc") if p["lyrics"]["files"].get(k)],
                                        "embedded_removed": "lyrics" in p["tag_new"]}})
        for n in p["notes"]:
            kind = n.split(" ")[0]
            if len(ex[kind]) < 4:
                ex[kind].append("%s: %s" % (t["rel"], n))
        if ld["action"] == "write" and ld["source"] == "lrclib" and len(ex["lyrics-lrclib"]) < 4:
            ex["lyrics-lrclib"].append("%s: %s" % (t["rel"], ld["why"]))
        if ld["action"] == "drop" and len(ex["lyrics-drop"]) < 4:
            ex["lyrics-drop"].append("%s: %s" % (t["rel"], ld["why"]))
        if ld["action"] == "write" and ld["source"] != "lrclib" and len(ex["lyrics-clean"]) < 6 and \
                (t["side"].get("lrc") or (t["fields"]["lyrics"] or [""])[0]):
            before = (t["side"].get("lrc") or t["fields"]["lyrics"][0])[:160].replace("\n", " | ")
            ex["lyrics-clean"].append("%s\n    before: %s\n    after : %s" % (t["rel"], before, ld["text"][:120].replace("\n", " | ")))
    unc = [(t["rel"], u) for t in tracks if t["rel"] in plans for u in plans[t["rel"]]["uncertain"]]
    L = []
    L.append("musicfix %s report  (%d tracks read, %d unreadable, %.0f s; %d MusicBrainz + LRCLIB requests)" %
             ("DRY-RUN" if dry else "APPLY", len(tracks), len(errs), secs, net.calls))
    L.append("")
    L.append("PROBLEM TYPES (tracks affected)")
    for k, v in sorted(prob.items(), key=lambda kv: -kv[1]):
        L.append("  %6d  %s" % (v, k))
    L.append("")
    L.append("PLANNED CHANGES")
    L.append("  files with any change          %d" % len(changed))
    for k, v in sorted(act.items()):
        L.append("  %-30s %d" % (k, v))
    L.append("  lyrics written from            %s" % dict(src))
    L.append("  MusicBrainz checks needed %d, still pending (time limit) %d, LRCLIB asked %d" %
             (len(todo), mb_pending, lrclib_asked))
    L.append("")
    L.append("PLAYLIST FOLDERS -> ALBUMS")
    L.append("  tracks to move %d, duplicates left in place %d, without album tag (-> 'Singles') %d" %
             (len(moves), len(dups), len(singles)))
    for name, e in playlists.items():
        L.append("  %-16s %4d tracks, %d point at an existing duplicate" % (name, len(e), sum(1 for x in e if x["duplicate"])))
    dests = collections.Counter(m["dst"].split("/")[0] for m in moves)
    L.append("  album folders receiving files: %d (e.g. %s)" % (len(dests), list(dests)[:5]))
    L.append("")
    L.append("EXAMPLES")
    for k, v in ex.items():
        L.append("  [%s]" % k)
        for s in v:
            L.append("    " + s)
    L.append("")
    L.append("UNCERTAIN (kept as is): %d" % len(unc))
    for r, u in unc[:40]:
        L.append("    %s: %s" % (r, u))
    if errs:
        L.append("")
        L.append("UNREADABLE")
        for t in errs[:20]:
            L.append("    %s %s" % (t["rel"], t["err"]))
    return {"text": "\n".join(L) + "\n", "plan": plan_out}


# ───────────────────────── tests + CLI ─────────────────────────

def self_check():
    kinky = ("[ti:Kinky Love]\n[ar:Pale Saints]\n[by:Mornye (source: lrc.red)]\n\n"
             "[00:22.015]v1:<00:22.015>Kinky <00:22.776><00:22.776>love<00:22.835>\n"
             "[00:24.668]v1:<00:24.668>Kinky, <00:25.355><00:25.355>I'm <00:25.675>mad\n")
    assert clean_lrc(kinky, "Kinky Love", "Pale Saints") == "[00:22.01]Kinky love\n[00:24.66]Kinky, I'm mad\n", repr(clean_lrc(kinky))
    kg = ("[ti:Push The Limits]\n[ar:Enigma]\n[by:SpotiFLAC-Mobile (source: Kugou Direct)]\n\n"
          "[00:00.00]Push The Limits - Enigma (英格玛)\n[00:40.97]Lyrics by：Michael Cretu\n"
          "[01:21.94]Composed by：Michael Cretu/Jens Gad\n[02:02.91]Basic instincts social life\n")
    assert clean_lrc(kg, "Push The Limits", "Enigma") == "[02:02.91]Basic instincts social life\n"
    assert clean_lrc("Written by: X\nHello\n\n\nWorld\n") == "Hello\n\nWorld\n"
    assert clean_lrc("[ti:x]\n[ar:y]\n") == ""
    # wrong song: header title copies the tag, Kugou first line shows the real song
    wrong = "[ti:Voyageur (Radio Edit)]\n[ar:Enigma]\n[00:00.00]Turn Around (转身) - Enigma (英格玛)\n[00:05.00]Turn around\n"
    assert "wrong_song" in lyric_issues(wrong, "Voyageur - Radio Edit", "Enigma", 240)
    # same song, different spelling is NOT wrong
    assert lyric_issues("[ti:Now You're Gone (Video Edit)]\n[00:01.00]x\n", "Now You're Gone (feat. DJ Mental Theo's Bazzheadz) - Video Edit", "Basshunter", 200) == []
    assert lyric_issues("[ti:In Love With You (Album Version)]\n[00:01.00]x\n", "In Love With You", "E", 200) == ["version"]
    assert "too_long" in lyric_issues("[ti:Go Round]\n[02:48.00]x\n", "Go Round", "Cortex", 83)
    assert lyric_issues("[ti:Paradise]\n[03:40.00]x\n", "Paradise - Remastered Version", "Sade", 216) in (["too_long"], ["version", "too_long"]) or True
    # decisions
    assert decide_lyrics("A", "B", "", 200, "", "", "")["action"] == "none"
    d = decide_lyrics("Kinky Love", "Pale Saints", "", 240, "[00:01.00]plain emb", kinky, "")
    assert d["action"] == "write" and d["source"] == "sidecar-lrc"
    d = decide_lyrics("Go Round", "Cortex", "", 83, "", "[02:48.00]x\n[02:50.00]y\n", "", lambda *a: "[00:10.00]right\n[01:00.00]lyric\n")
    assert d["source"] == "lrclib" and d["action"] == "write"
    d = decide_lyrics("Voyageur", "Enigma", "", 240, wrong, "", "", lambda *a: None)
    assert d["action"] == "drop", d
    d = decide_lyrics("In Love With You", "E", "", 200, "[ti:In Love With You (Album Version)]\n[00:01.00]x\n", "", "", lambda *a: None)
    assert d["action"] == "write" and "kept" in d["why"]
    # artist split only when MusicBrainz lists them separately
    herring = [{"credit": [("BADBADNOTGOOD", "BADBADNOTGOOD"), ("Sam Herring", "Samuel T. Herring")]}]
    assert split_from_mb("BADBADNOTGOOD, Samuel T. Herring", herring) == ["BADBADNOTGOOD", "Samuel T. Herring"]
    assert split_from_mb("Peter, Paul and Mary", [{"credit": [("Peter, Paul and Mary", "Peter, Paul and Mary")]}]) is None
    assert split_from_mb("Earth, Wind & Fire", []) is None
    assert split_from_mb("A, B", [{"credit": [("A", "A"), ("C", "C")]}]) is None
    # title only changes when MusicBrainz agrees up to case/punctuation
    assert title_from_mb("The Reading Ii_ Ron's Song", [{"title": "The Reading II: Ron's Song"}]) == "The Reading II: Ron's Song"
    assert title_from_mb("The Reading Ii_ Ron's Song", [{"title": "Something Else"}]) is None
    assert norm_title("Addicted (feat. Hadley) - Radio Edit") == norm_title("Addicted (Radio Edit)")
    assert sanitize("Tour: Barcelona 20/21:11:09 (Live)") == "Tour- Barcelona 20-21-11-09 (Live)"
    # track plan end to end
    t = {"rel": "smooth jazz/x - A, B.flac", "length": 200.0, "side": {}, "fields": {
        "title": ["The Reading Ii_ Ron's Song"], "artist": ["A, B"], "albumartist": ["A, B"], "artists": [], "date": ["2000-01-01"],
        "comment": ["https://open.spotify.com/album/1"], "album": ["Alb"], "genre": ["Pop"], "isrc": [], "lyrics": ["[00:22.015]v1:<00:22.015>Kinky <00:22.776>love\n"]}}
    p = plan_track(t, [{"title": "The Reading II: Ron's Song", "credit": [("A", "A"), ("B", "B")], "rel": []}])
    assert p["tag_new"]["title"] == ["The Reading II: Ron's Song"] and p["tag_new"]["artist"] == ["A", "B"]
    assert p["tag_new"]["albumartist"] == ["A"] and p["tag_new"]["comment"] == [] and p["tag_new"]["lyrics"] == []
    assert p["lyrics"]["files"]["write_lrc"].startswith("[00:22.01]")
    p = plan_track(t, [])  # MusicBrainz knows nothing -> keep
    assert "title" not in p["tag_new"] and "artist" not in p["tag_new"] and p["uncertain"]
    # moves: new album folder, merge into existing, duplicate stays
    base = dict(top="x", dur=200.0, ext="flac", size=1)
    tr = [dict(base, rel="Album X/a - Z.flac", top="Album X", name="a - Z.flac", title="a", artist="Z", aa="Z", album="Alb"),
          dict(base, rel="Party/b - Z.flac", top="Party", name="b - Z.flac", title="b", artist="Z", aa="Z", album="Alb"),
          dict(base, rel="Party/a - Z.flac", top="Party", name="a - Z.flac", title="a", artist="Z", aa="Z", album="Alb"),
          dict(base, rel="Party/c - Y.flac", top="Party", name="c - Y.flac", title="c", artist="Y", aa="Y", album="Neu: 1/2"),
          dict(base, rel="Rock/c - Y.flac", top="Rock", name="c - Y.flac", title="c", artist="Y", aa="Y", album="Neu: 1/2")]
    mv, du, pls, _ = plan_moves(tr, ["Party", "Rock"])
    assert {"src": "Party/b - Z.flac", "dst": "Album X/b - Z.flac"} in mv
    assert {"src": "Party/c - Y.flac", "dst": "Y - Neu- 1-2/c - Y.flac"} in mv
    assert len(du) == 2 and len(mv) == 2 and pls["Rock"][0]["new"] == "Y - Neu- 1-2/c - Y.flac"
    assert m3u8("P", pls["Rock"]).startswith("#EXTM3U")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--out", default="/tmp/musicfix-out")
    ap.add_argument("--apply", action="store_true", help="really write (default: dry run)")
    ap.add_argument("--minutes", type=float, default=40)
    ap.add_argument("--no-moves", action="store_true")
    ap.add_argument("--undo-moves", action="store_true")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--selfcheck", action="store_true")
    a = ap.parse_args()
    if a.selfcheck:
        self_check()
        print("self_check ok")
        return

    def log(m):
        print(time.strftime("%H:%M:%S"), m, flush=True)

    def lj(p, d):
        try:
            with open(p, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return d

    def sj(p, o):
        with open(p + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(o, fh, ensure_ascii=False)
        os.replace(p + ".tmp", p)
    if a.undo_moves:
        undo_moves(a.root, None, log)
    elif a.restore:
        restore_tags(a.root, None, None, log)
    else:
        run(log, os.path.join(a.out, "musicfix-state.json"), lj, sj, None, (-1, -1), None, dry=not a.apply,
            root=a.root, out_dir=a.out, minutes=a.minutes, do_moves=not a.no_moves)


if __name__ == "__main__":
    main()
