"""
Tidy the Jellyfin movie and series libraries to Jellyfin's naming scheme, with titles and years taken from Jellyfin.

    Filme/<Title> (<Year>)/<Title> (<Year>).<ext>      (+ every side file of that video, same new stem)
    Serien/<Title> (<Year>)/Season NN/<episode files>   (episode names stay if they carry SxxEyy / NxNN)

    python3 library_tidy.py /data --plan /tmp/tidy-plan.txt          # dry run: writes the plan, changes nothing
    python3 library_tidy.py /data --apply [--collections DIR]       # does it, writes <root>/undo-library-tidy.sh

Titles come from the Jellyfin API (URL and key are read from `midclt call app.config fire-free-trailers` on the NAS and
never printed). `--items FILE` reads a saved API dump instead (test runs).

What is NOT renamed, only listed in the plan header ("# ..." lines): folders Jellyfin does not know, movies with several
videos, folders whose Jellyfin title shares no word with the folder name (misidentified), name collisions, season folders
whose number is unclear, and episode files without SxxEyy whose number is not unambiguous.

Movies/season folders are renamed in place (owner and mode stay); only NEW directories (Season NN for loose episodes, their
.chapters) are created, chmod 0o770 because Jellyfin reads through the group `apps`.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import time
import unicodedata
import urllib.request

import ffconfig  # next to this file

sh = shlex.quote

VIDEO = (".mp4", ".mkv", ".avi", ".m2ts", ".m4v", ".ts", ".webm", ".mov", ".wmv", ".mpg", ".mpeg")
EXTRA = r"(?:trailer|behindthescenes|deleted|featurette|interview|scene|short|sample)"
EXTRA_VIDEO = re.compile(r"-" + EXTRA + r"\.\w+$|\.part(?:\.|$)", re.I)  # Jellyfin extras / half-downloaded parts: never "the" video
ART = r"(?:poster|backdrop\d*|landscape|logo|clearlogo|fanart\d*|thumb|banner|disc|discart|clearart|folder|" + EXTRA + r")"
# what may follow a video's stem for the file to count as its side file (matched against the whole remainder)
SIDE = re.compile(
    r"\.(?:nfo|edl|trickplay)|_chapters\.xml|\.(?:mkv|mp4|avi|m2ts|m4v|ts|webm|mov)\.nfo"
    r"|(?:\.[a-z]{2,3})?(?:\.(?:forced|default|sdh|hi|cc))*\.(?:srt|ass|ssa|sub|idx|vtt|sup)"
    r"|-" + ART + r"\.(?:jpg|jpeg|png|webp|mp4|mkv)", re.I)
SE = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._-]*e(\d{1,3})", re.I)           # S01E02, S01_E02, s01e01e02
NX = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![a-z0-9])", re.I)        # 1X17
SEASON_DIR = re.compile(r"(?:^|[ ._\-\[(])(?:s|season|staffel)[ ._]?(\d{1,2})(?=$|[ ._\-\])])", re.I)
NOT_SEASON = {".chapters", "trailers", "extrafanart", "theme-music", "metadata"}
MANUAL_EXCLUDE = {"aufbruch mond"}


# ------------------------------------------------------------------ name logic
def clean_title(name):
    """Jellyfin title -> path-safe title ('' if nothing is left)."""
    s = re.sub(r"[\x00-\x1f]", "", name or "")
    s = re.sub(r"\s*\((?:19|20)\d\d\)\s*$", "", s)      # Jellyfin name already ends in "(2022)": the year is added once
    s = re.sub(r"\s*:\s*", " - ", s)                    # "A: B" -> "A - B"
    s = re.sub(r"\s*[\\/]\s*", "-", s)
    s = re.sub(r'[?*"<>|]', "", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"(?:\s-)+\s*$", "", s)                  # "A:" -> "A -" -> "A"
    s = re.sub(r"(?: - )+", " - ", s)
    return s.strip(" .")


def stem_for(item):
    """'Title (Year)' or None when Jellyfin has no usable title/year."""
    t, y = clean_title(item.get("Name")), item.get("ProductionYear")
    return f"{t} ({y})" if t and y else None


def _words(s):
    s = unicodedata.normalize("NFKD", s.lower().replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"(?<=[aou])e", "", s)  # fuer = fur, ae = a
    return [w for w in re.split(r"[^a-z0-9]+", s) if w]


def related(folder, title):
    """True if the Jellyfin title and the folder name share a word (or one word starts with the other, or the folder
    contains the title run together: 'Betatest' / 'Beta Test'). Misidentified items fail this and are only listed."""
    fw, tw = _words(folder), _words(title)
    if set(fw) & set(tw):
        return True
    if any(len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)) for a in fw for b in tw):
        return True
    fc, tc = "".join(fw), "".join(tw)
    return (len(tc) >= 4 and tc in fc) or (len(fc) >= 4 and fc in tc)


def exact_related(folder, title):
    return bool(set(_words(folder)) & set(_words(title)))


def episode_marker(stem):
    """(season, episode) if the name carries SxxEyy or NxNN, else None."""
    m = SE.search(stem) or NX.search(stem)
    return (int(m.group(1)), int(m.group(2))) if m else None


def numbers(stem):
    """Candidate episode numbers in a name without marker: brackets and everything from the release tags on are dropped."""
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", stem)
    s = re.sub(r"(?i)(?<=\d)v\d+", "", s)  # 01v2 = revision 2 of episode 1
    s = re.split(r"(?i)\b(?:\d{3,4}p|german|ger|dl|web|webhd|bluray|bd|hdtv|x26[45]|h26[45]|ac3|aac|eac3|dubbed)\b", s)[0]
    return {int(x) for x in re.findall(r"(?<!\d)\d{1,3}(?!\d)", s)}


def season_from_dirname(name):
    if re.fullmatch(r"(?i)specials?", name.strip()):
        return 0
    m = SEASON_DIR.search(name)
    return int(m.group(1)) if m else None


def side_rest(stem, name):
    """Remainder of `name` after `stem` if it is a side file of that video, else None."""
    if name.startswith(stem) and SIDE.fullmatch(name[len(stem):]):
        return name[len(stem):]
    return None


# ------------------------------------------------------------------ Jellyfin data
def fetch_items():
    env = os.environ  # inside the trailers app the URL and key are its own environment
    if not env.get("JELLYFIN_API_KEY"):
        cfg = json.loads(subprocess.check_output(["midclt", "call", "app.config", "fire-free-trailers"]))
        env = cfg["services"]["trailers"]["environment"]
    url, key = env["JELLYFIN_URL"].rstrip("/"), env["JELLYFIN_API_KEY"]
    out = {}
    for t in ("Movie", "Series", "Season", "Episode"):
        req = urllib.request.Request(
            f"{url}/Items?Recursive=true&IncludeItemTypes={t}&Limit=20000&CollapseBoxSetItems=false"
            "&Fields=Path,ProductionYear,IndexNumber,ParentIndexNumber,IndexNumberEnd",
            headers={"Authorization": f'MediaBrowser Token="{key}"'})
        out[t] = json.load(urllib.request.urlopen(req, timeout=180))["Items"]
    return out


class Jelly:
    def __init__(self, items):
        by = lambda t: {i["Path"]: i for i in items.get(t, []) if i.get("Path")}
        self.movie, self.series, self.season, self.episode = by("Movie"), by("Series"), by("Season"), by("Episode")


JF_ROOT = "/data"  # how Jellyfin's items name the tidy root


def cpath(root, p):
    """host path -> path inside the Jellyfin container (/data/...)"""
    return JF_ROOT + "/" + os.path.relpath(p, root).replace(os.sep, "/")


# ------------------------------------------------------------------ plan
class Plan:
    """ops: ("mkdir", None, path, path) | ("mv", src, dst, shown_final_path); executed in this order, undone in reverse."""

    def __init__(self, root):
        self.root, self.ops, self.notes = root, [], []
        self.taken = {}      # lower-case destination -> source (collision guard)
        self.stats = {}

    def note(self, kind, text):
        self.notes.append((kind, text))

    def count(self, key, n=1):
        self.stats[key] = self.stats.get(key, 0) + n

    def free(self, dst, src=None):
        """destination is unused: not on disk (except as the source itself) and not claimed by another op"""
        k = dst.lower()
        return (k not in self.taken or self.taken[k] == src) and (not os.path.lexists(dst) or dst == src)

    def reserve(self, ops):
        for kind, src, dst, _ in ops:
            self.taken[dst.lower()] = src

    def claim(self, ops):
        self.reserve(ops)
        self.ops.extend(ops)


def unit_ops(p, src_dir, entries, video, new_stem, dst_dir, show_dir, made):
    """Moves/renames for one video and its side files. Returns (ops, new mkdirs) or ([], []) when nothing changes."""
    stem, ext = os.path.splitext(video)
    if src_dir == dst_dir and stem == new_stem:
        return [], [], []
    ops, mk, left = [("mv", os.path.join(src_dir, video), os.path.join(dst_dir, new_stem + ext),
                      os.path.join(show_dir, new_stem + ext))], [], []
    for n in entries:
        if n == video:
            continue
        rest = side_rest(stem, n)
        if rest is not None:
            ops.append(("mv", os.path.join(src_dir, n), os.path.join(dst_dir, new_stem + rest), os.path.join(show_dir, new_stem + rest)))
        elif n.startswith(stem) and not (n.lower().endswith(VIDEO) and not EXTRA_VIDEO.search(n)) and not n[len(stem)].isdigit():
            left.append(n)
    ch = os.path.join(src_dir, ".chapters")
    if os.path.isdir(ch):
        names = [n for n in sorted(os.listdir(ch)) if n.startswith(stem) and n[len(stem):] == "_chapters.xml"]
        if names:
            dch = os.path.join(dst_dir, ".chapters")
            if dch != ch and not os.path.isdir(dch) and dch not in made:
                mk.append(("mkdir", None, dch, dch))
                made.add(dch)
            for n in names:
                ops.append(("mv", os.path.join(ch, n), os.path.join(dch, new_stem + n[len(stem):]),
                            os.path.join(show_dir, ".chapters", new_stem + n[len(stem):])))
    return ops, mk, left


def movie_video(fp, entries):
    return [n for n in entries if os.path.isfile(os.path.join(fp, n)) and n.lower().endswith(VIDEO) and not EXTRA_VIDEO.search(n)]


def dup_targets(names_to_stems):
    """lower-case target -> number of folders that want it"""
    out = {}
    for stem in names_to_stems:
        if stem:
            out[stem.lower()] = out.get(stem.lower(), 0) + 1
    return out


def plan_movies(p, jf, name="Filme"):
    base = os.path.join(p.root, name)
    wants = {}
    for fname in os.listdir(base):
        fp = os.path.join(base, fname)
        if os.path.isdir(fp) and fname.lower() not in MANUAL_EXCLUDE and not closed(fp):
            v = movie_video(fp, sorted(os.listdir(fp)))
            it = jf.movie.get(cpath(p.root, os.path.join(fp, v[0]))) if len(v) == 1 else None
            if it and related(fname, it["Name"]):
                wants[fname] = stem_for(it)
    dups = dup_targets(wants.values())
    for fname in sorted(os.listdir(base)):
        fp = os.path.join(base, fname)
        if not os.path.isdir(fp) or ffconfig.skip_dir(fname) or closed(fp):
            continue
        if fname.lower() in MANUAL_EXCLUDE:
            p.note("EXCLUDED Filme", f"{fname}: excluded by hand (Jellyfin misidentifies it)")
            continue
        entries = sorted(os.listdir(fp))
        vids = movie_video(fp, entries)
        if len(vids) != 1:
            p.note("LIST Filme", f"{fname}: {len(vids)} videos in the folder (parts/extras?) {vids[:4]}")
            continue
        video = vids[0]
        item = jf.movie.get(cpath(p.root, os.path.join(fp, video)))
        if not item:
            p.note("LIST Filme", f"{fname}: not in Jellyfin")
            continue
        new_stem = stem_for(item)
        if not new_stem:
            p.note("LIST Filme", f"{fname}: Jellyfin has no title/year ({item.get('Name')!r}, {item.get('ProductionYear')})")
            continue
        if not related(fname, item["Name"]):
            p.note("EXCLUDED Filme", f"{fname}: Jellyfin title {item['Name']!r} shares no word with the folder name (misidentified?)")
            continue
        if not exact_related(fname, item["Name"]):
            p.note("WEAK Filme", f"{fname} -> {new_stem}  (matched only by word start / run-together words, please eyeball)")
        subs = [n for n in entries if os.path.isdir(os.path.join(fp, n)) and not n.endswith(".trickplay")
                and n not in (".chapters", "trailers", "extrafanart")]
        if subs:
            p.note("NOTE Filme", f"{fname}: subfolders stay inside: {subs}")
        new_dir = os.path.join(base, new_stem)
        if fname == new_stem and os.path.splitext(video)[0] == new_stem:
            p.count("movies already tidy")
            continue
        if dups.get(new_stem.lower(), 0) > 1 or (new_dir != fp and os.path.lexists(new_dir)):
            p.note("LIST Filme", f"{fname}: target folder {new_stem!r} is wanted by several folders (Jellyfin identified them as the same movie) or exists")
            continue
        ops, mk, left = unit_ops(p, fp, entries, video, new_stem, fp, new_dir, set())
        for kind, src, dst, shown in ops:      # destinations inside the old folder must be free
            if not p.free(dst, src):
                p.note("LIST Filme", f"{fname}: target file exists: {os.path.basename(dst)}")
                ops = None
                break
        if ops is None:
            continue
        if left:
            p.note("NOTE Filme", f"{fname}: files starting with the video name that are left behind: {left[:5]}")
        p.claim(ops)
        p.count("movie side files moved", len(ops) - 1)
        if new_dir != fp:
            p.claim([("mv", fp, new_dir, new_dir)])
            p.count("movie folders renamed")
        p.count("movies")


def plan_series(p, jf, name="Serien"):
    base = os.path.join(p.root, name)
    wants = {}
    for sname in os.listdir(base):
        it = jf.series.get(cpath(p.root, os.path.join(base, sname)))
        if it and related(sname, it["Name"]):
            wants[sname] = stem_for(it)
    dups = dup_targets(wants.values())
    for sname in sorted(os.listdir(base)):
        sp = os.path.join(base, sname)
        if not os.path.isdir(sp) or ffconfig.skip_dir(sname) or closed(sp):
            continue
        item = jf.series.get(cpath(p.root, sp))
        if not item:
            p.note("LIST Serien", f"{sname}: not in Jellyfin")
            continue
        new_stem = stem_for(item)
        if not new_stem:
            p.note("LIST Serien", f"{sname}: Jellyfin has no title/year ({item.get('Name')!r}, {item.get('ProductionYear')})")
            continue
        if not related(sname, item["Name"]):
            p.note("EXCLUDED Serien", f"{sname}: Jellyfin title {item['Name']!r} shares no word with the folder name (misidentified?)")
            continue
        if not exact_related(sname, item["Name"]):
            p.note("WEAK Serien", f"{sname} -> {new_stem}  (matched only by word start, please eyeball)")
        title = clean_title(item["Name"])
        new_sp = os.path.join(base, new_stem)
        if dups.get(new_stem.lower(), 0) > 1 or (new_sp != sp and os.path.lexists(new_sp)):
            p.note("LIST Serien", f"{sname}: target folder {new_stem!r} is taken")
            continue
        entries = sorted(os.listdir(sp))
        isvid = lambda d, n: os.path.isfile(os.path.join(d, n)) and n.lower().endswith(VIDEO) and not EXTRA_VIDEO.search(n)

        # --- season folders: number from Jellyfin's season item, else from the folder name
        season_dir = {}      # season number -> current folder name
        skipped_dirs = set()
        dir_ops = []
        for d in entries:
            dp = os.path.join(sp, d)
            if not os.path.isdir(dp) or d.endswith(".trickplay") or d.lower() in NOT_SEASON:
                continue
            sitem = jf.season.get(cpath(p.root, dp))
            if not sitem and not any(isvid(dp, n) for n in os.listdir(dp)):
                continue
            jn, pn = (sitem or {}).get("IndexNumber"), season_from_dirname(d)
            if jn is not None and pn is not None and jn != pn:
                p.note("LIST Serien", f"{sname}/{d}: season number unclear (Jellyfin {jn}, folder name {pn}); folder left alone")
                skipped_dirs.add(d)
                continue
            num = jn if jn is not None else pn
            if num is None:
                p.note("LIST Serien", f"{sname}/{d}: no season number (Jellyfin none, name has none); folder and its files left alone")
                skipped_dirs.add(d)
                continue
            if num in season_dir:
                p.note("LIST Serien", f"{sname}/{d}: second folder for season {num} (also {season_dir[num]!r}); left alone")
                skipped_dirs.add(d)
                continue
            season_dir[num] = d
        made = set()
        mk_ops, mv_ops = [], []

        def season_target(num):
            """current directory that holds (or will hold) season `num`, and the name it ends up with"""
            final = f"Season {num:02d}"
            if num in season_dir:
                return os.path.join(sp, season_dir[num]), final
            d = os.path.join(sp, final)
            if os.path.lexists(d) and not os.path.isdir(d):
                return None, final
            if not os.path.isdir(d) and d not in made:
                mk_ops.append(("mkdir", None, d, d))
                made.add(d)
            return d, final

        def handle(src_dir, ents, v, season_hint, loose):
            loc = os.path.relpath(os.path.join(src_dir, v), base).replace(os.sep, "/")
            stem, ext = os.path.splitext(v)
            mk_ = episode_marker(stem)
            jep = jf.episode.get(cpath(p.root, os.path.join(src_dir, v)))
            if mk_:
                num, new_stem_ep = mk_[0], stem
                if jep and jep.get("ParentIndexNumber") not in (None, num) and loose:
                    p.note("LIST Serien", f"{loc}: file says season {num}, Jellyfin season {jep.get('ParentIndexNumber')}; not moved")
                    return
            else:
                if not jep or jep.get("IndexNumber") is None or jep.get("ParentIndexNumber") is None:
                    p.note("LIST Serien", f"{loc}: no SxxEyy and Jellyfin has no episode number for it")
                    return
                if jep.get("IndexNumberEnd"):
                    p.note("LIST Serien", f"{loc}: double episode ({jep['IndexNumber']}-{jep['IndexNumberEnd']}), not renamed")
                    return
                num, ep = jep["ParentIndexNumber"], jep["IndexNumber"]
                if season_hint is not None and num != season_hint:
                    p.note("LIST Serien", f"{loc}: Jellyfin season {num} but it lies in season {season_hint}; not touched")
                    return
                cand = numbers(stem)
                if ep not in cand or not cand <= {ep, num}:
                    p.note("LIST Serien", f"{loc}: number not unambiguous (Jellyfin S{num:02d}E{ep:02d}, name has {sorted(cand)})")
                    return
                new_stem_ep = f"{title} S{num:02d}E{ep:02d}"
            if loose:
                dst_dir, final = season_target(num)
                if dst_dir is None:
                    p.note("LIST Serien", f"{loc}: 'Season {num:02d}' exists as a file; not moved")
                    return
                show_dir = os.path.join(new_sp, final)
            else:
                dst_dir, show_dir = src_dir, os.path.join(new_sp, f"Season {season_hint:02d}")
            ops, mk, left = unit_ops(p, src_dir, ents, v, new_stem_ep, dst_dir, show_dir, made)
            if not ops:
                return
            for kind, src, dst, shown in ops:
                if not p.free(dst, src):
                    p.note("LIST Serien", f"{loc}: target exists or is taken: {os.path.basename(dst)}; episode left alone")
                    return
            mk_ops.extend(mk)
            if left:
                p.note("NOTE Serien", f"{loc}: files starting with the video name that stay behind: {left[:4]}")
            p.reserve(ops)
            mv_ops.extend(ops)
            p.count("episodes moved into Season folders" if loose else "episodes renamed")
            p.count("episode side files", len(ops) - 1)

        for v in [n for n in entries if isvid(sp, n)]:
            handle(sp, entries, v, None, True)
        for num, d in sorted(season_dir.items()):
            dp = os.path.join(sp, d)
            ents = sorted(os.listdir(dp))
            for v in [n for n in ents if isvid(dp, n)]:
                handle(dp, ents, v, num, False)
        # --- season folder renames last (files above were addressed by their current folder names)
        for num, d in sorted(season_dir.items()):
            final = f"Season {num:02d}"
            if d == final:
                continue
            src, dst = os.path.join(sp, d), os.path.join(sp, final)
            if not p.free(dst, src):
                p.note("LIST Serien", f"{sname}/{d}: 'Season {num:02d}' already exists; folder not renamed")
                continue
            dir_ops.append(("mv", src, dst, os.path.join(new_sp, final)))
            p.count("season folders renamed")
        p.ops.extend(mk_ops)
        for o in mk_ops:
            p.taken[o[2].lower()] = None
        p.ops.extend(mv_ops)
        for o in dir_ops:
            p.claim([o])
        p.count("new Season folders", sum(1 for o in mk_ops if os.path.basename(o[2]).startswith("Season")))
        if new_sp != sp:
            p.claim([("mv", sp, new_sp, new_sp)])
            p.count("series folders renamed")
        p.count("series")


def closed(path):
    """Excluded ("nicht anfassen"), or a folder that holds something excluded: never renamed."""
    pol = ffconfig.POLICY[0]
    return pol is not None and bool(pol.why(path, True) or pol.whole(path))


def plan(root, items, movies="Filme", series="Serien"):
    jf = Jelly(items)
    p = Plan(root)
    if movies:
        plan_movies(p, jf, movies)
    if series:
        plan_series(p, jf, series)
    return p


def write_plan(p, path):
    rel = lambda x: os.path.relpath(x, p.root).replace(os.sep, "/")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# library_tidy dry run {time.strftime('%Y-%m-%d %H:%M')}  (root {p.root})\n")
        f.write("# counts: " + ", ".join(f"{k}={v}" for k, v in sorted(p.stats.items())) + "\n")
        f.write(f"# ops: {sum(1 for o in p.ops if o[0] == 'mv')} renames/moves, {sum(1 for o in p.ops if o[0] == 'mkdir')} new folders\n")
        for kind, text in sorted(p.notes):
            f.write(f"# {kind}: {text}\n")
        f.write("# ---- plan: old -> new (execution order; a file's old path is where it lies when its turn comes, new path = final location)\n")
        for kind, src, dst, shown in p.ops:
            f.write(f"mkdir  {rel(dst)}\n" if kind == "mkdir" else f"{rel(src)} -> {rel(shown)}\n")


# ------------------------------------------------------------------ apply
def apply(root, ops, collections=None, undo_name="undo-library-tidy.sh"):
    """Run the ops in order; refuses (and changes nothing) if a target already exists. Appends a block to
    <root>/undo-library-tidy.sh (read each block top to bottom; with several runs undo the newest block first)."""
    seen = set()
    for kind, src, dst, _ in ops:      # check everything before touching anything
        if os.path.lexists(dst) or dst in seen:
            raise FileExistsError(f"target exists, nothing changed: {dst}")
        if kind == "mv" and not os.path.lexists(src):
            raise FileNotFoundError(f"source missing, nothing changed: {src}")
        seen.add(dst)
    done = []
    try:
        for kind, src, dst, _ in ops:
            if os.path.lexists(dst):
                raise FileExistsError(f"target exists: {dst}")
            if kind == "mkdir":
                os.mkdir(dst)
                try:
                    os.chmod(dst, 0o770)   # Jellyfin reads through group apps
                except OSError:
                    pass  # ACL datasets refuse chmod; run inside the app the folder already belongs to Jellyfin's user
            else:
                os.rename(src, dst)
            done.append((kind, src, dst))
    finally:
        undo = [f"mv -n {sh(d)} {sh(s)}" if k == "mv" else f"rmdir {sh(d)}" for k, s, d in reversed(done)]
        if collections and done:
            undo += fix_collections(root, ops, collections)
        if undo:
            with open(os.path.join(root, undo_name), "a") as f:
                f.write(f"# {time.strftime('%Y-%m-%d %H:%M')}  ({len(done)} steps, undo = this block top to bottom)\n" + "\n".join(undo) + "\n")


def fix_collections(root, ops, coll_dir):
    """Jellyfin collections keep <Path> of each movie file: point them at the new files. Returns undo lines."""
    mapping = {cpath(root, s): cpath(root, shown) for k, s, d, shown in ops
               if k == "mv" and s.lower().endswith(VIDEO) and os.sep + "Filme" + os.sep in s}
    undo = []
    for dp, _, fs in os.walk(coll_dir):
        for fn in fs:
            if fn != "collection.xml":
                continue
            fp = os.path.join(dp, fn)
            txt = open(fp, encoding="utf-8-sig").read()
            new = re.sub(r"<Path>([^<]*)</Path>", lambda m: f"<Path>{mapping.get(m.group(1), m.group(1))}</Path>", txt)
            if new != txt:
                bak = fp + ".bak-tidy"
                os.rename(fp, bak)
                open(fp, "w", encoding="utf-8-sig").write(new)
                undo.append(f"mv -f {sh(bak)} {sh(fp)}")
    return undo


# ------------------------------------------------------------------ self check
def self_check():
    assert clean_title("Mortal Engines: Krieg der Städte") == "Mortal Engines - Krieg der Städte"
    assert clean_title("Ad Astra - Zu den Sternen") == "Ad Astra - Zu den Sternen"
    assert clean_title('Was? "Wer"/Wo*') == "Was Wer-Wo"
    assert clean_title("Urusei Yatsura (2022)") == "Urusei Yatsura" and clean_title("Titel:") == "Titel"
    assert clean_title("Chronicle – Wozu bist du fähig?") == "Chronicle – Wozu bist du fähig"
    assert stem_for({"Name": "Arrival", "ProductionYear": 2016}) == "Arrival (2016)"
    assert stem_for({"Name": "Arrival"}) is None
    assert related("Rush.Alles.fuer.den.Sieg.2013.German", "Rush - Alles für den Sieg")
    assert related("Der Betatest Die Versuchung 2021", "The Beta Test") and related("Blast of Tempes S2", "Blast of Tempest")
    assert related("Jinroh", "Jin-Roh: Die Wolfsbrigade") and related("Pacificrim", "Pacific Rim") and related("Limitless (2011) 1080p", "Ohne Limit")
    assert not related("zzz xyz", "Aufbruch in die Neue Welt") and not related("Foo", "Bar Baz")
    assert episode_marker("S01_E01") == (1, 1) and episode_marker("Show - S02e13 - Titel") == (2, 13)
    assert episode_marker("Initial D - 1X17 - x") == (1, 17) and episode_marker("Show.x265-1080p") is None
    assert episode_marker("01.mp4") is None and episode_marker("Rsg-airwolf-s01e01e02-sd") == (1, 1)
    assert numbers("01.-.Asteroid.Bluse") == {1} and numbers("6.11.Fair.Haven") == {6, 11}
    assert numbers("[SCY] Hellsing Ultimate - 01 (BD 1080p Hi10 FLAC) [C6BEBA80]") == {1}
    assert numbers("E06.German.Ac3.Dl.1080P.Webhd.X265-Fun") == {6} and numbers("Stars-Serial.Experiments.Lain.E06.720P") == {6}
    assert numbers("[EUR]_Hellsing_(2001)_-_01v2_[17A80948]") == {1} and numbers("17") == {17}
    assert season_from_dirname("Stargate SG1 S01 Complete GERMAN DUBBED") == 1 and season_from_dirname("S1") == 1
    assert season_from_dirname("Season 1") == 1 and season_from_dirname("Staffel 7") == 7 and season_from_dirname("Specials") == 0
    assert season_from_dirname("SouthLAnd (2009) S02 1080p WEBRip") == 2 and season_from_dirname("Initial D first stage") is None
    assert season_from_dirname("Full Metal Panic! (2002) S04 1080p BluRay") == 4 and season_from_dirname("Extras") is None
    assert side_rest("Arrival", "Arrival-trailer.mp4") == "-trailer.mp4" and side_rest("Arrival", "Arrival.trickplay") == ".trickplay"
    assert side_rest("X", "X.de.srt") == ".de.srt" and side_rest("X", "X.mkv.nfo") == ".mkv.nfo" and side_rest("S01_E01", "S01_E01-thumb.jpg")
    assert side_rest("Contact", "Contact_chapters.xml") and side_rest("A", "A.en.forced.srt") and side_rest("A", "A.idx")
    assert side_rest("Alien", "Alien-Covenant.mp4") is None and side_rest("Iron Man", "Iron Man 3.mp4") is None
    assert side_rest("S01_E01", "S01_E010.nfo") is None and side_rest("Arrival", "Arrival -1-poster.jpg") is None

    # end to end on a temp tree: plan, apply, undo
    import shutil
    import tempfile
    root = tempfile.mkdtemp()
    try:
        def touch(*parts):
            fp = os.path.join(root, *parts)
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            open(fp, "w").close()
        for n in ("pacificrim.mp4", "pacificrim.nfo", "pacificrim-poster.jpg", "pacificrim.trickplay/x.jpg", "movie.nfo", "theme.mp3"):
            touch("Filme", "pacificrim", n)
        touch("Filme", "aufbruch mond", "aufbruch mond.mp4")
        touch("Filme", "Two Parts", "a.mp4"); touch("Filme", "Two Parts", "b.mp4")
        touch("Filme", "Gone", "Gone.mp4")
        # series with loose episodes (SxxEyy + a bare "02.mp4") and a release-tag season folder
        for n in ("S01_E01.mkv", "S01_E01.nfo", "S01_E01-thumb.jpg", "S01_E01.trickplay/a.jpg", "S01_E01_x.txt", "02.mp4", "02.nfo",
                  "tvshow.nfo", "folder.jpg", ".chapters/S01_E01_chapters.xml"):
            touch("Serien", "my show S01 german", n)
        touch("Serien", "my show S01 german", "trailers", "trailer.mp4")
        touch("Serien", "my show S01 german", "Staffel 2 tag", "Show.S02E01.GER.mkv"); touch("Serien", "my show S01 german", "Staffel 2 tag", "Show.S02E01.GER.nfo")
        touch("Serien", "my show S01 german", "Staffel 2 tag", "season.nfo")
        P = lambda *a: "/data/" + "/".join(a)
        items = {
            "Movie": [{"Path": P("Filme", "pacificrim", "pacificrim.mp4"), "Name": "Pacific Rim", "ProductionYear": 2013},
                      {"Path": P("Filme", "aufbruch mond", "aufbruch mond.mp4"), "Name": "Aufbruch: Pilger", "ProductionYear": 2016},
                      {"Path": P("Filme", "Gone", "Gone.mp4"), "Name": "Zzz Qqq", "ProductionYear": 2000}],
            "Series": [{"Path": P("Serien", "my show S01 german"), "Name": "My Show: Redux", "ProductionYear": 2001}],
            "Season": [{"Path": P("Serien", "my show S01 german", "Staffel 2 tag"), "IndexNumber": 2}],
            "Episode": [{"Path": P("Serien", "my show S01 german", "02.mp4"), "IndexNumber": 2, "ParentIndexNumber": 1}],
        }
        pl = plan(root, items)
        kinds = [k for k, _ in pl.notes]
        assert kinds.count("LIST Filme") == 1 and any("two" in t.lower() or "2 videos" in t for _, t in pl.notes)
        assert any(k == "EXCLUDED Filme" and "aufbruch" in t for k, t in pl.notes) and any("Gone" in t and "shares no word" in t for _, t in pl.notes)
        moves = {os.path.relpath(s, root).replace(os.sep, "/"): os.path.relpath(sh_, root).replace(os.sep, "/") for k, s, d, sh_ in pl.ops if k == "mv"}
        M = "Filme/Pacific Rim (2013)/Pacific Rim (2013)"
        assert moves["Filme/pacificrim/pacificrim.mp4"] == M + ".mp4" and moves["Filme/pacificrim/pacificrim.trickplay"] == M + ".trickplay"
        assert moves["Filme/pacificrim/pacificrim-poster.jpg"] == M + "-poster.jpg" and moves["Filme/pacificrim"] == "Filme/Pacific Rim (2013)"
        assert "Filme/pacificrim/movie.nfo" not in moves and "Filme/pacificrim/theme.mp3" not in moves
        S = "Serien/My Show - Redux (2001)"
        assert moves["Serien/my show S01 german/S01_E01.mkv"] == S + "/Season 01/S01_E01.mkv"
        assert moves["Serien/my show S01 german/.chapters/S01_E01_chapters.xml"] == S + "/Season 01/.chapters/S01_E01_chapters.xml"
        assert moves["Serien/my show S01 german/02.mp4"] == S + "/Season 01/My Show - Redux S01E02.mp4"
        assert moves["Serien/my show S01 german/02.nfo"] == S + "/Season 01/My Show - Redux S01E02.nfo"
        assert moves["Serien/my show S01 german/Staffel 2 tag"] == S + "/Season 02" and moves["Serien/my show S01 german"] == S
        assert "Serien/my show S01 german/tvshow.nfo" not in moves and "Serien/my show S01 german/S01_E01_x.txt" not in moves
        assert [o[0] for o in pl.ops].count("mkdir") == 2 and pl.ops[-1][1].endswith("my show S01 german")
        write_plan(pl, os.path.join(root, "plan.txt"))
        assert " -> " in open(os.path.join(root, "plan.txt"), encoding="utf-8").read()
        # apply refuses when a target exists, and then changes nothing
        touch("Filme", "pacificrim", "Pacific Rim (2013).mp4")
        try:
            apply(root, pl.ops)
            assert False, "must refuse"
        except FileExistsError:
            pass
        assert os.path.isfile(os.path.join(root, "Filme", "pacificrim", "pacificrim.mp4")) and not os.path.exists(os.path.join(root, "undo-library-tidy.sh"))
        os.remove(os.path.join(root, "Filme", "pacificrim", "Pacific Rim (2013).mp4"))
        before = sorted(os.path.join(dp, f) for dp, ds, fs in os.walk(root) for f in fs + ds)
        apply(root, pl.ops)
        assert os.path.isfile(os.path.join(root, "Filme", "Pacific Rim (2013)", "Pacific Rim (2013).mp4"))
        assert os.path.isfile(os.path.join(root, S, "Season 01", "My Show - Redux S01E02.mp4"))
        assert os.path.isfile(os.path.join(root, S, "Season 02", "Show.S02E01.GER.mkv"))
        if os.name == "posix":
            assert oct(os.stat(os.path.join(root, S, "Season 01")).st_mode & 0o777) == "0o770"
            subprocess.check_call(["sh", os.path.join(root, "undo-library-tidy.sh")], stdout=subprocess.DEVNULL)
            after = sorted(os.path.join(dp, f) for dp, ds, fs in os.walk(root) for f in fs + ds if f != "undo-library-tidy.sh")
            assert after == before, "undo did not restore the tree"
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    self_check()
    args = sys.argv[1:]
    root = args[0] if args and not args[0].startswith("--") else "/data"
    opt = lambda name: args[args.index(name) + 1] if name in args else None
    items = json.load(open(opt("--items"), encoding="utf-8")) if opt("--items") else fetch_items()
    p = plan(root, items)
    if opt("--plan"):
        write_plan(p, opt("--plan"))
    print(", ".join(f"{k}={v}" for k, v in sorted(p.stats.items())))
    print(f"{sum(1 for o in p.ops if o[0] == 'mv')} renames/moves, {sum(1 for o in p.ops if o[0] == 'mkdir')} new folders, {len(p.notes)} notes")
    if "--apply" in args:
        apply(root, p.ops, opt("--collections"))
        print("applied; undo script:", os.path.join(root, "undo-library-tidy.sh"))
    else:
        print("dry run: nothing changed")
