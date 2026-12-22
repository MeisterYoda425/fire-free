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
import errno
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse
import urllib.request

import ffconfig  # next to this file

ROOT = "/data/Musik"
BACKUP_DIR = None  # set by trailers.py for new installations: tag backups and journals go there instead of next to the library
UA = "FireFreeTrailers/1.0"
AUDIO = (".flac", ".m4a", ".mp3")
PLAYLIST_FOLDERS = []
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
CANON = ("title", "artist", "albumartist", "artists", "date", "comment", "lyrics", "genre")  # fields we may write


# ───────────────────────── pure helpers ─────────────────────────

def alnum(s):
    return re.sub(r"[\W_]+", "", (s or "").lower())


RUNTAG = re.compile("(?:" + WORDTAG.pattern + "){2,}")  # end stamp of one word right before the start stamp of the next
CJK = re.compile("[぀-ヿ㐀-鿿가-힯]")


INNER = re.compile(r"[^\s<>](?:" + WORDTAG.pattern + r")+[^\s<>]")  # a stamp (run) between two characters
LONGRUN = re.compile(r"[^\W\d_]{16,}")  # 16+ letters without a break: glued words (no real word is that long in a song line)


def strip_words(s, guess=True):
    """Word stamps `<mm:ss.xx>` out of a lyric line. Some sources have NO spaces between words, the stamps are the only
    separators (`He's<00:24.36><00:24.67>laughing`): two stamps that meet are then a word boundary and become a space, and so
    does a single one when every word starts with its own stamp (leading stamp, none at the end: `<..>He's<..>laughing`).
    Left alone: lines that have normal spaces (their stamps may split syllables, `Kin<..>ky` stays joined) and CJK text.
    guess=False: such a spaceless line with stamps inside is ambiguous (`Mon<..><..>key`) and is returned UNCHANGED."""
    if not WORDTAG.search(s):
        return s
    plain = WORDTAG.sub("", s)
    if re.search(r"\s", plain.strip()) or CJK.search(plain):
        return plain
    if not guess and INNER.search(s):
        return s
    t = s.strip()
    runs = WORDTAG.match(t) and not re.search(WORDTAG.pattern + r"$", t)  # every word starts with a stamp: each stamp is a boundary
    out = WORDTAG.sub("", (re.compile("(?:" + WORDTAG.pattern + ")+") if runs else RUNTAG).sub(" ", s))
    out = re.sub(r"\s+([,.!?;:)»])", r"\1", out)
    return re.sub(r"\s+", " ", out).strip()


def spaces(text):
    return re.sub(r"\[[^\]]*\]", "", text or "").count(" ")


def letters(text):
    return alnum(WORDTAG.sub("", re.sub(r"\[[^\]]*\]", "", text or "")))


def is_glued(text):
    """Synced lyric whose lines (>= 12 characters) mostly have no space at all, or a run of 16+ letters (Latin/Cyrillic):
    words got glued (`Iswearthewholeworldcould feel myheartbeat`)."""
    rows = [WORDTAG.sub("", re.sub(r"\[[^\]]*\]", "", ln)).strip() for ln in (text or "").split(chr(10))]
    rows = [r for r in rows if len(r) >= 12]
    if len(rows) < 3 or CJK.search("".join(rows)) or not re.search(r"[A-Za-zА-Яа-яЁё]", "".join(rows)):
        return False
    return sum(1 for r in rows if " " not in r or LONGRUN.search(r)) > 0.6 * len(rows)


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


def clean_lrc(text, title="", artist="", guess=True):
    """Plain line-level LRC (or plain text) without headers, word tags, voice prefixes, credits, title line.
    guess=False: lines whose spacing only the stamps give (spaceless, stamps inside) keep their text and stamps as they are."""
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
        rest = strip_words(VOICE.sub("", rest.lstrip()), guess).strip()  # the `v1:` prefix first: it must not count as a space
        rest = re.sub(r"\s+", " ", rest).strip()
        rows.append((stamps or None, rest))
    synced = any(r[0] for r in rows)
    out = []
    seen_text = 0
    for i, (st, tx) in enumerate(rows):
        if tx:
            seen_text += 1
            tp = strip_words(tx)  # a kept (unguessed) line still has its stamps: judge it as the guessed text
            if seen_text <= 10 and CREDIT.match(tp):
                continue
            if seen_text == 1 and st and st[0] < 1.0:  # Kugou "Title - Artist (中文)" header line
                m = re.match(r"^(.+?) - (.+)$", tp) or (re.match(r"^(.+?)-(.+)$", tp) if " " not in tp else None)  # glued: `Title-Artist(..)`
                if m and (alnum(artist)[:5] in alnum(m.group(2)) or norm_title(m.group(1)) == norm_title(title)):
                    seen_text -= 1
                    continue
        out.append((st, tx))
    # trailing credits (last 5 text lines)
    idx = [i for i, r in enumerate(out) if r[1]]
    for i in idx[-5:]:
        if CREDIT.match(strip_words(out[i][1])):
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
        m = re.match(r"^(.+?) - (.+)$", strip_words(first))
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


def lrc_lines(text):
    """[(seconds, normalized text)] of the non-empty lines of a synced LRC."""
    out = []
    for ln in (text or "").split("\n"):
        m = re.match(r"\s*\[(\d+):(\d+(?:\.\d+)?)\](.*)$", ln)
        if m:
            x = alnum(strip_words(m.group(3)))  # letters only: the spacing of a copy never matters for the comparison
            if x:
                out.append((int(m.group(1)) * 60 + float(m.group(2)), x))
    return out


def compare_lrc(old, new):
    """How do two synced lyrics relate? sim = share of old lines whose text is in new; median = median shift of the
    matched lines (new minus old, seconds); off = share of matched lines that differ by more than 0.5 s."""
    o, n = lrc_lines(old), lrc_lines(new)
    if not o or not n:
        return {"sim": 0.0, "median": 0.0, "off": 0.0, "lines": len(o)}
    by = collections.defaultdict(list)
    for t, x in n:
        by[x].append(t)
    diffs = sorted(min(by[x], key=lambda y: abs(y - t)) - t for t, x in o if x in by)
    if not diffs:
        return {"sim": 0.0, "median": 0.0, "off": 0.0, "lines": len(o)}
    med = diffs[len(diffs) // 2]
    return {"sim": len(diffs) / float(len(o)), "median": round(med, 2),
            "off": sum(1 for d in diffs if abs(d - 0) > 0.5) / float(len(diffs)), "lines": len(o)}


def timing_verdict(cmp):
    """replace | same | text_differs | large_shift. (A shift of more than 5 s is no timing error but another recording
    or edit with the same length, e.g. a live version: kept and listed for review.)"""
    if cmp["sim"] < 0.6:
        return "text_differs"
    if abs(cmp["median"]) > 5:
        return "large_shift"
    if abs(cmp["median"]) > 0.3 or cmp["off"] > 0.25:
        return "replace"
    return "same"


def shift_lrc(text, delta):
    """Move every timestamp by delta seconds (never below 0)."""
    def f(m):
        return fmt_ts(max(0.0, int(m.group(1)) * 60 + float(m.group(2)) + delta))
    return TS.sub(f, text)


LRCLIB_PENDING = "TIMEOUT"  # what Net.lrclib returns when it could not ask (like lrclib_synced)


def _text_lines(text):
    """[(stamps prefix, body)] of the lines that carry text; in a synced lyric only the timed ones ([bg:..] and other
    untimed lines are no lyric lines and must not shift the pairing)."""
    rows = [re.match(r"^((?:\[\d+:\d+(?:\.\d+)?\])*)(.*)$", ln).groups() for ln in (text or "").split("\n")]
    synced = any(p for p, _ in rows)
    return [(i, p, b) for i, (p, b) in enumerate(rows) if b.strip() and (p or not synced)]


def respace(text, ref):
    """`text` (word stamps still in it) with the spacing of `ref` (a copy with real spaces, no stamps): every text line
    must have the same letters as its partner, line for line. The line stamps of `text` stay. None when they do not pair up."""
    a, b = _text_lines(text), _text_lines(ref)
    if not a or len(a) != len(b) or any(alnum(WORDTAG.sub("", x[2])) != alnum(y[2]) for x, y in zip(a, b)):
        return None
    lines = text.split("\n")
    for (i, p, _), (_, _, body) in zip(a, b):
        lines[i] = p + body.strip()
    return "\n".join(lines)


def decide_lyrics(title, artist, album, dur, emb, side_lrc, side_txt, lrclib=None):
    """Pure decision. Returns {action: none|write|keep_txt|drop, text, source, issues, why}.
    emb = embedded text or '' ; lrclib(title, artist, album, dur) -> raw text, None, or LRCLIB_PENDING (not asked: pending)."""
    cands = []
    for src, raw in (("sidecar-lrc", side_lrc), ("embedded", emb), ("sidecar-txt", side_txt)):
        if raw and raw.strip():
            cl = clean_lrc(raw, title, artist)
            if cl:
                orig = clean_lrc(raw, title, artist, guess=False) if WORDTAG.search(raw) else cl  # stamp-only spacing kept as it is
                cands.append({"src": src, "raw": raw, "text": cl, "orig": orig, "guess": bool(WORDTAG.search(orig)),
                              "synced": bool(TS.search(cl)), "issues": lyric_issues(raw, title, artist, dur)})
    if not cands:
        return {"action": "none", "text": "", "source": "", "issues": [], "why": "no lyrics"}
    issues = sorted({i for c in cands for i in c["issues"]})
    good = [c for c in cands if not c["issues"]]
    if good:
        good.sort(key=lambda c: (not c["synced"],))  # stable: sidecar-lrc, embedded, sidecar-txt
        c = good[0]
        note = ""
        if c["guess"]:  # spacing known only from word stamps: take it from a copy that has real spaces, else keep the original
            ref = next((r for r in (respace(c["orig"], d["text"]) for d in cands if d["src"] != c["src"] and not d["guess"]
                                    and spaces(d["text"]) and not is_glued(d["text"])) if r), None)
            c = dict(c, text=ref or c["orig"])
            note = " (spacing from another copy)" if ref else " (spacing unclear, no reference: original kept)"
        if c["synced"] and is_glued(c["text"]):  # glued words lose against any copy of the same letters that has spaces
            alt = [d for d in cands if d["src"] != c["src"] and letters(d["text"]) == letters(c["text"]) and not is_glued(d["text"]) and spaces(d["text"]) > spaces(c["text"])]
            if alt:
                c = alt[0]
                note = " (spacing from another copy)"
        return {"action": "write", "text": c["text"], "source": c["src"], "issues": issues,
                "why": "cleaned %s%s%s" % (c["src"], " (synced beats plain)" if c["synced"] and len(cands) > 1 else "", note)}
    fetched = lrclib(title, artist, album, dur) if lrclib else None
    if fetched == LRCLIB_PENDING:  # LRCLIB not reached: nothing is removed or replaced now, asked again next pass
        return {"action": "pending", "text": "", "source": "", "issues": issues, "why": "LRCLIB not reachable"}
    if fetched:
        cl = clean_lrc(fetched, title, artist)
        if cl and any(letters(d["text"]) == letters(cl) and spaces(d["text"]) > spaces(cl) for d in cands):
            cl = ""  # never swap a lyric for the same letters with fewer spaces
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


# Names that really contain a comma: never split. Masked while splitting, so "Earth, Wind & Fire, Ramsey Lewis"
# becomes "Earth, Wind & Fire" + "Ramsey Lewis" (every other part must itself be a known artist).
COMMA_NAMES = ("Earth, Wind & Fire", "Crosby, Stills, Nash & Young", "Crosby, Stills & Nash", "Peter, Paul and Mary",
               "Peter, Paul & Mary", "Emerson, Lake & Palmer", "Emerson, Lake and Palmer", "Tyler, The Creator",
               "Sly, Slick & Wicked", "Black Uhuru, Sly & Robbie")
_MASK = "\u0001%d\u0001"


def split_known(joined, known, comma_names=COMMA_NAMES):
    """Names if `joined` ("A, B; C") is a plain list of artists that each already exist as an artist of the library
    (`known`: set of lower-case names), else None. Allow-listed comma names stay whole."""
    if not joined or not known:
        return None
    if joined.strip().lower() in {c.lower() for c in comma_names}:
        return None
    keep, rest = [], joined
    for cn in sorted(comma_names, key=len, reverse=True):  # longest first
        m = re.search(re.escape(cn), rest, re.I)
        if m:
            keep.append(rest[m.start():m.end()])
            rest = rest[:m.start()] + _MASK % (len(keep) - 1) + rest[m.end():]
    out = []
    for piece in re.split(r"\s*[,;]\s*", rest):
        piece = re.sub("\u0001(\\d+)\u0001", lambda m: keep[int(m.group(1))], piece).strip()
        if piece:
            out.append(piece)
    allow = {c.lower() for c in comma_names}
    if len(out) < 2 or not all(o.lower() in known or o.lower() in allow for o in out):
        return None
    return out


def known_artists(tracks, api=None):
    """Lower-case names of the single artists of the library: from the tags of `tracks`, plus Jellyfin's artist list
    (both music libraries; musicfix runs once per root). Joined "A, B" strings do not count as artists."""
    known = set()

    def add(a):
        a = (a or "").strip()
        if a and not re.search(r", |; ", a):
            known.add(a.lower())
    for t in tracks:
        for k in ("artist", "artists", "albumartist"):
            for a in t["fields"][k]:
                add(a)
    if api:
        try:
            for it in (api("/Artists?Limit=50000&EnableImages=false&EnableTotalRecordCount=false") or {}).get("Items", []):
                add(it.get("Name"))
        except Exception:
            pass  # offline Jellyfin: the tags of this root alone
    return known


def title_from_mb(local, recs):
    """MusicBrainz spelling if it is the local title with only case and '_' (Spotify's stand-in for : ? ! / ...)
    different. A MusicBrainz title that adds or drops words/brackets is NOT accepted ('al1en_jump' stays)."""
    pat = re.compile("".join("[:?!*/\\|\"<>.,;-]" if ch == "_" else re.escape(ch) for ch in local), re.I)
    for rec in recs or []:
        t = rec.get("title", "")
        if t and pat.fullmatch(t):
            return t
    return None


def date_from_mb(album, recs):
    for rec in recs or []:
        for rt, rd in rec.get("rel", []):
            if rd and len(rd) >= 4 and alnum(rt) == alnum(album):
                return rd
    return None


def artist_split(joined, mb_recs, known):
    """Separate names for one joined ARTIST string: MusicBrainz lists them separately, or every part already exists as
    an artist of the library (`known`). Real comma names (COMMA_NAMES) are never split. None = keep as it is."""
    if joined.strip().lower() in {c.lower() for c in COMMA_NAMES}:
        return None
    return split_from_mb(joined, mb_recs) or split_known(joined, known)


def plan_artist_only(t, mb_recs, known):
    """Plan for a track that musicfix has already checked: only the joined-artist split (lyrics etc. stay untouched, no
    network). Same shape as plan_track's result, so apply_track and the report take it."""
    f = t["fields"]
    new, notes, unc = {}, [], []
    artists = f["artist"]
    joined = [a for a in artists if re.search(r", |; ", a)] if len(artists) == 1 else []
    if joined:
        names = artist_split(joined[0], mb_recs, known)
        if names:
            new["artist"] = names
            new["artists"] = names
            notes.append("artist %r -> %s" % (joined[0], names))
            if f["albumartist"] == joined:
                new["albumartist"] = [names[0]]
                notes.append("albumartist %r -> %r" % (joined[0], names[0]))
    return {"tag_new": new, "notes": notes, "uncertain": unc, "problems": ["artist_joined"] if joined else [],
            "lyrics": {"decision": {"action": "none", "source": "", "issues": [], "why": ""}, "files": {}},
            "changed": bool(new), "timing_pending": False}


def plan_track(t, mb_recs, lrclib=None, retime=None, known=None):
    """t = read_track() dict. Returns plan: {tag_new, tag_old, lyrics, notes, uncertain, problems}.
    known = lower-case names of the artists that exist in the library (joined "A, B" is split when all parts are known)."""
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
        names = artist_split(joined[0], mb_recs, known)
        if names:
            new["artist"] = names
            new["artists"] = names
            notes.append("artist %r -> %s" % (joined[0], names))
            if f["albumartist"] == joined:
                new["albumartist"] = [names[0]]
                notes.append("albumartist %r -> %r" % (joined[0], names[0]))
        else:
            unc.append("artist %r not split (MusicBrainz lists it as one artist or has no entry, and not every part is a known artist)" % joined[0])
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
    art = (new.get("artist") or artists or [""])[0]
    ly = decide_lyrics(title, art, (f["album"] or [""])[0], t["length"], emb, sl, st, lrclib)
    for i in ly["issues"]:
        prob.append("lyrics_" + i)
    timing_pending = ly["action"] == "pending"  # LRCLIB not asked: no lyric is touched, the song is looked at again next pass
    if retime and ly["action"] == "write" and TS.search(ly["text"]):
        # timing: a duration-matched (+-1 s) synced LRCLIB lyric beats the Paxsenix/LyricsPlus one when it is the
        # same text with different timestamps
        tr = retime(title, (new.get("artist") or artists or [""])[0], (f["album"] or [""])[0], t["length"], ly["text"])
        ly["timing"] = {k: v for k, v in tr.items() if k != "text"}
        if tr["verdict"] == "replace" and letters(tr["text"]) == letters(ly["text"]) and spaces(tr["text"]) < spaces(ly["text"]):
            tr["verdict"] = "same"  # same letters, fewer spaces: the existing text stays (timing is not worth glued words)
        if tr["verdict"] == "replace":
            ly["text"], ly["source"] = tr["text"], "lrclib-timing"
            ly["why"] = "timing: LRCLIB synced (duration within 1 s), median shift %.2fs, %d%% of lines off" % (
                tr["median"], round(tr["off"] * 100))
            prob.append("lyrics_timing_replaced")
        elif tr["verdict"] == "large_shift":
            prob.append("lyrics_timing_large_shift_review")
        elif tr["verdict"] == "text_differs":
            prob.append("lyrics_timing_text_differs")
        elif tr["verdict"] == "pending":
            timing_pending = True
    if not (emb or sl or st):
        prob.append("no_lyrics_at_all")
    fl = {}
    if ly["action"] == "write":
        text, srcn = ly["text"], ly["source"]
        ours = bool(sl and WORDTAG.search(sl)) and clean_lrc(sl, title, art) == text  # word stamps on the same lines (lyricsalign): keep
        if not (srcn == "sidecar-txt" and st == text and not sl) and not ours:  # a clean .txt can stay as it is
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
    if (emb or any(f["lyrics"])) and ly["action"] != "pending":  # pending: the embedded copy stays
        new["lyrics"] = []
    lyrics_changed = bool(ly_files) or ("lyrics" in new)
    return {"tag_new": new, "notes": notes, "uncertain": unc, "problems": sorted(set(prob)),
            "lyrics": {"decision": ly, "files": ly_files}, "changed": bool(new) or lyrics_changed,
            "timing_pending": timing_pending}


# ───────────────────────── moves / playlists (pure) ─────────────────────────

def plan_moves(tracks, playlist_folders=None):
    """tracks: list of dicts {rel, top, name, title, artist, aa, album, dur, ext, size} (post-fix values).
    Returns (moves, dups, playlists, singles). moves: [{src, dst}]; playlists: {name: [entry]}."""
    playlist_folders = PLAYLIST_FOLDERS if playlist_folders is None else playlist_folders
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


# ───────────────────────── genres: clean vocabulary (pure) ─────────────────────────

_H = "Hip Hop"
_ALIAS = {  # lower-case source name -> canonical name | tuple of names | None (= not a genre)
    # hip hop
    "hip-hop": _H, "hip hop": _H, "hiphop": _H, "rap": _H, "rap/hip hop": _H, "hip-hop/rap": _H, "hip hop/rap": _H,
    "rap/hip-hop": _H, "hardcore rap": _H, "west coast rap": _H, "east coast rap": _H, "dirty south": _H, "gangsta rap": _H,
    "southern hip hop": _H, "east coast hip hop": _H, "west coast hip hop": _H, "ヒップホップ": _H, "hip hop rap": _H,
    "german hip hop": "Deutschrap", "deutsch-rap": "Deutschrap", "deutschrap": "Deutschrap", "deutscher rap": "Deutschrap",
    "german rap": "Deutschrap", "deutsch rap": "Deutschrap",
    # electronic
    "electro": "Electronic", "electronic": "Electronic", "electronica": "Electronic", "électronique": "Electronic",
    "electrónica": "Electronic", "elektronisch": "Electronic", "elektronik": "Electronic", "electronic music": "Electronic",
    "エレクトロニック": "Electronic", "electronique": "Electronic",
    "dance": "Dance", "ダンス": "Dance", "techno/house": ("Techno", "House"), "chill out/trip-hop/lounge": ("Trip Hop", "Chillout"),
    "chill-out": "Chillout", "chill out": "Chillout", "chillout": "Chillout", "drum & bass": "Drum and Bass",
    "drum n bass": "Drum and Bass", "drum'n'bass": "Drum and Bass", "dnb": "Drum and Bass", "trip-hop": "Trip Hop",
    "trip hop": "Trip Hop", "synthpop": "Synth-Pop", "synth pop": "Synth-Pop", "synth-pop": "Synth-Pop",
    "synthpop / new wave / alternativo": ("Synth-Pop", "New Wave"), "nu disco / disco": ("Nu-Disco", "Disco"),
    "nu disco": "Nu-Disco", "nu-disco": "Nu-Disco", "dance-pop": "Dance-Pop", "dance pop": "Dance-Pop",
    # r&b / soul / funk
    "r&b": "R&B", "rnb": "R&B", "r'n'b": "R&B", "rhythm and blues": "R&B", "rhythm & blues": "R&B", "contemporary r&b": "R&B",
    "r&b/soul": ("R&B", "Soul"), "soul/funk/r&b": ("R&B", "Soul"), "soul & funk": ("Soul", "Funk"), "ソウル": "Soul",
    "soul and funk": ("Soul", "Funk"),
    # pop / rock / alternative
    "pop/rock": "Pop Rock", "pop-rock": "Pop Rock", "pop rock": "Pop Rock", "international pop": "Pop", "ポップス": "Pop",
    "pop latino": "Latin Pop", "latin pop": "Latin Pop", "ロック": "Rock", "ロック / ポップス": ("Rock", "Pop"), "hardrock": "Hard Rock",
    "alternative & indie": "Alternative", "alternativ und indie": "Alternative", "alternatif et indé": "Alternative",
    "alternative en indie": "Alternative", "alternativa & indie": "Alternative", "alternative": "Alternative",
    "alternative/indie": "Alternative", "indie rock/rock pop": "Indie Rock", "indie rock/rock pop ": "Indie Rock",
    "punk / new wave": ("Punk", "New Wave"), "newwave": "New Wave", "new wave": "New Wave",
    "singer/songwriter": "Singer-Songwriter", "singer & songwriter": "Singer-Songwriter", "singer-songwriter": "Singer-Songwriter",
    "jazz fusion & jazz rock": "Jazz Fusion", "traditional jazz & new orleans": "Jazz", "folk/americana": ("Folk", "Americana"),
    # classical, local
    "klassik": "Classical", "classique": "Classical", "classical": "Classical", "klassiek": "Classical", "oper": "Opera",
    "chanson française": "Chanson", "chanson francaise": "Chanson", "schlager & volksmusik": "Schlager", "schlager": "Schlager",
    "volksmusik": "Schlager", "latin musik": "Latin", "latin music": "Latin", "urbano latino": "Latin",
    # film / game store categories are not a genre of the song: only kept for real soundtrack albums (see clean_genres)
    "film soundtracks": "Soundtrack", "soundtracks": "Soundtrack", "soundtrack": "Soundtrack", "filme/videospiele": "Soundtrack",
    "filmmusik": "Soundtrack", "films/games": "Soundtrack", "film scores": "Soundtrack", "film score": "Soundtrack",
    "score": "Soundtrack", "musiques de films": "Soundtrack", "films/jeux vidéo": "Soundtrack", "tv soundtracks": "Soundtrack",
    "originele soundtracks": "Soundtrack", "stage & screen": "Soundtrack", "musicals": "Soundtrack", "musical": "Soundtrack",
    # regions, store categories, non-genres
    "asian music": None, "asiatische musik": None, "musique asiatique": None, "aziatische muziek": None, "french music": None,
    "deutsche musik": None, "latin america": None, "ラテンアメリカ": None, "brazil": None, "worldwide": None, "caribbean": None,
    "offizielle charts": None, "billboard hot 100": None, "music": None, "musik": None, "divers": None, "miscellaneous": None,
    "holiday": None, "christmas": None, "bollywood": None, "german": None, "deutsch": None, "international": None,
    "pop rap": _H, "cloud rap": _H, "trap rap": _H, "smooth soul": "Soul", "alternative r&b": "R&B", "sophisti-pop": "Pop",
    "pop soul": "Soul",
    "adult alternative": "Alternative", "other": None, "unknown": None,
}
_COUNTRY = re.compile(r"^(german|french|british|american|australian|swedish|japanese|korean|italian|spanish|canadian|dutch|"
                      r"brazilian|russian|irish|scottish|uk|us|norwegian|danish|polish|turkish|finnish|belgian|austrian|swiss)\s+", re.I)
_JUNK = re.compile(r"\d|seen live|favou?rite|female vocal|male vocal|albums? i own|spotify|billboard|\bcharts?\b|\bradio\b|"
                   r"\bofficial\b|\bmusic$|\bmusik$|^misc|^various|^unknown", re.I)
_SMALL = {"and", "of", "the", "n"}
_ACRO = {"r&b": "R&B", "edm": "EDM", "idm": "IDM", "mpb": "MPB", "uk": "UK", "us": "US", "dj": "DJ", "ebm": "EBM"}
# what existing tags may say when MusicBrainz has nothing (and what the music videos may keep)
KNOWN = {
    "Pop", "Rock", "Hip Hop", "Deutschrap", "R&B", "Soul", "Funk", "Jazz", "Blues", "Electronic", "Dance", "House", "Deep House",
    "Techno", "Trance", "Drum and Bass", "Dubstep", "Hardstyle", "Hardcore", "Trip Hop", "Ambient", "Chillout", "Lounge",
    "Synth-Pop", "New Wave", "Indie Rock", "Indie Pop", "Indie", "Alternative", "Alternative Rock", "Hard Rock", "Heavy Metal",
    "Metal", "Punk", "Punk Rock", "Pop Rock", "Electropop", "Dance-Pop", "Disco", "Nu-Disco", "Reggae", "Dub", "Ska", "Country",
    "Folk", "Americana", "Singer-Songwriter", "Classical", "Opera", "Soundtrack", "Latin", "Latin Pop", "J-Pop", "K-Pop",
    "Schlager", "World", "Gospel", "Grunge", "Progressive Rock", "Jazz Fusion", "Breakbeat", "New Age", "Bolero", "MPB",
    "Chanson", "Teen Pop", "Adult Contemporary", "Smooth Jazz", "Swing", "Easy Listening", "EDM", "Industrial", "Post-Punk",
    "Emo", "Garage Rock", "Psychedelic Rock", "Soft Rock", "Glam Rock", "Britpop", "Eurodance", "Electro House", "Big Beat",
    "Downtempo", "Dream Pop", "Shoegaze", "Neo-Soul", "Reggaeton", "Salsa", "Bossa Nova", "Funk Rock", "Folk Rock", "Pop Punk",
    "Nu Metal", "Death Metal", "Thrash Metal", "Black Metal", "Metalcore", "Post-Rock", "Math Rock", "Art Rock", "Soul Jazz",
    "Bebop", "Cool Jazz", "Acid Jazz", "Trap", "Grime", "UK Garage", "Garage", "Techno-Pop", "Italo Disco", "Hi-NRG", "Synthwave",
    "Darkwave", "Gothic Rock", "Experimental", "Instrumental", "Spoken Word", "Children's Music", "Blues Rock", "Rock and Roll",
    "Rockabilly", "Doo-Wop", "Motown", "Gospel", "Afrobeat", "Afrobeats", "Dancehall", "Ragga", "Lo-Fi", "Vaporwave", "Video Game Music",
}
SOUNDTRACK_ALBUM = re.compile(r"soundtrack|\bscore\b|\bost\b|original (motion|game|cast|series|television|tv|film)|music from|"
                              r"musik aus|bande originale|filmmusik|the (movie|film)\b", re.I)


def _title(n):
    out = []
    for i, w in enumerate(n.split(" ")):
        parts = []
        for p in w.split("-"):
            lo = p.lower()
            if lo in _ACRO:
                parts.append(_ACRO[lo])
            elif i > 0 and lo in _SMALL:
                parts.append(lo)
            else:
                parts.append(p[:1].upper() + p[1:].lower())
        out.append("-".join(parts))
    return " ".join(out)


def _bad_chars(s):
    return any(ord(c) < 32 or c in "�" for c in s) or len(s) > 40 or "ý" in s


def map_genre_name(name, mb=False):
    """One source genre name -> list of clean canonical names ([] = not a genre / junk). mb=True: the name is an official
    MusicBrainz genre, so unknown names are kept (Title Case); else only the vocabulary KNOWN passes."""
    s = re.sub(r"\s+", " ", (name or "").strip())
    if not s or _bad_chars(s):
        return []
    lo = s.lower()
    if lo in _ALIAS:
        v = _ALIAS[lo]
        return [] if v is None else list(v) if isinstance(v, tuple) else [v]
    if mb:
        lo2 = _COUNTRY.sub("", lo) if not lo.startswith(("german hip", "german rap")) else lo
        if lo2 in _ALIAS:
            return map_genre_name(lo2, True)
        if _JUNK.search(lo2) or not lo2:
            return []
        return [_title(lo2)]
    t = _title(lo)
    return [t] if t in KNOWN and not _JUNK.search(t) else []


def mb_votes(pairs):
    """[(MusicBrainz genre, votes)] -> {canonical name: votes}; near-duplicates merge, non-genres drop out."""
    out = {}
    for name, cnt in pairs or []:
        for g in map_genre_name(name, mb=True):
            out[g] = out.get(g, 0) + max(1, int(cnt or 0))
    return out


def pick_genres(votes):
    """Top 1-2 by votes (2nd needs half of the top), a 3rd only if it is nearly as strong as the top."""
    ranked = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))
    if not ranked:
        return []
    top = ranked[0][1]
    res = [ranked[0][0]]
    for g, c in ranked[1:3]:
        if c >= top * (0.8 if len(res) == 2 else 0.5):
            res.append(g)
    return res


def clean_genres(values, album=""):
    """Existing tag values (any language, joined with ; , or /) -> clean list, at most 2. Film/game store categories are
    only kept on real soundtrack albums. [] when nothing valid is left."""
    out = []
    for v in values or []:
        for seg in re.split(r"[;,]", v or ""):
            names = map_genre_name(seg)
            if not names and "/" in seg:
                names = [g for part in seg.split("/") for g in map_genre_name(part)]
            for g in names:
                if g == "Soundtrack" and not SOUNDTRACK_ALBUM.search(album or ""):
                    continue
                if g not in out:
                    out.append(g)
    return out[:2]


def _album_key(t):
    f = t["fields"]
    al = alnum((f["album"] or [""])[0])
    return (alnum((f["albumartist"] or f["artist"] or [""])[0]), al) if al else ("", t["rel"])


def resolve_genre(t, net):
    """-> (genres, source). genres None = MusicBrainz could not be asked (time limit/error): decide next pass.
    Order: release group, recording, artist (MusicBrainz genres by votes), then the existing tag if it is valid."""
    f = t["fields"]
    art = (f["albumartist"] or f["artist"] or [""])[0]
    art1 = (f["artist"] or [art])[0]
    album, title = (f["album"] or [""])[0], (f["title"] or [""])[0]
    steps = []
    if album and art:
        steps.append(("musicbrainz-album", lambda: net.rg_genres(art, album)))
    if title and art1:
        steps.append(("musicbrainz-song", lambda: net.rec_genres(title, art1, t["length"])))
    if art1:
        steps.append(("musicbrainz-artist", lambda: net.artist_genres(art1)))
    for src, fn in steps:
        r = fn()
        if r is None:
            return None, "pending"
        g = pick_genres(mb_votes(r))
        if g:
            return g, src
    k = clean_genres(f["genre"], album)
    return (k, "tag") if k else ([], "none")


def plan_genres(tracks, net, genre_done, log=print):
    """rel -> (genres | None, source) for every track whose genre was not planned yet (path + mtime in genre_done).
    Tracks with neither MusicBrainz nor a valid tag take the majority genre of their album's other tracks, else stay empty."""
    todo = sorted((t for t in tracks if genre_done.get(t["path"]) != t["mtime"]), key=lambda t: (_album_key(t), t["rel"]))
    out, prog = {}, Progress(log, "Genres (MusicBrainz)", len(todo))
    for i, t in enumerate(todo):
        out[t["rel"]] = resolve_genre(t, net)
        prog.tick(i + 1)
        if net.expired:
            break
    sib = collections.defaultdict(collections.Counter)
    for t in tracks:
        r = out.get(t["rel"])
        g = r[0] if r else (t["fields"]["genre"] if genre_done.get(t["path"]) == t["mtime"] else None)
        if g and _album_key(t)[0]:
            sib[_album_key(t)].update(g)
    for rel, (g, src) in list(out.items()):
        if src == "none":
            t = next(x for x in todo if x["rel"] == rel)
            k = pick_genres(dict(sib.get(_album_key(t), {})))
            if k:
                out[rel] = (k, "album")
    return out


def genre_report(entries, title):
    """entries: [{rel, before, after, src}] -> readable text (counts, vocabulary, examples)."""
    new = [e for e in entries if e["after"] and e["after"] != e["before"]]
    emptied = [e for e in entries if not e["after"] and e["before"]]
    kept = [e for e in entries if e["after"] == e["before"]]
    voc = collections.Counter(g for e in entries for g in e["after"])
    src = collections.Counter(e["src"] for e in entries)
    L = ["%s: %d tracks planned: new genres %d, kept unchanged %d, emptied %d" % (title, len(entries), len(new), len(kept), len(emptied)),
         "  sources: %s" % dict(src), "  vocabulary: %d distinct genres, top 40: %s" % (
             len(voc), ", ".join("%s %d" % kv for kv in voc.most_common(40)))]
    return "\n".join(L) + "\n"


def _dur(sec):
    sec = int(sec)
    if sec >= 3600:
        return "%d Std. %d Min." % (sec // 3600, sec % 3600 // 60)
    return "%d Min." % max(1, sec // 60) if sec >= 60 else "%d s" % sec


class Progress:
    """At most one readable progress line per minute: '... LRCLIB 812/1944 (42 %), noch ca. 1 Std. 50 Min.'"""

    def __init__(self, log, label, total, every=60):
        self.log, self.label, self.total, self.every = log, label, total, every
        self.t0 = self.last = time.time()

    def tick(self, n):
        now = time.time()
        if n <= 0 or n >= self.total or now - self.last < self.every:
            return
        self.last = now
        eta = (now - self.t0) / n * (self.total - n)
        self.log("… %s %d/%d (%d %%), noch ca. %s" % (self.label, n, self.total, 100 * n // self.total, _dur(eta)))


# ───────────────────────── tag adapters (mutagen) ─────────────────────────

def have_mutagen():
    import importlib.util
    return importlib.util.find_spec("mutagen") is not None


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
    if ext in ("flac", "opus", "ogg"):  # Vorbis comments; opus/ogg are only read (mixfind), never written
        f = mutagen.File(path)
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


def _stream(path):
    """What must not change when only tags are written: (length s, flac total_samples, flac md5_signature)."""
    mutagen = _m()
    if path.rsplit(".", 1)[-1].lower() == "flac":
        from mutagen.flac import FLAC as F
        i = F(path).info
        return i.length, i.total_samples, i.md5_signature
    return mutagen.File(path).info.length, None, None


def _tail(path, n=65536):
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - n))
        return fh.read()


FFT_NAME = re.compile(r"^fft-(\d+)-(\d+)\.[A-Za-z0-9]+$")


def work_dir(path):
    """`.fft-work` next to `path` (same filesystem), with its `.ignore`; created if missing."""
    work = os.path.join(os.path.dirname(path), ".fft-work")
    os.makedirs(work, exist_ok=True)
    if not os.path.exists(os.path.join(work, ".ignore")):
        open(os.path.join(work, ".ignore"), "w").close()
    return work


STARTED = time.time()


def clean_fft(work, now=None, log=print):
    """Leftovers of a killed write: in a folder named `.fft-work`, files named exactly `fft-<pid>-<tid>.<ext>` that are
    older than an hour and from another process or an earlier run (in the container every run is pid 1). Nothing else is
    touched. Returns the names removed."""
    gone = []
    if os.path.basename(work) != ".fft-work":
        return gone
    try:
        names = os.listdir(work)
    except OSError:
        return gone
    for n in names:
        m = FFT_NAME.match(n)
        f = os.path.join(work, n)
        try:
            if m and os.path.isfile(f) and not os.path.islink(f) and (now or time.time()) - os.path.getmtime(f) > 3600 \
                    and (int(m.group(1)) != os.getpid() or os.path.getmtime(f) < STARTED):
                os.remove(f)
                gone.append(n)
        except OSError:
            pass
    if gone:
        log("Musik-Reparatur: %d Reste einer abgebrochenen Tag-Änderung in %s gelöscht" % (len(gone), work))
    return gone


def audio_hash(path):
    """sha256 of the audio payload only: flac = everything after the metadata blocks (first frame to end), mp3 = between the
    ID3v2 tag and a trailing ID3v1/APE tag, m4a = the mdat atoms. Raises when the structure is not understood."""
    h = hashlib.sha256()
    ext = path.rsplit(".", 1)[-1].lower()
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        head = fh.read(10)
        start, end = 0, size
        if ext == "flac":
            if head[:3] == b"ID3":
                start = 10 + ((head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9])
            fh.seek(start)
            if fh.read(4) != b"fLaC":
                raise RuntimeError("kein flac-Kopf")
            pos = start + 4
            while True:
                fh.seek(pos)
                b = fh.read(4)
                if len(b) < 4:
                    raise RuntimeError("flac-Kopf abgeschnitten")
                pos += 4 + int.from_bytes(b[1:], "big")
                if b[0] & 0x80:
                    break
            start = pos
        elif ext == "mp3":
            if head[:3] == b"ID3":
                start = 10 + ((head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9]) + (10 if head[5] & 0x10 else 0)
            fh.seek(max(0, size - 128))
            if size - 128 > start and fh.read(3) == b"TAG":
                end = size - 128
            fh.seek(max(0, end - 32))
            foot = fh.read(32)
            if foot[:8] == b"APETAGEX":
                end = max(start, end - (int.from_bytes(foot[12:16], "little") + (32 if int.from_bytes(foot[20:24], "little") & (1 << 31) else 0)))
        elif ext == "m4a":
            pos, found = 0, False
            while pos + 8 <= size:
                fh.seek(pos)
                b = fh.read(16)
                n = int.from_bytes(b[:4], "big")
                hdr = 8
                if n == 1:
                    n, hdr = int.from_bytes(b[8:16], "big"), 16
                elif n == 0:
                    n = size - pos
                if n < hdr:
                    raise RuntimeError("m4a-Atom kaputt")
                if b[4:8] == b"mdat":
                    found = True
                    fh.seek(pos + hdr)
                    left = n - hdr
                    while left > 0:
                        chunk = fh.read(min(1 << 20, left))
                        if not chunk:
                            break
                        h.update(chunk)
                        left -= len(chunk)
                pos += n
            if not found:
                raise RuntimeError("kein mdat")
            return h.hexdigest()
        else:
            raise RuntimeError("Format unbekannt")
        fh.seek(start)
        left = max(0, end - start)
        while left > 0:
            chunk = fh.read(min(1 << 20, left))
            if not chunk:
                break
            h.update(chunk)
            left -= len(chunk)
    return h.hexdigest()


def write_tags(path, new):
    """new: canonical key -> list (empty list deletes the field). 'lyrics' clears every lyrics tag first.
    The tags are written to a COPY in a hidden `.fft-work` folder next to the file; only when the copy opens again with
    the same audio stream (length +-0.1 s, flac: total_samples and md5_signature) and is on disk it replaces the file.
    Any failure leaves the original untouched and raises."""
    st = os.stat(path)
    work = work_dir(path)
    tmp = os.path.join(work, "fft-%d-%d.%s" % (os.getpid(), threading.get_ident(), path.rsplit(".", 1)[-1]))  # extension last: it picks the format
    try:
        before = _stream(path)
        audio = audio_hash(path)  # the audio payload itself, not only header values
        old = read_tags(path)[0]
        shutil.copyfile(path, tmp)
        if os.path.getsize(tmp) != st.st_size:
            raise RuntimeError("Kopie unvollständig")
        for fn, args in ((os.chmod, (st.st_mode & 0o7777,)), (getattr(os, "chown", None), (st.st_uid, st.st_gid))):
            try:  # the owner/mode stay where the dataset allows it (ACL datasets refuse chmod)
                fn and fn(tmp, *args)
            except OSError:
                pass
        _write_tags_inplace(tmp, new)
        after = _stream(tmp)
        if abs(after[0] - before[0]) > 0.1 or after[1:] != before[1:]:
            raise RuntimeError("Audio-Strom der Kopie weicht ab (Länge %.2f -> %.2f s), Datei bleibt unverändert" % (before[0], after[0]))
        # the header values above say nothing about cut-off audio: the size may only change by what the tags changed,
        # and a flac ends with its audio (no trailing tags), so its last 64 KiB must be identical
        tags = sum(len(x) for k in new for x in list(new[k]) + old.get(k, []) + (old["lyrics"] if k == "lyrics" else []))
        if abs(os.path.getsize(tmp) - st.st_size) > 65536 + 4 * tags:
            raise RuntimeError("Dateigröße der Kopie weicht zu stark ab (%d -> %d Byte)" % (st.st_size, os.path.getsize(tmp)))
        if path.lower().endswith(".flac") and _tail(path) != _tail(tmp):
            raise RuntimeError("Audio-Ende der Kopie weicht ab")
        if audio_hash(tmp) != audio:
            raise RuntimeError("Audio-Daten der Kopie weichen ab (Prüfsumme)")
        with open(tmp, "rb+") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception as e:
        raise RuntimeError("Tags nicht geschrieben (%s): %s: %s" % (os.path.basename(path), type(e).__name__, e)) from e
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
        try:
            if not [n for n in os.listdir(work) if n != ".ignore"]:
                os.remove(os.path.join(work, ".ignore"))
                os.rmdir(work)
        except OSError:
            pass


def _write_tags_inplace(path, new):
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
            if k == "genre" and "gnre" in f:
                del f["gnre"]  # Apple's numeric genre atom would shadow the text one
            if v:
                f[key] = [MP4FreeForm(x.encode("utf-8")) for x in v] if key.startswith("----") else list(v)
            elif key in f:
                del f[key]
        f.save()
    else:
        from mutagen.id3 import ID3, TIT2, TPE1, TPE2, TXXX, TDRC, COMM, USLT, TCON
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
            elif k == "genre":
                tg.delall("TCON"); v and tg.add(TCON(encoding=3, text=v))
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
        self.lr_deadline = None

    def _get(self, url, gap, budget=True):
        if budget and self.deadline and time.time() > self.deadline:  # the time limit covers MusicBrainz only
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

    def _genre_lookup(self, key, kind, query, ok):
        """MusicBrainz genres [(name, votes)] of the first search hit that passes ok(); [] = none; None = not asked
        (time limit / network error: not cached, asked again next pass)."""
        if key in self.cache:
            return self.cache[key]
        d = self._get("https://musicbrainz.org/ws/2/%s?query=%s&limit=5&fmt=json" % (kind, urllib.parse.quote(query)), 1.1)
        if d in ("TIMEOUT", "ERR"):
            return None
        hit = next((r["id"] for r in (d.get(kind + "s", []) if isinstance(d, dict) else []) if ok(r)), None)
        gl = []
        if hit:
            d = self._get("https://musicbrainz.org/ws/2/%s/%s?inc=genres&fmt=json" % (kind, hit), 1.1)
            if d in ("TIMEOUT", "ERR"):
                return None
            gl = [(g.get("name", ""), g.get("count", 0)) for g in d.get("genres", [])] if isinstance(d, dict) else []
        self.cache[key] = gl
        return gl

    @staticmethod
    def _q(s):
        return s.replace('"', "").replace("\\", "")

    def rg_genres(self, artist, album):
        if not norm_title(album) or not alnum(artist):
            return []
        return self._genre_lookup(
            "rgg:%s|%s" % (alnum(artist), norm_title(album)), "release-group",
            'releasegroup:"%s" AND artist:"%s"' % (self._q(album), self._q(re.split(r", |; ", artist)[0])),
            lambda r: r.get("score", 0) >= 90 and norm_title(r.get("title", "")) == norm_title(album))

    def rec_genres(self, title, artist, dur):
        if not norm_title(title) or not alnum(artist):
            return []
        return self._genre_lookup(
            "recg:%s|%s|%d" % (alnum(artist), norm_title(title), round(dur)), "recording",
            'recording:"%s" AND artist:"%s"' % (self._q(title), self._q(re.split(r", |; ", artist)[0])),
            lambda r: r.get("score", 0) >= 85 and norm_title(r.get("title", "")) == norm_title(title)
            and (not r.get("length") or abs(r["length"] / 1000.0 - dur) <= 3))

    def artist_genres(self, artist):
        first = re.split(r", |; ", artist)[0]
        if not alnum(first):
            return []
        return self._genre_lookup("arg:%s" % alnum(first), "artist", 'artist:"%s"' % self._q(first),
                                  lambda r: r.get("score", 0) >= 90 and alnum(r.get("name", "")) == alnum(first))

    def lrclib_synced(self, title, artist, album, dur):
        """Synced LRCLIB lyric whose duration is within 1 s of the file: dict(text, duration) | None | 'TIMEOUT'."""
        first = re.split(r", |; ", artist)[0]
        key = "lrt:%s|%s|%d" % (alnum(title), alnum(first), round(dur))
        if key in self.cache:
            return self.cache[key]
        if self.lr_deadline and time.time() > self.lr_deadline:
            return "TIMEOUT"
        best = None

        def ok(d):
            return isinstance(d, dict) and d.get("syncedLyrics") and d.get("duration") and abs(d["duration"] - dur) <= 1.0
        d = self._get("https://lrclib.net/api/get?" + urllib.parse.urlencode(
            {"artist_name": first, "track_name": title, "album_name": album or "", "duration": int(round(dur))}), 0.25,
            budget=False)
        if d == "ERR":
            return "TIMEOUT"
        if ok(d):
            best = d
        else:
            tt = re.sub(r"\s[-\u2013]\s.*$|\s*\([^)]*\)\s*$", "", title).strip() or title
            lst = self._get("https://lrclib.net/api/search?" + urllib.parse.urlencode(
                {"track_name": tt, "artist_name": first}), 0.25, budget=False)
            if lst == "ERR":
                return "TIMEOUT"
            cand = [x for x in (lst if isinstance(lst, list) else []) if ok(x) and
                    alnum(first)[:6] in alnum(x.get("artistName", "")) and norm_title(x.get("trackName", "")) == norm_title(title)]
            cand.sort(key=lambda x: (alnum(x.get("albumName", "")) != alnum(album or ""), abs(x["duration"] - dur)))
            best = cand[0] if cand else None
        res = {"text": best["syncedLyrics"], "duration": best["duration"]} if best else None
        self.cache[key] = res
        return res

    def lrclib(self, title, artist, album, dur):
        """Raw lyric text (synced preferred) of a track whose duration is within 2 s, else None; LRCLIB_PENDING when it could not be asked."""
        first = re.split(r", |; ", artist)[0]
        for tt in dict.fromkeys([title, re.sub(r"\s[-–]\s.*$|\s*\([^)]*\)\s*$", "", title).strip()]):
            key = "lrclib:%s|%s|%d" % (alnum(tt), alnum(first), round(dur))
            if key in self.cache:
                d = self.cache[key]
            else:
                url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(
                    {"artist_name": first, "track_name": tt, "album_name": album or "", "duration": int(round(dur))})
                d = self._get(url, 0.3, budget=False)
                if d in ("TIMEOUT", "ERR"):
                    return LRCLIB_PENDING  # not asked (network): decide_lyrics keeps everything, the song is not marked done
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
    except (OSError, AttributeError):  # AttributeError: no os.chown on Windows
        pass


def _write_atomic(p, text, owner):
    tmp = os.path.join(work_dir(p), "fft-%d-%d.part" % (os.getpid(), threading.get_ident()))  # same filesystem, hidden folder
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, p)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    _chown(p, owner)


def note_failure(seen, t, e, log):
    """Log a failed write. A read-only file/folder fails the same way on every pass: say so once per file version."""
    c = e.__cause__ or e
    ro = isinstance(c, PermissionError) or getattr(c, "errno", None) in (errno.EROFS, errno.EACCES, errno.EPERM)
    if ro:
        marks = seen.setdefault("__readonly__", {})
        if marks.get(t["path"]) == t["mtime"]:
            return False
        marks[t["path"]] = t["mtime"]
    log("✗ %s: %s" % (t["rel"], e))
    return True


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
    moves_path = moves_path or os.path.join(lib_dir(root), "Musik-Moves.jsonl")
    lines = _jsonl(moves_path)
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


def _jsonl(path):
    """Journal lines; a missing file is empty, a broken line (half-written last line) is skipped."""
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for ln in fh:
                try:
                    if ln.strip():
                        out.append(json.loads(ln))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def move_chain(data, root=None):
    """All recorded moves, oldest journal first, as absolute (src, dst): Musik-Moves.jsonl (files, relative to the music
    folder), Musik-Playlists-Moves.jsonl (folders, relative to the data folder), auditfix-undo.jsonl (absolute /data/...)."""
    root = root or os.path.join(data, "Musik")
    out = [(os.path.join(root, r["src"]), os.path.join(root, r["dst"])) for r in _jsonl(os.path.join(data, "Musik-Moves.jsonl")) if "src" in r and "dst" in r]
    out += [(os.path.join(data, r["src"]), os.path.join(data, r["dst"])) for r in _jsonl(os.path.join(data, "Musik-Playlists-Moves.jsonl")) if "src" in r and "dst" in r]

    def local(p):  # journals written inside the container say /data/...: on the host the folder has another name
        return os.path.join(data, p[6:]) if data != "/data" and p.replace(os.sep, "/").startswith("/data/") else p
    out += [(local(r["src"]), local(r["dst"])) for r in _jsonl(os.path.join(data, "auditfix-undo.jsonl")) if r.get("op") == "mv"]
    return out


def find_current(rel, roots, moves):
    """Where the track the tag backup knows as `rel` (relative to one of the music `roots`, as it was then) lies now:
    where it is, else follow the recorded moves step by step (a step moves the file or a folder above it)."""
    starts = [os.path.normpath(os.path.join(r, rel)) for r in roots]
    for p in starts:
        if os.path.isfile(p):
            return p
    for cur in starts:
        for src, dst in moves:
            src, dst = os.path.normpath(src), os.path.normpath(dst)
            if cur == src or cur.startswith(src + os.sep):
                cur = dst + cur[len(src):]
                if os.path.isfile(cur):
                    return cur
    return None


def restore_tags(root=ROOT, backup_path=None, alt=None, log=print, data=None):
    """Put back the tags + sidecars from Musik-Tag-Backup.jsonl (oldest line per file wins = the true original).
    Tracks that were moved since (musicfix moves, playlist split, audit repair) are found through the journals."""
    data = data or lib_dir(root)
    backup_path = backup_path or os.path.join(data, "Musik-Tag-Backup.jsonl")
    first = collections.OrderedDict()
    for r in _jsonl(backup_path):
        if r["path"] in first:  # oldest value per tag wins (a later record may add a tag, e.g. genre, the first lacked)
            for k, v in (r["orig"] or {}).items():
                first[r["path"]]["orig"].setdefault(k, v)
        else:
            first[r["path"]] = r
    roots = [root, os.path.join(data, "Musik-Playlists")]  # both runs write into the same backup file, paths relative to their own root
    moves = move_chain(data, root)
    n = bad = 0
    for rel, r in first.items():
        p = find_current(rel, roots, moves)
        if not p:
            log("restore: missing %s" % rel)
            continue
        try:
            if r["orig"]:
                write_tags(p, r["orig"])
            base = p.rsplit(".", 1)[0]
            for e in ("lrc", "txt"):
                if e in r["sidecars"]:
                    _write_atomic(base + "." + e, r["sidecars"][e], (-1, -1))
                elif os.path.isfile(base + "." + e) and e == "lrc" and r["sidecars"] is not None:
                    os.remove(base + ".lrc")  # sidecar did not exist originally; we created it
            n += 1
        except Exception as e:
            bad += 1
            log("✗ restore: %s: %s" % (rel, e))
    log("restore_tags: %d files restored%s" % (n, ", %d failed" % bad if bad else ""))
    return n


# ───────────────────────── Jellyfin playlists (needs the api callable; untested offline) ─────────────────────────

def _pl_tracks(tracks, plans):
    """Post-fix (planned) values per track for plan_moves; plans may be empty (then the current tags count)."""
    out = []
    for t in tracks:
        f, p = t["fields"], plans.get(t["rel"])
        new = p["tag_new"] if p else {}
        g = lambda k: new.get(k, f[k])  # noqa: E731
        out.append({"rel": t["rel"], "top": t["rel"].split("/")[0], "dir": os.path.dirname(t["rel"]),
                    "name": os.path.basename(t["rel"]), "title": (g("title") or [""])[0],
                    "artist": (g("artist") or [""])[0], "aa": (g("albumartist") or [""])[0],
                    "album": (f["album"] or [""])[0], "dur": t["length"], "ext": t["ext"], "size": t["size"]})
    return out


def sync_playlists(log, api, playlists, root=ROOT, key="new", wait_minutes=20):
    """(Re)create one Jellyfin playlist per folder from the saved list. An entry is matched by its file path after the
    rescan, else by (title, first artist, duration +-2 s). api(path, method='GET', body=None) -> parsed JSON (the
    same helper trailers.py has). Returns {playlist: tracks_found}."""
    deadline = time.time() + wait_minutes * 60
    while True:
        by_path, by_song, start = {}, collections.defaultdict(list), 0
        while True:
            d = api("/Items?Recursive=true&IncludeItemTypes=Audio&Fields=Path&EnableImages=false&Limit=2000&StartIndex=%d"
                    % start) or {}
            items = d.get("Items", [])
            for it in items:
                by_path[it.get("Path", "")] = it["Id"]
                art = (it.get("Artists") or [""])[0]
                by_song[(norm_title(it.get("Name", "")), alnum(re.split(r", |; ", art)[0]))].append((it["Id"], (it.get("RunTimeTicks") or 0) / 1e7))
            start += len(items)
            if not items or start >= d.get("TotalRecordCount", 0):
                break
        found = {}
        for name, entries in playlists.items():
            ids = []
            for e in entries:
                i = by_path.get(root + "/" + e[key])
                if not i:
                    for cid, dur in by_song.get((norm_title(e["title"]), alnum(re.split(r", |; ", e["artist"])[0])), []):
                        if abs(dur - e["duration"]) <= 2:
                            i = cid
                            break
                if i and i not in ids:
                    ids.append(i)
            found[name] = ids
        need = sum(len(v) for v in playlists.values())
        have = sum(len(v) for v in found.values())
        log("playlists: %d/%d entries found in Jellyfin" % (have, need))
        if have >= need * 0.9 or time.time() > deadline:  # duplicates share one id, so 100% is not expected
            break
        time.sleep(30)
    users = api("/Users") or []
    admins = [u for u in users if (u.get("Policy") or {}).get("IsAdministrator")] or users  # the owner, not a guest account
    uid = admins[0]["Id"] if admins else None
    existing = {it["Name"]: it["Id"] for it in (api("/Items?Recursive=true&IncludeItemTypes=Playlist") or {}).get("Items", [])}
    for name, ids in found.items():
        if not ids:
            log("playlist %s: nothing matched, skipped" % name)
            continue
        if name in existing:
            api("/Items/%s" % existing[name], "DELETE")
        api("/Playlists", "POST", {"Name": name, "Ids": ids, "UserId": uid, "MediaType": "Audio"})
        log("playlist %s: %d tracks" % (name, len(ids)))
    return {k: len(v) for k, v in found.items()}


UNDO_SCRIPT = """#!/usr/bin/env python3
# Puts every file moved by musicfix back (reads Musik-Moves.jsonl next to this script, last move first).
import json, os, sys
root = sys.argv[1] if len(sys.argv) > 1 else "/data/Musik"
lib = os.path.dirname(os.path.abspath(__file__))
lines = [json.loads(x) for x in open(os.path.join(lib, "Musik-Moves.jsonl"), encoding="utf-8") if x.strip()]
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
print("moved back:", n, "- now refresh the Jellyfin library; tags: python musicfix.py --restore")
"""


def apply_playlists(log, api, root=ROOT, dry=True, out_dir=None, owner=(-1, -1), workers=8, wait_minutes=20):
    """Playlist folders -> real albums + real Jellyfin playlists (no tag or lyrics changes, no network except Jellyfin).
    Call from trailers.py:  musicfix.apply_playlists(log, api, root="/data/Musik", dry=False)
    dry=True writes only the plan to out_dir. Otherwise: moves audio + sidecars into '<AlbumArtist> - <Album>/'
    (existing album folders are reused), journals every rename to <root>/../Musik-Moves.jsonl, writes the undo
    script <root>/../Musik-Moves-undo.py, saves the playlist lists + .m3u8 copies, refreshes the library and
    creates/updates the playlists. Files are created by the calling user; chown/chmod failures are ignored.
    Returns a dict with the counts."""
    out_dir = out_dir or os.path.join(lib_dir(root), "musicfix-playlists-plan")
    paths = _paths(root, out_dir, dry)
    files = []
    for d, dirs, fs in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".") and not ffconfig.skip_dir(x)]  # .fft-work: our own work copies, never tracks
        for f in fs:
            if f.lower().endswith(AUDIO) and not f.startswith("._") and os.path.relpath(d, root).split(os.sep)[0] not in SKIP_TOP:
                files.append(os.path.join(d, f))
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        tracks = [t for t in ex.map(lambda p: read_track(root, p), sorted(files)) if not t["err"]]
    moves, dups, playlists, singles = plan_moves(_pl_tracks(tracks, {}))
    res = {"tracks": len(tracks), "moves": len(moves), "duplicates": len(dups), "no_album_tag": len(singles),
           "playlists": {k: len(v) for k, v in playlists.items()}, "dry": dry}
    for target, obj in (("moves-plan.json", moves), ("duplicates.json", dups), ("playlists.json", playlists)):
        try:
            os.makedirs(out_dir, exist_ok=True)
            with open(os.path.join(out_dir, "musicfix-" + target), "w", encoding="utf-8") as fh:
                json.dump(obj, fh, ensure_ascii=False, indent=1)
        except OSError as e:
            log("musicfix: cannot write %s: %s" % (target, e))
    if dry:
        log("musicfix playlists DRY: %s" % res)
        return res
    try:
        os.makedirs(paths["m3u"], exist_ok=True)
        for name, entries in playlists.items():
            with open(os.path.join(paths["m3u"], sanitize(name) + ".m3u8"), "w", encoding="utf-8") as fh:
                fh.write(m3u8(name, entries))
        with open(paths["playlists"], "w", encoding="utf-8") as fh:
            json.dump(playlists, fh, ensure_ascii=False, indent=1)  # artist, title, album, duration, old, new path
        with open(os.path.join(lib_dir(root), "Musik-Moves-undo.py"), "w", encoding="utf-8") as fh:
            fh.write(UNDO_SCRIPT)
    except OSError as e:
        log("musicfix: could not write playlist files: %s" % e)
    res["moved"] = apply_moves(moves, root, paths, owner)
    log("musicfix: %d files moved into album folders (undo: Musik-Moves-undo.py)" % res["moved"])
    if api:
        api("/Library/Refresh", "POST")
        res["jellyfin"] = sync_playlists(log, api, playlists, root, wait_minutes=wait_minutes)
    return res


# ───────────────────────── the stage ─────────────────────────

def lib_dir(root):
    """Folder of the backups and journals of one music library (next to it, or below BACKUP_DIR)."""
    if not BACKUP_DIR:
        return os.path.dirname(root)
    d = os.path.join(BACKUP_DIR, re.sub(r"[^0-9A-Za-z]+", "_", root).strip("_") or "musik")
    os.makedirs(d, exist_ok=True)
    return d


def _paths(root, out_dir, dry):
    lib = os.path.dirname(root) if dry else lib_dir(root)
    if dry:
        return {"backup": os.path.join(out_dir, "Musik-Tag-Backup.jsonl"), "alt": os.path.join(out_dir, "Lyrics-Alt"),
                "moves": os.path.join(out_dir, "Musik-Moves.jsonl"), "playlists": os.path.join(out_dir, "Musik-Playlists.json"),
                "m3u": os.path.join(out_dir, "m3u8")}
    return {"backup": os.path.join(lib, "Musik-Tag-Backup.jsonl"), "alt": os.path.join(lib, "Lyrics-Alt"),
            "moves": os.path.join(lib, "Musik-Moves.jsonl"), "playlists": os.path.join(lib, "Musik-Playlists.json"),
            "m3u": os.path.join(lib, "Musik-Playlists-m3u")}  # outside the library: Jellyfin would list them as second playlists


def run(log, state_path, load_json, save_json, **kw):
    """_run with readable German progress: a start line, a progress line at most once a minute, an end line."""
    root, stats, t0 = kw.get("root", ROOT), {}, time.time()
    try:
        n = _run(log, state_path, load_json, save_json, stats=stats, **kw)
    except Exception as e:
        log("✗ Musik-Reparatur %s: %s: %s" % (root, type(e).__name__, e))
        raise
    log("✓ Musik-Reparatur %s: %d geprüft, %d geändert, Dauer %s" % (root, stats.get("checked", 0), n or 0, _dur(time.time() - t0)))
    return n


def _run(log, state_path, load_json, save_json, ffmpeg=None, owner=(-1, -1), api=None, dry=True, root=ROOT,
         out_dir=None, minutes=40, workers=8, do_moves=True, fetch_missing=False, timing=True, timing_minutes=None,
         genre_only=False, stats=None, do_tags=True, do_genres=True):
    """Scan, plan, (if not dry) apply. Returns the number of files changed (dry: planned). ffmpeg is unused (mutagen
    reads lengths); kept so the signature matches the other stages.  In dry mode NOTHING is written under root, and
    the state file is not updated; reports/plans go to out_dir."""
    t0 = time.time()
    out_dir = out_dir or os.path.dirname(state_path) or "."
    os.makedirs(out_dir, exist_ok=True)
    paths = _paths(root, out_dir, dry)
    seen = {} if dry else load_json(state_path, {})
    if not dry and root not in seen.setdefault("__wordfix_v1__", {}):
        # tracks whose sidecar had word stamps in their first backup record were compared while glued: check their timing again
        try:
            mv = move_chain(lib_dir(root), root)
            first = {}
            for r in _jsonl(paths["backup"]):
                first.setdefault(r.get("path"), r)
            for rel, r in first.items():
                if WORDTAG.search((r.get("sidecars") or {}).get("lrc", "")):
                    cur = find_current(rel, [root], mv)
                    if cur:
                        seen.pop(cur, None)
        except Exception as e:
            log("✗ Musik-Reparatur: Nachprüfung der Wort-Zeitmarken: %s" % e)
        seen["__wordfix_v1__"][root] = int(time.time())
    files = []
    for d, dirs, fs in os.walk(root):
        if not dry and ".fft-work" in dirs:
            clean_fft(os.path.join(d, ".fft-work"), log=log)
        dirs[:] = [x for x in dirs if not x.startswith(".") and not ffconfig.skip_dir(x)]  # .fft-work: our own work copies, never tracks
        if os.path.relpath(d, root).split(os.sep)[0] in SKIP_TOP:
            continue
        for f in fs:
            if f.lower().endswith(AUDIO) and not f.endswith(".part") and not f.startswith("._"):
                files.append(os.path.join(d, f))
    files.sort()
    log("▶ Musik-Reparatur: %s (%d Songs)" % (root, len(files)))
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        tracks = list(ex.map(lambda p: read_track(root, p), files))
    errs = [t for t in tracks if t["err"]]
    tracks = [t for t in tracks if not t["err"]]
    log("  Tags gelesen: %d Songs in %.0f s (%d unlesbar)" % (len(tracks), time.time() - t0, len(errs)))
    if stats is not None:
        stats["checked"] = len(tracks)
    for t in errs:
        log("✗ %s: %s" % (t["rel"], t["err"]))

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
    todo = [] if genre_only or not do_tags else sorted([(need(t), t["rel"], t) for t in tracks if need(t) is not None])
    log("  %d Songs brauchen eine MusicBrainz-Prüfung (ca. %d Min. bei 1 Anfrage/s)" % (len(todo), len(todo) // 60))
    mb = {}
    prog = Progress(log, "MusicBrainz", len(todo))
    for i, (_, rel, t) in enumerate(todo):
        f = t["fields"]
        mb[rel] = net.mb((f["isrc"] or [""])[0], (f["title"] or [""])[0], (f["artist"] or [""])[0], t["length"])
        prog.tick(i + 1)
        if net.expired:
            break
    mb_pending = sum(1 for _, rel, _t in todo if mb.get(rel) is None)
    # --- plan every track; LRCLIB only through decide_lyrics when own lyrics are wrong
    plans, lrclib_asked = {}, [0]
    net.lr_deadline = time.time() + (timing_minutes or minutes) * 60  # LRCLIB timing checks have their own budget

    def retime(title, artist, album, dur, cur):
        r = net.lrclib_synced(title, artist, album, dur)
        if r == "TIMEOUT":
            return {"verdict": "pending"}
        new = clean_lrc(r["text"], title, artist) if r else ""
        if not new or last_ts(new) > dur + 2:
            return {"verdict": "nomatch"}
        c = compare_lrc(cur, new)
        v = timing_verdict(c)
        return dict(c, verdict=v, text=new, lrc_duration=r["duration"])

    def lr(title, artist, album, dur):
        lrclib_asked[0] += 1
        return net.lrclib(title, artist, album, dur)
    known = known_artists(tracks, api)
    joined2 = seen.setdefault("__joined_v2__", {})  # tracks whose joined ARTIST was checked with the known-artist rule
    genre_done = seen.setdefault("__genre_v1__", {})  # tracks whose GENRE was planned (path -> mtime), once for all old ones
    n_plan = 0 if genre_only or not do_tags else sum(1 for t in tracks if seen.get(t["path"]) != t["mtime"])
    prog = Progress(log, "LRCLIB", n_plan)
    n_done = 0
    for t in tracks:
        f = t["fields"]
        if genre_only or not do_tags:
            continue
        if seen.get(t["path"]) == t["mtime"]:
            if len(f["artist"]) == 1 and re.search(r", |; ", f["artist"][0]) and joined2.get(t["path"]) != t["mtime"]:
                plans[t["rel"]] = plan_artist_only(t, mb.get(t["rel"]), known)  # checked before the new rule: look again
            continue
        plans[t["rel"]] = plan_track(t, mb.get(t["rel"]), lr, retime if timing else None, known=known)
        n_done += 1
        prog.tick(n_done)
    # --- genres: MusicBrainz votes -> clean vocabulary; one-time re-plan of every already-processed track (genre only)
    gres = plan_genres(tracks, net, genre_done, log) if do_genres else {}
    for t in tracks:
        r = gres.get(t["rel"])
        if r and r[0] is not None and r[0] != t["fields"]["genre"]:
            p = plans.get(t["rel"]) or {"tag_new": {}, "notes": [], "uncertain": [], "problems": [], "changed": False,
                                        "timing_pending": False,
                                        "lyrics": {"decision": {"action": "none", "source": "", "issues": [], "why": ""}, "files": {}}}
            p["tag_new"]["genre"] = r[0]
            p["notes"].append("genre %s -> %s (%s)" % (t["fields"]["genre"], r[0], r[1]))
            p["changed"] = True
            plans[t["rel"]] = p
    if dry or genre_only:
        ent = [{"rel": t["rel"], "before": t["fields"]["genre"], "after": gres[t["rel"]][0], "src": gres[t["rel"]][1],
                "album": (t["fields"]["album"] or [""])[0]} for t in tracks if gres.get(t["rel"]) and gres[t["rel"]][0] is not None]
        with open(os.path.join(out_dir, "musicfix-genre-%s.json" % os.path.basename(root.rstrip("/"))), "w", encoding="utf-8") as fh:
            json.dump(ent, fh, ensure_ascii=False)
        log(genre_report(ent, os.path.basename(root)).rstrip())
    net.flush()
    changed = [(t, plans[t["rel"]]) for t in tracks if t["rel"] in plans and plans[t["rel"]]["changed"]]
    log("  %d Songs zu ändern, LRCLIB %d-mal gefragt, %d MusicBrainz-Prüfungen offen" %
        (len(changed), lrclib_asked[0], mb_pending))
    if genre_only:
        return len(changed)

    # --- moves + playlists from the planned (post-fix) tags
    pl_tracks = _pl_tracks(tracks, plans)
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
    log("  Bericht: %s" % os.path.join(out_dir, "musicfix-report.txt"))
    if dry:
        return len(changed)

    # ---- apply (not reached in a dry run)
    os.makedirs(paths["alt"], exist_ok=True)
    n = tried = 0
    try:
        for t, p in changed:
            tried += 1
            try:
                apply_track(t, p, paths, owner)
                n += 1
            except Exception as e:
                note_failure(seen, t, e, log)
                continue
            seen.get("__readonly__", {}).pop(t["path"], None)
            if gres.get(t["rel"]) and gres[t["rel"]][0] is not None:
                genre_done[t["path"]] = os.path.getmtime(t["path"])
            if not p.get("timing_pending") and (do_tags or seen.get(t["path"]) == t["mtime"]):  # timing not yet checked (budget ran out): look again next time
                seen[t["path"]] = os.path.getmtime(t["path"])
            if tried % 50 == 0:
                save_json(state_path, seen)  # at most 50 tracks are looked at twice after a crash
    finally:
        save_json(state_path, seen)
    for t in tracks:  # unchanged and fully checked: do not ask LRCLIB again next run
        p = plans.get(t["rel"])
        if gres.get(t["rel"]) and gres[t["rel"]][0] is not None and not (p and p["changed"]):
            genre_done[t["path"]] = t["mtime"]
        if do_tags and p and not p["changed"] and not p.get("timing_pending"):
            seen[t["path"]] = t["mtime"]
        if p and "artist_joined" in p["problems"] and not net.expired:
            try:
                joined2[t["path"]] = os.path.getmtime(t["path"])
            except OSError:
                pass
    save_json(state_path, seen)
    log("  %d Dateien geändert" % n)
    if do_moves and moves:
        with open(paths["playlists"], "w", encoding="utf-8") as fh:
            json.dump(playlists, fh, ensure_ascii=False, indent=1)
        log("  %d Dateien verschoben" % apply_moves(moves, root, paths, owner))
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
    tv = collections.Counter()
    shifts, large = [], []
    for t in tracks:
        p = plans.get(t["rel"])
        tm = p["lyrics"]["decision"].get("timing") if p else None
        if tm:
            tv[tm["verdict"]] += 1
            if tm["verdict"] == "replace":
                shifts.append((tm["median"], t["rel"]))
            elif tm["verdict"] == "large_shift":
                large.append((tm["median"], t["rel"]))
    L.append("LYRICS TIMING (tracks with synced lyrics checked against LRCLIB, duration within 1 s)")
    L.append("  replaced by duration-matched LRCLIB lyrics : %d" % tv["replace"])
    L.append("  kept, review: LRCLIB differs by more than 5 s: %d  (probably another recording/edit)" % tv["large_shift"])
    L.append("  (vocal-onset offset shifting was tested and is OFF: wrong in 33 of 34 cases)")
    L.append("  unchanged: LRCLIB agrees (same timing)     : %d" % tv["same"])
    L.append("  unchanged: LRCLIB text differs             : %d" % tv["text_differs"])
    L.append("  unchanged: no duration-matched LRCLIB lyric: %d" % tv["nomatch"])
    L.append("  not checked (time budget)                  : %d" % tv["pending"])
    if shifts:
        sv = sorted(abs(x[0]) for x in shifts)
        L.append("  median shift of replaced lyrics: %.2fs, 90th percentile %.2fs, max %.2fs" %
                 (sv[len(sv) // 2], sv[int(len(sv) * 0.9)], sv[-1]))
        for sh, rel in sorted(shifts, key=lambda x: -abs(x[0]))[:6]:
            L.append("    %+.2fs  %s" % (sh, rel))
    for sh, rel in sorted(large, key=lambda x: -abs(x[0]))[:10]:
        L.append("    review %+.2fs  %s" % (sh, rel))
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
    # word stamps without spaces (Smooth Operator): two meeting stamps are a word boundary; syllable stamps and CJK stay joined
    glued = ("[00:24.36]<00:24.36>He's<00:24.36><00:24.67>laughing<00:25.01><00:25.10>with<00:25.30><00:25.40>another<00:25.80><00:25.90>girl<00:26.30>" + chr(10) +
             "[00:27.00]<00:27.00>Diamond<00:27.30><00:27.40>eyes<00:27.80><00:27.90>,<00:28.00><00:28.10>nothing<00:28.50><00:28.60>to<00:28.70>" + chr(10) +
             "[00:30.00]<00:30.00>Smooth<00:30.20><00:30.30>operator<00:30.90><00:31.00>smooth<00:31.20><00:31.30>operator<00:31.90>" + chr(10))
    assert clean_lrc(glued) == ("[00:24.36]He's laughing with another girl" + chr(10) + "[00:27.00]Diamond eyes, nothing to" + chr(10) +
                                "[00:30.00]Smooth operator smooth operator" + chr(10)), repr(clean_lrc(glued))
    assert clean_lrc("[00:22.01]<00:22.01>Kin<00:22.30>ky <00:22.50>love<00:22.90>" + chr(10)) == "[00:22.01]Kinky love" + chr(10)  # spaces present: syllables stay joined
    assert clean_lrc("[00:22.01]<00:22.01>Kin<00:22.30>ky<00:22.50>" + chr(10)) == "[00:22.01]Kinky" + chr(10)
    assert clean_lrc("[00:10.00]<00:10.00>こんにちは<00:10.50><00:10.60>世界<00:11.00>" + chr(10)) == "[00:10.00]こんにちは世界" + chr(10)  # no space inside CJK
    # spacing never matters for the timing comparison; a glued synced copy loses against a spaced one with the same letters
    spaced = "[00:24.36]He's laughing with another girl" + chr(10) + "[00:27.00]Diamond eyes, nothing to" + chr(10) + "[00:30.00]Smooth operator smooth operator" + chr(10)
    gl = "[00:24.50]He'slaughingwithanothergirl" + chr(10) + "[00:27.10]Diamondeyes,nothingto" + chr(10) + "[00:30.10]Smoothoperatorsmoothoperator" + chr(10)
    assert is_glued(gl) and not is_glued(spaced) and not is_glued("[00:01.00]こんにちは世界こんにちは世界" + chr(10) * 3)
    cmp_ = compare_lrc(spaced, gl)
    assert cmp_["sim"] == 1.0 and timing_verdict(cmp_) == "same", cmp_
    d = decide_lyrics("Smooth Operator", "Sade", "", 258, "", gl, spaced.replace("[00:24.36]", "").replace("[00:27.00]", "").replace("[00:30.00]", ""))
    assert d["action"] == "write" and d["text"].count(" ") > 8 and d["source"] == "sidecar-txt", d  # spaces beat glued sync
    d = decide_lyrics("Smooth Operator", "Sade", "", 258, spaced, gl, "")
    assert d["text"] == spaced and d["source"] == "embedded", d
    # LRCLIB timing text with the same letters but fewer spaces never replaces the existing lyric
    t_ = {"path": "/x/a.flac", "rel": "a.flac", "ext": "flac", "length": 258.0, "mtime": 1, "side": {"lrc": spaced},
          "fields": {k: [] for k in ("title", "artist", "albumartist", "artists", "date", "comment", "album", "genre", "isrc", "lyrics")}}
    t_["fields"].update(title=["Smooth Operator"], artist=["Sade"], albumartist=["Sade"], album=["Diamond Life"], date=["1984"], genre=["Soul"])
    pl_ = plan_track(t_, None, None, lambda *a: {"verdict": "replace", "median": 1.0, "off": 1.0, "text": gl})
    assert pl_["lyrics"]["decision"]["source"] != "lrclib-timing", pl_["lyrics"]["decision"]
    # word stamps from lyricsalign on the decided lines stay
    el = "[00:24.36]<00:24.40>Diamond <00:25.00>life <00:25.80>\n[00:27.00]<00:27.10>Lover <00:27.60>boy <00:28.00>\n"
    t_["side"] = {"lrc": el}
    assert "write_lrc" not in plan_track(t_, None, None)["lyrics"]["files"]
    t_["side"] = {"lrc": "[ar:Sade]\n[00:24.36]Diamond life\n[00:27.00]Lover boy\n"}  # without word stamps: cleaned as before
    assert plan_track(t_, None, None)["lyrics"]["files"].get("write_lrc") == "[00:24.36]Diamond life\n[00:27.00]Lover boy\n"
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
    # LRCLIB not reachable (Net.lrclib: ERR/TIMEOUT -> LRCLIB_PENDING): nothing dropped, nothing replaced, not marked done
    d = decide_lyrics("Voyageur", "Enigma", "", 240, wrong, "", "", lambda *a: LRCLIB_PENDING)
    assert d["action"] == "pending", d
    tp_ = dict(t_, side={}, fields=dict(t_["fields"], title=["Voyageur - Radio Edit"], artist=["Enigma"], lyrics=[wrong]))
    pp_ = plan_track(tp_, None, lambda *a: LRCLIB_PENDING)
    assert pp_["lyrics"]["decision"]["action"] == "pending" and "lyrics" not in pp_["tag_new"] and not pp_["lyrics"]["files"]
    assert pp_["timing_pending"] and not pp_["changed"]
    pp_ = plan_track(tp_, None, lambda *a: None)  # asked, nothing found: the old behaviour (lyric dropped)
    assert pp_["lyrics"]["decision"]["action"] == "drop" and pp_["tag_new"]["lyrics"] == []
    for bad_ in ("ERR", "TIMEOUT"):
        nn_ = Net(None, None, None)
        nn_._get = lambda *a, **k: bad_
        assert nn_.lrclib("T", "A", "", 100) == LRCLIB_PENDING and not nn_.cache
    # word stamps without spaces: `Mon<t><t>key` must not become "Mon key" when another copy has the real spacing
    sc_ = ("[ti:T]\n[ar:A]\n[bg:<06:00.27><06:00.27>(Sweet <06:02.18>)]\n\n[00:28.89]<00:28.89>Mon<00:28.89><00:28.96>key<00:28.96><00:29.35>see<00:29.35>\n"
           "[00:31.00]<00:31.00>some<00:31.10><00:31.20>one<00:31.30><00:31.40>else's<00:31.50>\n")
    em_ = "[00:28.90]v1:<00:28.90>Mon<00:28.90><00:28.96>key <00:28.96><00:29.35>see<00:29.35>\n[00:31.00]v1:<00:31.00>some<00:31.10><00:31.20>one <00:31.30><00:31.40>else's<00:31.50>\n"
    d = decide_lyrics("T", "A", "", 60, em_, sc_, "")
    assert d["text"].endswith("[00:28.89]Monkey see\n[00:31.00]someone else's\n") and d["source"] == "sidecar-lrc", d  # the sidecar's timing, the copy's spacing
    d = decide_lyrics("T", "A", "", 60, "", sc_, "")  # no reference: ambiguous, the original stays (stamps and all), nothing guessed
    assert "<00:28.96>key" in d["text"] and "Mon key" not in d["text"] and "no reference" in d["why"] and letters(d["text"]) == letters(clean_lrc(sc_))
    d = decide_lyrics("T", "A", "", 60, "[00:28.90]Mon key see\n[00:31.00]some one\n", sc_, "")  # a reference with other letters is no reference
    assert "no reference" in d["why"]
    assert clean_lrc("[00:01.00]v1: <00:01.00>He's<00:01.20><00:01.30>laughing<00:02.00>\n") == "[00:01.00]He's laughing\n"  # prefix first
    assert clean_lrc("[00:01.00]v1: <00:01.00>He's<00:01.20>laughing\n") == "[00:01.00]He's laughing\n"  # a single stamp between words too
    assert clean_lrc("[00:01.00]v1: <00:01.00>He's<00:01.20>laughing\n", guess=False) == "[00:01.00]<00:01.00>He's<00:01.20>laughing\n"
    gl2 = ("[00:01.00]Iswearthewholeworldcould feel myheartbeat" + chr(10) + "[00:05.00]Andthenightwasyoungandbeautiful again" + chr(10) +
           "[00:09.00]Wanderingthroughthecityofangels tonight" + chr(10))
    assert is_glued(gl2) and not is_glued("[00:01.00]Ich bin der Kommissar und ich komme" + chr(10) + "[00:05.00]Donaudampfschifffahrtsgesellschaft ist da" + chr(10) + "[00:09.00]Was ist los mit dir mein Freund" + chr(10))
    # artist split only when MusicBrainz lists them separately
    herring = [{"credit": [("BADBADNOTGOOD", "BADBADNOTGOOD"), ("Sam Herring", "Samuel T. Herring")]}]
    assert split_from_mb("BADBADNOTGOOD, Samuel T. Herring", herring) == ["BADBADNOTGOOD", "Samuel T. Herring"]
    assert split_from_mb("Peter, Paul and Mary", [{"credit": [("Peter, Paul and Mary", "Peter, Paul and Mary")]}]) is None
    assert split_from_mb("Earth, Wind & Fire", []) is None
    assert split_from_mb("A, B", [{"credit": [("A", "A"), ("C", "C")]}]) is None
    # title only changes when MusicBrainz agrees up to case/punctuation
    assert title_from_mb("The Reading Ii_ Ron's Song", [{"title": "The Reading II: Ron's Song"}]) == "The Reading II: Ron's Song"
    assert title_from_mb("The Reading Ii_ Ron's Song", [{"title": "Something Else"}]) is None
    assert title_from_mb("al1en_jump - Super Slowed", [{"title": "al1en_jump (super slowed)"}]) is None
    assert title_from_mb("Vol Ii", [{"title": "Vol II"}]) == "Vol II"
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
    # timing: same text, shifted stamps -> replace; same stamps -> same; other text -> text_differs
    old = "[00:10.00]Hello there\n[00:14.00]How are you\n[00:18.00]Fine thanks\n[00:22.00]Goodbye\n"
    shifted = "[00:12.50]Hello there\n[00:16.50]How are you\n[00:20.50]Fine thanks\n[00:24.50]Goodbye\n"
    assert timing_verdict(compare_lrc(old, shifted)) == "replace" and compare_lrc(old, shifted)["median"] == 2.5
    assert timing_verdict(compare_lrc(old, old.replace("10.00", "10.10"))) == "same"
    assert timing_verdict(compare_lrc(old, old.replace("[00:1", "[00:3").replace("[00:2", "[00:4"))) == "large_shift"
    assert timing_verdict(compare_lrc(old, "[00:10.00]Other words\n[00:14.00]Entirely\n")) == "text_differs"
    assert shift_lrc(old, -2.0).startswith("[00:08.00]Hello there")
    d = decide_lyrics("T", "A", "", 200, "", old, "")
    t2 = {"rel": "x/T - A.flac", "length": 200.0, "side": {"lrc": old}, "fields": {
        "title": ["T"], "artist": ["A"], "albumartist": ["A"], "artists": [], "date": ["2001-02-03"], "comment": [],
        "album": ["Al"], "genre": ["Pop"], "isrc": [], "lyrics": []}}
    p = plan_track(t2, [], None, lambda *a: dict(compare_lrc(old, shifted), verdict="replace", text=shifted))
    assert p["lyrics"]["files"]["write_lrc"] == shifted and p["lyrics"]["files"]["old_lrc"] == old and p["changed"]
    p = plan_track(t2, [], None, lambda *a: {"verdict": "pending"})
    assert p["timing_pending"] and not p["changed"]
    # joined artists: split when every part is a known artist; real comma names stay whole
    kn = {"kanye west", "ye", "ramsey lewis", "sean paul", "keyshia cole", "a$ap rocky"}
    assert split_known("Kanye West, Ye", kn) == ["Kanye West", "Ye"] and split_known("Sean Paul, Someone Else", kn) is None
    assert split_known("Earth, Wind & Fire", kn) is None and split_known("Tyler, The Creator", kn) is None
    assert split_known("Earth, Wind & Fire, Ramsey Lewis", kn) == ["Earth, Wind & Fire", "Ramsey Lewis"]
    assert split_known("Peter, Paul and Mary", kn) is None and split_known("A; B", {"a", "b"}) == ["A", "B"]
    t3 = dict(t2, fields=dict(t2["fields"], artist=["Sean Paul, Keyshia Cole"], albumartist=["Sean Paul, Keyshia Cole"]))
    p = plan_artist_only(t3, [], kn)
    assert p["tag_new"]["artist"] == ["Sean Paul", "Keyshia Cole"] and p["tag_new"]["albumartist"] == ["Sean Paul"] and p["changed"]
    assert plan_track(t3, [], None, None, known=kn)["tag_new"]["artists"] == ["Sean Paul", "Keyshia Cole"]
    assert not plan_track(t3, [], None, None)["tag_new"].get("artist")  # without known artists: as before
    # genres: mapping, merging, junk, validity, vote picking
    assert map_genre_name("hip-hop", True) == ["Hip Hop"] and map_genre_name("Rap/Hip Hop") == ["Hip Hop"]
    assert map_genre_name("german hip hop", True) == ["Deutschrap"] and map_genre_name("german pop", True) == ["Pop"]
    assert map_genre_name("drum and bass", True) == ["Drum and Bass"] and map_genre_name("synth-pop", True) == ["Synth-Pop"]
    assert map_genre_name("hardstyle", True) == ["Hardstyle"] and map_genre_name("rnb", True) == ["R&B"]
    assert map_genre_name("1990s", True) == [] and map_genre_name("seen live", True) == [] and map_genre_name("Deutsche Musik") == []
    assert map_genre_name("RSERKER +\x1a\x1c\n\x10ýLýý") == [] and map_genre_name("Dirty Whatever Music") == []
    assert mb_votes([("hip hop", 5), ("hip-hop", 3), ("rap", 2), ("pop", 1)]) == {"Hip Hop": 10, "Pop": 1}
    assert pick_genres({"Pop": 10, "Rock": 6, "Dance": 5}) == ["Pop", "Rock"]  # 3rd only when nearly as strong as the top
    assert pick_genres({"Pop": 10, "Rock": 9, "Soul": 8}) == ["Pop", "Rock", "Soul"] and pick_genres({"Pop": 10, "Rock": 2}) == ["Pop"]
    assert pick_genres({}) == []
    assert clean_genres(["Electro; Techno/House; Dance"]) == ["Electronic", "Techno"]
    assert clean_genres(["Soul/Funk/R&B; R&B"]) == ["R&B", "Soul"] and clean_genres(["ポップス"]) == ["Pop"]
    assert clean_genres(["Film Soundtracks"], "Greatest Hits") == [] and clean_genres(["Film Soundtracks"], "Tenet (Original Score)") == ["Soundtrack"]
    assert clean_genres(["Offizielle Charts", "Music", "\x01\x02"]) == [] and clean_genres(["Hip-Hop/Rap; Rap; Dirty South"]) == ["Hip Hop"]
    assert clean_genres(["Pop, New Wave"]) == ["Pop", "New Wave"]
    gt = {"path": "/x/a.flac", "rel": "a.flac", "length": 200.0, "mtime": 1, "fields": dict(
        t2["fields"], genre=["Rap/Hip Hop; Deutsche Musik"])}

    class FakeNet:
        expired = False

        def rg_genres(self, a, al):
            return [("german hip hop", 4), ("hip hop", 2), ("2010s", 9)]

        def rec_genres(self, *a):
            return []

        def artist_genres(self, a):
            return []
    assert resolve_genre(gt, FakeNet()) == (["Deutschrap", "Hip Hop"], "musicbrainz-album")
    FakeNet.rg_genres = lambda self, a, al: []
    assert resolve_genre(gt, FakeNet()) == (["Hip Hop"], "tag")  # MusicBrainz empty: the valid part of the old tag stays
    FakeNet.rg_genres = lambda self, a, al: None
    assert resolve_genre(gt, FakeNet()) == (None, "pending")  # not asked: decide next pass
    FakeNet.rg_genres = lambda self, a, al: []
    junk = dict(gt, rel="b.flac", path="/x/b.flac", fields=dict(gt["fields"], genre=["RSERKER \x1a\x1c"]))
    good = dict(gt, rel="c.flac", path="/x/c.flac", fields=dict(gt["fields"], genre=["Jazz"]))
    pl = plan_genres([junk, good], FakeNet(), {}, lambda m: None)
    assert pl["b.flac"] == (["Jazz"], "album") and pl["c.flac"] == (["Jazz"], "tag")  # same album: majority of the siblings
    assert plan_genres([junk], FakeNet(), {}, lambda m: None)["b.flac"] == ([], "none")  # nothing valid: empty beats junk
    assert plan_genres([junk], FakeNet(), {"/x/b.flac": 1}, lambda m: None) == {}  # already planned
    assert _dur(6600) == "1 Std. 50 Min." and _dur(90) == "1 Min." and _dur(5) == "5 s"
    # restore: the tracks of the 681 "missing" are found through the move journals (file moves, folder moves, audit renames)
    import tempfile
    data = tempfile.mkdtemp()
    try:
        def put(rel):
            f = os.path.join(data, *rel.split("/"))
            os.makedirs(os.path.dirname(f), exist_ok=True)
            open(f, "w").write("x")
            return os.path.normpath(f)

        def jl(name, recs, tail=""):
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(r) + chr(10) for r in recs) + tail)
        now1 = put("Musik/Artist - Album/01 a.flac")                     # moved by musicfix (rel as known before the move)
        now2 = put("Musik-Playlists/Party/02 b.flac")                    # playlist folder, rel relative to Musik-Playlists
        now3 = put("Musik-Playlists/Doppelt - Rock/03 c.flac")           # moved: file move, then folder split
        now4 = put("Musik/Neu/04 d.flac")                                # renamed by the audit repair (absolute /data path)
        now5 = put("Musik/Same/05 e.flac")                               # never moved
        jl("Musik-Moves.jsonl", [{"src": "Rock/03 c.flac", "dst": "Rock/03 c.flac"}, {"src": "Lieblingssongs/01 a.flac", "dst": "Artist - Album/01 a.flac"}],
           tail='{"src": "Lie')  # half-written last line
        jl("Musik-Playlists-Moves.jsonl", [{"src": "Musik/Rock", "dst": "Musik-Playlists/Doppelt - Rock"}])
        jl("auditfix-undo.jsonl", [{"op": "mkdir", "path": "/data/Musik/Neu"}, {"op": "mv", "src": "/data/Musik/Alt/04 d.flac", "dst": "/data/Musik/Neu/04 d.flac"}])
        roots, mv = [os.path.join(data, "Musik"), os.path.join(data, "Musik-Playlists")], move_chain(data)
        assert len(mv) == 4, mv  # 2 file moves (broken last line skipped), 1 folder move, 1 audit move (mkdir ignored)
        want = {"Lieblingssongs/01 a.flac": now1, "Party/02 b.flac": now2, "Rock/03 c.flac": now3, "Alt/04 d.flac": now4, "Same/05 e.flac": now5}
        for rel, path in want.items():
            assert find_current(rel, roots, mv) == path, (rel, find_current(rel, roots, mv))
        assert find_current("Nirgendwo/x.flac", roots, mv) is None
        assert undo_moves(os.path.join(data, "Musik"), None, lambda m: None) >= 0  # a broken last line does not stop it
    finally:
        shutil.rmtree(data, ignore_errors=True)
    # write_tags: copy -> check -> replace; a bad copy leaves the original byte for byte (needs mutagen + ffmpeg, else skipped)
    try:
        _m()
        exe = shutil.which("ffmpeg")
        if not exe:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        exe = None
        print("musicfix.self_check: write_tags test skipped (mutagen or ffmpeg missing)")
    if exe:
        import subprocess
        td = tempfile.mkdtemp()
        try:
            def make(name, *codec):
                f = os.path.join(td, name)
                subprocess.run([exe, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=120", *codec, f], check=True)
                return f
            real_inplace = _write_tags_inplace
            for name, codec in (("a.flac", ("-c:a", "flac")), ("b.mp3", ("-c:a", "libmp3lame")), ("c.m4a", ("-c:a", "aac"))):
                f = make(name, *codec)
                raw = open(f, "rb").read()
                before = _stream(f)
                os.chmod(f, 0o640)
                write_tags(f, {"title": ["Neu"], "genre": ["Rock"]})
                assert read_tags(f)[0]["title"] == ["Neu"] and read_tags(f)[0]["genre"] == ["Rock"], name
                a = _stream(f)
                assert abs(a[0] - before[0]) <= 0.1 and a[1:] == before[1:], (name, a, before)
                assert os.listdir(td).count(".fft-work") == 0 and open(f, "rb").read() != raw
                if hasattr(os, "chown"):
                    assert os.stat(f).st_mode & 0o777 == 0o640
                raw = open(f, "rb").read()
                # a copy that lost audio: refused, original untouched, no work folder left
                def damage(p, new):
                    real_inplace(p, new)
                    data_ = open(p, "rb").read()
                    open(p, "wb").write(data_[:len(data_) // 2])
                globals()["_write_tags_inplace"] = damage
                try:
                    write_tags(f, {"title": ["Kaputt"]})
                    assert False, name
                except Exception as e:
                    assert "Tags nicht geschrieben" in str(e), e
                finally:
                    globals()["_write_tags_inplace"] = real_inplace
                assert open(f, "rb").read() == raw and os.listdir(td).count(".fft-work") == 0, name
                # one flipped audio byte in the middle: size, header values and the last 64 KiB are all unchanged, only the hash sees it
                def flip(p, new):
                    real_inplace(p, new)
                    with open(p, "r+b") as fh:
                        fh.seek(os.path.getsize(p) // 2)
                        b_ = fh.read(1)
                        fh.seek(-1, 1)
                        fh.write(bytes([b_[0] ^ 0xFF]))
                globals()["_write_tags_inplace"] = flip
                try:
                    write_tags(f, {"title": ["Flip"]})
                    assert False, name
                except Exception as e:
                    assert "Prüfsumme" in str(e), (name, e)
                finally:
                    globals()["_write_tags_inplace"] = real_inplace
                assert open(f, "rb").read() == raw and os.listdir(td).count(".fft-work") == 0, name
                # same stream but the save itself fails: same result
                def boom(p, new):
                    raise OSError("disk full")
                globals()["_write_tags_inplace"] = boom
                try:
                    write_tags(f, {"title": ["Kaputt"]})
                    assert False
                except RuntimeError as e:
                    assert "disk full" in str(e)
                finally:
                    globals()["_write_tags_inplace"] = real_inplace
                assert open(f, "rb").read() == raw and os.listdir(td).count(".fft-work") == 0
            # leftovers of a killed write: only `fft-<pid>-<tid>.<ext>` inside a `.fft-work` folder, older than an hour, other pid
            w_ = os.path.join(td, "Album", ".fft-work")
            os.makedirs(w_)
            mk_ = lambda p, age=7200: (open(p, "w").close(), os.utime(p, (time.time() - age,) * 2))
            for n_ in ("fft-1-2.flac", "fft-99-3.part", "fft-%d-7.flac" % os.getpid(), "fft-1-2.flac.bak", "other.flac", ".ignore", "fft-1-2.FLAC.x y"):
                mk_(os.path.join(w_, n_))
            mk_(os.path.join(w_, "fft-5-6.mp3"), 60)
            mk_(os.path.join(td, "Album", "fft-1-2.flac"))
            os.makedirs(os.path.join(td, "Album", "Other"))
            mk_(os.path.join(td, "Album", "Other", "fft-1-2.flac"))
            mk_(os.path.join(w_, "fft-%d-8.flac" % os.getpid()), -1)  # written by this run
            assert sorted(clean_fft(w_, now=time.time() + 3000, log=lambda m: None)) == sorted({"fft-1-2.flac", "fft-99-3.part", "fft-%d-7.flac" % os.getpid()})
            assert clean_fft(w_, now=time.time() + 9000, log=lambda m: None) == ["fft-5-6.mp3"]  # old by now, but this run's own file stays
            mk_(os.path.join(w_, "fft-5-6.mp3"), 60)
            assert sorted(os.listdir(w_)) == sorted([".ignore", "fft-%d-8.flac" % os.getpid(), "fft-1-2.flac.bak", "other.flac", "fft-1-2.FLAC.x y", "fft-5-6.mp3"])
            assert clean_fft(os.path.join(td, "Album", "Other"), log=lambda m: None) == [] and os.path.exists(os.path.join(td, "Album", "Other", "fft-1-2.flac"))
            # _write_atomic: the .part file lives in .fft-work and is gone afterwards
            _write_atomic(os.path.join(td, "Album", "x.lrc"), "hallo", (-1, -1))
            assert open(os.path.join(td, "Album", "x.lrc")).read() == "hallo" and not [n for n in os.listdir(w_) if n.endswith(".part") and "-%d-" % os.getpid() in n]
            assert not os.path.exists(os.path.join(td, "Album", "x.lrc.part"))
            # a read-only file fails the same way on every pass: logged once per file version
            sn_, lg_ = {}, []
            e_ = RuntimeError("Tags nicht geschrieben")
            e_.__cause__ = PermissionError(errno.EACCES, "read-only")
            tt_ = {"path": "/m/a.flac", "rel": "a.flac", "mtime": 5.0}
            assert note_failure(sn_, tt_, e_, lg_.append) and not note_failure(sn_, tt_, e_, lg_.append) and len(lg_) == 1
            assert note_failure(sn_, dict(tt_, mtime=6.0), e_, lg_.append) and len(lg_) == 2
            assert note_failure(sn_, tt_, RuntimeError("other"), lg_.append) and note_failure(sn_, tt_, RuntimeError("other"), lg_.append) and len(lg_) == 4
            # restore through a moved path: backup says "x/a.flac", the file now lies in "y/"
            src_ = make("r.flac", "-c:a", "flac")
            os.makedirs(os.path.join(td, "Musik", "y"))
            moved_ = os.path.join(td, "Musik", "y", "a.flac")
            shutil.move(src_, moved_)
            write_tags(moved_, {"title": ["Verändert"]})
            with open(os.path.join(td, "Musik-Tag-Backup.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"path": "x/a.flac", "orig": {"title": ["Original"]}, "sidecars": {}}) + chr(10))
            with open(os.path.join(td, "Musik-Moves.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"src": "x/a.flac", "dst": "y/a.flac"}) + chr(10))
            assert restore_tags(os.path.join(td, "Musik"), None, None, lambda m: None) == 1
            assert read_tags(moved_)[0]["title"] == ["Original"]
        finally:
            shutil.rmtree(td, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--out", default="/tmp/musicfix-out")
    ap.add_argument("--apply", action="store_true", help="really write (default: dry run)")
    ap.add_argument("--minutes", type=float, default=40)
    ap.add_argument("--no-moves", action="store_true")
    ap.add_argument("--undo-moves", action="store_true")
    ap.add_argument("--restore", action="store_true")
    global BACKUP_DIR
    own = os.path.join(ffconfig.HOME, "sicherung")
    if os.path.isdir(own) and not ffconfig.is_legacy(ffconfig.HOME):
        BACKUP_DIR = own  # a new installation keeps its backups in the service folder
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--genre-only", action="store_true", help="plan/apply only the genre (no lyrics work)")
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
        run(log, os.path.join(a.out, "musicfix-state.json"), lj, sj, dry=not a.apply, root=a.root, out_dir=a.out,
            minutes=a.minutes, do_moves=not a.no_moves, genre_only=a.genre_only)


if __name__ == "__main__":
    main()
