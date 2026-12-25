#!/usr/bin/env python3
"""lyricsalign.py - word-level timing for the EXISTING line lyrics, computed from the song itself. Fully local, CPU.

Pipeline per song:  audio -> vocal stem (MDX-Net ONNX) -> CTC emissions (MMS-300m forced aligner, ONNX int8)
                    -> one banded Viterbi forced alignment over the whole song: each line's words must sit within BAND
                       of its LRC time (soft cost outside the old window), a wildcard between lines takes ad-libs/backing vocals
                    -> per-word confidence -> reject rules -> json + enhanced LRC in an OUTPUT folder.

`run` (the service) also puts the accepted word timing into the song's .lrc as enhanced LRC (write_elrc), only when the
.lrc holds exactly the aligned lines; the original is copied once to <home>/lrc-original/. Output per song (relative path kept):
    <out>/words/<rel stem>.words.json     words with start/end/confidence, per line "src": "words" | "line"
    <out>/words/<rel stem>.elrc           enhanced LRC  [mm:ss.xx]<mm:ss.xx>word <mm:ss.xx>word ...
    <out>/done.jsonl                      resume log (one line per finished song)
    <out>/timing.log                      seconds per stage + real-time factor

Heavy packages (numpy, onnxruntime, uroman) are imported lazily; `self_check` needs none of them.

Japanese lyrics are read with janome (Apache-2.0, with the IPADIC dictionary under its own BSD-style licence; not part of
this repository, installed into <home>/site by the service). Imported only when a Japanese song shows up; without it
Japanese songs are handled as before.

Usage (inside the venv, see fire-free-lyricalign/README in the report):
    python3 lyricsalign.py self_check
    python3 lyricsalign.py refs   --backup /data/Musik-Tag-Backup.jsonl --root /data/Musik
    python3 lyricsalign.py align  --root /data/Musik --out /data/fire-free-lyricalign/out --pilot lyricsalign-pilot.txt
    python3 lyricsalign.py score  --out /data/fire-free-lyricalign/out --backup /data/Musik-Tag-Backup.jsonl --pilot lyricsalign-pilot.txt
Undo: delete the folder /data/fire-free-lyricalign (venv, models, out). Nothing else is touched.
"""
import argparse, json, math, os, re, subprocess, sys, time, unicodedata

HOME = os.environ.get("LYRICALIGN_HOME", "/data/fire-free-lyricalign")
AUDIO_EXT = (".flac", ".mp3", ".m4a", ".opus", ".ogg", ".wav", ".wma", ".aac")

# ---- tunables (documented; pilot decides) ----
PRE = 0.3            # window starts this long before the line's known start (s)
POST = 0.1           # window ends this long after the next line's start (s)
LAST_LINE_SPAN = 12.0  # window length for the last line (s)
MAX_WINDOW = 30.0
MIN_LINE_CONF = 0.02   # mean word confidence below -> whole line falls back to line timing
MIN_WORD_CONF = 0.04   # a word below this makes the line suspicious
MAX_BAD_WORD_SHARE = 1.0  # off: measured, the per-line mean is the better gate
MAX_START_SHIFT = 6.0  # first word may not start more than this after the known line start (s)
MIN_TOTAL_SPAN = 0.15  # aligned words must cover at least this many seconds
OVERLAP_SLACK = 0.3    # output: a word may not start before the previous line's last word end minus this (s)
MIN_ACCEPTED_LINES = 5   # song rejection: fewer accepted lines than this ...
MIN_ACCEPTED_SHARE = 0.2  # ... or a smaller share of all lines
MAX_OFFSET_IQR = 1.2     # spread of (first word start - line time) over accepted lines (s)
BAND = 1.0               # song alignment: a line's words lie within [t - BAND, next line t + BAND]
PRIOR_COST = 4.0         # ... and pay this log-prob per second outside the old window [t - PRE, next + POST]
STAR_LP = -1.0           # log-prob per frame of the wildcard between lines (ad-libs, backing vocals, intros)
MAX_GAP = 4.0            # a pause longer than this inside one line -> the line falls back (s)
MAX_LINE_OUTLIER = 0.7   # a line whose offset is this far from the song's median offset is aligned again ...
REALIGN = 0.6            # ... alone, in a window this much around (LRC time + median offset); else it falls back (s)
MAX_CELLS = 3e8          # frames x states above this -> per-line windows (align_lines) to bound memory
MIN_LATIN_SHARE = 0.5    # lyrics with a smaller share of Latin letters are skipped
ALGO = "v3"              # changes -> every stored result is recomputed
# Japanese only: the checks above let completely WRONG lyrics through (measured 25.12.2026), so the text must also beat
# itself put on the wrong times. Median line confidence right/shuffled: right lyrics 1.34 .. 4.02 (8 songs), wrong ones <= 1.16.
JA_MIN_RATIO = 1.25
FRAME = 0.02           # wav2vec2 stride: 320 samples at 16 kHz

# ============================================================ pure logic (no heavy imports)

_STAMP = re.compile(r"<(\d+):(\d{1,2})(?:[.:](\d{1,3}))?>")
_LINE = re.compile(r"^((?:\[\d+:\d{1,2}(?:[.:]\d{1,3})?\])+)(.*)$")
_TAG = re.compile(r"\[\d+:\d{1,2}(?:[.:]\d{1,3})?\]")
_META = re.compile(r"^\[[a-zA-Z]+:[^\]]*\]\s*$")
_VOICE = re.compile(r"^\s*(?:v\d+|bg|b|m|f|d)\s*:\s*", re.I)


def _secs(mm, ss, frac):
    f = 0.0
    if frac:
        f = int(frac) / (10 ** len(frac))
    return int(mm) * 60 + int(ss) + f


def fmt_t(sec, brackets="[]"):
    sec = max(0.0, sec)
    cs = int(round(sec * 100))
    return "%s%02d:%02d.%02d%s" % (brackets[0], cs // 6000, (cs // 100) % 60, cs % 100, brackets[1])


def parse_lrc(text):
    """Line-level LRC -> [{"t": seconds|None, "text": str}], sorted by time. Plain text lines get t=None.
    Word stamps <..>, voice prefixes (v1:), metadata lines are removed."""
    out, plain = [], []
    for raw in (text or "").splitlines():
        raw = raw.rstrip("\r")
        if not raw.strip() or _META.match(raw.strip()):
            continue
        m = _LINE.match(raw.strip())
        if m:
            body = _STAMP.sub("", m.group(2))
            body = _VOICE.sub("", body).strip()
            if not body:
                continue
            for tg in _TAG.findall(m.group(1)):
                mm = re.match(r"\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]", tg)
                out.append({"t": _secs(*mm.groups()), "text": body})
        else:
            body = _STAMP.sub("", raw).strip()
            if body:
                plain.append({"t": None, "text": body})
    if out:
        out.sort(key=lambda x: x["t"])
        return out
    return plain


def parse_word_stamps(text):
    """OLD enhanced-LRC lyrics (reference) -> [{"t": line start, "words": [{"w","s","e"}]}].
    Handles <t>word <t>word and <t>word <end><start>word, syllables joined without space, 'v1:' prefixes."""
    lines = []
    for raw in (text or "").splitlines():
        m = _LINE.match(raw.strip())
        if not m:
            continue
        mm = re.match(r"\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]", _TAG.findall(m.group(1))[0])
        lt = _secs(*mm.groups())
        body = _VOICE.sub("", m.group(2))
        toks = []  # alternating stamp/text
        pos = 0
        for sm in _STAMP.finditer(body):
            if sm.start() > pos:
                toks.append(("x", body[pos:sm.start()]))
            toks.append(("t", _secs(*sm.groups())))
            pos = sm.end()
        if pos < len(body):
            toks.append(("x", body[pos:]))
        words, cur = [], None  # cur = current (possibly multi-syllable) word being built
        stamp = None
        for i, (k, v) in enumerate(toks):
            if k == "t":
                stamp = v
                if cur and cur.get("e") is None and cur["closed"]:
                    pass
                continue
            if stamp is None:
                continue
            nxt = toks[i + 1][1] if i + 1 < len(toks) and toks[i + 1][0] == "t" else None
            parts = re.split(r"(\s+)", v)
            first = True
            for p in parts:
                if not p:
                    continue
                if p.isspace():
                    if cur:
                        cur["closed"] = True
                    continue
                if cur and not cur["closed"] and first:
                    cur["w"] += p  # syllable continues the previous word
                    cur["e"] = nxt
                else:
                    cur = {"w": p, "s": stamp, "e": nxt, "closed": False}
                    words.append(cur)
                first = False
            if v[-1:].isspace() and cur:
                cur["closed"] = True
        for a, b in zip(words, words[1:]):
            if a["e"] is None or a["e"] > b["s"]:
                a["e"] = b["s"]
        words = [{"w": w["w"], "s": w["s"], "e": w["e"]} for w in words if w["w"].strip()]
        if words:
            lines.append({"t": lt, "words": words})
    return lines


def norm_word(w):
    """Comparison key for words across timing sources (case/punctuation/accents insensitive)."""
    w = unicodedata.normalize("NFKD", w.lower())
    return "".join(c for c in w if c.isalnum())


_CJK = re.compile(r"[぀-ヿ㐀-鿿豈-﫿가-힯฀-໿]")


def split_units(line):
    """Line text -> list of word units. Whitespace separates; long runs of CJK/Thai (no spaces) go per character."""
    units = []
    for w in line.split():
        if len(_CJK.findall(w)) >= 2 and len(_CJK.findall(w)) >= len(w) * 0.6:
            units.extend(list(w))
        else:
            units.append(w)
    return units


_TRANSLIT = {"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "đ": "d", "ð": "d", "þ": "th", "ł": "l", "ı": "i", "ħ": "h",
             "’": "'", "‘": "'", "`": "'", "´": "'"}
# Arabic script -> Latin, letter by letter as uroman writes it (the aligner was trained on uroman text), U+0621..063A and U+0641..0652
_TRANSLIT.update(zip(map(chr, range(0x621, 0x63B)), "' a a w i y a b a t th j h kh d th r z s sh s d t z ' gh".split()))
_TRANSLIT.update(zip(map(chr, range(0x641, 0x653)), "f q k l m n h w a y n n n a u i".split() + ["", ""]))
_TRANSLIT.update({"ـ": "", "ٰ": "a", "ٱ": "a", "پ": "p", "چ": "tch", "ژ": "j", "ڤ": "v", "ڨ": "q", "ک": "k", "گ": "g", "ی": "y", "ے": "ye"})
MAX_ARABIC_WORD = 4.0  # s; before a long instrumental the last word otherwise "lasts" until the next line


def is_arabic(c):
    return "\u0600" <= c <= "\u06ff"


def latin_fold(s):
    """Lower case, accents off, ß->ss, ä->a, ö->o, ü->u, æ->ae ... (what uroman does for Latin scripts, without uroman)."""
    s = s.lower()
    s = "".join(_TRANSLIT.get(c, c) for c in s)
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def tokens_for(unit, romanize, vocab):
    """Unit -> list of vocab ids. romanize(str)->latin string (uroman) or None (then NFKD ascii fallback)."""
    s = unit
    if romanize:
        try:
            s = romanize(unit)
        except Exception:
            s = unit
    return [vocab[c] for c in latin_fold(s) if c in vocab]


def viterbi_ctc(logp, tokens, blank, use_numpy=True):
    """CTC forced alignment. logp: T x V (list of lists or ndarray, log-probs). tokens: list of ids (non-empty).
    Returns frame labels = list of token index (0..L-1) or -1 for blank/none, length T; or None if T too short."""
    T, L = len(logp), len(tokens)
    if L == 0 or T < L:
        return None
    S = 2 * L + 1
    ext = [blank if i % 2 == 0 else tokens[i // 2] for i in range(S)]
    NEG = -1e30
    back = []
    if use_numpy:
        try:
            import numpy as np
            lp = np.asarray(logp, dtype=np.float32)
            extn = np.array(ext)
            skip_ok = np.array([i >= 2 and ext[i] != blank and ext[i] != ext[i - 2] for i in range(S)])
            prev = np.full(S, NEG, dtype=np.float32)
            prev[0] = lp[0, ext[0]]
            if S > 1:
                prev[1] = lp[0, ext[1]]
            bp = np.zeros((T, S), dtype=np.int8)
            for t in range(1, T):
                c0 = prev
                c1 = np.concatenate(([NEG], prev[:-1]))
                c2 = np.concatenate(([NEG, NEG], prev[:-2]))
                c2 = np.where(skip_ok, c2, NEG)
                stack = np.stack([c0, c1, c2])
                arg = stack.argmax(0)
                bp[t] = arg
                prev = stack.max(0) + lp[t, extn]
            end = S - 1 if S == 1 or prev[S - 1] >= prev[S - 2] else S - 2
            path = [0] * T
            s = end
            for t in range(T - 1, -1, -1):
                path[t] = s
                s -= int(bp[t, s])
            return [(-1 if p % 2 == 0 else p // 2) for p in path]
        except ImportError:
            pass
    prev = [NEG] * S
    prev[0] = logp[0][ext[0]]
    if S > 1:
        prev[1] = logp[0][ext[1]]
    for t in range(1, T):
        cur = [NEG] * S
        bt = [0] * S
        row = logp[t]
        for s in range(S):
            best, a = prev[s], 0
            if s >= 1 and prev[s - 1] > best:
                best, a = prev[s - 1], 1
            if s >= 2 and ext[s] != blank and ext[s] != ext[s - 2] and prev[s - 2] > best:
                best, a = prev[s - 2], 2
            cur[s] = best + row[ext[s]]
            bt[s] = a
        back.append(bt)
        prev = cur
    s = S - 1 if S == 1 or prev[S - 1] >= prev[S - 2] else S - 2
    path = [0] * T
    for t in range(T - 1, -1, -1):
        path[t] = s
        if t > 0:
            s -= back[t - 1][s]
    return [(-1 if p % 2 == 0 else p // 2) for p in path]


def words_from_path(path, logp, tokens, unit_tokens, frame_off, frame_len=FRAME):
    """Frame path -> per-word [{"s","e","c"}] (seconds in song time, c = mean prob of the word's token frames).
    unit_tokens = number of tokens per word unit in order (units with 0 tokens are skipped by the caller)."""
    first, last, probs = {}, {}, {}
    for t, k in enumerate(path):
        if k < 0:
            continue
        first.setdefault(k, t)
        last[k] = t
        probs.setdefault(k, []).append(math.exp(logp[t][tokens[k]]))
    out, k0 = [], 0
    for n in unit_tokens:
        ks = list(range(k0, k0 + n))
        k0 += n
        if not ks or ks[0] not in first:
            out.append(None)
            continue
        s = first[ks[0]] + frame_off
        e = last[ks[-1]] + 1 + frame_off
        ps = [sum(probs[k]) / len(probs[k]) for k in ks if k in probs]
        out.append({"s": s * frame_len, "e": e * frame_len, "c": sum(ps) / len(ps) if ps else 0.0})
    return out


def judge_line(words, line_t, win_start, win_end):
    """Reject rules. words = [{"s","e","c"}|None]. Returns (ok, reason)."""
    if not words or any(w is None for w in words):
        return False, "missing-words"
    c = [w["c"] for w in words]
    mean = sum(c) / len(c)
    if mean < MIN_LINE_CONF:
        return False, "low-confidence %.2f" % mean
    bad = sum(1 for x in c if x < MIN_WORD_CONF) / len(c)
    if bad > MAX_BAD_WORD_SHARE:
        return False, "many-bad-words %.2f" % bad
    if words[0]["s"] < win_start - 0.1 or words[-1]["e"] > win_end + 0.1:
        return False, "outside-window"
    for a, b in zip(words, words[1:]):
        if b["s"] < a["s"] - 1e-6 or b["s"] < a["e"] - 0.05:
            return False, "non-monotonic"
    if words[0]["s"] - line_t > MAX_START_SHIFT:
        return False, "starts-too-late"
    if words[-1]["e"] - words[0]["s"] < MIN_TOTAL_SPAN:
        return False, "too-short"
    return True, ""


def line_windows(lines, duration):
    """Known line starts -> [(win_start, win_end)] seconds. Lines without time get None."""
    res = []
    for i, ln in enumerate(lines):
        if ln["t"] is None:
            res.append(None)
            continue
        nxt = next((l["t"] for l in lines[i + 1:] if l["t"] is not None and l["t"] > ln["t"] + 0.05), None)
        end = (nxt + POST) if nxt is not None else ln["t"] + LAST_LINE_SPAN
        s = max(0.0, ln["t"] - PRE)
        end = min(end, s + MAX_WINDOW, duration if duration else end)
        res.append((s, max(end, s + 0.5)))
    return res


# ---- Japanese: no spaces between words, kanji readings depend on the context (uroman reads them as Chinese) ----
_KANA = re.compile(r"[ぁ-ゖァ-ヺｦ-ﾟ]")
_JA = re.compile(r"([ぁ-ゖ゛-ゟァ-ヺー-ヿｦ-ﾟ㐀-鿿豈-﫿々〆]+)")  # a run for the reader; punctuation and Latin stay outside
_KANJI = re.compile(r"[㐀-鿿豈-﫿々〆]")
_ROMAJI = dict(zip("アイウエオカキクケコガギグゲゴサシスセソザジズゼゾタチツテトダヂヅデドナニヌネノハヒフヘホバビブベボパピプペポマミムメモヤユヨラリルレロワヰヱヲンヴ",
                   ("a i u e o ka ki ku ke ko ga gi gu ge go sa shi su se so za ji zu ze zo ta chi tsu te to da ji zu de do "
                    "na ni nu ne no ha hi fu he ho ba bi bu be bo pa pi pu pe po ma mi mu me mo ya yu yo ra ri ru re ro wa i e o n vu").split()))
_SMALL_Y = {"ャ": "a", "ュ": "u", "ョ": "o"}
_SMALL_V = dict(zip("ァィゥェォヮ", "aiueoa"))


def romaji(kana):
    """Hiragana/katakana -> Hepburn as sung: きゃ kya, ファ fa, っ doubles the next consonant, ー holds the vowel."""
    out, double = [], False
    for c in unicodedata.normalize("NFKC", kana):
        if "ぁ" <= c <= "ゖ":
            c = chr(ord(c) + 0x60)
        prev = out[-1] if out else ""
        if c == "ッ":
            double = True
            continue
        if c == "ー":
            if prev[-1:] in tuple("aiueo"):
                out.append(prev[-1])
            continue
        if c in _SMALL_Y and prev.endswith("i"):
            out[-1] = prev[:-1] + ("" if prev.endswith(("shi", "chi", "ji")) else "y") + _SMALL_Y[c]
            continue
        if c in _SMALL_V and len(prev) > 1:
            out[-1] = prev[:-1] + _SMALL_V[c]
            continue
        if c == "ァ" or c in _SMALL_V or c in _SMALL_Y:
            r = _SMALL_V.get(c) or "y" + _SMALL_Y[c]
            if prev == "u" and c in _SMALL_V:  # ウィ wi
                out[-1], r = "w", r
        else:
            r = _ROMAJI.get(c, "")
        if double and r[:1] not in ("", "a", "i", "u", "e", "o", "n"):
            r = ("t" if r.startswith("ch") else r[0]) + r
        double = False
        out.append(r)
    return "".join(out)


def is_japanese(texts):
    """A Japanese song: several lines with kana. One quoted line in an English song or a stray の in a Chinese text is not."""
    n = sum(1 for t in texts if len(_KANA.findall(t)) >= 2)
    return n >= max(2, 0.1 * len(texts))


_READER = []  # [tokenizer or None], filled at the first Japanese song


def japanese_reader():
    if not _READER:
        try:
            from janome.tokenizer import Tokenizer
            _READER.append(Tokenizer())
        except Exception as e:
            print("Japanisch: janome fehlt (%s), japanische Lieder wie bisher" % e, file=sys.stderr)
            _READER.append(None)
    return _READER[0]


def readable(texts):
    """Can the aligner read these lyrics at all?"""
    return latin_share(" ".join(texts)) >= MIN_LATIN_SHARE or (is_japanese(texts) and japanese_reader() is not None)


def japanese_units(text, reader):
    """One line -> [(unit, latin spelling)]: words with their particles/endings, every character of the line in order (only
    white space between units). None when a kanji has no reading: the line then keeps its line time."""
    out = []
    for chunk in text.split():
        units = []
        head, lead = "", ""  # opening bracket or prefix (and its sound) waiting for the next word
        for i, part in enumerate(_JA.split(chunk)):
            if not part:
                continue
            if not i % 2:  # Latin words, digits, punctuation
                if any(c.isalnum() for c in part):
                    units.append([head + part, lead + latin_fold(part)])
                    head = lead = ""
                elif units and not head and part[0] not in "(（[「『【〈《“\"":
                    units[-1][0] += part
                else:
                    head += part
                continue
            tokens = list(reader.tokenize(part))
            if "".join(t.surface for t in tokens) != part:
                return None
            for t in tokens:
                pos = t.part_of_speech.split(",")
                said = t.phonetic if pos[0] == "助詞" else t.reading  # particles: は is said wa, へ e
                if said in ("", "*"):
                    if _KANJI.search(t.surface):
                        return None
                    said = t.surface
                said = romaji(said)
                glue = pos[0] in ("助詞", "助動詞") or pos[1:2] in (["接尾"], ["非自立"]) or t.surface[0] in "ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮー"
                if pos[0] == "接頭詞":
                    head, lead = head + t.surface, lead + said
                elif glue and units and not head:
                    units[-1][0] += t.surface
                    units[-1][1] += said
                else:
                    units.append([head + t.surface, lead + said])
                    head = lead = ""
        if head:  # a closing rest: stays with the last word
            if units:
                units[-1][0] += head
                units[-1][1] += lead
            else:
                units.append([head, lead])
        out += [(u, r) for u, r in units]
    return out


def line_units(lines, vocab, rom):
    """Per line: (units, token ids per unit, why the line cannot be aligned or None)."""
    ja = is_japanese([l["text"] for l in lines])
    reader = japanese_reader() if ja else None
    twins = set()  # translation / romanisation lines on the same stamp: only the Japanese one is sung along
    if reader:
        kana = {round(l["t"], 2) for l in lines if l["t"] is not None and _KANA.search(l["text"])}
        sung = set()
        for i, l in enumerate(lines):
            if l["t"] is None or round(l["t"], 2) not in kana:
                continue
            first = next(j for j, x in enumerate(lines) if x["t"] is not None and round(x["t"], 2) == round(l["t"], 2) and _KANA.search(x["text"]))
            if i != first:
                twins.add(i)
    out = []
    for i, ln in enumerate(lines):
        if i in twins:
            out.append(([], [], "uebersetzung"))
            continue
        if reader:
            pairs = japanese_units(ln["text"], reader)
            if pairs is None:
                out.append(([], [], "keine-lesung"))
                continue
            units = [u for u, _ in pairs]
            toks = [[vocab[c] for c in r if c in vocab] for _, r in pairs]
        else:
            units = split_units(ln["text"])
            toks = [tokens_for(u, rom, vocab) for u in units]
        out.append((units, toks, None))
    return out


def fill_units(units, per_unit, ws):
    """Every unit of the line stays in the output. Units without tokens (digits, '&', unromanisable) borrow timing:
    start/end = end of the previous word (or start of the next one at the line start), confidence None.
    ws = timings of the units that HAVE tokens, in order."""
    out, it = [], iter(ws)
    for u, n in zip(units, per_unit):
        if n:
            w = next(it)
            out.append({"w": u, "s": round(w["s"], 3), "e": round(w["e"], 3), "c": round(w["c"], 3)})
        else:
            out.append({"w": u, "s": None, "e": None, "c": None})
    for i, w in enumerate(out):
        if w["s"] is None:
            prev = next((o["e"] for o in reversed(out[:i]) if o["e"] is not None), None)
            nxt = next((o["s"] for o in out[i + 1:] if o["s"] is not None), None)
            t = prev if prev is not None else nxt
            w["s"] = w["e"] = t
    return out


def gaps(text, units):
    """White space in front of each unit, as the line has it (Japanese words follow each other without any)."""
    out, pos = [], 0
    for u in units:
        i = text.find(u, pos)
        if i < 0:
            return [""] + [" "] * (len(units) - 1)
        out.append(text[pos:i])
        pos = i + len(u)
    return out


def to_elrc(lines):
    """Lines with words -> enhanced LRC text. Fallback lines are plain line-level."""
    out = []
    for ln in lines:
        if ln.get("words"):
            ws = [w["w"] for w in ln["words"]]
            sep = gaps(ln.get("text") or " ".join(ws), ws)
            body = "".join("%s%s%s" % (g, fmt_t(w["s"], "<>"), w["w"]) for g, w in zip(sep, ln["words"]))
            end = "" if _JA.search(ws[-1]) else " "
            out.append("%s%s%s%s" % (fmt_t(ln["t"]), body, end, fmt_t(ln["words"][-1]["e"], "<>")))
        elif ln["t"] is not None:
            out.append("%s%s" % (fmt_t(ln["t"]), ln["text"]))
        else:
            out.append(ln["text"])
    return "\n".join(out) + "\n"


def compare_words(ref_lines, got_lines, tol=1.2):
    """Start-time errors (seconds, signed got-ref) of words matched between reference and result.
    One-to-one: every reference line is used at most once (repeated lines would otherwise give fake errors); a result
    line matches the unused reference line of the same normalised text whose start is closest and within tol.
    The edition offset (median line-start difference) is removed first; if it is large, the median word error too."""
    got = [l for l in got_lines if l.get("t") is not None]
    if not ref_lines or not got:
        return []
    diffs = [min((l["t"] - x["t"] for l in got), key=abs) for x in ref_lines]
    diffs.sort()
    off = diffs[len(diffs) // 2]
    errs, used = [], set()
    for l in got:
        if not l.get("words"):
            continue
        cand = [(abs(l["t"] - off - x["t"]), i) for i, x in enumerate(ref_lines) if i not in used and abs(l["t"] - off - x["t"]) < tol]
        if not cand:
            continue
        i = min(cand)[1]
        rw = [(norm_word(w["w"]), w["s"]) for w in ref_lines[i]["words"] if norm_word(w["w"])]
        gw = [(norm_word(w["w"]), w["s"]) for w in l["words"] if norm_word(w["w"])]
        if [k for k, _ in rw] != [k for k, _ in gw]:
            continue
        used.add(i)
        errs += [q - p for (_, p), (_, q) in zip(rw, gw)]
    if errs and abs(off) > 0.2:
        m = sorted(errs)[len(errs) // 2]
        errs = [e - m for e in errs]
    return errs


def percentile(xs, q):
    """Like numpy.percentile (linear interpolation), q in 0..100."""
    a = sorted(xs)
    if not a:
        return 0.0
    k = (len(a) - 1) * q / 100.0
    f = int(math.floor(k))
    c = min(f + 1, len(a) - 1)
    return a[f] + (a[c] - a[f]) * (k - f)


_LIVE = re.compile(r"\b(?:unplugged|in concert)\b|(?:^|[\s(\[-])live\s*(?:$|[)\]]|(?:at|in|from|on|version|session|sessions|recording|performance|album|tour)\b)")


def is_live(*names):
    """Title/album marked live: 'unplugged', 'in concert', or 'live' as a mark ('(Live)', '- Live in Mexico City', 'Live at ...').
    A song merely called 'Live Forever' is not live."""
    return any(n and _LIVE.search(n.lower()) for n in names)


def latin_share(text):
    """Share of letters the aligner can read (Latin or Arabic script, see _TRANSLIT) among all letters."""
    let = [c for c in text if c.isalpha()]
    if not let:
        return 0.0
    return sum(1 for c in let if ord(c) < 0x250 or is_arabic(c) or unicodedata.name(c, "").startswith("LATIN")) / len(let)


def median_conf(res):
    c = sorted(l["conf"] for l in res if l["src"] == "words")
    return percentile(c, 50)


def control_ratio(res, lines, align):
    """Counter-check: the same lines with their texts rotated onto other times. align(lines) -> result lines. About 1 means
    the confidences say nothing about this text."""
    lines = [l for l, r in zip(lines, res) if r.get("why") != "uebersetzung"]
    n, control = len(lines), 0.0
    for part in (0.5, 0.3):
        k = max(1, int(n * part))
        control = max(control, median_conf(align([dict(l, text=lines[(i + k) % n]["text"]) for i, l in enumerate(lines)])))
    return median_conf(res) / max(control, 1e-6)


def judge_song(res, live=False):
    """Whole-song rejection on the result lines (those carry 'off' = first word start - line time when accepted).
    Returns (ok, reason). Rejected songs stay line-timed."""
    if live:
        return False, "live-aufnahme"
    acc = [l for l in res if l["src"] == "words"]
    ratio = next((l["ratio"] for l in res if "ratio" in l), None)  # set for Japanese songs (compute_song)
    res = [l for l in res if l.get("why") != "uebersetzung"]  # a translation under each line is nothing that could be sung
    if len(acc) < MIN_ACCEPTED_LINES:
        return False, "zu-wenige-zeilen %d" % len(acc)
    if len(acc) < MIN_ACCEPTED_SHARE * len(res):
        return False, "zu-wenig-anteil %d/%d" % (len(acc), len(res))
    off = [l["off"] for l in acc]
    iqr = percentile(off, 75) - percentile(off, 25)
    if iqr > MAX_OFFSET_IQR:
        return False, "streuung %.2f" % iqr
    if ratio is not None and ratio < JA_MIN_RATIO:
        return False, "gegenprobe %.2f" % ratio
    return True, ""


def clip_line(words, prev_last):
    """Output rule across lines. words = this line's [{"s","e",..}] (modified); prev_last = last word dict of the previous
    accepted line (its "e" is clamped). No word starts before prev_last end - OVERLAP_SLACK; starts stay monotonic and
    the previous line's last word ends at the latest where this line starts."""
    if prev_last is None:
        return
    cur = max(prev_last["e"] - OVERLAP_SLACK, prev_last["s"])
    for w in words:
        if w["s"] < cur:
            w["s"] = round(cur, 3)
        if w["e"] < w["s"]:
            w["e"] = w["s"]
        cur = w["s"]
    if prev_last["e"] > words[0]["s"]:
        prev_last["e"] = max(prev_last["s"], words[0]["s"])


def stats(errs, total=None):
    if not errs:
        return {"n": 0, "coverage": 0.0 if total else None}
    a = sorted(abs(e) for e in errs)
    med = a[len(a) // 2] if len(a) % 2 else (a[len(a) // 2 - 1] + a[len(a) // 2]) / 2
    sg = sorted(errs)
    return {"n": len(errs), "coverage": round(len(errs) / total, 3) if total else None, "median_abs": round(med, 3), "within_0.2": round(sum(1 for x in a if x <= 0.2 + 1e-9) / len(a), 3),
            "within_0.5": round(sum(1 for x in a if x <= 0.5 + 1e-9) / len(a), 3), "median_signed": round(sg[len(sg) // 2], 3)}


def ref_sanity(ref_lines):
    """Is the old stamp data itself usable as a reference? Share of monotonic lines, plausible word lengths."""
    if not ref_lines:
        return {"lines": 0, "ok": False}
    mono = 0
    durs = []
    for l in ref_lines:
        w = l["words"]
        if all(b["s"] >= a["s"] for a, b in zip(w, w[1:])):
            mono += 1
        durs += [x["e"] - x["s"] for x in w if x["e"] is not None]
    durs.sort()
    med = durs[len(durs) // 2] if durs else 0
    first_ok = sum(1 for l in ref_lines if abs(l["words"][0]["s"] - l["t"]) < 1.5) / len(ref_lines)
    return {"lines": len(ref_lines), "monotonic": round(mono / len(ref_lines), 2), "median_word_s": round(med, 2),
            "first_word_near_line": round(first_ok, 2), "ok": mono / len(ref_lines) > 0.9 and 0.05 < med < 2.0 and first_ok > 0.8}


def read_pilot(path):
    """Pilot list: 'relative/path.flac<TAB>group<TAB>note' ; '#' comments. Returns [(rel, group)]."""
    out = []
    if not path:
        return out
    for ln in open(path, encoding="utf-8"):
        ln = ln.rstrip("\n")
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        p = ln.split("\t")
        out.append((p[0].strip(), p[1].strip() if len(p) > 1 else ""))
    return out


# ============================================================ heavy parts (lazy)

def _ffmpeg():
    for c in (os.environ.get("FFMPEG"),):
        if c and os.path.exists(c):
            return c
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    import shutil
    f = shutil.which("ffmpeg")
    if f:
        return f
    sys.exit("ffmpeg not found (set FFMPEG=/path/to/ffmpeg)")


def load_audio(path, sr, channels):
    import numpy as np
    cmd = [_ffmpeg(), "-v", "error", "-nostdin", "-i", path, "-vn", "-ac", str(channels), "-ar", str(sr), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("ffmpeg failed: " + r.stderr.decode("utf8", "replace")[-200:])
    a = np.frombuffer(r.stdout, dtype=np.float32)
    return a.reshape(-1, channels).T  # channels x samples, a view: no second copy of a long song


class MdxStft:
    """numpy twin of UVR's STFT (uvr_lib_v5/stft.py): center=True reflect padding, periodic Hann, and the plane order
    [L_re, L_im, R_re, R_im] (channel-interleaved), keeping the first dim_f bins."""

    def __init__(self, n_fft, hop, dim_f):
        import numpy as np
        self.np, self.n, self.h, self.dim_f = np, n_fft, hop, dim_f
        self.win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n_fft) / n_fft)).astype(np.float32)  # periodic hann

    def stft(self, x):  # x: 2 x N -> 4 x dim_f x frames
        np, n, h = self.np, self.n, self.h
        xp = np.pad(x, ((0, 0), (n // 2, n // 2)), mode="reflect")
        frames = 1 + (xp.shape[1] - n) // h
        idx = np.arange(n)[None, :] + h * np.arange(frames)[:, None]
        spec = np.fft.rfft(xp[:, idx] * self.win, axis=-1).transpose(0, 2, 1)  # 2 x bins x frames
        z = np.stack([spec[0].real, spec[0].imag, spec[1].real, spec[1].imag])
        return z[:, :self.dim_f, :].astype(np.float32)

    def istft(self, z, length):  # z: 4 x dim_f x frames -> 2 x length
        np, n, h = self.np, self.n, self.h
        full = np.zeros((4, n // 2 + 1, z.shape[2]), np.float32)
        full[:, :self.dim_f] = z
        cplx = np.stack([full[0] + 1j * full[1], full[2] + 1j * full[3]]).transpose(0, 2, 1)  # 2 x frames x bins
        fr = np.fft.irfft(cplx, n=n, axis=-1) * self.win
        out = np.zeros((2, h * (fr.shape[1] - 1) + n), np.float32)
        norm = np.zeros(out.shape[1], np.float32)
        for i in range(fr.shape[1]):
            out[:, i * h:i * h + n] += fr[:, i]
            norm[i * h:i * h + n] += self.win ** 2
        out /= np.maximum(norm, 1e-8)
        return out[:, n // 2:n // 2 + length]


class Separator:
    """MDX-Net vocal separation with the ONNX model (UVR Kim_Vocal_2 / Voc_FT), numpy STFT, no torch."""
    HOP = 1024

    def __init__(self, model_path, threads):
        import numpy as np, onnxruntime as ort
        self.np = np
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.enable_cpu_mem_arena = False  # the arena keeps every peak allocation for the life of the session
        so.enable_mem_pattern = False
        self.sess = ort.InferenceSession(model_path, so, providers=["CPUExecutionProvider"])
        shape = self.sess.get_inputs()[0].shape  # [1, 4, dim_f, dim_t]
        self.dim_f, self.dim_t = int(shape[2]), int(shape[3])
        self.n_fft = int(os.environ.get("MDX_NFFT", 7680))   # Kim_Vocal_2 / Voc_FT: 7680 with dim_f 3072 (check at pilot)
        self.compensate = float(os.environ.get("MDX_COMP", 1.009))
        self.in_name = self.sess.get_inputs()[0].name
        self.tf = MdxStft(self.n_fft, self.HOP, self.dim_f)
        self._stft, self._istft = self.tf.stft, self.tf.istft

    def vocals(self, stereo, both=False):
        """stereo: 2 x N float32 at 44.1 kHz -> vocal stem, MONO (mean of both channels; both=True: 2 x N), length N.
        Streams chunk by chunk: no padded copy of the song, only the mono result is kept."""
        np = self.np
        n_samples = stereo.shape[1]
        chunk = self.HOP * (self.dim_t - 1)
        trim = self.n_fft // 2
        gen = chunk - 2 * trim
        pad = gen - (n_samples % gen)
        total = trim + n_samples + pad + trim  # length of the virtual padded mix
        out = np.zeros((2, n_samples) if both else n_samples, np.float32)
        pos = 0
        for i in range(0, total - 2 * trim, gen):
            seg = np.zeros((2, chunk), np.float32)
            a, b = i - trim, i - trim + chunk  # this chunk in song coordinates
            lo, hi = max(a, 0), min(b, n_samples)
            if hi > lo:
                seg[:, lo - a:hi - a] = stereo[:, lo:hi]
            z = self._stft(seg)[None]
            y = self.sess.run(None, {self.in_name: z})[0][0]
            part = self._istft(y, chunk)[:, trim:chunk - trim]
            part = part if both else part.mean(0)
            k = min(part.shape[-1], n_samples - pos)
            if k > 0:
                out[..., pos:pos + k] = part[..., :k]
            pos += gen
        return out * np.float32(self.compensate)


class Emitter:
    """MMS-300m forced-aligner (ONNX) -> log-probs per 20 ms frame for a whole 16 kHz mono track."""

    def __init__(self, model_path, vocab_path, threads):
        import numpy as np, onnxruntime as ort
        self.np = np
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.enable_cpu_mem_arena = False
        so.enable_mem_pattern = False
        self.sess = ort.InferenceSession(model_path, so, providers=["CPUExecutionProvider"])
        self.in_name = self.sess.get_inputs()[0].name
        self.vocab = json.load(open(vocab_path, encoding="utf-8"))
        self.blank = self.vocab.get("<blank>", self.vocab.get("<pad>", 0))
        self.bar = self.vocab.get("|")  # wav2vec2 word delimiter: our forced path has none, so it counts as blank
        self.single = {k.lower(): v for k, v in self.vocab.items() if len(k) == 1 and k != "|"}

    def emissions(self, wav, chunk_s=30.0, overlap_s=2.0):
        np = self.np
        sr = 16000
        n = len(wav)
        step = int((chunk_s - overlap_s) * sr)
        size = int(chunk_s * sr)
        total_frames = (n - 400) // 320 + 1
        res = np.zeros((total_frames, len(self.vocab)), np.float32)
        have = np.zeros(total_frames, bool)
        pos = 0
        while pos < n:
            seg = wav[pos:pos + size]
            if len(seg) < 3200:
                break
            seg = (seg - seg.mean()) / math.sqrt(seg.var() + 1e-7)
            lo = self.sess.run(None, {self.in_name: seg[None].astype(np.float32)})[0][0]
            lo = lo - lo.max(-1, keepdims=True)
            lp = lo - np.log(np.exp(lo).sum(-1, keepdims=True))
            f0 = pos // 320
            cut = 0 if pos == 0 else int(overlap_s * 50 / 2)  # drop the first half of the overlap (edge effects)
            f1 = min(f0 + len(lp), total_frames)
            res[f0 + cut:f1] = lp[cut:f1 - f0]
            have[f0 + cut:f1] = True
            if pos + size >= n:
                break
            pos += step
        if self.bar is not None:
            res[:, self.blank] = np.logaddexp(res[:, self.blank], res[:, self.bar])
            res[:, self.bar] = -1e4
        return res


def romanizer():
    """Latin scripts need no romaniser (latin_fold does ä->a, ß->ss ...). uroman only when LYRICALIGN_UROMAN=1 (non-Latin tests)."""
    if not os.environ.get("LYRICALIGN_UROMAN"):
        return None
    try:
        from uroman import Uroman
        u = Uroman()
        return lambda s: u.romanize_string(s)
    except Exception as e:
        print("warning: uroman missing:", e, file=sys.stderr)
        return None


def align_lines(lines, emis, blank, vocab, duration, rom):
    """Per line forced alignment inside its window. Returns result lines."""
    wins = line_windows(lines, duration)
    res, prev_last = [], None
    for ln, win, (units, tks, why) in zip(lines, wins, line_units(lines, vocab, rom)):
        entry = {"t": ln["t"], "text": ln["text"], "src": "line", "conf": None, "words": None}
        res.append(entry)
        toks = [x for tk in tks for x in tk]
        per_unit = [len(tk) for tk in tks]
        counts = [n for n in per_unit if n]
        if not toks or win is None:
            entry["why"] = why or ("no-tokens" if not toks else "no-time")
            continue
        f0, f1 = int(win[0] / FRAME), min(int(win[1] / FRAME) + 1, len(emis))
        sub = emis[f0:f1]
        path = viterbi_ctc(sub, toks, blank)
        if path is None:
            entry["why"] = "window-too-short"
            continue
        ws = words_from_path(path, sub, toks, counts, f0)
        ok, why = judge_line(ws, ln["t"], win[0], win[1])
        if not ok:
            entry["why"] = why
            continue
        full = fill_units(units, per_unit, ws)
        entry["off"] = round(ws[0]["s"] - ln["t"], 3)
        clip_line(full, prev_last)
        entry["src"] = "words"
        entry["conf"] = round(sum(w["c"] for w in ws) / len(ws), 3)
        entry["words"] = full
        prev_last = full[-1]
    return res


def viterbi_band(lp, ext, blank, lo, hi, clo, chi):
    """CTC Viterbi (numpy) where state s may only be used in frames lo[s]..hi[s] and pays PRIOR_COST per second outside
    clo[s]..chi[s]. lp: T x V log-probs, ext: labels with blank at even positions. Returns state per frame or None."""
    import numpy as np
    T, S = lp.shape[0], len(ext)
    NEG = np.float32(-1e30)
    extn = np.array(ext)
    skip_ok = np.array([i >= 2 and ext[i] != blank and ext[i] != ext[i - 2] for i in range(S)])
    lo, hi = np.asarray(lo), np.asarray(hi)
    clo, chi = np.asarray(clo, np.float32), np.asarray(chi, np.float32)
    cost = np.float32(PRIOR_COST * FRAME)
    prev = np.full(S, NEG, np.float32)
    prev[0] = lp[0, ext[0]]
    if S > 1 and lo[1] <= 0:
        prev[1] = lp[0, ext[1]]
    bp = np.zeros((T, S), np.int8)
    for t in range(1, T):
        c1 = np.concatenate(([NEG], prev[:-1]))
        c2 = np.where(skip_ok, np.concatenate(([NEG, NEG], prev[:-2])), NEG)
        st = np.stack([prev, c1, c2])
        bp[t] = st.argmax(0)
        prev = st.max(0) + lp[t, extn] - np.maximum(0, np.maximum(clo - t, t - chi)) * cost
        prev[(lo > t) | (hi < t)] = NEG
    end = S - 1 if S == 1 or prev[S - 1] >= prev[S - 2] else S - 2
    if prev[end] < -1e29:
        return None
    path = [0] * T
    s = end
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(bp[t, s])
    return path


def align_song(lines, emis, blank, vocab, duration, rom):
    """Whole-song forced alignment: STAR line1 STAR line2 ... STAR, each line's tokens banded around its LRC time.
    Lines float a little (offset or sloppy LRC), never swap, and stray vocals go to the wildcard. Same result form as align_lines."""
    import numpy as np
    emis = np.asarray(emis, np.float32)
    T, V = emis.shape
    res, items = [], []
    split = line_units(lines, vocab, rom)
    for i, ln in enumerate(lines):
        entry = {"t": ln["t"], "text": ln["text"], "src": "line", "conf": None, "words": None}
        res.append(entry)
        units, per_unit, why = split[i]
        toks = [x for tk in per_unit for x in tk]
        if not toks or ln["t"] is None:
            entry["why"] = why or ("no-tokens" if not toks else "no-time")
            continue
        nxt = next((l["t"] for l in lines[i + 1:] if l["t"] is not None and l["t"] > ln["t"] + 0.05), None)
        end = nxt if nxt is not None else ln["t"] + LAST_LINE_SPAN
        items.append((i, units, [len(x) for x in per_unit], toks, ln["t"] - BAND, end + BAND, ln["t"] - PRE, end + POST))
    S = 2 * (sum(len(x[3]) for x in items) + len(items) + 1) + 1
    if not items or T * S > MAX_CELLS:
        return res if not items else align_lines(lines, emis, blank, vocab, duration, rom)
    lp = np.concatenate([emis, np.full((T, 1), STAR_LP, np.float32)], 1)
    FAR = 1e9
    ext, lo, hi, clo, chi, owner = [blank, V], [0, 0], [T, T], [-FAR, -FAR], [FAR, FAR], [None, None]
    for n, (i, units, counts, toks, a, b, ca, cb) in enumerate(items):
        for k, tk in enumerate(toks):
            ext += [blank, tk]
            lo += [0, max(0, int(a / FRAME))]
            hi += [T, min(T, int(b / FRAME) + 1)]
            clo += [-FAR, ca / FRAME]
            chi += [FAR, cb / FRAME]
            owner += [None, (n, k)]
        ext += [blank, V]
        lo += [0, 0]
        hi += [T, T]
        clo += [-FAR, -FAR]
        chi += [FAR, FAR]
        owner += [None, None]
    ext.append(blank)
    lo.append(0)
    hi.append(T)
    clo.append(-FAR)
    chi.append(FAR)
    owner.append(None)
    path = viterbi_band(lp, ext, blank, lo, hi, clo, chi)
    if path is None:
        return align_lines(lines, emis, blank, vocab, duration, rom)
    first, last, probs = {}, {}, {}
    for t, s in enumerate(path):
        o = owner[s]
        if o is None:
            continue
        first.setdefault(o, t)
        last[o] = t
        probs.setdefault(o, []).append(math.exp(lp[t, ext[s]]))
    prev_last = None
    for n, (i, units, counts, toks, a, b, ca, cb) in enumerate(items):
        entry, k0, ws = res[i], 0, []
        for c in counts:
            if not c:
                continue
            ks = [(n, k) for k in range(k0, k0 + c)]
            k0 += c
            ps = [sum(probs[k]) / len(probs[k]) for k in ks if k in probs]
            ws.append({"s": first[ks[0]] * FRAME, "e": (last[ks[-1]] + 1) * FRAME, "c": sum(ps) / len(ps) if ps else 0.0}
                      if ks[0] in first else None)
        ok, why = judge_line(ws, lines[i]["t"], a, b)
        if ok and any(y["s"] - x["e"] > MAX_GAP for x, y in zip(ws, ws[1:])):
            ok, why = False, "gap"
        if not ok:
            entry["why"] = why
            continue
        full = fill_units(units, counts, ws)
        entry["off"] = round(ws[0]["s"] - lines[i]["t"], 3)
        clip_line(full, prev_last)
        entry.update(src="words", conf=round(sum(w["c"] for w in ws) / len(ws), 3), words=full)
        prev_last = full[-1]
    offs = sorted(l["off"] for l in res if l["src"] == "words")
    if len(offs) >= MIN_ACCEPTED_LINES:  # a line far off the song's usual offset was most likely put on the wrong singing
        med = offs[len(offs) // 2]
        for n, (i, units, counts, toks, a, b, ca, cb) in enumerate(items):
            l = res[i]
            if l["src"] == "words" and abs(l["off"] - med) > MAX_LINE_OUTLIER:
                w0 = max(0.0, lines[i]["t"] + med - REALIGN)
                w1 = cb - POST + med + REALIGN
                f0, f1 = int(w0 / FRAME), min(int(w1 / FRAME) + 1, T)
                p2 = viterbi_ctc(emis[f0:f1], toks, blank)
                ws = words_from_path(p2, emis[f0:f1], toks, [c for c in counts if c], f0) if p2 else None
                pw = next((x["words"][-1]["e"] for x in reversed(res[:i]) if x["src"] == "words"), 0.0)
                nw = next((x["words"][0]["s"] for x in res[i + 1:] if x["src"] == "words"), 1e9)
                if ws and judge_line(ws, lines[i]["t"], w0, w1)[0] and abs(ws[0]["s"] - lines[i]["t"] - med) <= MAX_LINE_OUTLIER \
                        and ws[0]["s"] >= pw - OVERLAP_SLACK and ws[-1]["e"] <= nw + OVERLAP_SLACK:  # never cross a neighbour
                    l.update(words=fill_units(units, counts, ws), off=round(ws[0]["s"] - lines[i]["t"], 3),
                             conf=round(sum(w["c"] for w in ws) / len(ws), 3))
                else:
                    l.update(src="line", words=None, conf=None, why="ausreisser")
    return res


def reject_song(res, why):
    """The whole song stays line-timed."""
    for l in res:
        if l["src"] == "words":
            l["why"] = "song:" + why
        l["src"], l["words"], l["conf"] = "line", None, None
    return res


def public_doc(rel, res, lrc_sig):
    """Served/stored form: {"version":1,"audio":..,"lines":[{"t","text","words":[{"w","s","e"}]|null}]} (+ the lrc signature)."""
    lines = []
    for l in res:
        w = [{"w": x["w"], "s": round(x["s"], 3), "e": round(x["e"], 3)} for x in l["words"]] if l.get("words") else None
        lines.append({"t": l["t"], "text": l["text"], "words": w})
    return {"version": 1, "audio": rel, "lrc": {"size": lrc_sig[0], "mtime_ns": lrc_sig[1]}, "lines": lines}


def find_lyrics(audio_path):
    stem = os.path.splitext(audio_path)[0]
    for ext in (".lrc", ".LRC", ".txt"):
        if os.path.exists(stem + ext):
            return open(stem + ext, encoding="utf-8", errors="replace").read()
    try:
        import mutagen
        f = mutagen.File(audio_path, easy=False)
        if f is not None:
            for k in ("LYRICS", "UNSYNCEDLYRICS", "\xa9lyr"):
                v = f.tags.get(k) if f.tags else None
                if v:
                    return str(v[0])
    except Exception:
        pass
    return None


def free_memory():
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)  # glibc: give freed arenas back to the OS
    except Exception:
        pass


def peak_mb():
    """Peak resident memory of this process (MB), -1 if unknown."""
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    except ImportError:
        pass
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        k.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        pm = PMC()
        pm.cb = ctypes.sizeof(pm)
        if psapi.GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(pm), pm.cb):
            return pm.PeakWorkingSetSize // (1024 * 1024)
    except Exception:
        pass
    return -1


def lower_priority(nice=19):
    """posix: os.nice(nice); Windows: BELOW_NORMAL priority class."""
    try:
        if os.name == "nt":
            import ctypes
            h = ctypes.windll.kernel32.GetCurrentProcess()
            ctypes.windll.kernel32.SetPriorityClass(h, 0x4000)
        else:
            os.nice(nice)
    except Exception:
        pass


LANG_MODELS = {"en": ("en.onnx", "en_vocab.json", -0.04)}  # language -> (aligner, vocab, word shift s); measured 16.12.2026
_EN = set("the you and i me my your it is to a in on that what don't i'm be we all so love oh baby like know".split())
_DE = set("ich du und der die das nicht ist ein eine mich dich mir dir wir sie es auf mit für was wie noch so zu".split())


def song_lang(text):
    """'en' / 'de' when the lyric's common words clearly say so, else '?'."""
    ws = re.findall(r"[a-zäöüß']+", text.lower().replace("’", "'"))
    e, d = sum(w in _EN for w in ws), sum(w in _DE for w in ws)
    return "en" if e > 1.5 * d and e >= 5 else "de" if d > 1.5 * e and d >= 5 else "?"


def pick_aligner(models, text, japanese=False):
    """(aligner, vocab, word shift): the language's own large model when its files are there, else the default one."""
    d, m = os.path.dirname(models[1]), None if japanese else LANG_MODELS.get(song_lang(text))  # English lines in a Japanese song: still MMS
    if m and all(os.path.exists(os.path.join(d, f)) for f in m[:2]):
        return os.path.join(d, m[0]), os.path.join(d, m[1]), m[2]
    return models[1], models[2], 0.0


def shift_words(res, sec):
    """Move every word stamp (and the line offset) by sec: a model's measured constant lateness."""
    for l in res:
        for w in l.get("words") or []:
            for k in ("s", "e"):
                if w.get(k) is not None:
                    w[k] = round(max(0.0, w[k] + sec), 3)
        if "off" in l:
            l["off"] = round(l["off"] + sec, 3)


def cap_arabic(res):
    for l in res:
        for w in l.get("words") or []:
            if any(map(is_arabic, w["w"])) or _JA.search(w["w"]):
                w["e"] = min(w["e"], w["s"] + MAX_ARABIC_WORD)


def compute_song(path, lines, models, threads, rom=None, save_emis=None, rel=""):
    """audio + parsed lrc lines -> (result lines, duration, timings). Models are opened for this song only and released after it
    (no arena, no session kept: memory stays at one song's working set). models = (separator.onnx, aligner.onnx, vocab.json)."""
    t0 = time.time()
    st = load_audio(path, 44100, 2)
    dur = st.shape[1] / 44100.0
    t1 = time.time()
    sep = Separator(models[0], threads)
    voc = sep.vocals(st)
    del sep, st
    free_memory()
    t2 = time.time()
    wav16 = _resample(voc, 44100, 16000)
    del voc
    aligner, vocab, shift = pick_aligner(models, " ".join(l["text"] for l in lines), is_japanese([l["text"] for l in lines]))
    em = Emitter(aligner, vocab, threads)
    emis = em.emissions(wav16)
    blank, single = em.blank, em.single
    del em, wav16
    free_memory()
    if save_emis:  # tuning: try thresholds again without separating and emitting anew
        import hashlib
        os.makedirs(save_emis, exist_ok=True)
        __import__("numpy").save(os.path.join(save_emis, hashlib.sha1(rel.encode()).hexdigest()[:12]), emis.astype("float16"))
    t3 = time.time()
    res = align_song(lines, emis, blank, single, dur, rom)
    texts = [l["text"] for l in lines]
    if res and is_japanese(texts) and japanese_reader():
        res[0]["ratio"] = round(control_ratio(res, lines, lambda x: align_song(x, emis, blank, single, dur, rom)), 3)
    shift_words(res, shift)
    cap_arabic(res)
    t4 = time.time()
    return res, dur, {"load": t1 - t0, "sep": t2 - t1, "emis": t3 - t2, "align": t4 - t3, "total": t4 - t0}


def process_song(rel, root, out, models, rom, threads, log):
    """Pilot mode (full result incl. confidences, elrc)."""
    path = os.path.join(root, rel)
    text = find_lyrics(path)
    if not text:
        return {"status": "no-lyrics"}
    lines = parse_lrc(text)
    if not lines:
        return {"status": "no-lyrics"}
    if not any(l["t"] is not None for l in lines):
        return {"status": "unsynced-skipped"}
    if not readable([l["text"] for l in lines]):
        return {"status": "non-latin-skipped"}
    res, dur, tm = compute_song(path, lines, models, threads, rom, os.environ.get("SAVE_EMIS"), rel)
    ok, why = judge_song(res, is_live(os.path.splitext(os.path.basename(rel))[0], os.path.basename(os.path.dirname(rel))))
    if not ok:
        reject_song(res, why)
    n_w = sum(1 for l in res if l["src"] == "words")
    doc = {"version": 1, "audio": rel, "duration": round(dur, 2), "lines": res, "song": "ok" if ok else why,
           "stats": {"lines": len(res), "aligned": n_w}}
    base = os.path.join(out, "words", os.path.splitext(rel)[0])
    os.makedirs(os.path.dirname(base), exist_ok=True)
    json.dump(doc, open(base + ".words.json", "w", encoding="utf-8"), ensure_ascii=False)
    open(base + ".elrc", "w", encoding="utf-8").write(to_elrc(res))
    log.write("%s | dur %.0fs | load %.1f sep %.1f emis %.1f align %.1f | total %.1fs rtf %.2f | lines %d/%d aligned | peak RSS %d MB\n" % (
        rel, dur, tm["load"], tm["sep"], tm["emis"], tm["align"], tm["total"], tm["total"] / max(dur, 1), n_w, len(res), peak_mb()))
    log.flush()
    return {"status": "ok" if ok else "rejected", "why": why, "aligned": n_w, "lines": len(res), "secs": round(tm["total"], 1)}


def _resample(x, a, b):
    """mono float32 x at a Hz -> b Hz through ffmpeg's resampler (good filter, no scipy)."""
    import numpy as np
    cmd = [_ffmpeg(), "-v", "error", "-nostdin", "-f", "f32le", "-ar", str(a), "-ac", "1", "-i", "-", "-ar", str(b), "-f", "f32le", "-"]
    r = subprocess.run(cmd, input=np.ascontiguousarray(x, dtype=np.float32).tobytes(), capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("ffmpeg resample failed: " + r.stderr.decode("utf8", "replace")[-200:])
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def cmd_align(a):
    os.environ.setdefault("OMP_NUM_THREADS", str(a.threads))
    out = a.out
    os.makedirs(out, exist_ok=True)
    pilot = read_pilot(a.pilot)
    if not pilot:
        sys.exit("give --pilot list.txt (the full library run is intentionally not wired up yet)")
    done = {}
    dj = os.path.join(out, "done.jsonl")
    if os.path.exists(dj):
        for ln in open(dj, encoding="utf-8"):
            try:
                d = json.loads(ln)
                done[d["rel"]] = d
            except ValueError:
                pass
    models = a.models or os.path.join(HOME, "models")
    mods = (os.path.join(models, a.sep_model), os.path.join(models, a.align_model), os.path.join(models, "vocab.json"))
    rom = romanizer()
    log = open(os.path.join(out, "timing.log"), "a", encoding="utf-8")
    for i, (rel, grp) in enumerate(pilot[:a.limit] if a.limit else pilot):
        if rel in done and done[rel].get("status") in ("ok", "no-lyrics"):
            continue
        try:
            r = process_song(rel, a.root, out, mods, rom, a.threads, log)
        except Exception as e:
            r = {"status": "error", "error": str(e)[:300]}
        r["rel"] = rel
        r["group"] = grp
        open(dj, "a", encoding="utf-8").write(json.dumps(r, ensure_ascii=False) + "\n")
        print("[%d/%d] %s -> %s" % (i + 1, len(pilot), rel, r.get("status")), flush=True)


def load_refs(backup, wanted=None):
    """Oldest backup line per path that carries word stamps -> {rel: ref_lines}."""
    refs = {}
    for ln in open(backup, encoding="utf-8"):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        rel = d.get("path")
        if rel in refs or (wanted is not None and rel not in wanted):
            continue
        for v in (d.get("orig") or {}).get("lyrics", []) or []:
            if len(_STAMP.findall(v)) >= 5:
                rl = parse_word_stamps(v)
                if rl:
                    refs[rel] = rl
                    break
    return refs


def cmd_refs(a):
    refs = load_refs(a.backup)
    ex = {r: x for r, x in refs.items() if os.path.exists(os.path.join(a.root, r))}
    good = {r: ref_sanity(x) for r, x in ex.items()}
    print("songs with word stamps in backup: %d, still existing: %d, sane reference: %d" % (
        len(refs), len(ex), sum(1 for s in good.values() if s["ok"])))
    for r, s in sorted(good.items()):
        print("%s\t%s" % (r, json.dumps(s)))


def cmd_score(a):
    pilot = read_pilot(a.pilot)
    groups = {r: g for r, g in pilot}
    refs = load_refs(a.backup, set(groups))
    per, by_group, allerr, alltot = [], {}, [], 0
    for rel, rl in refs.items():
        p = os.path.join(a.out, "words", os.path.splitext(rel)[0] + ".words.json")
        if not os.path.exists(p):
            continue
        got = json.load(open(p, encoding="utf-8"))["lines"]
        errs = compare_words(rl, got)
        total = sum(len(l["words"]) for l in rl)
        s = stats(errs, total)
        s["song"] = rel
        s["group"] = groups.get(rel, "")
        s["lines_aligned"] = "%d/%d" % (sum(1 for l in got if l["src"] == "words"), len(got))
        per.append(s)
        allerr += errs
        alltot += total
        by_group.setdefault(s["group"], [0, []])
        by_group[s["group"]][0] += total
        by_group[s["group"]][1].extend(errs)
    for s in per:
        print(json.dumps(s, ensure_ascii=False))
    for g, (tot, e) in sorted(by_group.items()):
        print("GROUP %-12s %s" % (g, json.dumps(stats(e, tot))))
    print("ALL %s" % json.dumps(stats(allerr, alltot)))
    print("NOTE: coverage = matched reference words / all reference words. Lines whose word counts differ are skipped "
          "(Japanese: reference splits on stamps, result per character, so it scores ~0 unless compared by character).")


# ============================================================ batch run over the library (resumable)
#   run --root /data/Musik --root /data/Musik-Playlists --out /data/fire-free-lyricalign/words
# Reads the libraries (audio + sidecar .lrc), writes ONLY below --out:
#   <out>/<root name>/<rel>.words.json   result per song (rel = audio path inside the root, with extension)
#   <out>/state.json                     progress + one record per song (atomic, fsync)
#   <out>/run.log                        German progress lines
# Control files (default: the parent folder of --out):  stop = end after the current song and do not start;
# pause = do not start new songs while it exists.

STATE_NAME = "state.json"
LOG_NAME = "run.log"
MAX_FAILS = 3


def atomic_write(path, data):
    """bytes -> path: temp file, flush, fsync, rename (a power cut leaves the old file or the new one)."""
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:  # Windows cannot fsync a directory
        pass


def fmt_dauer(sec):
    """German duration: 'unter 1 Min', '35 Min', '2 Std 10 Min', '3 Tage 4 Std'."""
    m = int(round(sec / 60.0))
    if m < 1:
        return "unter 1 Min"
    if m < 60:
        return "%d Min" % m
    h, m = divmod(m, 60)
    if h < 24:
        return "%d Std %d Min" % (h, m) if m else "%d Std" % h
    d, h = divmod(h, 24)
    return "%d Tag%s %d Std" % (d, "" if d == 1 else "e", h)


def lyrics_hash(text):
    import hashlib
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def scan_library(roots):
    """[{"key","root","rel","audio","lrc","sig":[audio size, lrc size, lrc mtime_ns]}] for every audio file with a sidecar .lrc.
    Hidden folders (.fft-work, .originale ...) are skipped. key = '<root name>/<rel>'."""
    names = [os.path.basename(os.path.normpath(r)) for r in roots]
    if len(set(names)) != len(names):
        raise ValueError("root names must differ: %s" % names)
    songs = []
    for root, rname in zip(roots, names):
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x.lower() not in ("@eadir", "#recycle", "#snapshot", "@tmp"))
            low = {f.lower(): f for f in files}
            for f in sorted(files):
                stem, ext = os.path.splitext(f)
                if ext.lower() not in AUDIO_EXT or f.startswith("."):
                    continue
                lf = low.get(stem.lower() + ".lrc")
                if not lf:
                    continue
                ap, lp = os.path.join(d, f), os.path.join(d, lf)
                try:
                    sa, sl = os.stat(ap), os.stat(lp)
                except OSError:
                    continue
                rel = os.path.relpath(ap, root).replace(os.sep, "/")
                songs.append({"key": rname + "/" + rel, "root": rname, "rel": rel, "audio": ap, "lrc": lp,
                              "sig": [sa.st_size, sl.st_size, sl.st_mtime_ns]})
    return songs


def out_path(out, song_or_key):
    key = song_or_key["key"] if isinstance(song_or_key, dict) else song_or_key
    return os.path.join(out, *(key + ".words.json").split("/"))


def load_state(path):
    try:
        st = json.load(open(path, encoding="utf-8"))
        if st.get("algo") == ALGO and isinstance(st.get("songs"), dict):
            return st
    except (OSError, ValueError, AttributeError):
        pass
    return {"algo": ALGO, "songs": {}, "run": {}}


def save_state(path, st):
    atomic_write(path, json.dumps(st, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def remove_result(out, key):
    """Delete the stored result of a song (only below out, only *.words.json)."""
    p = out_path(out, key)
    ro, rp = os.path.realpath(out), os.path.realpath(p)
    if rp.startswith(ro + os.sep) and rp.endswith(".words.json"):
        try:
            os.remove(rp)
        except OSError:
            pass


def classify(song, text):
    """Cheap decisions before any audio work -> (record-or-None, lines, hash). Record = final answer (skipped / rejected)."""
    h = lyrics_hash(text)
    base = {"sig": song["sig"], "h": h, "out": None, "ar": 1}
    lines = parse_lrc(text)
    if not lines:
        return dict(base, status="skipped", why="kein-text"), lines, h
    # all lines on one stamp (e.g. every line [00:00.00]) is plain text in LRC dress: no usable line times to align against
    if len({l["t"] for l in lines if l["t"] is not None}) < max(1, len(lines) / 2):
        return dict(base, status="skipped", why="nicht-synchron"), lines, h
    if not readable([l["text"] for l in lines]):
        return dict(base, status="skipped", why="nicht-lateinisch"), lines, h
    stem = os.path.splitext(os.path.basename(song["rel"]))[0]
    if is_live(stem, os.path.basename(os.path.dirname(song["rel"]))):
        return dict(base, status="rejected", why="live-aufnahme"), lines, h
    return None, lines, h


def read_text(path):
    return open(path, encoding="utf-8", errors="replace").read()


def prepare(songs, st, out, log):
    """Bring the state in line with the library: results of changed or vanished lrc/audio are deleted; new songs get the cheap
    classification. Returns the songs that still need real work (in order)."""
    now = {s["key"]: s for s in songs}
    for key in list(st["songs"]):
        rec = st["songs"][key]
        s = now.get(key)
        if s is None or rec.get("sig") != s["sig"]:
            remove_result(out, key)
            del st["songs"][key]
            log("Ergebnis verworfen (Datei oder Liedtext geändert/verschwunden): " + key)
    todo = []
    for s in songs:
        rec = st["songs"].get(s["key"])
        if rec is not None and rec.get("why") == "nicht-lateinisch":
            rec = None  # cheap to decide again: a script may have become readable since (Arabic, 22.12.2026)
        if rec is not None and "ar" not in rec:  # once per result from before Arabic was readable: its Arabic lines were left out
            try:
                rec["ar"] = 1
                if rec["status"] in ("ok", "rejected") and any(map(is_arabic, read_text(s["lrc"]))):
                    remove_result(out, s["key"])
                    del st["songs"][s["key"]]
                    rec = None
            except OSError:
                pass
        if rec is not None and "ja" not in rec and rec["status"] == "rejected":  # once, as soon as Japanese can be read
            try:
                if is_japanese([l["text"] for l in parse_lrc(read_text(s["lrc"]))]) and japanese_reader():
                    remove_result(out, s["key"])
                    del st["songs"][s["key"]]
                    rec = None
                elif _READER:
                    rec["ja"] = 1
            except OSError:
                pass
        if rec is not None and not (rec["status"] == "error" and rec.get("fails", 0) < MAX_FAILS):
            continue
        if rec is None:
            try:
                text = read_text(s["lrc"])
            except OSError:
                continue
            fin, _, h = classify(s, text)
            if fin:
                st["songs"][s["key"]] = fin
                continue
        todo.append(s)
    return todo


def copy_result(out, src_key, song, rec):
    """Duplicate (same audio size + same lrc text): reuse the result of the finished twin."""
    new = dict(rec, dup=src_key, sig=song["sig"])
    if rec["status"] == "ok":
        doc = json.load(open(out_path(out, src_key), encoding="utf-8"))
        doc["audio"] = song["rel"]
        doc["lrc"] = {"size": song["sig"][1], "mtime_ns": song["sig"][2]}
        p = out_path(out, song)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        atomic_write(p, json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        new["out"] = song["key"] + ".words.json"
    return new


ELRC_BACKUP = "lrc-original"  # below HOME: each .lrc as it was before word stamps went in (copied once)


def write_elrc(song, doc, home=None):
    """Word timing into the song's own .lrc as enhanced LRC (Symfonium reads it; Jellyfin turns it into Cues and gives every
    other app the clean line text). Only when the .lrc still holds exactly the lines the words were made for. The original goes
    once to <home>/lrc-original/<key stem>.lrc. Returns the new [audio size, lrc size, lrc mtime_ns] or None (nothing written)."""
    lp = song["lrc"]
    st0 = os.stat(lp)
    if [st0.st_size, st0.st_mtime_ns] != song["sig"][1:]:
        return None
    text = read_text(lp)
    lines = doc["lines"]
    if doc.get("plain"):  # song no longer accepted: take OUR old stamps out again (only where we put them in: backup exists)
        if not _STAMP.search(text) or not os.path.exists(os.path.join(home or HOME, ELRC_BACKUP, *(os.path.splitext(song["key"])[0] + ".lrc").split("/"))):
            return None
    elif not any(l.get("words") for l in lines):
        return None
    if "�" in text or \
            [(l["t"], l["text"]) for l in parse_lrc(text)] != [(l["t"], l["text"]) for l in lines]:
        return None
    meta = [ln.strip() for ln in text.splitlines() if _META.match(ln.strip())]  # [offset:..], [ar:..] stay
    new = "\n".join(meta + [to_elrc(lines).rstrip("\n")]) + "\n"
    if new == text:
        return None
    bk = os.path.join(home or HOME, ELRC_BACKUP, *(os.path.splitext(song["key"])[0] + ".lrc").split("/"))
    if not os.path.exists(bk):  # the first version we ever replace (later runs replace only our own)
        import shutil
        os.makedirs(os.path.dirname(bk), exist_ok=True)
        shutil.copy2(lp, bk)
    tmp = os.path.join(os.path.dirname(lp), ".%s.ffw-tmp" % os.path.basename(lp))
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(new)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(tmp, st0.st_mode & 0o7777)
        os.chown(tmp, st0.st_uid, st0.st_gid)
    except (OSError, AttributeError):  # not allowed / Windows: the file keeps our owner
        pass
    s1 = os.stat(lp)
    if [s1.st_size, s1.st_mtime_ns] != song["sig"][1:]:  # changed while we wrote: leave it alone
        os.remove(tmp)
        return None
    os.replace(tmp, lp)
    s2 = os.stat(lp)
    return [song["sig"][0], s2.st_size, s2.st_mtime_ns]


def apply_elrc(out, song, rec, log):
    """After an accepted song: word stamps into its .lrc, then the new .lrc signature into the result file and the record."""
    if rec.get("status") not in ("ok", "rejected"):
        return rec
    p = out_path(out, song)
    try:
        if rec["status"] == "rejected":
            doc = {"plain": True, "lines": [dict(l, words=None) for l in parse_lrc(read_text(song["lrc"]))]}
        else:
            doc = json.load(open(p, encoding="utf-8"))
        sig = write_elrc(song, doc, os.path.dirname(os.path.abspath(out)))  # out = <home>/words
        if not sig:
            return rec
        if rec["status"] == "ok":
            doc["lrc"] = {"size": sig[1], "mtime_ns": sig[2]}
            atomic_write(p, json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as e:
        log("Wort-LRC nicht geschrieben: %s (%s)" % (song["key"], e))
        return rec
    song["sig"] = sig
    return dict(rec, sig=sig)


def make_processor(out, models, threads, rom):
    """Real work for one song: returns a record; writes <out>/<key>.words.json when accepted."""
    def process(song, lines, h):
        res, dur, tm = compute_song(song["audio"], lines, models, threads, rom, None, song["rel"])
        ok, why = judge_song(res)
        n_w = sum(1 for l in res if l["src"] == "words")
        rec = {"sig": song["sig"], "h": h, "out": None, "ar": 1, "aligned": n_w, "lines": len(res), "secs": round(tm["total"], 1),
               "peak_mb": peak_mb(), "dur": round(dur, 1)}
        if _READER and _READER[0]:
            rec["ja"] = 1  # judged with the Japanese reader at hand
        if not ok:
            return dict(rec, status="rejected", why=why)
        p = out_path(out, song)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        atomic_write(p, json.dumps(public_doc(song["rel"], res, song["sig"][1:]), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        return dict(rec, status="ok", why="", out=song["key"] + ".words.json")
    return process


def run_batch(songs, out, process, stop_file, pause_file, log, limit=0, only=None, sleep=time.sleep, now=time.time):
    """The resumable loop. process(song, lines, hash) -> record. Returns the state."""
    os.makedirs(out, exist_ok=True)
    sp = os.path.join(out, STATE_NAME)
    st = load_state(sp)
    if os.path.exists(stop_file):
        log("Stopp-Datei vorhanden, nichts gestartet: " + stop_file)
        return st
    todo = prepare(songs, st, out, log)
    total = len(songs)
    started = now()
    run = st["run"] = {"running": True, "phase": "läuft", "total": total, "started": int(started), "pid": os.getpid()}

    def finished():
        return sum(1 for s in songs if s["key"] in st["songs"] and st["songs"][s["key"]]["status"] != "error")

    def save(phase=None, eta=None):
        if phase:
            run["phase"] = phase
        run.update(done=finished(), eta_s=None if eta is None else int(eta), updated=int(now()))
        save_state(sp, st)

    n_elrc = 0  # results from before the .lrc got word stamps (and any that missed it): bring them in now
    for s in songs:
        r = st["songs"].get(s["key"])
        if r and r["status"] == "ok" and r.get("sig") == s["sig"]:
            r2 = apply_elrc(out, s, r, log)
            if r2 is not r:
                st["songs"][s["key"]] = r2
                n_elrc += 1
    if n_elrc:
        log("Wort-Zeiten in %d .lrc-Dateien eingetragen (Originale in %s)" % (n_elrc, ELRC_BACKUP))
    save()
    twins = {}  # (audio size, lrc hash) -> key of a finished song
    for k, r in st["songs"].items():
        if r["status"] in ("ok", "rejected") and r.get("h"):
            twins.setdefault((r["sig"][0], r["h"]), k)
    if only:
        todo = [s for s in todo if only.lower() in s["key"].lower()]
    log("▶ Wortgenaue Texte: %d Lieder in der Bibliothek, %d fertig, %d offen" % (total, finished(), len(todo)))
    real_secs, n_real, handled, phase_note = 0.0, 0, 0, False
    for i, song in enumerate(todo):
        if limit and handled >= limit:
            break
        while os.path.exists(pause_file) and not os.path.exists(stop_file):
            if not phase_note:
                log("Pause: neue Lieder werden erst nach dem Löschen der Datei 'pause' gestartet")
                save("pausiert")
                phase_note = True
            sleep(10)
        if phase_note:
            log("Weiter nach der Pause")
            phase_note = False
            save("läuft")
        if os.path.exists(stop_file):
            log("Stopp-Datei gefunden: beendet nach dem letzten Lied")
            break
        try:  # the lrc or the audio may have changed since the scan: then this song waits for the next run
            sa, sl = os.stat(song["audio"]), os.stat(song["lrc"])
            if [sa.st_size, sl.st_size, sl.st_mtime_ns] != song["sig"]:
                continue
            text = read_text(song["lrc"])
            fin, lines, h = classify(song, text)
            twin = twins.get((song["sig"][0], h))
            t0 = now()
            if fin:
                rec = fin
            elif twin and twin in st["songs"]:
                rec = copy_result(out, twin, song, st["songs"][twin])
            else:
                rec = process(song, lines, h)
                real_secs += now() - t0
                n_real += 1
            sl2 = os.stat(song["lrc"])
            if sl2.st_size != song["sig"][1] or sl2.st_mtime_ns != song["sig"][2]:  # changed while we worked
                remove_result(out, song["key"])
                continue
            rec = apply_elrc(out, song, rec, log)
        except Exception as e:  # one song never stops the run
            old = st["songs"].get(song["key"], {})
            rec = {"sig": song["sig"], "status": "error", "why": ("%s: %s" % (type(e).__name__, e))[:200], "out": None,
                   "fails": old.get("fails", 0) + 1}
            log("✗ %s: %s" % (song["key"], rec["why"]))
        handled += 1
        st["songs"][song["key"]] = rec
        if rec["status"] in ("ok", "rejected") and rec.get("h"):
            twins.setdefault((rec["sig"][0], rec["h"]), song["key"])
        left = len(todo) - i - 1
        eta = (real_secs / n_real) * left if n_real else None
        save(eta=eta)
        if rec["status"] == "ok":
            what = "%d von %d Zeilen wortgenau" % (rec["aligned"], rec["lines"])
        elif rec["status"] == "error":
            what = "Fehler"
        else:
            what = "bleibt zeilengenau (%s)" % rec.get("why", "")
        log("[%d von %d] %s · %s%s" % (run["done"], total, song["key"], what,
                                        " · noch ca. " + fmt_dauer(eta) if eta is not None and left else ""))
    left_open = total - finished()
    stopped = os.path.exists(stop_file)
    run["running"] = False
    save("gestoppt" if stopped else ("fertig" if left_open <= 0 else "angehalten"), eta=0 if left_open <= 0 else None)
    log("✓ Wortgenaue Texte: %d von %d fertig" % (run["done"], total))
    return st


def make_logger(path):
    def log(msg):
        line = "%s %s" % (time.strftime("%d.%m. %H:%M"), msg)
        print(line, flush=True)
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    return log


def cmd_run(a):
    import ffconfig  # next to this file: the same folder guard as the service (policy from its environment)
    ffconfig.guard_from_env()
    os.environ.setdefault("OMP_NUM_THREADS", str(a.threads))
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    lower_priority(a.nice)
    ctl = os.path.dirname(out)
    stop_file = a.stop_file or os.path.join(ctl, "stop")
    pause_file = a.pause_file or os.path.join(ctl, "pause")
    models = a.models or os.path.join(HOME, "models")
    mods = (os.path.join(models, a.sep_model), os.path.join(models, a.align_model), os.path.join(models, "vocab.json"))
    log = make_logger(os.path.join(out, LOG_NAME))
    songs = scan_library([os.path.abspath(r) for r in a.root])
    run_batch(songs, out, make_processor(out, mods, a.threads, romanizer()), stop_file, pause_file, log, a.limit, a.only)


# ============================================================ self check (no heavy packages)

def elrc_checks():
    import tempfile, shutil
    tmp = tempfile.mkdtemp(prefix="elrc-")
    try:
        lib, out, home = os.path.join(tmp, "Musik"), os.path.join(tmp, "h", "words"), os.path.join(tmp, "h")
        os.makedirs(os.path.join(lib, "A"))
        open(os.path.join(lib, "A", "s.flac"), "wb").write(b"x" * 9)
        orig = "[offset:+0]\n[00:01.00]Hello there\n[00:03.00]my friend\n"
        lp = os.path.join(lib, "A", "s.lrc")
        open(lp, "w", encoding="utf-8").write(orig)
        song = scan_library([lib])[0]
        res = [{"t": 1.0, "text": "Hello there", "words": [{"w": "Hello", "s": 1.05, "e": 1.4}, {"w": "there", "s": 1.5, "e": 2.0}]},
               {"t": 3.0, "text": "my friend", "words": None}]
        p = out_path(out, song)
        os.makedirs(os.path.dirname(p))
        atomic_write(p, json.dumps(public_doc(song["rel"], res, song["sig"][1:])).encode())
        rec = apply_elrc(out, song, {"status": "ok", "sig": song["sig"]}, print)
        new = open(lp, encoding="utf-8").read()
        assert new == "[offset:+0]\n[00:01.00]<00:01.05>Hello <00:01.50>there <00:02.00>\n[00:03.00]my friend\n", repr(new)
        assert open(os.path.join(home, ELRC_BACKUP, "Musik", "A", "s.lrc"), encoding="utf-8").read() == orig
        s2 = os.stat(lp)
        assert rec["sig"] == [9, s2.st_size, s2.st_mtime_ns] == song["sig"]
        assert json.load(open(p))["lrc"] == {"size": s2.st_size, "mtime_ns": s2.st_mtime_ns}
        assert [(l["t"], l["text"]) for l in parse_lrc(new)] == [(1.0, "Hello there"), (3.0, "my friend")]
        assert apply_elrc(out, song, rec, print) is rec  # already done: untouched
        song["sig"] = rec["sig"]
        rej = apply_elrc(out, song, {"status": "rejected", "sig": song["sig"]}, print)  # no longer accepted: our stamps go out
        assert open(lp, encoding="utf-8").read() == "[offset:+0]\n[00:01.00]Hello there\n[00:03.00]my friend\n"
        assert rej["sig"] != rec["sig"] and apply_elrc(out, dict(song, sig=rej["sig"]), rej, print) is rej
        open(lp, "w", encoding="utf-8").write("[00:01.00]Other text\n")  # lines no longer match: never written
        song = scan_library([lib])[0]
        assert write_elrc(song, json.load(open(p))) is None and open(lp).read() == "[00:01.00]Other text\n"
        assert not [f for f in os.listdir(os.path.join(lib, "A")) if f.startswith(".")]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def new_checks():
    import tempfile, shutil
    assert (PRE, POST, MIN_LINE_CONF, MIN_WORD_CONF, MAX_BAD_WORD_SHARE) == (0.3, 0.1, 0.02, 0.04, 1.0)
    # Latin transliteration: German umlauts and sharp s, typographic apostrophe
    vocab = {c: i + 2 for i, c in enumerate("abcdefghijklmnopqrstuvwxyz'")}
    assert latin_fold("Größe Mädchen über Straße Ærø") == "grosse madchen uber strasse aero"
    assert tokens_for("Mädchen", None, vocab) == [vocab[c] for c in "madchen"]
    assert tokens_for("Schloß", None, vocab) == [vocab[c] for c in "schloss"]
    assert tokens_for("don\u2019t", None, vocab) == [vocab[c] for c in "don't"]
    # percentile = numpy's linear rule
    assert percentile([1, 2, 3, 4], 25) == 1.75 and percentile([1, 2, 3, 4], 50) == 2.5 and percentile([5], 90) == 5 and percentile([], 50) == 0.0
    # song rejection
    def acc(off, n=1):
        return [{"t": float(i), "src": "words", "off": off[i % len(off)], "words": [{"w": "a", "s": 0, "e": 1, "c": 1}]} for i in range(n)]
    good = acc([0.05, 0.1, 0.0, 0.08, -0.02], 10) + [{"t": 99.0, "src": "line", "words": None}] * 5
    assert judge_song(good) == (True, "")
    assert judge_song(good, live=True)[1] == "live-aufnahme"
    assert judge_song(acc([0.0], 4))[1].startswith("zu-wenige")                                   # < 5 accepted
    assert judge_song(acc([0.0], 5) + [{"t": 1.0, "src": "line", "words": None}] * 30)[1].startswith("zu-wenig-anteil")  # < 20 %
    assert judge_song(acc([0.0, 0.0, 0.0, 2.0, 2.0, 2.0], 12))[1].startswith("streuung")        # IQR 2.0 > 1.2
    assert judge_song(acc([0.4, 0.45, 0.35], 9)) == (True, "")  # a constant offset is the LRC's, the words are still right
    r = reject_song(acc([0.0], 6), "x")
    assert all(l["src"] == "line" and l["words"] is None for l in r)
    # live / non-Latin
    for t in ("Walking In My Shoes - Live in Mexico City - Depeche Mode", "Song (Live)", "Song [Live at Wembley]", "MTV Unplugged in New York",
              "Alive In Concert", "Hits - Live"):
        assert is_live(t), t
    for t in ("Live Forever - Oasis", "Alive - Pearl Jam", "Live and Let Die", "Deliver Us", "Olive Tree"):
        assert not is_live(t), t
    assert is_live(None, "Concerto (Unplugged)")
    assert latin_share("Hello wörld") == 1.0 and latin_share("Звезда по имени Солнце") == 0.0 and latin_share("夜に駆ける") == 0.0
    with tempfile.TemporaryDirectory() as td:  # results from before Arabic was readable are made again, once
        old, songs = {"status": "ok", "h": "x", "sig": [1, 2, 3]}, []
        for k, line in (("ar", "شمس la vie"), ("fr", "la vie")):
            with open(os.path.join(td, k + ".lrc"), "w", encoding="utf-8") as f:
                f.write("[00:01.00]%s\n[00:05.00]%s\n" % (line, line))
            songs.append({"key": k, "rel": k + ".flac", "lrc": os.path.join(td, k + ".lrc"), "sig": [1, 2, 3]})
        st = {"songs": {k: dict(old) for k in ("ar", "fr")}}
        assert [s["key"] for s in prepare(songs, st, td, lambda m: None)] == ["ar"] and list(st["songs"]) == ["fr"]
        st["songs"]["ar"] = dict(old, ar=1)
        assert prepare(songs, st, td, lambda m: None) == []
    assert latin_fold("شَمس الغلطان") == "shams alghltan" and latin_share("شمس") == 1.0
    capped = [{"words": [{"w": "شمس", "s": 1.0, "e": 23.0}, {"w": "la", "s": 1.0, "e": 9.0}]}, {"words": None}]
    cap_arabic(capped)
    assert [w["e"] for w in capped[0]["words"]] == [5.0, 9.0]
    assert latin_share("Utada ひかる") > 0.5 and latin_share("123 !!") == 0.0
    # clipping across lines
    prev = {"w": "x", "s": 10.0, "e": 12.0}
    line = [{"w": "a", "s": 10.5, "e": 11.0}, {"w": "b", "s": 11.5, "e": 12.5}]
    clip_line(line, prev)  # floor = 11.7: both words pulled forward, monotonic; previous end clamped to the new start
    assert line[0]["s"] == 11.7 and line[1]["s"] == 11.7 and line[0]["e"] == 11.7 and line[1]["e"] == 12.5, line
    assert prev["e"] == 11.7 and prev["s"] == 10.0
    prev = {"w": "x", "s": 10.0, "e": 12.0}
    line = [{"w": "a", "s": 12.0, "e": 12.4}]
    clip_line(line, prev)
    assert line[0]["s"] == 12.0 and prev["e"] == 12.0
    clip_line(line, None)
    # one-to-one comparison: a repeated line is matched with its own reference line, not with the first one
    R = lambda t, ws: {"t": t, "words": [{"w": w, "s": t + 0.1 * i, "e": t + 0.1 * i + 0.1} for i, w in enumerate(ws)]}
    G = lambda t, ws, d=0.0: {"t": t, "words": [{"w": w, "s": t + 0.1 * i + d, "e": t + 0.1 * i + 0.1 + d} for i, w in enumerate(ws)]}
    ref = [R(10.0, ["la", "la"]), R(20.0, ["la", "la"]), R(30.0, ["no", "way"])]
    got = [G(10.0, ["la", "la"], 0.05), G(20.0, ["la", "la"], 0.05), G(30.5, ["no", "way"], 0.0), {"t": 40.0, "text": "x", "words": None}]
    er = compare_words(ref, got)
    assert len(er) == 6 and all(abs(e - 0.05) < 1e-9 for e in er[:4]) and abs(er[4] + 0.0) < 1.0, er  # 3rd line: edition offset .5 removed? no: median is 0.0 -> matched within 1.2
    only_one = compare_words([R(10.0, ["la"])], [G(10.0, ["la"], 0.3), G(10.3, ["la"], 0.0)])
    assert len(only_one) == 1  # the reference line is used once
    assert compare_words([], got) == [] and compare_words(ref, []) == []
    # time/format helpers
    assert fmt_dauer(20) == "unter 1 Min" and fmt_dauer(35 * 60) == "35 Min" and fmt_dauer(7800) == "2 Std 10 Min" and fmt_dauer(7200) == "2 Std"
    assert fmt_dauer(100 * 3600) == "4 Tage 4 Std" and fmt_dauer(25 * 3600) == "1 Tag 1 Std"
    assert public_doc("a.flac", [{"t": 1.0, "text": "x y", "words": [{"w": "x", "s": 1.0, "e": 1.5, "c": 0.9}], "src": "words"},
                                 {"t": 2.0, "text": "z", "words": None}], (5, 7))["lines"][0]["words"] == [{"w": "x", "s": 1.0, "e": 1.5}]
    # batch run on a throw-away library with a fake processor (no audio, no models)
    tmp = tempfile.mkdtemp(prefix="lyral-")
    try:
        lib, out = os.path.join(tmp, "Musik"), os.path.join(tmp, "fire-free-lyricalign", "words")
        def mk(rel, data=b"x", lrc=None):
            pth = os.path.join(lib, *rel.split("/"))
            os.makedirs(os.path.dirname(pth), exist_ok=True)
            open(pth, "wb").write(data)
            if lrc is not None:
                open(os.path.splitext(pth)[0] + ".lrc", "w", encoding="utf-8").write(lrc)
            return pth
        L1 = "[00:01.00]Hello there\n[00:03.00]my friend\n"
        mk("A/one.flac", b"1" * 10, L1)
        mk("A/two.flac", b"1" * 10, L1)                       # twin of one: same size, same text
        mk("A/three.mp3", b"3" * 11, L1.replace("Hello", "Bye"))
        mk("A/Live at X - four.flac", b"4" * 12, L1)           # live: rejected without work
        mk("A/five.flac", b"5" * 13, "[00:01.00]\u0417\u0432\u0435\u0437\u0434\u0430 \u043f\u043e\n")  # Cyrillic
        mk("A/six.flac", b"6" * 14, "just plain text\n")      # unsynced
        mk("A/seven.flac", b"7" * 15)                          # no lrc: not part of the library list
        mk(".fft-work/hidden.flac", b"8", L1)                   # hidden folder
        mk("B/boom.flac", b"9" * 16, L1.replace("Hello", "Boom"))
        songs = scan_library([lib])
        assert [s["key"] for s in songs] == ["Musik/A/Live at X - four.flac", "Musik/A/five.flac", "Musik/A/one.flac", "Musik/A/six.flac",
                                             "Musik/A/three.mp3", "Musik/A/two.flac", "Musik/B/boom.flac"], [s["key"] for s in songs]
        calls, logs = [], []
        def fake(song, lines, h):
            calls.append(song["key"])
            if "boom" in song["key"] and calls.count(song["key"]) == 1 and FAIL[0]:
                raise RuntimeError("kaputt")
            res = [{"t": 1.0, "text": "Hello there", "src": "words", "off": 0.05, "conf": 0.9, "words": [{"w": "Hello", "s": 1.05, "e": 1.4, "c": 0.9}, {"w": "there", "s": 1.5, "e": 2.0, "c": 0.9}]}] * 6
            okk, why = judge_song(res)
            rec = {"sig": song["sig"], "h": h, "out": None, "aligned": 6, "lines": 6, "secs": 1.0}
            p = out_path(out, song)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            atomic_write(p, json.dumps(public_doc(song["rel"], res, song["sig"][1:])).encode())
            return dict(rec, status="ok", why="", out=song["key"] + ".words.json")
        FAIL = [True]
        stop, pause = os.path.join(tmp, "fire-free-lyricalign", "stop"), os.path.join(tmp, "fire-free-lyricalign", "pause")
        st = run_batch(songs, out, fake, stop, pause, logs.append)
        S = st["songs"]
        assert S["Musik/A/Live at X - four.flac"]["why"] == "live-aufnahme" and S["Musik/A/five.flac"]["why"] == "nicht-lateinisch"
        assert S["Musik/A/six.flac"]["why"] == "nicht-synchron"
        assert S["Musik/B/boom.flac"]["status"] == "error" and S["Musik/B/boom.flac"]["fails"] == 1  # failure recorded, run went on
        assert calls.count("Musik/A/one.flac") == 1 and "Musik/A/two.flac" not in calls            # twin reused
        assert S["Musik/A/two.flac"]["dup"] == "Musik/A/one.flac" and S["Musik/A/two.flac"]["status"] == "ok"
        d2 = json.load(open(out_path(out, "Musik/A/two.flac"), encoding="utf-8"))
        assert d2["audio"] == "A/two.flac" and d2["version"] == 1 and d2["lines"][0]["words"][0] == {"w": "Hello", "s": 1.05, "e": 1.4}
        assert st["run"]["done"] == 6 and st["run"]["total"] == 7 and st["run"]["phase"] == "angehalten" and not st["run"]["running"]
        assert os.path.exists(os.path.join(out, "state.json")) and not os.path.exists(os.path.join(out, "state.json.tmp"))
        assert any("von 7" in l and "Zeilen wortgenau" in l for l in logs), logs
        # resume: nothing is redone except the failed song, which now works
        calls.clear()
        FAIL[0] = False
        st = run_batch(songs, out, fake, stop, pause, logs.append)
        assert calls == ["Musik/B/boom.flac"] and st["run"]["phase"] == "fertig" and st["run"]["done"] == 7, (calls, st["run"])
        calls.clear()
        run_batch(songs, out, fake, stop, pause, logs.append)
        assert calls == []
        # changed lrc: result deleted, song redone (and its twin no longer counts as one)
        pth = os.path.splitext(os.path.join(lib, "A", "one.flac"))[0] + ".lrc"
        open(pth, "w", encoding="utf-8").write(L1 + "[00:05.00]more words here\n")
        os.utime(pth, (1, 1))
        songs = scan_library([lib])
        st = run_batch(songs, out, fake, stop, pause, logs.append)
        assert calls == ["Musik/A/one.flac"], calls
        assert json.load(open(out_path(out, "Musik/A/one.flac"), encoding="utf-8"))["lrc"]["mtime_ns"] == 10 ** 9
        # vanished lrc: result and record are gone
        os.remove(pth)
        songs = scan_library([lib])
        st = run_batch(songs, out, fake, stop, pause, logs.append)
        assert "Musik/A/one.flac" not in st["songs"] and not os.path.exists(out_path(out, "Musik/A/one.flac")) and os.path.exists(out_path(out, "Musik/A/two.flac"))
        # stop file: nothing starts; pause file: no new song while it exists (sleep hook removes it after two rounds)
        open(stop, "w").close()
        calls.clear()
        mk("B/late.flac", b"L" * 17, L1.replace("Hello", "Late"))
        songs = scan_library([lib])
        run_batch(songs, out, fake, stop, pause, logs.append)
        assert calls == []
        os.remove(stop)
        open(pause, "w").close()
        naps = []
        def nap(sec):
            naps.append(sec)
            if len(naps) == 2:
                os.remove(pause)
        run_batch(songs, out, fake, stop, pause, logs.append, sleep=nap)
        assert len(naps) == 2 and calls == ["Musik/B/late.flac"] and any("Pause" in l for l in logs)
        # limit / only
        mk("B/more.flac", b"M" * 18, L1.replace("Hello", "More"))
        mk("B/most.flac", b"N" * 19, L1.replace("Hello", "Most"))
        songs = scan_library([lib])
        calls.clear()
        run_batch(songs, out, fake, stop, pause, logs.append, limit=1)
        assert len(calls) == 1
        calls.clear()
        run_batch(songs, out, fake, stop, pause, logs.append, only="most")
        assert calls == ["Musik/B/most.flac"] or calls == [], calls
        # nothing outside the out folder was written; the library is unchanged
        assert sorted(os.listdir(lib)) == [".fft-work", "A", "B"] and not any(f.endswith(".words.json") for _, _, fs in os.walk(lib) for f in fs)
        # stale temp files never replace results; invalid state falls back to empty
        open(os.path.join(out, "state.json"), "w").write("{kaputt")
        assert load_state(os.path.join(out, "state.json"))["songs"] == {}
        # duplicate root names refused
        try:
            scan_library([lib, os.path.join(tmp, "x", "Musik")])
            assert False
        except ValueError:
            pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("batch checks OK")


def japanese_checks():
    """Made-up words and a fake reader: needs no janome."""
    for kana, latin in (("きょう", "kyou"), ("しゃしん", "shashin"), ("まっちゃ", "matcha"), ("がっこう", "gakkou"), ("ラーメン", "raamen"),
                        ("ファイル", "fairu"), ("ティー", "tii"), ("ウィ", "wi"), ("ﾊﾝﾄﾞ", "hando"), ("じょ", "jo"), ("ん", "n")):
        assert romaji(kana) == latin, (kana, romaji(kana))
    assert is_japanese(["あさの そら", "yeah", "ひるの うみ"]) and not is_japanese(["天空の海", "明月", "我的心"])
    assert not is_japanese(["hello"] * 30 + ["ありがとう"])

    class Tok:
        def __init__(self, s, r="*", pos="名詞,一般", p=None):
            self.surface, self.reading, self.part_of_speech, self.phonetic = s, r, pos, p or r

    words = [Tok("朝", "アサ"), Tok("は", "ハ", "助詞,係助詞", "ワ"), Tok("青い", "アオイ", "形容詞,自立"), Tok("空", "ソラ"), Tok("うみ", "ウミ"),
             Tok("へ", "ヘ", "助詞,格助詞", "エ"), Tok("お", "オ", "接頭詞,名詞接続"), Tok("水", "ミズ"), Tok("龘")]

    class Reader:
        def tokenize(self, run):
            while run:
                t = next((w for w in words if run.startswith(w.surface)), None) or Tok(run)
                yield t
                run = run[len(t.surface):]

    before = list(_READER)
    _READER[:] = [Reader()]
    try:
        line = "朝は青い空、 「うみへ」　love お水!"
        pairs = japanese_units(line, _READER[0])
        assert pairs == [("朝は", "asawa"), ("青い", "aoi"), ("空、", "sora"), ("「うみへ」", "umie"), ("love", "love"), ("お水!", "omizu")], pairs
        assert japanese_units("朝 龘", _READER[0]) is None
        vocab = {c: i + 2 for i, c in enumerate("abcdefghijklmnopqrstuvwxyz'")}
        lines = [{"t": 1.0, "text": line}, {"t": 1.0, "text": "a made up translation"}, {"t": 5.0, "text": "うみへ"}, {"t": 9.0, "text": "朝龘"}]
        lu = line_units(lines, vocab, None)
        assert [x[2] for x in lu] == [None, "uebersetzung", None, "keine-lesung"], lu
        full = fill_units(lu[0][0], [len(t) for t in lu[0][1]], [{"s": float(i), "e": i + 0.5, "c": 1.0} for i in range(6)])
        el = to_elrc([{"t": 1.0, "text": line, "words": full}])
        assert parse_lrc(el)[0]["text"] == line and "<00:00.00>朝は<00:01.00>青い<00:02.00>空、 <00:03.00>「うみへ」　<00:04.00>love <00:05.00>お水!<00:05.50>" in el, el
        assert to_elrc([{"t": 1.0, "text": "朝は", "words": full[:1]}]).strip().endswith("朝は<00:00.50>")
        assert readable([l["text"] for l in lines]) and not readable(["Звезда по имени"])
        good = [{"src": "words", "off": 0.0}] * 5 + [{"src": "line", "why": "uebersetzung"}] * 40
        assert judge_song(good) == (True, "")
        # counter-check: confidences that follow the text pass, confidences that are the same for any text do not
        said = [{"t": float(i), "text": "x%d" % i} for i in range(10)]
        aligner = lambda good: lambda ls: [{"src": "words", "conf": 0.3 if good and l["text"] == "x%d" % l["t"] else 0.1} for l in ls]
        for good, want in ((True, 3.0), (False, 1.0)):
            assert abs(control_ratio(aligner(good)(said), said, aligner(good)) - want) < 1e-9
        flat = [{"src": "words", "off": 0.0, "conf": 0.1}] * 6
        assert judge_song([dict(flat[0], ratio=1.09)] + flat)[1] == "gegenprobe 1.09"
        assert judge_song([dict(flat[0], ratio=1.46)] + flat) == (True, "") == judge_song(flat)  # other songs carry no ratio
        _READER[:] = [None]  # without the package: as before
        assert not readable(["朝は青い空", "うみへ"]) and line_units(lines, vocab, None)[2][0] == list("うみへ")
    finally:
        _READER[:] = before
    big = ("s.onnx", os.path.join(os.path.dirname(os.path.abspath(__file__)), "m.onnx"), "v.json")
    exists, os.path.exists = os.path.exists, lambda p: True
    try:  # English words in a Japanese song must not pick the English model
        assert pick_aligner(big, "you and me and my love so I know it", True)[0] == big[1] != pick_aligner(big, "you and me and my love so I know it")[0]
    finally:
        os.path.exists = exists


def self_check():
    # LRC parsing: voice prefix, metadata, word stamps, multi-stamp lines
    lrc = "[ti:X]\n[00:07.57]v1:<00:07.6>Hi <00:08.0>there\n[00:09.5]Bye\n[01:00.00][02:00.50]Loop\n"
    ls = parse_lrc(lrc)
    assert [l["text"] for l in ls] == ["Hi there", "Bye", "Loop", "Loop"], ls
    assert abs(ls[0]["t"] - 7.57) < 1e-9 and abs(ls[3]["t"] - 120.5) < 1e-9
    assert parse_lrc("a\nb")[0]["t"] is None
    assert fmt_t(61.234) == "[01:01.23]" and fmt_t(5, "<>") == "<00:05.00>"
    # per-language aligner: English lyric -> en model only when its files exist; shift moves words and offset
    assert song_lang("I know you love me baby, and I don't know what to do") == "en"
    assert song_lang("Ich weiß nicht, was du mir sagst, und ich bin noch so müde") == "de"
    assert song_lang("la la la") == "?"
    _s = {"sig": [1, 2, 3], "rel": "A/x.flac"}
    assert classify(_s, "[00:00.00]Eins zwei\n[00:00.00]Drei vier\n[00:00.00]Fünf\n")[0]["why"] == "nicht-synchron"
    assert classify(_s, "[00:01.00]Eins zwei\n[00:03.00]Drei vier\n[00:05.00]Fünf\n")[0] is None
    assert pick_aligner(("s.onnx", os.path.join("nirgends", "m.onnx"), "v.json"), "you and me and my love so I know it")[2] == 0.0
    r = [{"off": 0.5, "words": [{"w": "a", "s": 0.02, "e": 0.3}]}, {"words": None}]
    shift_words(r, -0.04)
    assert r[0]["words"][0] == {"w": "a", "s": 0.0, "e": 0.26} and r[0]["off"] == 0.46, r
    # word stamps: syllables, end stamps, plain start stamps
    wl = parse_word_stamps("[00:24.155]v1:<00:24.155>When <00:24.535><00:24.535>your <00:24.936><00:24.936>heart's <00:25.331>"
                           "<00:25.331>in <00:25.575><00:25.575>some<00:25.891><00:25.891>one <00:26.116>")
    assert [w["w"] for w in wl[0]["words"]] == ["When", "your", "heart's", "in", "someone"], wl
    assert abs(wl[0]["words"][4]["s"] - 25.575) < 1e-9 and abs(wl[0]["words"][4]["e"] - 26.116) < 1e-9
    wl2 = parse_word_stamps("[00:25.89]<00:26.234>And <00:26.544>you <00:27.861>can")
    assert [w["w"] for w in wl2[0]["words"]] == ["And", "you", "can"]
    assert abs(wl2[0]["words"][0]["e"] - 26.544) < 1e-9 and wl2[0]["words"][2]["e"] is None
    # units and tokens
    assert split_units("Hello  world") == ["Hello", "world"]
    assert split_units("夜に駆ける") == list("夜に駆ける")
    vocab = {c: i + 2 for i, c in enumerate("abcdefghijklmnopqrstuvwxyz'")}
    assert tokens_for("Héllo!", None, vocab) == [vocab[c] for c in "hello"]
    assert tokens_for("привет", lambda s: "privet", vocab) == [vocab[c] for c in "privet"]
    # Viterbi on a synthetic emission: blank=0; tokens a,b,b (needs a blank between the two b)
    def em(seq, V=5):
        rows = []
        for s in seq:
            r = [math.log(0.02)] * V
            r[s] = math.log(0.92)
            rows.append(r)
        return rows
    seq = [0, 0, 1, 1, 0, 2, 2, 2, 0, 2, 0]
    for use_np in (False, True):
        p = viterbi_ctc(em(seq), [1, 2, 2], 0, use_numpy=use_np)
        assert p == [-1, -1, 0, 0, -1, 1, 1, 1, -1, 2, -1], (use_np, p)
        assert viterbi_ctc(em([1, 2]), [1, 2, 2], 0, use_numpy=use_np) is None  # too short
    lp = em(seq)
    ws = words_from_path(viterbi_ctc(lp, [1, 2, 2], 0, use_numpy=False), lp, [1, 2, 2], [1, 2], 10)
    assert abs(ws[0]["s"] - 12 * FRAME) < 1e-9 and abs(ws[0]["e"] - 14 * FRAME) < 1e-9
    assert ws[1]["s"] > ws[0]["e"] and 0.9 < ws[0]["c"] < 0.93
    try:  # whole-song alignment (needs numpy): a line sung 0.8 s late is found, a stray syllable between lines goes to the wildcard
        import numpy as np
        lp = np.full((300, 6), math.log(0.02), np.float32)
        lp[:, 0] = math.log(0.9)
        for k, f in ((1, 90), (2, 100), (5, 150), (3, 200), (4, 210)):  # a@1.8 b@2.0, stray x@3.0, c@4.0 d@4.2
            lp[f:f + 4, k], lp[f:f + 4, 0] = math.log(0.9), math.log(0.02)
        voc = {"a": 1, "b": 2, "c": 3, "d": 4, "x": 5}
        r = align_song([{"t": 1.0, "text": "a b"}, {"t": 4.0, "text": "c d"}], lp, 0, voc, 6.0, None)
        assert [w["s"] for w in r[0]["words"]] == [1.8, 2.0] and [w["s"] for w in r[1]["words"]] == [4.0, 4.2], r
    except ImportError:
        pass
    # windows
    lines = [{"t": 10.0, "text": "a"}, {"t": 14.0, "text": "b"}, {"t": None, "text": "c"}, {"t": 20.0, "text": "d"}]
    w = line_windows(lines, 100.0)
    assert w[0] == (9.7, 14.1) and w[2] is None and abs(w[3][1] - 32.0) < 1e-9
    # reject rules
    good = [{"s": 10.2, "e": 10.6, "c": 0.8}, {"s": 10.7, "e": 11.2, "c": 0.7}]
    assert judge_line(good, 10.0, 9.2, 14.6) == (True, "")
    assert judge_line([dict(x, c=0.01) for x in good], 10.0, 9.2, 14.6)[0] is False          # low conf
    assert judge_line([good[1], good[0]], 10.0, 9.2, 14.6)[1] == "non-monotonic"
    assert judge_line([dict(good[0], s=8.0), good[1]], 10.0, 9.2, 14.6)[1] == "outside-window"
    assert judge_line(good, 10.0, 9.2, 14.6) == (True, "")  # overlapping the previous line is no longer a reason to reject
    assert judge_line([good[0], None], 10.0, 9.2, 14.6)[1] == "missing-words"
    assert judge_line([dict(good[0], s=17.0, e=17.5), dict(good[1], s=17.6, e=18)], 10.0, 9.0, 20.0)[1] == "starts-too-late"
    # output + comparison + stats
    res = [{"t": 10.0, "text": "Hello world", "src": "words", "words": [{"w": "Hello", "s": 10.2, "e": 10.6}, {"w": "world", "s": 10.7, "e": 11.2}]},
           {"t": 14.0, "text": "plain", "src": "line", "words": None}]
    el = to_elrc(res).splitlines()
    assert el[0] == "[00:10.00]<00:10.20>Hello <00:10.70>world <00:11.20>" and el[1] == "[00:14.00]plain", el
    ref = [{"t": 10.0, "words": [{"w": "Hello,", "s": 10.1, "e": 10.5}, {"w": "World", "s": 10.9, "e": 11.2}]}]
    er = compare_words(ref, res)
    assert [round(e, 2) for e in er] == [0.1, -0.2], er
    s = stats(er)
    assert s["n"] == 2 and s["within_0.2"] == 1.0 and stats([])["n"] == 0
    assert ref_sanity(parse_word_stamps("[00:10.00]<00:10.10>Hello <00:10.50>world <00:11.00>"))["ok"] is True
    # every unit survives, token-less ones borrow timing; joined text == input text
    line = "Wir 2 & du"
    units = split_units(line)
    per = [len(tokens_for(u, None, vocab)) for u in units]
    assert per == [3, 0, 0, 2], per
    full = fill_units(units, per, [{"s": 1.0, "e": 1.4, "c": 0.9}, {"s": 2.0, "e": 2.3, "c": 0.8}])
    assert " ".join(w["w"] for w in full) == line
    assert full[1]["s"] == full[2]["s"] == 1.4 and full[1]["c"] is None
    assert fill_units(["7", "a"], [0, 1], [{"s": 3.0, "e": 3.2, "c": 1.0}])[0]["s"] == 3.0
    assert "<00:01.40>2" in to_elrc([{"t": 1.0, "text": line, "words": full}])
    assert stats([0.1, -0.3], 4)["coverage"] == 0.5
    new_checks()
    japanese_checks()
    elrc_checks()
    # MDX STFT round trip (needs numpy; skipped where it is missing, run it on the NAS venv)
    try:
        import numpy as np
        tf = MdxStft(512, 128, 257)
        x = np.random.RandomState(0).randn(2, 4000).astype(np.float32)
        z = tf.stft(x)
        assert z.shape[:2] == (4, 257)
        assert np.abs(tf.istft(z, 4000) - x).max() < 1e-3, "stft/istft round trip"
        assert np.allclose(z[0][:, 0], np.fft.rfft(np.pad(x[0], 256, mode="reflect")[:512] * tf.win).real, atol=1e-3)  # plane 0 = L real
        assert np.allclose(z[3][:, 0], np.fft.rfft(np.pad(x[1], 256, mode="reflect")[:512] * tf.win).imag, atol=1e-3)  # plane 3 = R imag
        print("numpy parts OK")
        try:
            _ffmpeg()
        except SystemExit:
            print("ffmpeg missing here: karaoke check skipped")
        else:
            karaoke_check()
    except ImportError:
        print("numpy missing here: STFT round-trip assert skipped")
    print("self_check OK")


def write_instrumental(src, dst, sep):
    """Karaoke: the song without the voice (mix minus vocal stem) as AAC in <dst>; only a complete file gets the name."""
    import numpy as np
    st = load_audio(src, 44100, 2)
    out = np.clip(st - sep.vocals(st, both=True), -1.0, 1.0).astype(np.float32)
    tmp = dst + ".part"
    cmd = [_ffmpeg(), "-v", "error", "-y", "-f", "f32le", "-ar", "44100", "-ac", "2", "-i", "-", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", "-f", "mp4", tmp]
    try:
        r = subprocess.run(cmd, input=out.T.tobytes(), capture_output=True)
        if r.returncode:
            raise RuntimeError("ffmpeg failed: " + r.stderr.decode("utf8", "replace")[-200:])
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def karaoke_check():
    """Separator with a fake model session (zero = no voice found, identity = everything is voice) and a real encode."""
    import tempfile
    import numpy as np
    sep = Separator.__new__(Separator)
    sep.np, sep.dim_t, sep.n_fft, sep.compensate, sep.in_name = np, 32, 7680, 1.0, "x"
    tf = MdxStft(sep.n_fft, Separator.HOP, 3072)
    sep._stft, sep._istft = tf.stft, tf.istft
    t = np.arange(44100 * 2) / 44100.0
    mix = np.stack([0.4 * np.sin(2 * np.pi * 220 * t), 0.3 * np.sin(2 * np.pi * 330 * t)]).astype(np.float32)
    sep.sess = type("S", (), {"run": lambda self, o, d: [d["x"]]})()
    both = sep.vocals(mix, both=True)
    assert both.shape == mix.shape and np.abs(mix - both)[:, 5000:-5000].max() < 0.01, np.abs(mix - both).max()
    assert np.array_equal(sep.vocals(mix), both.mean(0).astype(np.float32)) or np.abs(sep.vocals(mix) - both.mean(0)).max() < 1e-6
    sep.sess = type("Z", (), {"run": lambda self, o, d: [d["x"] * 0]})()
    with tempfile.TemporaryDirectory() as d:
        src, dst = os.path.join(d, "in.wav"), os.path.join(d, "out.m4a")
        subprocess.run([_ffmpeg(), "-v", "error", "-f", "f32le", "-ar", "44100", "-ac", "2", "-i", "-", src], input=mix.T.tobytes(), check=True)
        write_instrumental(src, dst, sep)
        got = load_audio(dst, 44100, 2)  # no voice found: the song comes out as it went in
        assert abs(got.shape[1] - mix.shape[1]) < 4096 and abs(float(np.abs(got).mean()) - float(np.abs(mix).mean())) < 0.02
        assert sorted(os.listdir(d)) == ["in.wav", "out.m4a"]


def cmd_karaoke(a):
    import ffconfig  # next to this file: the same folder guard as the service
    ffconfig.guard_from_env()
    if a.nice and hasattr(os, "nice"):
        os.nice(a.nice)
    write_instrumental(a.src, a.dst, Separator(a.model, a.threads))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("self_check")
    r = sp.add_parser("refs")
    r.add_argument("--backup", required=True)
    r.add_argument("--root", required=True)
    al = sp.add_parser("align")
    al.add_argument("--root", required=True)
    al.add_argument("--out", required=True)
    al.add_argument("--pilot")
    al.add_argument("--models")
    al.add_argument("--sep-model", default="Kim_Vocal_2.onnx")
    al.add_argument("--align-model", default="model_int8.onnx")
    al.add_argument("--threads", type=int, default=4)
    al.add_argument("--limit", type=int, default=0)
    al.add_argument("--keep-vocals", action="store_true")
    ru = sp.add_parser("run", help="resumable batch over the libraries")
    ru.add_argument("--root", action="append", required=True)
    ru.add_argument("--out", required=True)
    ru.add_argument("--models")
    ru.add_argument("--sep-model", default="Kim_Vocal_2.onnx")
    ru.add_argument("--align-model", default="model_int8.onnx")
    ru.add_argument("--threads", type=int, default=4)
    ru.add_argument("--nice", type=int, default=19)
    ru.add_argument("--limit", type=int, default=0, help="process at most this many songs (0 = all)")
    ru.add_argument("--only", help="only songs whose key contains this text")
    ru.add_argument("--stop-file")
    ru.add_argument("--pause-file")
    ka = sp.add_parser("karaoke", help="one song without the voice")
    ka.add_argument("--in", dest="src", required=True)
    ka.add_argument("--out", dest="dst", required=True)
    ka.add_argument("--model", required=True)
    ka.add_argument("--threads", type=int, default=4)
    ka.add_argument("--nice", type=int, default=19)
    sc = sp.add_parser("score")
    sc.add_argument("--out", required=True)
    sc.add_argument("--backup", required=True)
    sc.add_argument("--pilot", required=True)
    a = p.parse_args()
    if a.cmd == "self_check":
        self_check()
    elif a.cmd == "refs":
        cmd_refs(a)
    elif a.cmd == "align":
        cmd_align(a)
    elif a.cmd == "run":
        cmd_run(a)
    elif a.cmd == "karaoke":
        cmd_karaoke(a)
    elif a.cmd == "score":
        cmd_score(a)


if __name__ == "__main__":
    main()
