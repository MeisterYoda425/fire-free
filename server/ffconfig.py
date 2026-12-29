"""
Settings of the Fire Free service: one file `settings.ini` next to the scripts, environment variables win over it.

  load()/bootstrap()  read + validate (German errors, a bad value falls back to the safe one). The first start writes the file:
                      an EXISTING installation (musicfix-state.json is there) gets today's behaviour and today's folders,
                      a NEW one only the harmless features. `installation.json` remembers which of the two it is, so a
                      deleted settings.ini never turns a new installation into an "everything on" one.
  CUR                 the settings of the running pass (trailers.py swaps it only between two steps)
  guard               an audit hook: nothing outside the chosen folders is scanned, read below a media mount, or written
                      (real path, so symlinks count; HOME, temp and the service's own files excepted; "nicht anfassen" wins)
Standard library only.
"""
import configparser
import json
import os
import re
import sys
import tempfile
import threading
import time

HOME = os.environ.get("FF_HOME") or os.path.dirname(os.path.abspath(__file__))  # state and settings; the ready-made image keeps them apart from the scripts
INI, MARK = "settings.ini", "installation.json"
SKIP_DIRS = {"@eadir", "#recycle", "#snapshot", "@tmp", "@sharebin", "@recently-snapshot", "@recycle"}  # Synology / QNAP system folders

# (key, group, label, kind, new installation, existing installation, risky, help)
# kind "s" = aus/an, "p" = aus/probelauf/an. risky: the page asks twice; "p" switches start in Probelauf.
FEATURES = [
    ("trailer", "Filme und Serien", "Trailer laden", "s", "an", "an", False, "Lädt fehlende Trailer neben Film oder Serie."),
    ("titelmusik", "Filme und Serien", "Titelmusik", "s", "an", "an", False, "Lädt fehlende theme.mp3."),
    ("vorhandene_ersetzen", "Filme und Serien", "Vorhandene Trailer und Titelmusik ersetzen", "p", "aus", "an", True,
     "Ersetzt auch Dateien, die schon da sind, und löscht Titelmusik schlechter Qualität."),
    ("trailer_schneiden", "Filme und Serien", "KinoCheck-Vorspann, Abspann und Ränder schneiden", "p", "aus", "an", True,
     "Kodiert vorhandene Trailer neu."),
    ("filmordner", "Filme und Serien", "Filmordner anlegen", "p", "aus", "an", True, "Verschiebt lose Filme in eigene Ordner."),
    ("aufraeumen", "Filme und Serien", "Bibliothek aufräumen (umbenennen)", "p", "aus", "an", True,
     "Benennt Filme und Serien einmal nach Jellyfins Schema um; ein Rückgängig-Skript wird geschrieben."),
    ("ignore_datei", "Filme und Serien", "Leere .ignore im Hauptordner entfernen", "p", "aus", "an", True,
     "Eine leere .ignore im Bibliotheksordner blendet in Jellyfin alles aus."),
    ("musikvideos", "Musikvideos", "Musikvideos laden", "p", "aus", "an", True, "Sucht offizielle Videos zu deinen Songs und legt die Bibliothek Musikvideos an."),
    ("musikvideos_4k", "Musikvideos", "Musikvideos durch 4K ersetzen", "p", "aus", "an", True, "Ersetzt vorhandene 1080p-Videos, wenn es ein 4K-Original gibt."),
    ("musikvideos_vorhandene", "Musikvideos", "Vorhandene Musikvideos ordnen", "p", "aus", "an", True,
     "Künstlerordner auflösen, Cover, nfo, Suchtitel und Genres vorhandener Videos neu schreiben."),
    ("musikvideos_umpacken", "Musikvideos", "Musikvideos umpacken (mp4 zu mkv)", "p", "aus", "an", True, "Verlustfrei; Originale bleiben in .originale."),
    ("musik_tags", "Musik", "Musik-Tags und Liedtexte reparieren", "p", "aus", "an", True, "Ändert Tags und .lrc-Dateien; die alten Werte werden gesichert."),
    ("genres", "Musik", "Genres aus MusicBrainz", "p", "aus", "an", True, "Schreibt saubere Genres in die Musikdateien."),
    ("mixplaylists", "Musik", "Mix-Playlists aufteilen (feste Ordnerliste)", "p", "aus", "an", True,
     "Playlist-Ordner werden einmal zu Albumordnern und Jellyfin-Playlists."),
    ("mix_erkennen", "Musik", "Mix-Playlists automatisch erkennen", "p", "aus", "probelauf", True,
     "Neue Ordner mit gemischten Songs werden zu Wiedergabelisten. Probelauf: nur vorschlagen und fragen."),
    ("karaoke", "Musik", "Karaoke-Spuren auf Anfrage", "s", "aus", "an", False, "Trennt auf Wunsch der App die Stimme aus einem Lied; braucht die Modelle für wortgenaue Liedtexte."),
    ("takt", "Musik", "Tempo und Tonart messen", "s", "aus", "an", False, "Für Übergänge im Takt und den Lauf-Mix; liest die Lieder nur. Braucht die Pakete der wortgenauen Liedtexte."),
    ("wortgenau", "Musik", "Wortgenaue Liedtexte", "s", "aus", "an", False, "Berechnet Zeiten je Wort (viel Rechenzeit) und trägt sie in die .lrc ein (Symfonium); Originale im Ordner des Dienstes."),
    ("wortgenau_laden", "Musik", "Modelle für wortgenaue Liedtexte herunterladen", "s", "aus", "aus", True,
     "Lädt einmalig etwa 400 MB (Sprachmodell: CC-BY-NC, nur private Nutzung)."),
    ("dj_stimme", "Musik", "Eigene Stimme für den KI-DJ", "s", "aus", "aus", True,
     "Spricht Ansagen und Hintergründe des DJ auf diesem Gerät vor, kostenlos und ohne fremden Dienst. Lädt einmalig etwa 6 GB; braucht beim Sprechen etwa 10 GB Arbeitsspeicher und bis zu 8 Prozessorkerne."),
    ("dj_geschichten", "Musik", "Hintergründe zu Liedern für den KI-DJ", "s", "aus", "aus", False,
     "Sucht je Lied, Album und Künstler einen Wikipedia-Artikel (dorthin gehen nur diese drei Namen) und lässt Gemini daraus kurze Texte schreiben, mit deinem eigenen Schlüssel. Schlüssel und Tagesgrenze stehen unten auf dieser Seite."),
    ("umwandeln", "Videos umwandeln", "Videos umwandeln", "p", "aus", "an", True, "Macht Videos überall abspielbar; Originale bleiben in .originale."),
    ("umwandeln_umpacken", "Videos umwandeln", "· umpacken (verlustfrei, MKV)", "s", "an", "an", False, ""),
    ("umwandeln_ton", "Videos umwandeln", "· passende Tonspur ergänzen", "s", "an", "an", False, ""),
    ("umwandeln_video", "Videos umwandeln", "· Bild neu kodieren", "s", "aus", "an", True, "Sehr viel Rechenzeit, auf schwachen NAS Tage je Film."),
    ("umwandeln_gpu", "Videos umwandeln", "· mit Grafikeinheit statt Prozessor", "s", "aus", "aus", False,
     "Braucht /dev/dri (Intel/AMD) oder NVIDIA im Container; sonst wird nicht neu kodiert."),
    ("umwandeln_beim_schauen", "Videos umwandeln", "· weiterrechnen, während jemand schaut", "s", "aus", "aus", False,
     "Aus: Neu kodieren macht Pause, solange ein Video läuft. An: schneller fertig, Videos starten dafür langsamer."),
    ("umwandeln_kleiner", "Videos umwandeln", "· große Filme und Folgen verkleinern", "s", "aus", "aus", True,
     "Nachts, alle Ton- und Untertitelspuren bleiben. Platz wird erst frei, wenn auch die Originale gelöscht werden."),
    ("umwandeln_originale_loeschen", "Videos umwandeln", "· geprüfte Originale nach 7 Tagen löschen", "s", "aus", "aus", True,
     "Nur wenn der umgewandelte Film vollständig ist. Lässt sich nicht rückgängig machen."),
    ("videos_pruefen", "Videos umwandeln", "Kaputte Videos finden", "s", "aus", "aus", False,
     "Prüft nach und nach, ob Filme und Folgen bis zum Ende lesbar sind, wenn niemand schaut: nachts von 3 bis 6 Uhr, sonst erst, wenn nichts mehr umzuwandeln ist. Meldet nur, ändert nichts. Ergebnis im Bibliotheks-Check."),
    ("homeassistant", "Home Assistant", "Home Assistant verbinden", "s", "aus", "aus", False,
     "Die Apps zeigen und schalten dann die Geräte, die du weiter unten freigibst. Es ist nichts vorausgewählt."),
    ("ha_filmlicht", "Home Assistant", "Licht passt zum Film", "s", "aus", "aus", False,
     "Gewählte Lampen werden beim Film dunkler, bei Pause sanft heller und danach wieder wie vorher. Was du selbst schaltest, bleibt so."),
    ("ha_musiklicht", "Home Assistant", "Licht folgt der Musik", "s", "aus", "aus", False,
     "Gewählte Farblampen nehmen beim Musikhören die Farben des Covers an und danach wieder ihre alte Farbe. Das Filmlicht geht vor."),
    ("zitate", "Filme und Serien", "Szenen über Zitate finden", "s", "aus", "aus", False,
     "Liest nach und nach die Untertitel aller Filme und Folgen in eine Suche ein, dann findest du eine Stelle über einen Satz daraus. Nur Text-Untertitel, Pause beim Schauen."),
    ("sicherung", "Dienst", "Jellyfin jede Woche sichern", "s", "aus", "aus", False,
     "Konten, gesehene Titel, Favoriten und Playlists, mit Jellyfins eigener Sicherung und nur, wenn niemand schaut. Alte Sicherungen löscht der Dienst nicht."),
    ("automatik", "Dienst", "Durchläufe automatisch", "s", "an", "an", False,
     "Aus: Durchläufe und wortgenaue Texte starten nur über „Jetzt kompletten Durchlauf starten“ auf der Status-Seite."),
    ("waechter", "Dienst", "Wächter", "s", "an", "an", False, "Meldet, wenn eine Bibliothek plötzlich schrumpft. Liest nur."),
    ("statusseite", "Dienst", "Status-Seite", "s", "an", "an", False, "Aus heißt auch: keine wortgenauen Texte für die App. Wirkt nach einem Neustart."),
    ("steuerung", "Dienst", "Steuerung auf der Status-Seite", "s", "an", "an", False, "Wirkt nur mit STATUS_PASSWORD."),
]
BY_KEY = {f[0]: f for f in FEATURES}
AREAS = [("filme", "Filme", "movies"), ("serien", "Serien", "tvshows"), ("musik", "Musik", "music"), ("playlists", "Playlist-Alben", None),
         ("musikvideos", "Musikvideos", "musicvideos"), ("umwandeln", "Videos umwandeln (leer = Filme und Serien)", None)]
AREA_KEYS = [a[0] for a in AREAS]
LEGACY_FOLDERS = {"filme": ["/data/Filme"], "serien": ["/data/Serien"], "musik": ["/data/Musik"], "playlists": ["/data/Musik-Playlists"],
                  "musikvideos": ["/data/Musikvideos"], "umwandeln": ["/data/Filme", "/data/Serien", "/data/GFilme", "/data/GSerien"]}
# own files of the existing installation below /data, besides the libraries (backups, journals, collections, word lyrics)
LEGACY_EXTRA = ["/data/" + x for x in ("Originale", "AV1-Originale", "Lyrics-Alt", "Musik-Playlists-m3u", "musicfix-playlists-plan", "auditfix-moved",
                                      "configstorage/data/collections", "fire-free-lyricalign", "Hoerspiele", "Bücher")]
VALUES = {  # key -> (env name, default, check, help)
    "umwandeln_zeit": ("CONVERT_HOURS", "23-7", lambda v: re.fullmatch(r"immer|\d{1,2}-\d{1,2}", v) and all(int(x) <= 24 for x in re.findall(r"\d+", v)),
                       "Uhrzeiten zum Neu-Kodieren: 23-7, 8-17 oder immer"),
    "max_hoehe": ("MAX_HEIGHT", "1080", lambda v: v.isdigit() and 360 <= int(v) <= 4320, "höchste Auflösung der Trailer"),
    "pause_stunden": ("INTERVAL_HOURS", "24", lambda v: re.fullmatch(r"\d+(\.\d+)?", v) and 0.1 <= float(v) <= 720, "Stunden zwischen zwei Durchläufen"),
    "musikvideo_mindesthoehe": ("MV_MIN_HEIGHT", "240", lambda v: v.isdigit() and 144 <= int(v) <= 2160,
                                "kleinste Bildhöhe offizieller Musikvideos (ältere Bands gibt es nur in 360p bis 480p)"),
    "geschichten_anfragen": ("STORIES_PER_DAY", "40", lambda v: v.isdigit() and int(v) <= 500, "Anfragen an Gemini am Tag für die Hintergründe des KI-DJs, je etwa acht Lieder"),
    "stimme_platz": ("VOICE_GB", "2", lambda v: v.isdigit() and 1 <= int(v) <= 50, "GB für die vorab gesprochenen Sätze des KI-DJs"),
    "path_map": ("PATH_MAP", "", lambda v: all(re.fullmatch(r"\s*/[^=]+=\s*/[^=]+", p) for p in v.split("|") if p.strip()),
                 "wenn Jellyfin die Ordner anders sieht: /jellyfin-pfad=/pfad-hier | /noch-einer=/pfad"),
    "mixplaylist_ordner": ("MIXPLAYLIST_FOLDERS", "", lambda v: "/" not in v, "Namen der Playlist-Ordner im Musikordner (für mixplaylists), mit | getrennt"),
}
ONE_SHOT = ("aufraeumen", "mixplaylists", "musikvideos_umpacken")


def skip_dir(name):
    """Folders no scan may enter: the NAS's own hidden helpers."""
    return name.lower() in SKIP_DIRS


def uniq(xs):
    return list(dict.fromkeys(xs))


def below(path, root):
    r = root.rstrip("/\\")
    return path == root or path == r or path.startswith(r + os.sep) or path.startswith(r + "/")


def under(path, roots):
    return any(below(path, r) for r in roots)


class Config:
    """One snapshot. values: feature/value key -> text; folders: area -> list or None (= auto); roots: what is really used."""

    def __init__(self, legacy=False):
        self.legacy, self.values, self.folders = legacy, {}, {a: None for a in AREA_KEYS}
        self.exclude, self.errors, self.fixed, self.notes = [], [], set(), []
        self.roots = {a: [] for a in AREA_KEYS}
        self.vfolders = []

    def get(self, key):
        return self.values.get(key, "")

    def on(self, key):
        return self.values.get(key) == "an"

    def dry(self, key):
        return self.values.get(key) == "probelauf"

    def active(self, key):
        return self.values.get(key) in ("an", "probelauf")

    def pathmap(self):
        out = []
        for p in self.get("path_map").split("|"):
            a, _, b = p.partition("=")
            if a.strip() and b.strip():
                out.append((a.strip().rstrip("/"), b.strip().rstrip("/")))
        return sorted(out, key=lambda t: -len(t[0]))

    def convert_roots(self):
        return self.roots["umwandeln"] or (self.roots["filme"] + self.roots["serien"])

    def video_roots(self):
        """Where trailers and theme music may go."""
        return uniq(self.roots["filme"] + self.roots["serien"] + (self.roots["umwandeln"] if self.legacy else []))

    def music_roots(self):
        return self.roots["musik"] + self.roots["playlists"]

    def all_roots(self):
        return uniq([r for a in AREA_KEYS for r in self.roots[a]])


CUR = Config()  # everything off until trailers.py loads the file


# ---------- path mapping: what Jellyfin calls a folder -> what this service calls it ----------

def map_in(path, pm):
    for a, b in pm:
        if path == a or path.startswith(a + "/"):
            return b + path[len(a):]
    return path


def map_out(path, pm):
    for a, b in pm:
        if path == b or path.startswith(b + "/"):
            return a + path[len(b):]
    return path


def map_answer(obj, pm):
    """A Jellyfin answer with every item Path and library location in our view. Without PATH_MAP the answer is untouched."""
    if not pm:
        return obj
    if isinstance(obj, dict):
        for it in obj.get("Items") or []:
            if isinstance(it, dict) and isinstance(it.get("Path"), str):
                it["Path"] = map_in(it["Path"], pm)
    elif isinstance(obj, list):
        for it in obj:
            if isinstance(it, dict) and isinstance(it.get("Locations"), list):
                it["Locations"] = [map_in(x, pm) for x in it["Locations"]]
    return obj


# ---------- read / write ----------

def split_list(text):
    return uniq([x.strip() for x in re.split(r"[|\n]", text or "") if x.strip()])


def bad_folder(p, mounts, home, legacy=False):
    """Why a folder may not be chosen, or ''."""
    if legacy and p in [x for v in LEGACY_FOLDERS.values() for x in v]:
        return ""
    if not os.path.isabs(p) or ".." in re.split(r"[/\\]", p):
        return "kein vollständiger Pfad"
    real, rh = os.path.realpath(p), os.path.realpath(home)
    if below(rh, real):
        return "enthält den Ordner des Dienstes"
    if below(real, rh):
        return "liegt im Ordner des Dienstes"
    if not under(real, [os.path.realpath(m) for m in mounts]):
        return "nicht in den Container eingehängt"
    return ""


def defaults(legacy):
    v = {f[0]: f[5 if legacy else 4] for f in FEATURES}
    v.update({k: d[1] for k, d in VALUES.items()})
    return v


def all_off(c):
    c.values.update({f[0]: "aus" for f in FEATURES})
    c.values["statusseite"] = "an"  # so the reason can be seen


def parse(text, legacy=False, env=None, home=None, mounts=None):
    """settings.ini text -> Config. Never raises."""
    home = home or HOME
    env = os.environ if env is None else env
    mounts = list_mounts(home) if mounts is None else mounts
    c = Config(legacy)
    c.values = defaults(False)  # a key the file does not name (newer version): the harmless value
    cp = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",), comment_prefixes=("#", ";"))
    broken = False
    try:
        cp.read_string((text or "").lstrip("\ufeff"))
    except configparser.Error as e:
        broken = True
        c.errors.append("settings.ini ist nicht lesbar (" + str(e).splitlines()[0][:100] + "): alle Funktionen bleiben aus")
        cp = configparser.ConfigParser()

    def sec(n):
        return dict(cp.items(n)) if cp.has_section(n) else {}
    funk, werte, ordner = sec("funktionen"), sec("werte"), sec("ordner")
    for s, names in ((funk, BY_KEY), (werte, VALUES), (ordner, AREA_KEYS + ["nicht_anfassen"])):
        for k in s:
            if k not in names and k != "audit":  # "audit" was a switch until 22.12.2026: still in older settings.ini files
                c.errors.append(f"settings.ini: unbekannter Eintrag {k!r} (Tippfehler?)")
    for f in FEATURES:
        key, allowed = f[0], ("aus", "an") if f[3] == "s" else ("aus", "probelauf", "an")
        if key in funk:
            v = funk[key].strip().lower()
            v = {"ja": "an", "true": "an", "1": "an", "on": "an", "nein": "aus", "false": "aus", "0": "aus", "off": "aus"}.get(v, v)
            if v in allowed:
                c.values[key] = v
            else:
                c.values[key] = "an" if key == "statusseite" else "aus"
                c.errors.append(f"settings.ini: {key} = {v!r} ist ungültig (erlaubt: {', '.join(allowed)}), bleibt {c.values[key]}")
        e = env.get("FF_" + key.upper())
        if e is not None and e.strip():
            v = e.strip().lower()
            if v in allowed:
                c.values[key] = v
                c.fixed.add(key)
            else:
                c.errors.append(f"Umgebungsvariable FF_{key.upper()} = {v!r} ist ungültig (erlaubt: {', '.join(allowed)}), wird ignoriert")
    for k, (name, _d, ok, hlp) in VALUES.items():
        for src, v in (("settings.ini", werte.get(k)), ("Umgebungsvariable " + name, env.get(name))):
            if v is None or not v.strip():
                continue
            v = v.strip()
            try:
                good = bool(ok(v))
            except ValueError:
                good = False
            if good:
                c.values[k] = v
                if src != "settings.ini":
                    c.fixed.add(k)
            else:
                c.errors.append(f"{src}: {k} = {v!r} ist ungültig ({hlp}), nehme {c.values[k] or 'nichts'}")
    for a in AREA_KEYS:
        e = env.get("FF_FOLDERS_" + a.upper())
        raw = e if e and e.strip() else ordner.get(a)
        if e and e.strip():
            c.fixed.add("ordner:" + a)
        if raw is None and a in ("playlists", "umwandeln"):
            raw = ""
        if raw is None or raw.strip().lower() == "auto":
            c.folders[a] = [] if broken else None
            continue
        c.folders[a] = []
        for p in split_list(raw):
            p = p.rstrip("/\\") or p
            why = bad_folder(p, mounts, home, legacy)
            if why:
                c.errors.append(f"Ordner {p} ({a}): {why}, wird nicht benutzt")
            else:
                c.folders[a].append(p)
    ex = env.get("FF_EXCLUDE")
    if ex and ex.strip():
        c.fixed.add("ordner:nicht_anfassen")
    for p in split_list(ex if ex and ex.strip() else ordner.get("nicht_anfassen")):
        if os.path.isabs(p):
            c.exclude.append(os.path.normpath(p))
        else:  # an exclude that cannot be understood must not quietly exclude nothing
            c.errors.append(f"nicht_anfassen: {p!r} ist kein vollständiger Pfad. Zur Sicherheit sind alle Funktionen aus, bis das stimmt")
            broken = True
    if broken:
        all_off(c)
    return resolve(c, [], mounts, home)


def resolve(c, vfolders, mounts=None, home=None):
    """Fills c.roots: the chosen folders, or (auto) the folders of Jellyfin's libraries of that type that exist here.
    Missing ones are dropped with one note (an existing installation keeps its fixed folders, as before)."""
    home = home or HOME
    mounts = list_mounts(home) if mounts is None else mounts
    c.vfolders = vfolders or c.vfolders
    c.notes = []
    for a, label, ctype in AREAS:
        if c.folders[a] is not None:
            want = c.folders[a]
        else:
            want = uniq([loc.rstrip("/\\") for v in c.vfolders if ctype and (v.get("CollectionType") or "").lower() == ctype for loc in v.get("Locations") or []])
        c.roots[a] = []
        for p in want:
            if c.legacy and c.folders[a] is not None and p in LEGACY_FOLDERS[a] and not excluded(p, c.exclude):
                c.roots[a].append(p)
            elif os.path.isdir(p) and not bad_folder(p, mounts, home) and not excluded(p, c.exclude):
                c.roots[a].append(p)
            else:
                c.notes.append(f"{label}: Ordner {p} ist hier nicht vorhanden oder ausgeschlossen und wird nicht benutzt (eingehängt? PATH_MAP?)")
        if not want and ctype and c.vfolders and c.folders[a] is None:
            c.notes.append(f"{label}: keine solche Bibliothek in Jellyfin gefunden, die Funktionen dafür ruhen")
    return c


def excluded(p, exclude):
    r = os.path.normcase(os.path.realpath(p))
    return any(below(r, os.path.normcase(os.path.realpath(e))) for e in exclude)


def render(legacy):
    """The text of a new settings.ini (documented)."""
    v = defaults(legacy)
    out = ["# Einstellungen des Fire-Free-Dienstes. Jede Änderung gilt ab dem nächsten Durchlauf.",
           "# Schalter: aus, probelauf (nur ins Protokoll schreiben, nichts ändern), an.",
           "# Umgebungsvariablen (z. B. FF_TRAILER=aus) gehen vor. Erklärung: README-Server.md", "", "[funktionen]"]
    group = None
    for f in FEATURES:
        if f[1] != group:
            group = f[1]
            out += ["", "# ---- " + group]
        out += (["# " + f[7]] if f[7] else []) + [f"{f[0]} = {v[f[0]]}"]
    out += ["", "[ordner]", "# Welche Ordner der Dienst anfassen darf, mit | getrennt. auto = die Bibliotheken, die Jellyfin meldet.",
            "# Außerhalb dieser Ordner wird nichts gelesen oder geändert."]
    for a, label, _t in AREAS:
        out += ["# " + label, f"{a} = " + (" | ".join(LEGACY_FOLDERS[a]) if legacy else ("" if a in ("umwandeln", "playlists") else "auto"))]
    out += ["# Diese Ordner (mit allem darunter) werden nie angefasst, auch wenn sie oben stehen", "nicht_anfassen =", "", "[werte]"]
    for k, (_e, d, _o, h) in VALUES.items():
        out += ["# " + h, f"{k} = {d}"]
    return "\n".join(out) + "\n"


def atomic(path, text):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


WRITE_LOCK = threading.Lock()


def set_key(section, key, value, home=None):
    """Change one line of settings.ini; comments and everything else stay. Atomic."""
    path = os.path.join(home or HOME, INI)
    if "\n" in value or "\r" in value:
        raise ValueError("Zeilenumbruch im Wert")
    with WRITE_LOCK:
        try:
            with open(path, encoding="utf-8-sig") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            lines = render(is_legacy(home or HOME)).splitlines()
        cur, end, done, drop, out = None, None, False, False, []
        for ln in lines:
            m = re.match(r"\s*\[([^\]]+)\]\s*$", ln)
            if m:
                cur, drop = m.group(1).strip().lower(), False
            elif drop and ln[:1] in (" ", "\t") and ln.strip():
                continue  # continuation lines of the old value
            else:
                drop = False
                k = re.match(r"([^=#;\s][^=]*)=", ln)
                if cur == section and k and k.group(1).strip().lower() == key:
                    drop = True
                    if done:
                        continue
                    done = True
                    ln = f"{key} = {value}"
            out.append(ln)
            if cur == section:
                end = len(out)
        if not done:
            if end is None:
                out += ["", f"[{section}]"]
                end = len(out)
            out.insert(end, f"{key} = {value}")
        atomic(path, "\n".join(out) + "\n")


def read_mark(home):
    try:
        with open(os.path.join(home, MARK), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_mark(home, d):
    atomic(os.path.join(home, MARK), json.dumps(d, ensure_ascii=False))


def is_legacy(home):
    """An installation from before settings.ini. Only the full service ever wrote musicfix-state.json."""
    m = read_mark(home)
    if m.get("art") in ("neu", "bestand"):
        return m["art"] == "bestand"
    return not os.path.exists(os.path.join(home, INI)) and os.path.exists(os.path.join(home, "musicfix-state.json"))


def bootstrap(log, home=None, env=None, mounts=None):
    """First thing at the start: write settings.ini if there is none, load it, log what is wrong. Returns the Config."""
    home = home or HOME
    legacy = is_legacy(home)
    path = os.path.join(home, INI)
    try:
        if not read_mark(home).get("art"):
            write_mark(home, {"art": "bestand" if legacy else "neu"})
        if not os.path.exists(path):
            atomic(path, render(legacy))
            log("Einstellungen: settings.ini angelegt, " + ("vorhandene Installation erkannt: alles bleibt, wie es war" if legacy else
                "neue Installation: an sind nur Trailer, Titelmusik, Wächter und Status-Seite"))
    except OSError as e:
        log(f"✗ Einstellungen: {HOME if home is None else 'Ordner des Dienstes'} ist nicht beschreibbar ({e.strerror or e}): es gelten die Vorgaben")
        if not os.path.exists(path):
            return parse(render(legacy), legacy, env, home, mounts)
    c = load(home, env, mounts)
    for e in c.errors:
        log("✗ Einstellungen: " + e)
    return c


def load(home=None, env=None, mounts=None):
    home = home or HOME
    try:
        with open(os.path.join(home, INI), encoding="utf-8-sig") as f:
            text = f.read()
    except FileNotFoundError:
        text = render(is_legacy(home))
    except (OSError, UnicodeDecodeError):
        text = "[kaputt\n"  # unreadable: everything off
    return parse(text, is_legacy(home), env, home, mounts)


def transitions(c, home=None):
    """[(key, old, new)] of the one-shot features since the last call (remembered in installation.json)."""
    home = home or HOME
    m = read_mark(home)
    old, now = m.get("zuletzt"), {k: c.get(k) for k in ONE_SHOT}
    if old == now:
        return []
    m["zuletzt"] = now
    m.setdefault("art", "bestand" if c.legacy else "neu")
    write_mark(home, m)
    if not isinstance(old, dict):  # very first call: an existing installation did not switch anything
        old = now if c.legacy else {k: "aus" for k in now}
    return [(k, old.get(k), v) for k, v in now.items() if old.get(k) != v]


# ---------- mounts, folder list for the page ----------

_PLAIN = threading.local()  # .on: this thread lists folders for the settings page (names only), the guard lets it


class unguarded:
    def __enter__(self):
        _PLAIN.on = True

    def __exit__(self, *a):
        _PLAIN.on = False


def list_mounts(home=None):
    """Media mounts of the container (MEDIA_MOUNTS=/data:/media2 overrides), without system mounts and our own folder."""
    home = home or HOME
    if os.environ.get("MEDIA_MOUNTS"):
        return [p.rstrip("/\\") for p in os.environ["MEDIA_MOUNTS"].split(os.pathsep) if p.strip()]
    out = ["/data"] if os.path.isdir("/data") else []
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
            for ln in f:
                left, _, right = ln.partition(" - ")
                p = re.sub(r"\\(\d{3})", lambda m: chr(int(m.group(1), 8)), left.split()[4])
                if right.split()[0] in ("proc", "sysfs", "devpts", "cgroup", "cgroup2", "mqueue", "overlay", "tmpfs", "devtmpfs"):
                    continue
                if p == "/" or re.match(r"/(proc|sys|dev|etc|run|boot|usr|var|lib)(/|$)", p) or p == home:
                    continue
                out.append(p)
    except (OSError, IndexError):
        pass
    return uniq(out)


def list_folders(c, mounts=None, home=None, limit=400):
    """For the settings page: Jellyfin's libraries, the mounts with two levels below, and what is chosen now.
    File counts only for chosen folders (others are never scanned)."""
    home = home or HOME
    mounts = list_mounts(home) if mounts is None else mounts
    src = {}
    for v in c.vfolders:
        for loc in v.get("Locations") or []:
            src.setdefault(loc.rstrip("/\\"), "Jellyfin: " + (v.get("Name") or "?"))
    chosen = set(c.all_roots()) | {p for v in c.folders.values() for p in (v or [])}

    def kids(d):
        try:
            with os.scandir(d) as it:
                return sorted(e.path for e in it if not e.name.startswith(".") and not skip_dir(e.name) and e.is_dir(follow_symlinks=False))
        except OSError:
            return []
    with unguarded():
        for m in mounts:
            for p in [m] + [q for a in kids(m) for q in [a] + kids(a)]:
                if not below(p, home) and len(src) < limit:
                    src.setdefault(p, "Ordner")
        for p in sorted(chosen) + c.exclude:
            src.setdefault(p, "Ordner")
        out = []
        for p in sorted(src):
            n = count_files(p, c.exclude) if p in chosen and os.path.isdir(p) else None
            out.append({"pfad": p, "quelle": src[p], "da": os.path.isdir(p), "lesbar": os.access(p, os.R_OK | os.X_OK), "schreibbar": os.access(p, os.W_OK),
                        "dateien": n, "gesperrt": "" if c.legacy and p in chosen else bad_folder(p, mounts, home)})
    return out


_COUNT = {}


def count_files(root, exclude=(), max_s=10.0):
    """Number of files below root (cached an hour); '>n' when counting takes too long. Excluded folders do not count."""
    now = time.time()
    hit = _COUNT.get(root)
    if hit and now - hit[0] < 3600:
        return hit[1]
    n, res = 0, None
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".") and not skip_dir(x) and not (exclude and excluded(os.path.join(d, x), exclude))]
        n += len(files)
        if time.time() - now > max_s:
            res = f">{n}"
            break
    _COUNT[root] = (now, res or n)
    return res or n


# ---------- the guard ----------

class Denied(PermissionError):
    pass


def _norm(p):
    return os.path.normcase(os.path.realpath(p))


class Policy:
    def __init__(self, roots, exclude=(), extra=(), mounts=(), flat=()):
        lex = lambda ps: [os.path.normcase(os.path.abspath(p)) for p in ps]  # noqa: E731
        self.roots = uniq([_norm(p) for p in roots])
        self.exclude = uniq([_norm(p) for p in exclude] + lex(exclude))
        self.extra = uniq([_norm(p) for p in extra])
        self.own = lex(extra)  # reading a link of ours: venv/bin/python points to /usr/local/bin/python
        self.mounts = uniq([_norm(p) for p in mounts] + lex(mounts))
        self.flat = [_norm(p) for p in flat]  # files directly in these folders (old journals in /data)
        self.lex = uniq(self.mounts + lex(roots) + self.roots + self.exclude)

    def why(self, path, write):
        """'' = allowed, else the German reason. The real path decides: a link counts as what it points to."""
        lex, p = os.path.normcase(os.path.abspath(path)), _norm(path)
        if under(p, self.extra) or (not write and under(lex, self.own)):
            return ""
        if under(p, self.exclude) or under(lex, self.exclude):
            return "steht auf der Liste nicht_anfassen"
        if under(p, self.roots):
            return ""
        if os.path.dirname(p) in self.flat and not os.path.isdir(p):
            return ""
        return "liegt nicht in den gewählten Ordnern" if write or under(p, self.mounts) or under(lex, self.lex) else ""

    def whole(self, path):
        """Moving or deleting a folder: refuse when it is (or holds) a chosen folder, or holds something excluded."""
        p = _norm(path)
        if any(below(r, p) for r in self.roots):
            return "ist ein gewählter Hauptordner"
        if any(below(e, p) for e in self.exclude):
            return "enthält einen Ordner von der Liste nicht_anfassen"
        return ""


POLICY = [None]
_HOOKED = []
_W = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _full(path, fd=None):
    """Path argument of an audit event as text, or None (file descriptors)."""
    if isinstance(path, int) or path is None:
        return None
    try:
        s = os.fsdecode(path)
    except TypeError:
        return None
    if isinstance(fd, int) and fd >= 0 and not os.path.isabs(s):
        try:
            return os.path.join(os.readlink(f"/proc/self/fd/{fd}"), s)
        except OSError:
            return None
    return s


def check(path, write=True, whole=False):
    pol = POLICY[0]
    if pol is None or getattr(_PLAIN, "on", False):
        return
    s = _full(path)
    if not s:
        return
    if not write and not under(os.path.normcase(os.path.abspath(s)), pol.lex):  # fast: reads outside the media folders (Python's own files)
        return
    why = pol.why(s, write) or (pol.whole(s) if whole else "")
    if why:
        raise Denied(13, f"nicht erlaubt ({why})", s)


def _entry(path, fd=None, whole=False):
    """rename / remove / mkdir: for a symlink the link itself is meant, so its folder must be allowed, not its target."""
    s = _full(path, fd)
    if s:
        check(os.path.dirname(os.path.abspath(s)) if os.path.islink(s) else s, True, whole and not os.path.islink(s))


def _hook(event, args):
    if POLICY[0] is None:
        return
    if event == "open":
        path, mode, flags = args
        s = _full(path)
        if s and s != os.devnull and not s.startswith(("/dev/", "/proc/")):
            check(s, (isinstance(flags, int) and bool(flags & _W)) or (isinstance(mode, str) and any(x in mode for x in "wax+")))
    elif event in ("os.listdir", "os.scandir"):
        check("." if not args or args[0] is None else args[0], False)
    elif event in ("os.rename", "os.link"):
        _entry(args[0], args[2], event == "os.rename")
        _entry(args[1], args[3])
    elif event in ("os.remove", "os.rmdir", "os.mkdir"):
        _entry(args[0], args[-1], event == "os.rmdir")
    elif event == "os.symlink":
        check(args[1], True)
    elif event in ("os.chmod", "os.chown", "os.utime", "os.truncate"):
        check(args[0], True)
    elif event == "shutil.rmtree":
        _entry(args[0], None, True)
    elif event == "subprocess.Popen":
        for a in args[1] if isinstance(args[1], (list, tuple)) else []:  # Windows hands over one joined line
            s = _full(a)
            if s and os.path.isabs(s):
                check(s, False)


def policy_for(c, home=None, mounts=None, extra=()):
    home = home or HOME
    mounts = list_mounts(home) if mounts is None else mounts
    ex = [home, tempfile.gettempdir(), sys.prefix] + list(extra) + (LEGACY_EXTRA if c.legacy else [])
    return Policy(c.all_roots(), c.exclude, ex, mounts, ["/data"] if c.legacy else [])


def guard(policy):
    """Switch the guard on (an audit hook cannot be removed again, but None makes it idle)."""
    POLICY[0] = policy
    if policy is not None and not _HOOKED:
        _HOOKED.append(1)
        sys.addaudithook(_hook)


def guard_env(p):
    """The policy for a child process (lyricsalign.py), as an environment value."""
    return json.dumps({"roots": p.roots, "exclude": p.exclude, "extra": p.extra, "mounts": p.mounts, "flat": p.flat})


def guard_from_env():
    d = os.environ.get("FF_GUARD")
    if d:
        guard(Policy(**json.loads(d)))


def self_check():
    import ffconfig_test  # next to this file (only for tests; the service runs without it)
    ffconfig_test.run()


if __name__ == "__main__":
    sys.modules.setdefault("ffconfig", sys.modules["__main__"])
    self_check()
    print("ffconfig: ok")
