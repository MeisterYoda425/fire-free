"""Self check of ffconfig.py (settings, folder choice, path mapping, guard). Temp folders only."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import ffconfig as F


def run():
    td = os.path.realpath(tempfile.mkdtemp(prefix="ffcfg-"))
    home = os.path.join(td, "home")
    m1, m2 = os.path.join(td, "m1"), os.path.join(td, "m2")
    os.mkdir(home)
    for d in ("Filme/A", "Filme/Privat", "Musik", "Geheim", "@eaDir", ".x"):
        os.makedirs(os.path.join(m1, *d.split("/")))
    os.makedirs(os.path.join(m2, "Serien"))
    logs, env = [], {}
    old_mounts, old_pol = os.environ.get("MEDIA_MOUNTS"), F.POLICY[0]
    os.environ["MEDIA_MOUNTS"] = os.pathsep.join((m1, m2))
    j = lambda *a: os.path.join(m1, *a)  # noqa: E731
    try:
        # new installation: harmless defaults, documented file, marker; a deleted settings.ini later never means "everything on"
        c = F.bootstrap(logs.append, home, env, [m1, m2])
        on = {f[0] for f in F.FEATURES if c.active(f[0])}
        assert on == {"trailer", "titelmusik", "automatik", "waechter", "statusseite", "steuerung", "umwandeln_umpacken", "umwandeln_ton"} and not c.errors, (on, c.errors)
        assert not c.active("umwandeln") and len(logs) == 1 and "neue Installation" in logs[0] and not c.legacy
        open(os.path.join(home, "musicfix-state.json"), "w").close()  # written later by the music repair
        os.remove(os.path.join(home, F.INI))
        assert not F.bootstrap(logs.append, home, env, [m1, m2]).legacy and not F.load(home, env, [m1, m2]).active("musik_tags")
        # existing installation: found by its state file, everything as it was, the same folders
        h2 = os.path.join(td, "home2")
        os.mkdir(h2)
        open(os.path.join(h2, "musicfix-state.json"), "w").close()
        assert F.is_legacy(h2)
        c = F.bootstrap(logs.append, h2, env)
        assert c.legacy and "vorhandene Installation" in logs[-1] and not c.errors, c.errors
        assert {f[0] for f in F.FEATURES if not c.on(f[0])} == {"wortgenau_laden", "dj_stimme", "dj_geschichten", "umwandeln_gpu", "umwandeln_beim_schauen", "umwandeln_kleiner", "umwandeln_originale_loeschen", "mix_erkennen", "videos_pruefen", "sicherung", "homeassistant", "ha_filmlicht", "ha_musiklicht", "zitate"} and c.dry("mix_erkennen")
        if os.name != "nt":  # "/data/..." is an absolute path only there
            assert c.roots["filme"] == ["/data/Filme"] and c.convert_roots() == ["/data/Filme", "/data/Serien", "/data/GFilme", "/data/GSerien"], c.roots
            assert c.music_roots() == ["/data/Musik", "/data/Musik-Playlists"] and c.roots["musikvideos"] == ["/data/Musikvideos"]
            assert "/data/Downloads" not in c.all_roots()
        assert not c.exclude and F.transitions(c, h2) == [] and F.transitions(c, h2) == []
        assert F.bootstrap(logs.append, h2, env).legacy  # the second start reads the file it wrote
        # validation: bad values are safe and named; environment wins; unreadable file = everything off
        c = F.parse("[funktionen]\ntrailer = vielleicht\nfilmordner = an\nstatusseite = blau\nquatsch = 1\n[werte]\nmax_hoehe = viel\npause_stunden = 12\n", False, {}, home, [m1])
        assert not c.active("trailer") and c.on("filmordner") and c.on("statusseite") and c.get("max_hoehe") == "1080" and c.get("pause_stunden") == "12"
        assert len(c.errors) == 4, c.errors
        c = F.parse("[funktionen]\ntrailer = an\n", False, {"FF_TRAILER": "aus", "FF_GENRES": "x", "MAX_HEIGHT": "720", "INTERVAL_HOURS": "nie"}, home, [m1])
        assert not c.active("trailer") and c.fixed == {"trailer", "max_hoehe"} and c.get("max_hoehe") == "720" and len(c.errors) == 2, (c.fixed, c.errors)
        c = F.parse("kein ini\n[[[", False, {}, home, [m1])
        assert [f[0] for f in F.FEATURES if c.active(f[0])] == ["statusseite"] and c.errors
        c = F.parse("[ordner]\nnicht_anfassen = relativ\n", False, {}, home, [m1])
        assert not c.active("trailer") and c.errors
        # folders: only mounted ones, never our own folder or one around it, no '..'
        c = F.parse(f"[ordner]\nfilme = {j('Filme')} | {td} | {home} | {j('Filme')}/../Geheim | /etc\nnicht_anfassen = {j('Filme', 'Privat')}\n", False, {}, home, [m1, m2])
        assert c.roots["filme"] == [j("Filme")] and len(c.errors) == 4, (c.roots, c.errors)
        c = F.parse(f"[ordner]\nfilme = {j('Filme')}\nnicht_anfassen = {j('Filme')}\n", False, {}, home, [m1, m2])
        assert not c.roots["filme"]
        # discovery from Jellyfin with PATH_MAP, several mounts; a missing library gives one note
        pm = [("/volume1/video", m1), ("/media/serien", os.path.join(m2, "Serien"))]
        ans = F.map_answer([{"Name": "F", "CollectionType": "movies", "Locations": ["/volume1/video/Filme", "/volume1/video/Weg"]},
                            {"Name": "S", "CollectionType": "tvshows", "Locations": ["/media/serien"]}], pm)
        c = F.parse("", False, {}, home, [m1, m2])
        F.resolve(c, [dict(v, Locations=[x.replace("/", os.sep) for x in v["Locations"]]) for v in ans], [m1, m2], home)
        assert c.roots["filme"] == [j("Filme")] and c.roots["serien"] == [os.path.join(m2, "Serien")] and len([n for n in c.notes if "Weg" in n]) == 1, c.notes
        assert F.map_answer({"Items": [{"Path": "/volume1/video/a"}, {"Path": "/volume1/videos/a"}]}, pm)["Items"] == [{"Path": m1 + "/a"}, {"Path": "/volume1/videos/a"}]
        assert F.map_out(m1 + "/a", pm) == "/volume1/video/a" and F.parse("[werte]\npath_map = /a=/b | /c=/d\n", False, {}, home, [m1]).pathmap() == [("/a", "/b"), ("/c", "/d")]
        # one line changes, comments stay; atomic
        F.set_key("funktionen", "genres", "probelauf", home)
        F.set_key("ordner", "filme", j("Filme"), home)
        c = F.load(home, env, [m1, m2])
        txt = open(os.path.join(home, F.INI), encoding="utf-8").read()
        assert c.dry("genres") and c.folders["filme"] == [j("Filme")] and "# Schalter:" in txt and txt.count("\ngenres =") == 1 and not [n for n in os.listdir(home) if n.endswith(".tmp")]
        assert F.transitions(c, home) == []  # nothing of the one-shot kind changed
        F.set_key("funktionen", "aufraeumen", "an", home)
        assert F.transitions(F.load(home, env, [m1, m2]), home) == [("aufraeumen", "aus", "an")] and F.transitions(F.load(home, env, [m1, m2]), home) == []
        # folder list for the page: two levels, hidden and @eaDir skipped, counts only for chosen folders
        open(j("Filme", "A", "a.mkv"), "w").close()
        open(j("Filme", "Privat", "p.mkv"), "w").close()
        c.exclude = [j("Filme", "Privat")]
        lst = {x["pfad"]: x for x in F.list_folders(c, [m1, m2], home)}
        assert j("Filme", "A") in lst and j("@eaDir") not in lst and j(".x") not in lst and lst[j("Filme")]["dateien"] == 1 and lst[j("Geheim")]["dateien"] is None, lst
        # ---- the guard
        c.roots = {a: [] for a in F.AREA_KEYS}
        c.roots["filme"], c.roots["serien"] = [j("Filme")], [os.path.join(m2, "Serien")]
        open(j("Geheim", "g.txt"), "w").close()
        links = True
        try:
            os.symlink(j("Geheim"), j("Filme", "raus"), target_is_directory=True)
            os.symlink(j("Geheim", "g.txt"), j("Filme", "l.txt"))
        except (OSError, NotImplementedError):
            links = False  # Windows without the right to make links: the Linux run covers it

        def no(fn, *a, **k):
            try:
                fn(*a, **k)
            except F.Denied:
                return
            raise AssertionError((getattr(fn, "__name__", fn), a))
        pol = F.Policy(c.all_roots(), c.exclude, [home], [m1, m2])  # by hand: policy_for allows the temp folder, which holds this whole tree
        F.guard(pol)
        try:
            open(j("Filme", "A", "neu"), "w").close()
            os.rename(j("Filme", "A", "neu"), j("Filme", "A", "neu2"))
            os.remove(j("Filme", "A", "neu2"))
            os.makedirs(os.path.join(m2, "Serien", "S", ".originale", ".work"))  # second mount, own hidden work folder
            open(os.path.join(home, "x.json"), "w").close()
            assert "a.mkv" in os.listdir(j("Filme", "A"))
            no(open, j("Geheim", "g.txt"))
            no(open, j("Geheim", "n.txt"), "w")
            no(open, j("Filme", "Privat", "p.mkv"))
            no(os.listdir, j("Geheim"))
            no(os.listdir, m1)
            no(os.scandir, j("Filme", "Privat"))
            no(os.open, j("Geheim", "g.txt"), os.O_RDWR)
            no(open, os.path.join(j("Filme"), "..", "Geheim", "n.txt"), "w")
            no(os.mkdir, j("Neu"))
            no(os.mkdir, os.path.join(td, "irgendwo"))
            no(open, os.path.join(td, "irgendwo.txt"), "w")
            no(os.remove, j("Filme", "Privat", "p.mkv"))
            no(os.rename, j("Filme", "A", "a.mkv"), j("Geheim", "a.mkv"))
            no(os.rename, j("Filme", "A", "a.mkv"), j("Filme", "Privat", "a.mkv"))
            no(os.rename, j("Geheim", "g.txt"), j("Filme", "g.txt"))
            no(os.rename, j("Filme"), j("Filme") + "2")  # a chosen folder itself never moves
            no(shutil.rmtree, j("Filme", "Privat"))
            no(os.utime, j("Geheim", "g.txt"))
            no(os.truncate, j("Geheim", "g.txt"), 0)
            no(shutil.copyfile, j("Geheim", "g.txt"), j("Filme", "g.txt"))
            if os.name != "nt":
                no(subprocess.Popen, [sys.executable, "-c", "0", j("Geheim", "g.txt")])
            subprocess.run([sys.executable, "-c", "0", j("Filme", "A", "a.mkv")], check=True)
            found = [f for _, _, fs in os.walk(j("Filme")) for f in fs]
            assert "a.mkv" in found and "p.mkv" not in found  # os.walk just skips what is excluded
            os.makedirs(j("Filme", "B", "C"))
            open(j("Filme", "B", "C", "b"), "w").close()
            shutil.rmtree(j("Filme", "B"))
            assert not os.path.exists(j("Filme", "B"))
            if os.name == "nt":
                no(open, j("Filme", "PRIVAT", "p.mkv"))
            if links:
                no(open, j("Filme", "l.txt"))
                no(open, j("Filme", "l.txt"), "w")
                no(os.listdir, j("Filme", "raus"))
                no(open, j("Filme", "raus", "neu"), "w")
                os.remove(j("Filme", "l.txt"))  # the link itself lies in a chosen folder: removing it touches nothing outside
            with F.unguarded():
                os.listdir(m1)
            F.POLICY[0] = F.Policy([j("Filme")], [j("Filme", "A", "tief")], [home], [m1])
            no(os.rename, j("Filme", "A"), j("Filme", "A2"))  # a folder that holds something excluded does not move
        finally:
            F.guard(None)
        assert os.path.exists(j("Filme", "Privat", "p.mkv")) and os.listdir(j("Geheim")) == ["g.txt"]
        d = json.loads(F.guard_env(pol))  # the child's policy survives the trip through the environment
        if hasattr(os, "symlink") and os.name != "nt":  # the venv's python is a link out of the mount: reading/starting it is fine, writing not
            import sys as _s
            os.symlink(os.path.realpath(_s.executable), os.path.join(home, "pylink"))
            assert pol.why(os.path.join(home, "pylink"), False) == "" and pol.why(os.path.join(home, "pylink"), True) != ""
        assert F.Policy(**d).roots == pol.roots and F.Policy(**d).exclude == pol.exclude
        if os.name != "nt":  # the existing installation's own files stay reachable, its Downloads do not
            c = F.Config(True)
            c.roots = {a: list(v) for a, v in F.LEGACY_FOLDERS.items()}
            p = F.policy_for(c, home, ["/data"])
            for x in ("/data/Musik-Tag-Backup.jsonl", "/data/Lyrics-Alt/a/b.lrc", "/data/undo-library-tidy.sh", "/data/Filme/a/b.mkv", "/data/GSerien/.originale/x",
                      "/data/configstorage/data/collections/x/collection.xml", "/data/auditfix-undo.jsonl", "/data/Originale/Filme/x", "/data/fire-free-lyricalign/words/state.json",
                      "/data/Musik-Moves-undo.py", "/data/Musik-Playlists.json.1.2.tmp", "/data/Hoerspiele/.ignore"):
                assert p.why(x, True) == "", x
            for x in ("/data/Downloads/a", "/data/cachestorage/a", "/data/configstorage/data/jellyfin.db", "/data/transcodes/x"):
                assert p.why(x, True) and p.why(x, False), x
    finally:
        F.POLICY[0] = old_pol
        if old_mounts is None:
            os.environ.pop("MEDIA_MOUNTS", None)
        else:
            os.environ["MEDIA_MOUNTS"] = old_mounts
        F._COUNT.clear()
        shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    run()
    print("ffconfig: ok")
