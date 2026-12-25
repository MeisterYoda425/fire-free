"""
The DJ's own voice: sentences for the Fire Free apps as sound, computed here, free of charge and without any other service.

Qwen3-TTS 1.7B Base (package `qwen-tts` and model: Apache-2.0) speaks like the short recording dj-stimme.wav (its words: dj-stimme.txt), a voice
made by a computer, nobody's. It takes several times as long as the sound lasts, so everything is spoken ahead: what an app waits for
first, then the fixed sentences, then the stories about the songs (stories.py). The model runs in one child process that ends after a few
minutes without work, because it holds about 10 GB of memory. Finished sentences are kept as Opus files and handed out as WAV.
Another model: change VERSION, PACKAGES, SOURCE, FILES and engine(), nothing else.
A text is only ever data: it goes to the child as JSON, its file is named after a hash.
"""
import argparse
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE, WORDS = os.path.join(HERE, "dj-stimme.wav"), os.path.join(HERE, "dj-stimme.txt")
SEED = 1
WORDING = 1  # one more whenever spoken() or smooth() changes
THREADS = 8
NICE = 15  # behind Jellyfin, before the long computations (19)
IDLE = 180  # s without work, then the child ends
MAX_TEXT = 600
MAX_RUN = 1200  # s for one text, the start of the child included
WANTED = 60  # s an app's wish holds: it asks again while it still needs the sentence
MAX_WANTS, MAX_USER = 30, 12
ONCE, WAVES = 60 * 10 ** 6, 100 * 10 ** 6  # bytes: sentences with names, not said again soon; decoded ones
MIN_MEM = 11 * 1024 ** 3  # bytes that must be free before the child is started
MIN_DISK = 14 * 10 ** 9
HZ = 24000


def _version():
    h = hashlib.sha256()
    try:
        with open(SAMPLE, "rb") as f, open(WORDS, encoding="utf-8") as g:
            h.update(f.read() + " ".join(g.read().split()).encode())  # other line endings are no other voice
    except OSError:
        return ""
    return f"qwen3tts-{h.hexdigest()[:10]}-{SEED}-{WORDING}"


VERSION = _version()  # part of every file name, here and in the apps: what an older one said is not used again. "" = the recording is missing
PACKAGES = ("qwen-tts==0.1.1", "torch==2.16.0+cpu", "torchaudio==2.11.0+cpu")
WHEELS = "https://download.pytorch.org/whl/cpu"  # without the parts for graphics cards
SOURCE = "https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base/resolve/fd4b254389122332181a7c3db7f27e918eec64e3/"
FILES = {
    "README.md": "621b7e88f1867bc03d817176fc1f7f55f4b5a70654b2a07fdcda1e169efb024b",
    "config.json": "b4f01752d15a488abde3e1ab44723ae4f4b9e68a4037257b098b3737893cc1f9",
    "generation_config.json": "f1b90b4513f3b34c62851049e2492d7b4c5940daf1276f89c82b8ef04127f3aa",
    "merges.txt": "599bab54075088774b1733fde865d5bd747cbcc7a547c5bc12610e874e26f5e3",
    "model.safetensors": "38fc7fc51c5e776e840414b6fd443962e9411b9654888fd7913e4da643cb857c",
    "preprocessor_config.json": "efdde1022ea9d76928bf7a9cd53139138f5ba2e466e837f08f6105ab1af1c119",
    "speech_tokenizer/config.json": "ee65bb901c876664ab8707c487157aa1a6ee57c65969b28fb5ec9dc211e68167",
    "speech_tokenizer/configuration.json": "6bc26d64eb5024b4d1dab5a52371958b429256d6c9d59787f1f5294a54e0cebd",
    "speech_tokenizer/model.safetensors": "836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258",
    "speech_tokenizer/preprocessor_config.json": "fcb3805e597e786d4067706e602f6688524640f8d3396790e2e09b5942fcbdfb",
    "tokenizer_config.json": "dc3c31c3bdaedd5016382bb3cbe07323026775ad51f5a4fb564505992ae4a670",
    "vocab.json": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
}

# What is said when a sentence with names is not ready in time (the name is on the screen then). No names and nothing that may be untrue.
FIXED = {
    "morgen": ("Guten Morgen! Schön, dass du da bist. Los geht's mit Musik.", "Morgen! Mach dir einen Kaffee, ich kümmere mich um den Rest.", "Guten Morgen! Wir fangen ganz entspannt an.",
               "Na, schon wach? Dann habe ich etwas für dich.", "Guten Morgen! Der Tag kann kommen, die Musik ist schon da."),
    "tag": ("Hey, schön, dass du da bist! Ich habe dir etwas herausgesucht.", "Hallo! Zeit für ein bisschen Musik.", "Da bist du ja! Dann legen wir los.",
            "Hey! Lehn dich zurück, ich suche aus.", "Hallo! Mal sehen, was deine Sammlung heute hergibt."),
    "abend": ("Guten Abend! Schön, dass du da bist.", "Hey, der Abend gehört dir. Ich sorge für die Musik.", "Guten Abend! Mach es dir bequem, es geht los.",
              "Da bist du ja! Dann machen wir uns einen schönen Abend.", "Guten Abend! Ich habe schon mal etwas herausgesucht."),
    "nacht": ("Na, noch wach? Ich auch.", "Hey, Nachteule! Ich habe noch etwas für dich.", "So spät noch unterwegs? Dann mit guter Musik.",
              "Schön, dass du noch da bist. Es geht leise weiter.", "Noch nicht müde? Dann hören wir noch ein bisschen."),
    "weiter": ("So, weiter geht's!", "Und jetzt das hier.", "Das nächste mag ich besonders.", "Bleib dran, jetzt kommt etwas Schönes.", "Hör mal rein.", "Weiter im Programm!",
               "Und gleich noch eins hinterher.", "Jetzt etwas aus deiner Sammlung.", "Ohren auf, hier kommt das nächste.", "Das hier passt jetzt richtig gut.",
               "Lange nicht nachgedacht, einfach aufgelegt.", "Und weiter, ohne große Worte.", "Genau das Richtige für jetzt.", "Kleiner Wechsel, gleich bist du drin."),
    "wunsch": ("Gern, kommt sofort.", "Gute Idee! Los geht's.", "Alles klar, ich habe da was.", "Mach ich gern.", "Schöner Wunsch! Hör mal.", "Okay, dann drehen wir das mal in deine Richtung.",
               "Klar, bin schon dabei.", "Das lässt sich machen.", "Wird gemacht!", "Gern! Mal hören, ob dir das gefällt."),
}


# ---------------------------------------------------------------- the text

ADDED = r"(?:\w*master\w*|live|versions?|edit|edition|\w*mix|feat|ft|featuring|deluxe|mono|stereo|bonus|track|demo|acoustic|akustik|radio|single|album|extended|original|instrumental|explicit|soundtrack|anniversary|\d{4})"


@functools.lru_cache(30000)
def spoken(text):
    """The text as it is said, while the screen shows it in full: one line, no additions to a title ("(Remastered 2006)", " - Live"), no quotes
    and markup. Titles and names keep their spelling, numbers too: the model says "Sandstorm" and "Summer of 69" in English only that way."""
    t = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", text))
    t = re.sub(r"\s*[(\[]([^()\[\]]*)[)\]]", lambda m: "" if re.search(rf"\b{ADDED}\b", m[1], re.I) else " " + m[1], t)
    t = re.sub(rf"\s-\s(?:{ADDED}\b\s?)+", " ", t, flags=re.I)
    for a, b in ((r"…|\.{2,}", "."), (r"\s[-–—]\s|\s*[;·•|]\s*", ", "), (r"[_~*#<>^\\„“”«»\"()\[\]{}]", " ")):
        t = re.sub(a, b, t)
    t = re.sub(r"\s+", " ", re.sub(r"\s+(?=[.,!?:])", "", t)).strip(" ,")
    return re.sub(r"([.!?,:])(?:\s*,)+", r"\1", re.sub(r",(?=[.!?:])", "", t))


# ---------------------------------------------------------------- the child

def smooth(x, hz, most=.22):
    """Quiet stretches between words (breaths, pauses) silenced and cut to `most` seconds."""
    import numpy as np
    n = hz // 100
    e = np.sqrt((x[:len(x) // n * n].reshape(-1, n) ** 2).mean(1))
    if not len(e):
        return x
    quiet, out, i = e < np.sort(e)[int(len(e) * .9)] * .09, [], 0
    while i < len(quiet):
        j = i
        while j < len(quiet) and quiet[j] == quiet[i]:
            j += 1
        part = x[i * n:j * n]
        if quiet[i] and j - i >= 12:  # keep the ends of the words, silence between
            k = min((j - i) // 2, 4) * n
            fade = np.arange(k) / k
            part = np.concatenate([part[:k] * (1 - fade), np.zeros(max(0, int(min((j - i) * .01, most) * hz) - 2 * k)), part[-k:] * fade])
        out.append(part)
        i = j
    return np.concatenate(out)


def engine(models, threads):
    """Loads the model -> (function: text, seed -> samples from -1 to 1 or None when it never came to an end, samples per second)."""
    import torch
    from qwen_tts import Qwen3TTSModel
    torch.set_num_threads(threads)
    model = Qwen3TTSModel.from_pretrained(models, device_map="cpu", dtype=torch.float32)  # bfloat16 has only one thread on many processors
    with open(WORDS, encoding="utf-8") as f:
        prompt = model.create_voice_clone_prompt(ref_audio=SAMPLE, ref_text=f.read().strip())

    def say(text, seed):
        torch.manual_seed(seed)
        most = int((len(text) / 9 + 4) * 12.5)  # 12.5 steps make one second; about 15 characters are said in one
        w, hz = model.generate_voice_clone(text=text, language="German", voice_clone_prompt=prompt, max_new_tokens=most)
        return None if len(w[0]) / hz >= (most - 2) / 12.5 else w[0]
    return say, HZ


def serve(models, threads):
    """One JSON line {"text", "out"} on stdin -> a WAV file and one JSON line; ends with stdin."""
    if hasattr(os, "nice"):
        os.nice(NICE)
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")  # memory runs out: this one goes, not Jellyfin
    except OSError:
        pass
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # whatever a library prints is no answer
    import numpy as np
    say, hz = engine(models, threads)
    for line in sys.stdin:
        try:
            job = json.loads(line)
            w = say(job["text"], SEED)
            if w is None:
                w = say(job["text"], SEED + 1)
            w = smooth(np.squeeze(np.asarray(w, dtype="float64")), hz)
            loud = np.flatnonzero(np.abs(w) > 0.012)
            w = w[max(0, loud[0] - int(.03 * hz)):loud[-1] + int(.06 * hz)]  # no silence around it
            pcm = (w * .9 / float(np.abs(w).max()) * 32767).astype("<i2")
            with wave.open(job["out"], "wb") as f:
                f.setnchannels(1)
                f.setsampwidth(2)
                f.setframerate(hz)
                f.writeframes(pcm.tobytes())
            out = {"ok": True, "s": round(len(pcm) / hz, 2)}
        except Exception as e:
            out = {"ok": False, "why": type(e).__name__}
        answers.write(json.dumps(out) + "\n")
        answers.flush()


# ---------------------------------------------------------------- the service's side

def ffmpeg_run(ffmpeg, src, dst, *how):
    r = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-y", "-i", src, *how, dst], capture_output=True, timeout=60)
    if r.returncode:
        raise OSError("ffmpeg")


class Voice:
    def __init__(self, home, problem, log, busy=lambda: None, limit=lambda: 2 * 10 ** 9, stories=lambda: [], ffmpeg=lambda: "ffmpeg", popen=subprocess.Popen, command=None, convert=ffmpeg_run):
        """home() -> own folder (models/, site/, ton-*/, einmal-*/, wav/); problem() -> why nothing can be computed now, or None; busy() -> why
        nothing is spoken ahead now, or None; limit() -> bytes for what is kept; stories() -> the texts to speak ahead, the most important first."""
        self.home, self.problem, self.log, self.busy, self.limit, self.stories, self.ffmpeg, self.popen, self.convert = home, problem, log, busy, limit, stories, ffmpeg, popen, convert
        self.command = command or (lambda: [sys.executable, "-u", os.path.abspath(__file__), "serve", "--models", os.path.join(home(), "models"), "--threads", str(THREADS)])
        self.lock, self.turn, self.wake = threading.Lock(), threading.Lock(), threading.Event()  # turn: held by whoever uses the child
        self.down, self.fails, self.down_why = 0, 0, ""  # nothing is tried before `down`: the child itself is broken, not a text
        self.wants, self.bad, self.proc, self.rest_at, self.pace, self.seen = {}, {}, None, None, .36, (0, None)  # wants {text: [user, asked last]}; pace: s for one character

    def ready(self):
        """Packages and every file of the model are there."""
        h = self.home()
        return bool(VERSION) and packed(h) and all(os.path.isfile(os.path.join(h, "models", *n.split("/"))) for n in FILES)

    def loop(self, on, fetch, wait=None):
        """Thread: loads packages and model once the switch is on (after a failure again in 6 hours), then speaks one text after the other."""
        wait = wait or (lambda s: (self.wake.wait(s), self.wake.clear()))
        again = 0
        while True:
            pause = 60
            if on() and VERSION and not self.ready():
                if time.time() >= again:
                    try:
                        os.makedirs(self.home(), exist_ok=True)
                        if shutil.disk_usage(self.home()).free < MIN_DISK:
                            raise OSError(f"weniger als {MIN_DISK // 10 ** 9} GB frei")
                        self.log("▶ DJ-Stimme: Modell wird geladen (etwa 6 GB, einmalig)")
                        setup(self.home(), fetch)
                        self.log("✓ DJ-Stimme: bereit, spricht jetzt vor")
                        pause = 0
                    except Exception as e:
                        self.log(f"✗ DJ-Stimme: Einrichtung fehlgeschlagen ({type(e).__name__}: {str(e)[:200]}), neuer Versuch in 6 Std.")
                        again = time.time() + 6 * 3600
            elif on():
                try:
                    job = self.next()
                    if job:
                        self.compute(*job)
                        pause = 0
                except Exception as e:
                    self.log(f"DJ-Stimme: {type(e).__name__}")
            wait(pause)

    # ---- files
    def dir(self, kind):
        return os.path.join(self.home(), kind if kind == "wav" else f"{kind}-{hashlib.sha256(VERSION.encode()).hexdigest()[:8]}")

    @staticmethod
    def name(clean):
        return hashlib.sha256(clean.encode()).hexdigest()

    def file(self, clean):
        """Where this text is as sound, or None."""
        return next((p for k in ("ton", "einmal") if os.path.isfile(p := os.path.join(self.dir(k), self.name(clean) + ".opus"))), None)

    def has(self, text):
        return bool(self.file(spoken(text)))

    def kept(self):
        """({names}, bytes) of what is spoken ahead."""
        try:
            l = [(e.name[:-5], e.stat().st_size) for e in os.scandir(self.dir("ton")) if e.name.endswith(".opus")]
        except OSError:
            l = []
        return {n for n, _ in l}, sum(s for _, s in l)

    # ---- for the apps and the page
    def status(self):
        """`bereit`: from now on this voice speaks, and no other one: there is a sentence for every occasion. `saetze`: what can be said at once."""
        have = self.kept()[0]
        said = {k: [t for t in l if self.name(spoken(t)) in have] for k, l in FIXED.items()}
        return {"bereit": self.ready() and all(said.values()), "stimme": VERSION, "saetze": said}

    def progress(self):
        """For the page, looked up at most every 20 s."""
        if time.time() - self.seen[0] > 20:
            have, size = self.kept()
            todo = {self.name(c): len(c) for t in [*(x for l in FIXED.values() for x in l), *self.stories()] if (c := spoken(t))}
            left = [n for k, n in todo.items() if k not in have]
            self.seen = time.time(), {"gesprochen": len(todo) - len(left), "offen": len(left), "platz": size, "grenze": self.limit(), "rest_s": int(sum(left) * self.pace),
                                      "pause": self.problem() or (self.down_why if time.time() < self.down else None) or (self.busy() if left else None) or ("Platz ist aufgebraucht" if left and size >= self.limit() else "")}
        return self.seen[1]

    def say(self, user, text):
        """-> (200, path of the WAV), (202, ...) = it is being spoken, ask again within a minute, or (code, {"text": why not})."""
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            return 400, {"text": f"text: 1 bis {MAX_TEXT} Zeichen"}
        clean = spoken(text)
        if not re.search(r"\w", clean):
            return 400, {"text": "nichts zu sagen"}
        src = self.file(clean)
        if src:
            return 200, self.wav(src)
        why = self.problem()
        if why or self.bad.get(clean, 0) > 1:
            return 503, {"text": why or "der Satz ließ sich nicht sprechen"}
        now = time.time()
        with self.lock:
            self.wants = {t: w for t, w in self.wants.items() if now - w[1] < WANTED}
            if clean not in self.wants and (len(self.wants) >= MAX_WANTS or sum(w[0] == user for w in self.wants.values()) >= MAX_USER):
                return 429, {"text": "es warten schon viele Sätze"}
            self.wants.setdefault(clean, [user, now])[1] = now
        self.wake.set()
        return 202, {"text": "wird gesprochen"}

    def wav(self, src):
        dst = os.path.join(self.dir("wav"), os.path.basename(src)[:-5] + ".wav")
        if os.path.isfile(dst):
            os.utime(dst)
        else:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            part = f"{dst}.{threading.get_ident()}.part.wav"
            try:
                self.convert(self.ffmpeg(), src, part, "-ar", str(HZ), "-ac", "1", "-c:a", "pcm_s16le", "-bitexact")
                os.replace(part, dst)
            finally:
                if os.path.exists(part):
                    os.remove(part)
            trim(self.dir("wav"), WAVES)
        return dst

    # ---- speaking
    def next(self):
        """(text, folder) to speak now, or None. An app that waits goes first, also while a video runs."""
        now = time.time()
        if now < self.down or self.problem():
            return None
        with self.lock:
            self.wants = {t: w for t, w in self.wants.items() if now - w[1] < WANTED}
            want = next((t for t in self.wants if self.bad.get(t, 0) < 2 and not self.file(t)), None)
        if not want and self.busy():
            return None
        have, size = self.kept()
        fixed, stories = [x for l in FIXED.values() for x in l], self.stories()
        if want:
            return want, "ton" if size < self.limit() and any(want == spoken(t) for t in (*fixed, *stories)) else "einmal"
        for t in fixed if size >= self.limit() else (*fixed, *stories):
            c = spoken(t)
            if self.name(c) not in have and self.bad.get(c, 0) < 2 and re.search(r"\w", c) and len(c) <= 2 * MAX_TEXT:
                return c, "ton"
        return None

    def compute(self, text, kind):
        if self.rest_at:
            self.rest_at.cancel()
        with self.turn:
            path = os.path.join(self.dir(kind), self.name(text) + ".opus")
            t, part, late = time.time(), path + ".part.wav", None
            for old in os.scandir(self.home()) if os.path.isdir(self.home()) else ():  # of a voice before this one
                if old.is_dir() and old.name.startswith(("ton-", "einmal-")) and old.path not in (self.dir("ton"), self.dir("einmal")):
                    shutil.rmtree(old.path, ignore_errors=True)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            try:
                warm = self.proc is not None and self.proc.poll() is None
                if not warm:
                    env = {k: v for k, v in os.environ.items() if not re.search("KEY|TOKEN|SECRET|PASS", k, re.I)}  # a foreign package needs none of them
                    env.update(PYTHONPATH=os.path.join(self.home(), "site"), PYTHONIOENCODING="utf-8", OMP_NUM_THREADS=str(THREADS), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                               NUMBA_CACHE_DIR=os.path.join(self.home(), "numba"))
                    self.proc = self.popen(self.command(), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8")
                late = threading.Timer(MAX_RUN, self.proc.kill)
                late.daemon = True
                late.start()
                self.proc.stdin.write(json.dumps({"text": text, "out": part}) + "\n")
                self.proc.stdin.flush()
                answer = self.proc.stdout.readline()
                if not answer:
                    raise ChildProcessError
                out = json.loads(answer)
                if not out.get("ok"):
                    raise ValueError(out.get("why"))
                self.convert(self.ffmpeg(), part, path + ".part.opus", "-c:a", "libopus", "-b:a", "40k")
                os.replace(path + ".part.opus", path)
                if warm:
                    self.pace = .9 * self.pace + .1 * (time.time() - t) / len(text)
                self.log(f"DJ-Stimme: {out['s']} s Ton in {time.time() - t:.0f} s")
                self.fails = 0
                if kind == "einmal":
                    trim(self.dir(kind), ONCE)
                return True
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                self.bad[text] = self.bad.get(text, 0) + 1  # twice, then it is left alone until the next start
                self.log(f"DJ-Stimme: Satz fehlgeschlagen ({type(e).__name__}{': ' + str(e)[:60] if type(e) is ValueError else ''})")
                if not isinstance(e, ValueError):
                    self.end()
                    self.fails += 1
                    self.down, self.down_why = time.time() + min(3600, 30 * 2 ** self.fails), f"das Sprechprogramm bricht ab ({type(e).__name__}), neuer Versuch folgt"
                return False
            finally:
                if late:
                    late.cancel()
                for p in (part, path + ".part.opus"):
                    if os.path.exists(p):
                        os.remove(p)
                with self.lock:
                    self.wants.pop(text, None)
                self.rest_at = threading.Timer(IDLE, self.rest)
                self.rest_at.daemon = True
                self.rest_at.start()

    def rest(self):
        """Nothing to do for a while: the memory goes back."""
        if self.turn.acquire(blocking=False):  # else there is work again
            try:
                self.end()
            finally:
                self.turn.release()

    def end(self):
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.kill()
            p.wait(10)
            p.stdin.close()
            p.stdout.close()
        except (OSError, subprocess.TimeoutExpired):
            pass


def trim(folder, most):
    """The oldest used files go when the folder is over its size."""
    all_ = sorted((e.stat().st_mtime, e.stat().st_size, e.path) for e in os.scandir(folder) if ".part." not in e.name)
    size = sum(a[1] for a in all_)
    for _, n, p in all_[:-1]:
        if size <= most:
            return
        os.remove(p)
        size -= n


def packed(home):
    return os.path.isfile(os.path.join(home, "site", ".fertig")) and open(os.path.join(home, "site", ".fertig")).read() == " ".join(PACKAGES)


def setup(home, fetch, run=subprocess.run):
    """Loads what is missing: `fetch(url, target, sha256)`. The packages go into an own folder, not into the service's."""
    site = os.path.join(home, "site")
    for name, sha in FILES.items():
        dst = os.path.join(home, "models", *name.split("/"))
        if not os.path.isfile(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            fetch(SOURCE + name, dst, sha)
    if not packed(home):
        shutil.rmtree(site, ignore_errors=True)
        tmp = os.path.join(home, "tmp")  # /tmp is often small or may not run anything
        os.makedirs(tmp, exist_ok=True)
        try:
            r = run([sys.executable, "-m", "pip", "install", "-q", "--only-binary=:all:", "--no-cache-dir", "--target", site, "--extra-index-url", WHEELS, *PACKAGES], capture_output=True, text=True, timeout=7200, env=dict(os.environ, TMPDIR=tmp))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if r.returncode:
            raise RuntimeError((r.stderr.strip().splitlines() or ["pip fehlgeschlagen"])[-1])
        with open(os.path.join(site, ".fertig"), "w") as f:
            f.write(" ".join(PACKAGES))


# ---------------------------------------------------------------- self-test

FAKE = r"""
import json, sys, time
for line in sys.stdin:
    j = json.loads(line)
    if j["text"] == "Absturz.": sys.exit(1)
    if j["text"] == "Zu langsam.": time.sleep(5)
    ok = j["text"] != "Nein."
    if ok: open(j["out"], "wb").write(b"RIFF" + j["text"].encode())
    print(json.dumps({"ok": ok, "s": 1.0, "why": "x"}), flush=True)
"""


def self_check():
    for shown, said in (
            ("Von 1984,\n aus den 80ern: Summer of ’69, 99 Luftballons und Sandstorm.", "Von 1984, aus den 80ern: Summer of ’69, 99 Luftballons und Sandstorm."),
            ("Und jetzt Heroes (Remastered 2017) von David Bowie.", "Und jetzt Heroes von David Bowie."),
            ("Jezebel - Live hast du 12 Mal gehört.", "Jezebel hast du 12 Mal gehört."),
            ("Hier ist Sade mit Smooth Operator - 2011 Remaster.", "Hier ist Sade mit Smooth Operator."),
            ("(I Can't Get No) Satisfaction. The Rolling Stones.", "I Can't Get No Satisfaction. The Rolling Stones."),
            ("Das Lied „Lemon“ von Yonezu [Official] lief.", "Das Lied Lemon von Yonezu Official lief."),
            ("Stay (feat. Mikky Ekko) von Rihanna & Freunden…", "Stay von Rihanna & Freunden."),
            ("Von A$AP Rocky, das ist AC/DC – ganz anders; oder? <b>", "Von A$AP Rocky, das ist AC/DC, ganz anders, oder? b"),
            ("Lange passierte nichts – 1984 kam der Durchbruch.", "Lange passierte nichts, 1984 kam der Durchbruch."),
            ("Das Album Alive lief in der Radiostation.", "Das Album Alive lief in der Radiostation.")):
        assert spoken(shown) == said, spoken(shown)
    with tempfile.TemporaryDirectory() as d:
        why, busy, logs, told, room = [None], [None], [], ["Eine Geschichte von 1984.", "Noch eine."], [10 ** 9]

        def convert(_ffmpeg, src, dst, *how):
            shutil.copy(src, dst)
        v = Voice(lambda: d, lambda: why[0], logs.append, lambda: busy[0], lambda: room[0], lambda: told, command=lambda: [sys.executable, "-u", "-c", FAKE], convert=convert)
        step = lambda: (lambda j: j and (v.compute(*j), j)[1])(v.next())  # noqa: E731
        try:
            os.environ["FF_TEST_API_KEY"] = "x"
            assert not v.ready() and v.status()["bereit"] is False and VERSION
            for bad in (None, 5, "", "  ", "x" * (MAX_TEXT + 1), "(Live) – …"):
                assert v.say("a", bad)[0] == 400, bad
            os.makedirs(os.path.join(d, "ton-alt"))
            # what an app waits for goes first, is ready at the next question, and does not count as spoken ahead
            assert v.say("a", "../../böse; rm -rf /")[0] == 202 and v.say("a", "../../böse; rm -rf /")[0] == 202 and len(v.wants) == 1
            assert step()[1] == "einmal" and not v.wants and not os.path.exists(os.path.join(d, "ton-alt"))
            code, path = v.say("a", "../../böse; rm -rf /")
            assert code == 200 and re.fullmatch(r"[0-9a-f]{64}\.wav", os.path.basename(path)) and os.path.dirname(path) == os.path.join(d, "wav")
            first = v.proc
            # a story an app waits for is kept; then the fixed sentences, then the other stories
            assert v.say("a", told[1])[0] == 202 and step() == (told[1], "ton") and v.proc is first and v.has(told[1])
            fixed = [x for l in FIXED.values() for x in l]
            assert [step()[0] for _ in fixed] == [spoken(x) for x in fixed] and all(v.status()["saetze"].values())
            v.seen, v.pace = (0, None), .33
            assert {k: v.progress()[k] for k in ("gesprochen", "offen", "pause")} == {"gesprochen": len(fixed) + 1, "offen": 1, "pause": ""} and v.progress()["rest_s"] > 0
            # a video runs: only what is waited for. No room left: nothing more ahead
            busy[0] = "Video"
            assert step() is None and v.say("a", "Der laufende Block.")[0] == 202 and step()[0] == "Der laufende Block."
            busy[0], room[0] = None, 1
            assert step() is None
            room[0] = 10 ** 9
            assert step()[0] == spoken(told[0]) and step() is None
            # nobody asks for it any more: not spoken
            assert v.say("a", "Vorbei.")[0] == 202
            v.wants["Vorbei."][1] -= WANTED + 1
            assert step() is None
            assert [v.say("a", f"Satz {'x' * i}.")[0] for i in range(1, MAX_USER + 2)] == [202] * MAX_USER + [429] and v.say("b", "Meiner.")[0] == 202
            v.wants.clear()
            for x in ("Nein.", "Absturz."):
                for _ in range(2):
                    v.down = 0
                    assert v.say("a", x)[0] == 202 and step()[0] == x
                assert v.say("a", x)[0] == 503  # not again and again
            starts, real = [], v.popen  # the child dies at once, every time: one start, then a pause that nobody who asks can shorten
            v.popen, v.down, v.fails = lambda *a, **k: starts.append(1) or real([sys.executable, "-c", ""], **k), 0, 0
            v.end()
            for i in range(5):
                v.say("a", f"Kaputt {'x' * i}.")
                step()
            v.seen = (0, None)
            assert len(starts) == 1 and 50 < v.down - time.time() <= 60 and "bricht ab" in v.progress()["pause"]
            v.popen, v.down = real, 0
            v.wants.clear()
            assert v.compute("Geht wieder.", "einmal") and v.fails == 0
            why[0] = "kein Speicher"
            assert v.say("a", "Neu.") == (503, {"text": "kein Speicher"}) and v.say("a", told[0])[0] == 200 and step() is None  # finished ones stay
            why[0] = None
            globals()["MAX_RUN"], keep = 0, MAX_RUN
            assert v.compute("Zu langsam.", "ton") is False and not v.has("Zu langsam.")
            v.down = 0
            globals()["MAX_RUN"] = keep
            globals()["IDLE"], keep = .05, IDLE
            assert v.compute("Sechs.", "ton")
            globals()["IDLE"] = keep
            for _ in range(200):
                if v.proc is None:
                    break
                time.sleep(.02)
            assert v.proc is None  # gone without work
            assert not [n for _p, _d, l in os.walk(d) for n in l if ".part" in n] and not any("böse" in x for x in logs)
            w = os.path.join(d, "wav")
            os.utime(path, (1, 1))
            trim(w, sum(e.stat().st_size for e in os.scandir(w)) - 1)
            assert not os.path.exists(path) and os.listdir(w)
            got = []

            def fetch(url, dst, sha):
                got.append(url)
                open(dst, "w").close()

            def run(cmd, **kw):
                got.append(cmd)
                os.makedirs(os.path.join(d, "site"))
                return subprocess.CompletedProcess(cmd, 0, "", "")
            setup(d, fetch, run)
            assert v.ready() and v.status()["bereit"] and len(got) == len(FILES) + 1
            setup(d, fetch, run)
            assert len(got) == len(FILES) + 1  # nothing twice
            told.append("Neu dazu.")
            pauses, on = [], [False]

            def wait(s):
                pauses.append(s)
                on[0] = True
                if len(pauses) == 3:
                    raise InterruptedError
            try:
                v.loop(lambda: on[0], fetch, wait)
            except InterruptedError:
                pass
            assert pauses == [60, 0, 60] and v.has("Neu dazu.")  # off: nothing; on: spoken, then idle
        finally:
            os.environ.pop("FF_TEST_API_KEY", None)
            if v.rest_at:
                v.rest_at.cancel()
            v.end()
    try:
        import numpy as np
    except ImportError:
        return
    x = np.concatenate([np.full(HZ, .5), np.full(HZ, .01), np.full(HZ, .5)])  # a breath of one second becomes a short pause
    y = smooth(x, HZ)
    assert abs(len(y) / HZ - 2.22) < .02 and not y[int(1.06 * HZ):int(1.15 * HZ)].any() and len(smooth(x[:HZ], HZ)) == HZ


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", choices=["serve"])
    ap.add_argument("--models")
    ap.add_argument("--threads", type=int, default=THREADS)
    a = ap.parse_args()
    if a.cmd == "serve":
        serve(a.models, max(1, min(a.threads, os.cpu_count() or 1)))
    else:
        self_check()
        print("voice ok")
