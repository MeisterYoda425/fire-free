"""
Give every movie that lies loose in the movies folder its own folder, so Jellyfin links its
"-trailer.mp4" and theme.mp3 (Jellyfin ignores trailers of movies in a shared flat folder).
trailers.py runs this on every pass, so new movies dropped into the folder are handled too.

    python3 movie_folders.py /data/Filme            # dry run: only prints the plan
    python3 movie_folders.py /data/Filme --apply    # moves, appends to the undo script

A movie "B.mp4" takes along only files that clearly belong to it: B.nfo, B.trickplay/, B_chapters.xml,
B.srt / B.de.srt, B.edl, and B-poster/backdrop/landscape/logo/fanart/thumb/banner/trailer.*
Leftovers without a video (old .nfo/images) stay where they are.
"""
import os
import re
import shlex
import sys
import time

sh = shlex.quote

VIDEO = (".mp4", ".mkv", ".avi", ".m2ts", ".m4v", ".ts", ".webm")
ART = r"(poster|backdrop\d*|landscape|logo|clearlogo|fanart\d*|thumb|banner|trailer|disc|clearart)"
MIN_AGE = 3600  # a video changed within the last hour may still be copying in: leave it for the next pass


def belongs(base, name):
    """True if `name` is a side file of the movie whose file name without extension is `base`."""
    if not name.startswith(base):
        return False
    rest = name[len(base):]
    return bool(re.fullmatch(r"\.(nfo|trickplay|edl)|_chapters\.xml|(\.[a-z]{2,3})?(\.forced)?\.(srt|ass|sub|idx)"
                             r"|-" + ART + r"\.(jpg|jpeg|png|webp|mp4|mkv)", rest, re.I))


def plan(folder, min_age=MIN_AGE):
    names = sorted(os.listdir(folder))
    now = time.time()
    movies = [n for n in names if not n.startswith("._") and os.path.isfile(os.path.join(folder, n)) and n.lower().endswith(VIDEO)
              and not re.search(r"-trailer\.\w+$", n, re.I) and os.path.splitext(n)[0]
              and now - os.path.getmtime(os.path.join(folder, n)) >= min_age]
    moves, taken, stems = [], set(), set()
    for m in movies:
        base = os.path.splitext(m)[0]
        if os.path.exists(os.path.join(folder, base)) or base.lower() in stems:
            continue  # a folder of that name exists already / two videos with one name (A.mkv, A.mp4): never mix two movies, the second stays
        stems.add(base.lower())
        group = [m] + [n for n in names if n != m and n not in taken and belongs(base, n)]
        taken.update(group)
        moves.append((base, group))
    left = [n for n in names if n not in taken and os.path.isfile(os.path.join(folder, n))]
    return moves, left


def apply(folder, moves):
    """Move each group into its folder; every undo line is appended to <folder>/undo-movie-folders.sh (and on disk)
    BEFORE its rename, so a crash or an error half way leaves a script that covers everything moved so far."""
    if not moves:
        return
    with open(os.path.join(folder, "undo-movie-folders.sh"), "a") as f:
        def line(text):
            f.write(text + chr(10))
            f.flush()
            os.fsync(f.fileno())
        line(f"# {time.strftime('%Y-%m-%d %H:%M')}")
        for base, group in moves:
            dest = os.path.join(folder, base)
            os.mkdir(dest)
            try:
                os.chmod(dest, 0o770)  # run by hand over ssh it was owner-only (700): Jellyfin (group apps) could not read it
            except OSError:  # chmod is forbidden on some datasets: the folder is usable anyway
                pass
            try:
                for n in group:
                    line(f"mv -n {sh(os.path.join(dest, n))} {sh(folder)}/")
                    os.rename(os.path.join(folder, n), os.path.join(dest, n))
            finally:
                line(f"rmdir {sh(dest)}")


def self_check():
    assert belongs("Arrival", "Arrival-trailer.mp4") and belongs("Arrival", "Arrival.trickplay")
    assert belongs("Contact (1997)", "Contact (1997)_chapters.xml") and belongs("X", "X.de.srt")
    assert not belongs("Arrival", "Arrival -1-poster.jpg")  # another (older) entry, not this movie
    assert not belongs("Alien", "Alien-Covenant.mp4")  # a different movie that shares the prefix
    assert not belongs("Iron Man", "Iron Man 3.mp4")
    # a fresh file (still copying) is left alone; an old one moves with its side files
    import tempfile
    d = tempfile.mkdtemp()
    for n in ("Old.mp4", "Old-poster.jpg", "New.mkv"):
        open(os.path.join(d, n), "w").close()
    os.utime(os.path.join(d, "Old.mp4"), (time.time() - 7200, time.time() - 7200))
    moves, _ = plan(d)
    assert moves == [("Old", ["Old.mp4", "Old-poster.jpg"])], moves
    real_chmod = os.chmod
    os.chmod = lambda *a: (_ for _ in ()).throw(PermissionError("chmod forbidden"))  # must not stop the move
    try:
        apply(d, moves)
    finally:
        os.chmod = real_chmod
    assert sorted(os.listdir(os.path.join(d, "Old"))) == ["Old-poster.jpg", "Old.mp4"]
    assert os.path.isfile(os.path.join(d, "New.mkv"))
    undo = open(os.path.join(d, "undo-movie-folders.sh")).read().splitlines()
    assert undo[1].startswith("mv -n ") and undo[-1].startswith("rmdir ") and len(undo) == 4, undo
    # two videos with one name: only the first moves, the other stays and shows up in the leftovers
    d2 = tempfile.mkdtemp()
    for n in ("Twin.mkv", "Twin.mp4", "Twin.nfo"):
        open(os.path.join(d2, n), "w").close()
        os.utime(os.path.join(d2, n), (time.time() - 7200, time.time() - 7200))
    moves, left = plan(d2)
    assert moves == [("Twin", ["Twin.mkv", "Twin.nfo"])] and left == ["Twin.mp4"], (moves, left)
    # an error half way: the undo line of the failed file is already there, the earlier ones too
    os.remove(os.path.join(d2, "Twin.nfo"))
    try:
        apply(d2, moves)
        assert False
    except FileNotFoundError:
        pass
    u = open(os.path.join(d2, "undo-movie-folders.sh")).read()
    assert "Twin.mkv" in u and "Twin.nfo" in u and u.splitlines()[-1].startswith("rmdir "), u


if __name__ == "__main__":
    self_check()
    folder = sys.argv[1]
    moves, left = plan(folder)
    for base, group in moves:
        print(f"[{base}]  <- " + ", ".join(group))
    if "--apply" in sys.argv:
        apply(folder, moves)
    print(f"\n{len(moves)} movies, {sum(len(g) for _, g in moves)} files" + (" moved" if "--apply" in sys.argv else " would move (dry run)"))
    print(f"{len(left)} loose files stay (no matching video): " + ", ".join(left[:40]) + (" ..." if len(left) > 40 else ""))
