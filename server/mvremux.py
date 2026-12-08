"""
Musikvideos: VP9 in .mp4 -> .mkv, lossless (ffmpeg -map 0 -c copy), one file at a time, resumable.

Why: Jellyfin/Moonfin play VP9 in mkv better than in mp4 on the Fire TV. Nothing is re-encoded and nothing is deleted:
the original mp4 goes to `<Musikvideos>/.originale/Musikvideos/` (hidden, `.ignore`), the nfo/jpg/srt keep their name
(same basename). Before each swap the copy must equal the source packet for packet.

Flag file (trailers.py): `musicvideos-remux` with content `dry` (log only) or `apply`; it stays, so later passes also
convert any new VP9 mp4. Journal (written BEFORE each swap, fsync): `musicvideos-remux.jsonl`; undo: `undo()`.
"""
import errno
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

import mediafix  # next to this file

ROOT = "/data/Musikvideos"
MIN_FREE = 150 * 10 ** 9  # no new file below this much free space
SKIP = re.compile(r"\.(part|tags|4k|remux)\b", re.I)
PASS_SECONDS = 4 * 3600  # one pass stops starting new files after this long (trailers.py joins this thread)


def exe_of(ffmpeg):
    return ffmpeg[1] if len(ffmpeg) > 1 else "ffmpeg"


def run_ff(exe, args, timeout=3600):
    return subprocess.run([exe, "-hide_banner", "-nostdin", *args], capture_output=True, text=True, errors="replace", timeout=timeout)


def candidates(root=ROOT):
    """Flat list of the mp4 files in the library's top folder (hidden folders and work files skipped), sorted."""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    return [os.path.join(root, n) for n in names
            if n.lower().endswith(".mp4") and not n.startswith(".") and not SKIP.search(n) and os.path.isfile(os.path.join(root, n))]


def video_codec(info):
    v = [s for s in info["streams"] if s["type"] == "video" and not s.get("cover")]
    return v[0]["codec"] if v else ""


def norm_streams(info):
    """(type, codec) of the real streams in order; pictures (mp4 cover = attached pic, mkv = attachment) are counted apart."""
    real = [(s["type"], s["codec"]) for s in info["streams"] if not s.get("cover") and s["type"] != "attachment"]
    pics = sum(1 for s in info["streams"] if s.get("cover") or s["type"] == "attachment")
    return real, pics


def packets(exe, path):
    """{stream index: [(size, md5)]} of the video and audio packets (copied, not decoded) and the streamhash md5 list."""
    r = run_ff(exe, ["-i", path, "-map", "0:V", "-map", "0:a", "-c", "copy", "-f", "framemd5", "-"])
    if r.returncode != 0:
        raise RuntimeError("Pakete nicht lesbar: " + (r.stderr.strip().splitlines() or ["?"])[-1])
    pk = {}
    for ln in r.stdout.splitlines():
        if ln and not ln.startswith("#"):
            f = [x.strip() for x in ln.split(",")]
            if len(f) >= 6:
                pk.setdefault(int(f[0]), []).append((f[4], f[5]))
    h = run_ff(exe, ["-i", path, "-map", "0:V", "-map", "0:a", "-c", "copy", "-f", "streamhash", "-hash", "md5", "-"])
    if h.returncode != 0:
        raise RuntimeError("Prüfsumme nicht lesbar")
    return pk, sorted(ln.split(",", 1)[1] for ln in h.stdout.splitlines() if ln and not ln.startswith("#"))


def verify_copy(exe, src, dst):
    """'' when `dst` is a faithful remux of `src`, else the problem: same streams (number/type/codec), duration within 0.1 s,
    identical video and audio packets (count, size, md5) and identical streamhash, the last 30 s decode."""
    a, b = mediafix.probe(exe, src), mediafix.probe(exe, dst)
    (ra, pa), (rb, pb) = norm_streams(a), norm_streams(b)
    if ra != rb or pa != pb:
        return f"Ströme weichen ab: {ra}/{pa} Bilder statt {rb}/{pb}"
    if not a["duration"] or not b["duration"] or abs(a["duration"] - b["duration"]) > 0.1:
        return f"Länge weicht ab ({b['duration']} s statt {a['duration']} s)"
    (ka, ha), (kb, hb) = packets(exe, src), packets(exe, dst)
    if sorted(ka) != sorted(kb) or any(ka[i] != kb[i] for i in ka):
        return "Pakete (Anzahl/Größe/Prüfsumme) weichen ab"
    if ha != hb:
        return "Stream-Prüfsumme weicht ab"
    r = run_ff(exe, ["-v", "error", "-sseof", "-30", "-i", dst, "-f", "null", "-"], 900)
    if r.returncode != 0 or tail_errors(r.stderr):
        return "Ende lässt sich nicht dekodieren"
    return ""


def tail_errors(stderr):
    """Real decoding errors only: after a jump to the end the null muxer complains about repeated timestamps
    ("non monotonically increasing dts"), also for the untouched original. That is no damage."""
    return [ln for ln in stderr.splitlines() if ln.strip() and "non monotonically increasing dts" not in ln]


def journal(path, rec):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def read_journal(path):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for ln in fh:
                try:
                    out.append(json.loads(ln))
                except ValueError:  # half-written last line
                    pass
    except OSError:
        pass
    return out


def remap_list(path, old, new, load_json, save_json):
    """State files that are lists of paths (meta/4k checked): the old mp4 becomes the new mkv, so nothing is done twice."""
    cur = load_json(path, [])
    if isinstance(cur, list) and old in cur:
        save_json(path, sorted({new if x == old else x for x in cur}))


def free_ok(root=ROOT, need=MIN_FREE):
    try:
        return shutil.disk_usage(root).free > need
    except OSError:
        return False


def remux_one(exe, path, store_dir, jpath, log, remap=lambda old, new: None, nice=True, min_free=MIN_FREE):
    """Convert one mp4. Returns the new path, or '' when nothing was done (reason logged). Never raises for a bad file."""
    final = os.path.splitext(path)[0] + ".mkv"
    name = os.path.basename(path)
    try:
        info = mediafix.probe(exe, path)
        if video_codec(info) != "vp9":
            return ""
        store = mediafix.store_for(path) if store_dir is None else store_dir
        os.makedirs(store, exist_ok=True)
        if not os.path.exists(os.path.join(store, ".ignore")):
            open(os.path.join(store, ".ignore"), "w").close()
        if os.path.lexists(final):  # killed between the two renames, or a stray mkv: only a verified copy of THIS mp4 counts
            bad = verify_copy(exe, path, final) if any(r.get("dst") == final and r.get("src") == path for r in read_journal(jpath)) else "nicht von uns"
            if bad:
                log(f"✗ Musikvideo-Umpacken: {os.path.basename(final)} liegt schon neben {name} ({bad}): beide bleiben")
                return ""
            backup = mediafix.backup_name(store, path)
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            shutil.move(path, backup)
            remap(path, final)
            log(f"✓ Musikvideo-Umpacken: {os.path.basename(final)} fertig (Tausch war unterbrochen), Original: {os.path.relpath(backup, store)}")
            return final
        if not free_ok(os.path.dirname(path), min_free):
            log("✗ Musikvideo-Umpacken: weniger als 150 GB frei, nichts angefasst")
            return ""
        work = os.path.join(store, ".work")
        os.makedirs(work, exist_ok=True)
        tmp = os.path.join(work, os.path.splitext(name)[0] + ".remux.mkv")
        cmd = [exe, "-hide_banner", "-nostdin", "-y", "-i", path, "-map", "0", "-map_metadata", "0", "-map_chapters", "0", "-c", "copy", "-f", "matroska", tmp]
        if nice and shutil.which("nice"):
            cmd = ["nice", "-n", "10"] + cmd
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=3 * 3600)
            if r.returncode != 0 or not os.path.isfile(tmp):
                raise RuntimeError((r.stderr.strip().splitlines() or ["ffmpeg failed"])[-1][:150])
            bad = verify_copy(exe, path, tmp)
            if bad:
                raise RuntimeError("Prüfung: " + bad)
            before = os.path.getmtime(path)
            backup = mediafix.backup_name(store, path)
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            journal(jpath, {"src": path, "dst": final, "backup": backup, "t": int(time.time())})  # BEFORE the renames
            if os.path.getmtime(path) != before:
                raise RuntimeError("Quelle hat sich geändert")
            if not mediafix.swap(tmp, path, final, backup):
                log(f"✗ Musikvideo-Umpacken: {name}: Original konnte nicht beiseite, mp4 und mkv liegen nebeneinander")
                return ""
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        try:
            shutil.copystat(backup, final)
            os.chown(final, os.stat(backup).st_uid, os.stat(backup).st_gid)
        except (OSError, AttributeError):
            pass
        remap(path, final)
        log(f"✓ Musikvideo-Umpacken: {os.path.basename(final)} (mp4 → mkv, verlustfrei geprüft)")
        return final
    except Exception as e:  # one bad file never stops the others
        log(f"✗ Musikvideo-Umpacken: {name}: {(str(e).splitlines() or [type(e).__name__])[0][:150]}")
        return ""


def clean_work(store, log, now=None):
    """Our own half-written `*.remux.mkv` in `<store>/.work`, older than an hour (nothing runs in parallel)."""
    work = os.path.join(store, ".work")
    for n in (os.listdir(work) if os.path.isdir(work) else []):
        f = os.path.join(work, n)
        try:
            if n.endswith(".remux.mkv") and os.path.isfile(f) and (now or time.time()) - os.path.getmtime(f) > 3600:
                os.remove(f)
                log(f"Musikvideo-Umpacken: Rest einer abgebrochenen Umwandlung gelöscht: {n}")
        except OSError:
            pass


def userdata_key(path):
    return os.path.splitext(os.path.basename(path or ""))[0].lower()


def save_userdata(api, out_path, log):
    """Played/PlayCount/Favourite/LastPlayed/Position of every music video, for every user, once before the first swap."""
    if os.path.exists(out_path):
        return True
    try:
        data = {}
        for u in api("/Users") or []:
            items = api(f"/Items?userId={u['Id']}&Recursive=true&IncludeItemTypes=MusicVideo&Fields=Path&EnableImages=false")["Items"]
            data[u["Id"]] = {userdata_key(i.get("Path")): {k: (i.get("UserData") or {}).get(k) for k in
                                                           ("Played", "PlayCount", "IsFavorite", "LastPlayedDate", "PlaybackPositionTicks")}
                             for i in items if i.get("Path")}
        tmp = out_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out_path)
        log(f"Musikvideo-Umpacken: Wiedergabe-Daten gesichert ({sum(len(v) for v in data.values())} Einträge)")
        return True
    except Exception as e:
        log(f"✗ Musikvideo-Umpacken: Wiedergabe-Daten nicht gesichert ({e}): es wird nichts umgepackt")
        return False


def has_none(ud):
    ud = ud or {}
    return not (ud.get("Played") or ud.get("PlayCount") or ud.get("IsFavorite") or ud.get("PlaybackPositionTicks"))


def reapply_userdata(api, saved_path, log):
    """After the scan: items whose saved basename matches and which have no data yet get the old data back. Idempotent."""
    try:
        with open(saved_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return 0
    n = 0
    try:  # each entry is given back once: a favourite you remove later stays removed
        with open(saved_path + ".applied", encoding="utf-8") as fh:
            applied = set(json.load(fh))
    except (OSError, ValueError):
        applied = set()
    known = len(applied)
    for uid, old in data.items():
        have = {k: v for k, v in old.items() if v and (v.get("Played") or v.get("PlayCount") or v.get("IsFavorite") or v.get("PlaybackPositionTicks"))}
        if not have:
            continue
        try:
            items = api(f"/Items?userId={uid}&Recursive=true&IncludeItemTypes=MusicVideo&Fields=Path&EnableImages=false")["Items"]
        except Exception:
            continue
        for i in items:
            key = userdata_key(i.get("Path"))
            v = have.get(key)
            if not v or f"{uid}|{key}" in applied or (i.get("Path") or "").lower().endswith(".mp4"):  # still the old item
                continue
            if not has_none(i.get("UserData")):
                applied.add(f"{uid}|{key}")
            else:
                body = {k: v[k] for k in v if v[k] is not None}
                try:
                    api(f"/UserItems/{i['Id']}/UserData?userId={uid}", "POST", body)
                    n += 1
                    applied.add(f"{uid}|{key}")
                except Exception:
                    pass
    if len(applied) != known:
        tmp = saved_path + ".applied.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(sorted(applied), fh, ensure_ascii=False)
        os.replace(tmp, saved_path + ".applied")
    if n:
        log(f"✓ Musikvideo-Umpacken: Wiedergabe-Daten bei {n} Videos wiederhergestellt")
    return n


def run(log, flag, jpath, ud_path, ffmpeg, api, load_json, save_json, state_lists=(), root=ROOT, apply=None, limit=PASS_SECONDS):
    """One pass: nothing without the flag file; `dry` only counts. Returns the number of files converted."""
    if not os.path.exists(flag):
        return 0
    if apply is None:
        try:
            apply = open(flag, encoding="utf-8").read().strip().lower() == "apply"
        except OSError:
            return 0
    exe = exe_of(ffmpeg)
    t0, done = time.time(), 0
    todo = []
    for p in candidates(root):
        try:
            if video_codec(mediafix.probe(exe, p)) == "vp9":
                todo.append(p)
        except Exception:
            pass
    reapply_userdata(api, ud_path, log)
    if not todo:
        return 0
    if not apply:
        log(f"Musikvideo-Umpacken (Probelauf): {len(todo)} VP9-mp4 würden zu mkv umgepackt, nichts geändert")
        return 0
    if not save_userdata(api, ud_path, log):
        return 0
    store = os.path.join(root, ".originale")
    clean_work(store, log)

    def remap(old, new):
        for lst in state_lists:
            remap_list(lst, old, new, load_json, save_json)
    for r in read_journal(jpath):  # killed after the swap but before the state followed: make it follow now (idempotent)
        if r.get("src") and r.get("dst") and os.path.isfile(r["dst"]) and not os.path.lexists(r["src"]):
            remap(r["src"], r["dst"])
    log(f"▶ Musikvideo-Umpacken: {len(todo)} Dateien (mp4 → mkv, verlustfrei)")
    for p in todo:
        if time.time() - t0 > limit:
            break
        if remux_one(exe, p, store, jpath, log, remap):
            done += 1
    if done:
        try:
            api("/Library/Refresh", "POST")
        except Exception:
            pass
    return done


def undo(jpath, log=print, load_json=None, save_json=None, state_lists=()):
    """Reverse the journal (newest first): the mkv is set aside inside `.originale` (never deleted), the original mp4
    comes back. Returns the count."""
    n = 0
    for r in reversed(read_journal(jpath)):
        src, dst, bk = r.get("src"), r.get("dst"), r.get("backup")
        if not (src and dst and bk) or os.path.lexists(src) or not os.path.isfile(bk):
            continue
        aside = bk + ".mkv-undone"
        k = 0
        while os.path.lexists(aside):
            k += 1
            aside = bk + f".mkv-undone.{k}"
        if os.path.lexists(dst):
            shutil.move(dst, aside)
        shutil.move(bk, src)
        for lst in state_lists:
            if load_json:
                remap_list(lst, dst, src, load_json, save_json)
        n += 1
        log(f"Musikvideo-Umpacken rückgängig: {os.path.basename(src)}")
    return n


def self_check():
    assert not tail_errors("[null @ 0x1] Application provided invalid, non monotonically increasing dts to muxer in stream 0: 1 >= 1")
    assert tail_errors("[vp9 @ 0x2] Corrupt frame detected") and not tail_errors("")
    assert userdata_key("/data/Musikvideos/A - B.mkv") == userdata_key("/x/A - B.MP4") == "a - b"
    assert has_none({}) and has_none(None) and has_none({"Played": False, "PlayCount": 0}) and not has_none({"PlayCount": 2}) and not has_none({"IsFavorite": True})
    d = tempfile.mkdtemp()
    try:
        for n in ("A - B.mp4", "C - D.mp4", "x.part.mp4", "E.tags.mp4", "F.4k.mp4", "G.mkv", ".hidden.mp4", "H.MP4"):
            open(os.path.join(d, n), "w").close()
        os.makedirs(os.path.join(d, ".fft-work"))
        open(os.path.join(d, ".fft-work", "z.mp4"), "w").close()
        assert [os.path.basename(x) for x in candidates(d)] == ["A - B.mp4", "C - D.mp4", "H.MP4"]
        jp = os.path.join(d, "j.jsonl")
        journal(jp, {"src": "a", "dst": "b", "backup": "c"})
        with open(jp, "a") as fh:
            fh.write('{"src": "half')
        assert len(read_journal(jp)) == 1
        sl, saved = os.path.join(d, "l.json"), {}
        json.dump(["/r/A - B.mp4", "/r/other.mp4"], open(sl, "w"))
        ld = lambda p, df: json.load(open(p))  # noqa: E731
        sv = lambda p, o: json.dump(o, open(p, "w"))  # noqa: E731
        remap_list(sl, "/r/A - B.mp4", "/r/A - B.mkv", ld, sv)
        assert json.load(open(sl)) == ["/r/A - B.mkv", "/r/other.mp4"]
        # user data: saved once, put back only where the new item has none
        calls, items = [], {"u1": [{"Id": "n1", "Path": "/data/Musikvideos/A - B.mkv", "UserData": {"PlayCount": 0}},
                                   {"Id": "n2", "Path": "/data/Musikvideos/C - D.mkv", "UserData": {"PlayCount": 3}}]}
        old = {"u1": [{"Id": "o1", "Path": "/data/Musikvideos/A - B.mp4", "UserData": {"Played": True, "PlayCount": 4, "IsFavorite": True, "PlaybackPositionTicks": 0, "LastPlayedDate": "2026-01-01T00:00:00Z"}},
                      {"Id": "o2", "Path": "/data/Musikvideos/C - D.mp4", "UserData": {"PlayCount": 1}}]}
        phase = ["old"]

        def api(path, method="GET", body=None):
            if path == "/Users":
                return [{"Id": "u1"}]
            if method == "POST":
                calls.append((path, body))
                return None
            return {"Items": (old if phase[0] == "old" else items)["u1"]}
        ud = os.path.join(d, "ud.json")
        assert save_userdata(api, ud, lambda m: None) and json.load(open(ud))["u1"]["a - b"]["PlayCount"] == 4
        phase[0] = "new"
        old_b = open(ud).read()
        assert save_userdata(api, ud, lambda m: None) and open(ud).read() == old_b  # never overwritten after the first save
        assert reapply_userdata(api, ud, lambda m: None) == 1 and calls[0][0] == "/UserItems/n1/UserData?userId=u1" and calls[0][1]["IsFavorite"] is True
        assert "/UserItems/n2" not in calls[0][0] and len(calls) == 1  # C - D has data already
        assert reapply_userdata(api, ud, lambda m: None) == 0 and len(calls) == 1  # once only: a favourite removed later stays removed
        # without the flag nothing happens at all
        assert run(lambda m: None, os.path.join(d, "noflag"), jp, ud, [], api, ld, sv, root=d) == 0
        # real files: faithful copy passes, a changed copy fails, kill between the renames is recognised
        exe = shutil.which("ffmpeg")
        if not exe:
            try:
                import imageio_ffmpeg
                exe = imageio_ffmpeg.get_ffmpeg_exe()
            except Exception:
                exe = None
        if exe:
            def mk(name, secs=3, codec="mpeg4"):
                out = os.path.join(d, name)
                subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=d={secs}:s=64x64:r=10", "-f", "lavfi", "-i",
                                f"sine=d={secs}", "-c:v", codec, "-c:a", "aac", out], check=True, timeout=120)
                return out
            vp9 = "libvpx-vp9" in subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
            src = mk("V - One.mp4", 3, "libvpx-vp9" if vp9 else "mpeg4")
            good = os.path.join(d, "good.mkv")
            subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-map", "0", "-c", "copy", good], check=True)
            assert verify_copy(exe, src, good) == ""
            other = mk("other.mkv", 3, "mpeg4")
            assert verify_copy(exe, src, other) != ""
            short = os.path.join(d, "short.mkv")
            subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-map", "0", "-c", "copy", "-t", "1", short], check=True)
            assert verify_copy(exe, src, short) != ""
            if vp9:
                msgs, store = [], os.path.join(d, ".originale")
                jp2 = os.path.join(d, "j2.jsonl")
                nl = os.path.join(d, "n.json")
                json.dump([src], open(nl, "w"))
                new = remux_one(exe, src, store, jp2, msgs.append, lambda o, n_: remap_list(nl, o, n_, ld, sv), nice=False, min_free=0)
                assert new.endswith("V - One.mkv") and os.path.isfile(new) and not os.path.exists(src), msgs
                bk = read_journal(jp2)[0]["backup"]
                assert os.path.isfile(bk) and json.load(open(nl)) == [new]
                # undo: the mkv goes aside inside .originale, the mp4 is back, never deleted
                assert undo(jp2, lambda m: None, ld, sv, [nl]) == 1 and os.path.isfile(src) and not os.path.exists(new)
                assert os.path.isfile(bk + ".mkv-undone") and json.load(open(nl)) == [src]
                # killed between the renames: mkv + mp4 side by side, journal has the line -> finished without re-encoding
                shutil.copyfile(bk + ".mkv-undone", new)
                journal(jp2, {"src": src, "dst": new, "backup": bk})
                assert remux_one(exe, src, store, jp2, msgs.append, nice=False, min_free=0) == new and not os.path.exists(src) and os.path.isfile(bk) and os.path.isfile(new)
            else:
                print("mvremux.self_check: VP9 swap test skipped (no libvpx-vp9)")
        else:
            print("mvremux.self_check: ffmpeg tests skipped (no ffmpeg)")
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    self_check()
    print("ok")
