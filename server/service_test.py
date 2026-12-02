"""
Whole-service tests with a fake Jellyfin (no real server, temp folders only). Not run by the service itself.

    python3 service_test.py                      all off -> nothing happens; Probelauf -> nothing changes; defaults; child guard
    python3 service_test.py --compare <folder>   additionally: an existing installation makes the same calls as the older scripts there
"""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REQ = []
LIBS = []
ITEMS = []
CODE = [200]


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        REQ.append((method, self.path))
        p = self.path
        if p.startswith("/Library/VirtualFolders") and method == "GET":
            obj = LIBS
        elif "IncludeItemTypes=Movie,Series" in p or "IncludeItemTypes=Movie&" in p:
            obj = {"Items": ITEMS, "TotalRecordCount": len(ITEMS)}
        elif p.startswith("/Items"):
            obj = {"Items": [], "TotalRecordCount": 0}
        else:
            obj = []
        data = json.dumps(obj).encode()
        self.send_response(CODE[0])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer("GET")

    def do_POST(self):
        self.answer("POST")

    def do_DELETE(self):
        self.answer("DELETE")


PRE = """
import os, sys, json, threading
os.getpid = lambda: 1  # as in the container
import trailers as T
T.ffconfig.FORCE = 1
def run(first=True):
    T.reload_config(first=first)
    T.ensure_threads()
    T.run_once()
"""


def child(home, code, env=None, pre=PRE):
    e = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", **(env or {}))
    r = subprocess.run([sys.executable, "-c", (pre + code)], cwd=home, env=e, capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    return r.stdout


def install(td, name):
    home = os.path.join(td, name)
    os.mkdir(home)
    for f in os.listdir(HERE):
        if f.endswith(".py"):
            shutil.copy(os.path.join(HERE, f), home)
    return home


def tree(root):
    out = {}
    for d, dirs, files in os.walk(root):
        for f in files + dirs:
            p = os.path.join(d, f)
            st = os.lstat(p)
            out[os.path.relpath(p, root).replace(os.sep, "/")] = (st.st_size if os.path.isfile(p) else 0, st.st_mtime_ns)
    return out


def media_tree(td):
    """A small library with something for every feature to do; everything two hours old."""
    m = os.path.join(td, "media")
    ff = shutil.which("ffmpeg")
    for p in ("video/filme/Lose.mp4", "video/filme/Alt (1999)/Alt (1999).avi", "video/filme/Alt (1999)/Alt (1999)-trailer.mp4", "video/filme/Alt (1999)/theme.mp3",
              "video/filme/Neu (2001)/Neu (2001).mkv", "video/filme/@eaDir/Lose.mp4/SYNO.avi", "video/filme/.ignore", "video/serien/Show/S1/a.avi",
              "video/Privat/x.avi", "music/Mix/cover.jpg", "mv/Kuenstler/K - Lied.mp4", "Downloads/d.avi"):
        f = os.path.join(m, *p.split("/"))
        os.makedirs(os.path.dirname(f), exist_ok=True)
        open(f, "wb").write(b"" if p.endswith(".ignore") else b"x" * 2000)
        if ff and p.endswith((".avi", ".mp4")) and "@eaDir" not in p:
            subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=64x64:d=1", "-c:v", "mpeg4", f], check=True)
    for i in range(9):
        f = os.path.join(m, "music", "Mix", f"{i} s.flac")
        if ff:
            subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=1", "-metadata", f"album=Alb {i}", "-metadata", f"artist=Band {i}", "-metadata", f"title=T {i}", f], check=True)
        else:
            open(f, "wb").write(b"x")
    for d, dirs, files in os.walk(m, topdown=False):
        for x in files + dirs:
            os.utime(os.path.join(d, x), (time.time() - 7200,) * 2)
    return m


def main():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    td = os.path.realpath(tempfile.mkdtemp(prefix="ffsvc-"))
    os.mkdir(os.path.join(td, "tmp"))  # the children get their own temp folder: the guard allows temp, and it must not hold the media
    base = {"JELLYFIN_URL": f"http://127.0.0.1:{srv.server_address[1]}", "JELLYFIN_API_KEY": "k" * 32, **{k: os.path.join(td, "tmp") for k in ("TMP", "TEMP", "TMPDIR")}}
    try:
        media = media_tree(td)
        j = lambda *a: os.path.join(media, *a)  # noqa: E731
        base["MEDIA_MOUNTS"] = os.pathsep.join((j("video"), j("music"), j("mv"), j("Downloads")))
        base["PATH_MAP"] = f"/volume1/video={j('video')} | /volume1/music={j('music')} | /volume1/mv={j('mv')}" if os.name != "nt" else ""
        px = (lambda s: "/volume1/" + s) if os.name != "nt" else (lambda s: j(*s.split("/")))
        LIBS[:] = [{"Name": "Filme", "ItemId": "1", "CollectionType": "movies", "Locations": [px("video/filme")]},
                   {"Name": "Serien", "ItemId": "2", "CollectionType": "tvshows", "Locations": [px("video/serien")]},
                   {"Name": "Musik", "ItemId": "3", "CollectionType": "music", "Locations": [px("music")]},
                   {"Name": "Clips", "ItemId": "4", "CollectionType": "musicvideos", "Locations": [px("mv")]}]
        ITEMS[:] = [{"Id": "a", "Name": "Alt", "Type": "Movie", "Path": px("video/filme/Alt (1999)/Alt (1999).avi"), "LocalTrailerCount": 1, "ProductionYear": 1999},
                    {"Id": "n", "Name": "Neu", "Type": "Movie", "Path": px("video/filme/Neu (2001)/Neu (2001).mkv"), "LocalTrailerCount": 0, "ProductionYear": 2001},
                    {"Id": "p", "Name": "Privat", "Type": "Movie", "Path": px("video/Privat/x.avi"), "LocalTrailerCount": 0, "ProductionYear": 2001}]
        t0 = tree(media)
        keys = [l.split('"')[1] for l in open(os.path.join(HERE, "ffconfig.py"), encoding="utf-8") if l.startswith('    ("') and l.count('", "') >= 5]
        assert len(keys) == 26, keys
        block = """
import subprocess, socket, urllib.request
def deny(*a, **k): raise AssertionError(('network/process', a))
subprocess.run = subprocess.Popen = deny
"""
        # 1. everything off: only the check asks Jellyfin, nothing is written outside HOME, no thread starts
        home = install(td, "home-off")
        out = child(home, block + "run(); print('THREADS', sorted(T.THREADS)); print('DIRS', sorted(os.listdir(T.HOME)))\n", dict(base, **{"FF_" + k.upper(): "aus" for k in keys}))
        assert tree(media) == t0 and "THREADS []" in out and "alle Stufen sind aus" in out, out
        assert set(REQ) == {("GET", "/Library/VirtualFolders")}, REQ
        left = set(json.loads(out[out.index("DIRS ") + 5:].splitlines()[0].replace("'", '"'))) - set(os.listdir(HERE))
        assert left <= {"settings.ini", "installation.json", "trailers.log", "status.json", "__pycache__"}, left
        # 2. Probelauf everywhere: read and report, change nothing, ask Jellyfin nothing but GETs
        REQ.clear()
        home = install(td, "home-dry")
        env = dict(base, FF_TRAILER="aus", FF_TITELMUSIK="aus", FF_WAECHTER="aus", FF_UMWANDELN_VIDEO="an", FF_STATUSSEITE="aus",
                   **{"FF_" + k.upper(): "probelauf" for k in ("vorhandene_ersetzen", "trailer_schneiden", "filmordner", "aufraeumen", "ignore_datei", "musikvideos", "musikvideos_4k",
                                                               "musikvideos_vorhandene", "musikvideos_umpacken", "musik_tags", "genres", "mixplaylists", "mix_erkennen", "umwandeln")})
        out = child(home, """
T.ensure_threads = lambda: None
import musicfix
musicfix.Net._get = lambda self, url, gap, budget=True: None  # no MusicBrainz / LRCLIB in the test
T.reload_config(first=True); T.ensure_threads(); T.run_once()
T.mediafix.run(T.log, T.AV1_STATE, T.load_json, T.save_json, T.ffmpeg_args(), (-1, -1), T.api)
print('HOME', sorted(os.listdir(T.HOME)))
""", env)
        assert tree(media) == t0, set(tree(media).items()) ^ set(t0.items())
        assert REQ and not [r for r in REQ if r[0] != "GET"], REQ
        want = ["Filmordner (Probelauf): 1 lose", "Aufräumen (Probelauf)", "Musikvideos (Probelauf)", ".ignore im Hauptordner würde", "Umwandlung (Probelauf)",
                "Trailer schneiden (Probelauf): 1", "Vorhandene ersetzen (Probelauf): 1"]
        if shutil.which("ffmpeg"):
            assert "Umwandlung (Probelauf): 3 Dateien" in out or "Umwandlung (Probelauf): 4 Dateien" in out, out  # never @eaDir, Privat, Downloads
            plan = open(os.path.join(home, "umwandlung-plan.txt"), encoding="utf-8").read()
            assert "@eaDir" not in plan and "Privat" not in plan and "Downloads" not in plan, plan
            try:
                import mutagen  # noqa: F401
                want += ["würde als Wiedergabeliste gelten: Mix (9 Songs)", "Musik-Reparatur (Probelauf)"]
            except ImportError:
                print("note: mutagen missing, music part skipped")
        for w in want:
            assert w in out, (w, out[-4000:])
        # 3. new installation as it comes: a trailer and a theme only where none is; existing ones, other folders and the rest stay
        REQ.clear()
        home = install(td, "home-new")
        child(home, """
import time
time.sleep = lambda s: None
def dl(url, target, searched=False):
    T.os.makedirs(T.os.path.dirname(target), exist_ok=True)
    open(target, 'wb').write(b't'); return 'Kanal | Titel | 1080p'
T.download = dl; T.finalize = lambda p, intro=False: 'clean'; T.kinocheck = lambda i: []
T.download_theme = lambda url, target, only=None: (open(target, 'wb').write(b'm'), 'x')[1]
T.watchdog_loop = lambda *a, **k: None
run(); run(False)
assert not T.THREADS.get('media') and not T.THREADS.get('wortgenau')
""", base)
        new = tree(media)
        diff = {k for k in new if k not in t0} | {k for k in t0 if k in new and t0[k] != new[k] and not os.path.isdir(j(*k.split("/")))}
        assert diff == {"video/filme/Neu (2001)/Neu (2001)-trailer.mp4", "video/filme/Neu (2001)/theme.mp3"} and not set(t0) - set(new), diff
        assert "[werte]" in open(os.path.join(home, "settings.ini"), encoding="utf-8").read()
        # 4. wrong key, unreachable: clear German text, no crash
        CODE[0] = 401
        home = install(td, "home-key")
        out = child(home, "T.reload_config(first=True); print(json.dumps(T.status_snapshot()['pruefungen'], ensure_ascii=False))", base)
        assert "API-Schlüssel ist ungültig" in out, out
        CODE[0] = 200
        out = child(home, "T.reload_config(first=True); print(json.dumps(T.status_snapshot()['pruefungen'], ensure_ascii=False))", dict(base, JELLYFIN_URL="http://jellyfin.local:8096"))
        assert "nicht erreichbar" in out, out
        # 5. the word-lyrics child carries the same guard
        out = child(home, """
import subprocess
os.makedirs(T.HOME + '/wortgenau/words', exist_ok=True)
T.ffconfig.guard(T.ffconfig.Policy([%r], [], [T.HOME, sys.prefix], [%r]))
env = T.lyrics_env()
r = subprocess.run([sys.executable, '-c', "import ffconfig; ffconfig.guard_from_env(); import os; os.listdir(%%r)" %% %r], env=env, cwd=T.HOME, capture_output=True, text=True)
print('GUARD', 'nicht erlaubt' in r.stderr or 'Denied' in r.stderr)
""" % (j("music"), media, j("Downloads")), base)
        assert "GUARD True" in out, out
        if "--compare" in sys.argv:
            compare(td, sys.argv[sys.argv.index("--compare") + 1], base)
        print("service_test: ok")
    finally:
        srv.shutdown()
        shutil.rmtree(td, ignore_errors=True)


REC = r"""
import os, sys, json, time
os.getpid = lambda: 1
time.sleep = lambda s: None
real_isdir = os.path.isdir
import trailers as T
C = []
norm = lambda v: v if isinstance(v, (str, int, float, bool, type(None))) else [norm(x) for x in v] if isinstance(v, (list, tuple)) else {k: norm(x) for k, x in v.items()} if isinstance(v, dict) else getattr(v, '__name__', type(v).__name__)
def rec(name, ret=None):
    def f(*a, **k):
        C.append([name, norm(a), {x: norm(y) for x, y in sorted(k.items())}])
        return ret() if callable(ret) else ret
    f.__name__ = name
    return f
items = [{'Id': 'a', 'Name': 'A', 'Type': 'Movie', 'Path': '/data/Filme/A/A.mkv', 'LocalTrailerCount': 1}, {'Id': 'g', 'Name': 'G', 'Type': 'Movie', 'Path': '/data/GFilme/G/G.mkv'},
         {'Id': 'l', 'Name': 'L', 'Type': 'Movie', 'Path': '/data/GFilme/L.mkv'}, {'Id': 's', 'Name': 'S', 'Type': 'Series', 'Path': '/data/Serien/S'}]
def api(path, method='GET', body=None):
    if path != '/Library/VirtualFolders':
        C.append(['api', path, method, norm(body)])
    return {'Items': list(items)} if path.startswith('/Items') else []
if hasattr(T, 'ffconfig'):
    c = T.ffconfig.bootstrap(lambda m: None)
    assert c.legacy
    T.set_config(c)
    T.ffconfig.guard(None)
    T.musicfix.have_mutagen = lambda: True
    T.mixfind.run = lambda *a, **k: 0  # new feature, tested on its own
os.path.isdir = lambda p: True if str(p).replace(os.sep, '/').startswith('/data') else real_isdir(p)
T.api = api
T.log = lambda m: C.append(['log', m]) if 'Dauer' not in m else None
T.unhide_libraries = rec('unhide')
T.watchdog_once = rec('watchdog')
T.movie_folders.plan = rec('plan', lambda: ([('X', ['X.mkv'])], []))
T.movie_folders.apply = rec('apply')
T.musicvideos.run = rec('mv', 0)
T.musicvideos.add_search_titles = rec('titles', 0)
T.musicvideos.fix_nfo_genres = rec('nfo', lambda: [])
T.mvremux.run = rec('remux', 0)
T.musicfix.run = rec('musicfix', 0)
T.intros_once = rec('intros'); T.outros_once = rec('outros'); T.bars_once = rec('bars', 0)
T.themes_once = rec('themes', 0)
T.auditfix.run = rec('audit', lambda: {'moves': [], 'pending': []})
T.library_tidy.fetch_items = rec('fetch', lambda: {})
class P: ops = []
T.library_tidy.plan = rec('tidyplan', P); T.library_tidy.write_plan = rec('tidywrite'); T.library_tidy.apply = rec('tidyapply')
T.musicfix.apply_playlists = rec('playlists', lambda: {'moves': 0})
T.download = rec('download', lambda: 'x | y | 1080p'); T.finalize = rec('finalize', ''); T.kinocheck = rec('kino', lambda: [])
T.mediafix.find_files.__globals__['os'] = os
for f in FLAGS:
    open(T.__dict__[f], 'w').write('dry' if f == 'AUDITFIX_FLAG' else 'apply')
T.run_once()
left = sorted(f for f in os.listdir(T.HOME) if f in ('tidy-apply', 'playlists-apply', 'auditfix-apply', 'musicvideos-remux', 'playlists-split'))
S = '/data/Serien/S/a.avi'
paths = [T.target_for(i) for i in items] + [T.theme_target(i) for i in items]
M = T.mediafix
facts = {'libs': M.LIBRARIES, 'hours': M.hours_setting(), 'interval': T.INTERVAL, 'maxh': T.MAX_H, 'owner': [T.UID, T.GID], 'mvroot': T.musicvideos.ROOT, 'lyr': list(T.LYRIC_ROOTS), 'lyrhome': T.LYRIC_HOME,
         'paths': paths, 'backup': M.backup_name('/data/Serien/.originale', S), 'sib': M.sibling_originals(S), 'pl': T.musicfix.PLAYLIST_FOLDERS, 'mvmin': T.musicvideos.songs([{'Path': '/data/Musik/a.mp3', 'AlbumArtist': 'A', 'Name': 'X', 'RunTimeTicks': 2e9}, {'Path': '/data/Musik2/a.mp3', 'AlbumArtist': 'A', 'Name': 'Y', 'RunTimeTicks': 2e9}]),
         'p': T.musicfix._paths('/data/Musik', '/o', False), 'cmd': M.build_cmd('ffmpeg', 'a', 'b', {'kind': 'video', 'out': [{'src': 0, 'type': 'video', 'act': 'hevc', 'w': 3, 'h': 2, 'kbps': 0, 'hdr': False, 'codec': 'av1', 'color': (), 'interlaced': True}]}),
         'on': T.lyrics_command()[2:], 'left': left, 'mw': T.mvremux.ROOT}
print('JSON' + json.dumps([C, norm(facts)]))
"""


def compare(td, old, base):
    """The same recorded pass with the older scripts and with these, both as an existing installation."""
    out = []
    flags = "FLAGS = ('TIDY_FLAG', 'PLAYLIST_FLAG', 'AUDITFIX_FLAG', 'MVREMUX_FLAG')\n"
    for i, (src, fl) in enumerate(((old, "FLAGS = ()\n"), (HERE, "FLAGS = ()\n"), (old, flags), (HERE, flags))):
        home = os.path.join(td, f"cmp{i}", "fire-free-trailers")
        os.makedirs(home)
        for f in os.listdir(src):
            if f.endswith(".py"):
                shutil.copy(os.path.join(src, f), home)
        open(os.path.join(home, "musicfix-state.json"), "w").write("{}")
        open(os.path.join(home, "convert-paused"), "w").close()
        e = {k: v for k, v in base.items() if k.startswith("JELLY")}
        e["TZ"] = "Europe/Berlin"
        text = child(home, fl + REC, e, pre="").replace(json.dumps(home)[1:-1], "HOME")
        calls, facts = json.loads(text[text.index("JSON") + 4:].splitlines()[0])
        calls = [c for c in calls if not (c[0] == "log" and ("Einstellungen" in c[1] or "Prüfung" in c[1]))]
        for c in calls:
            if len(c) == 3 and isinstance(c[2], dict):  # arguments that are new and have the old behaviour as their default
                for k, v in (("do_tags", True), ("do_genres", True), ("new", "an"), ("k4", "an"), ("existing", "an"), ("apply", None), ("root", "/data/Musikvideos"), ("log", "<lambda>")):
                    if c[0] in ("musicfix", "mv", "remux", "titles", "nfo") and k in c[2] and c[2][k] == v and not (c[0] == "musicfix" and k == "root"):
                        del c[2][k]
                if c[0] in ("titles", "nfo") and c[1] == ["/data/Musikvideos"]:
                    c[1] = []
                if c[0] == "tidyplan":
                    c[1] = c[1][:2]
                if c[0] == "tidyapply":
                    c[1] = c[1][:3]
        out.append((sorted(json.dumps(c, ensure_ascii=False) for c in calls), facts))
    for a, b in ((0, 1), (2, 3)):
        assert out[a][0] == out[b][0], "\n".join(sorted(set(out[a][0]) ^ set(out[b][0])))
        for k in out[a][1]:
            assert out[a][1][k] == out[b][1][k], (k, out[a][1][k], out[b][1][k])
    assert any('"musicfix"' in c for c in out[1][0]) and any('"remux"' in c for c in out[1][0]) and any('"download"' in c for c in out[1][0]) and any('"audit"' in c for c in out[3][0]), out[1][0]
    print(f"compare: {len(out[1][0])} and {len(out[3][0])} recorded calls identical, {len(out[1][1])} facts identical")


if __name__ == "__main__":
    main()
