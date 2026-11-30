# Fire Free Server (optional, für Fortgeschrittene)

Die Fire-Free-App braucht **nichts davon**. Dieser Ordner ist ein Python-Dienst, der **auf dem Rechner läuft, auf dem dein Jellyfin-Server liegt** (gedacht für ein NAS mit Docker, z. B. TrueNAS SCALE), und deine Bibliothek so pflegt, dass Fire Free Trailer und Titelmusik abspielen kann.

> **Achtung, er ändert deine Mediendateien.** Mit den Standardeinstellungen verschiebt er lose Filme in eigene Ordner, wandelt AV1-Videos in HEVC um (das Original wandert nach `/data/AV1-Originale/`) und lädt Dateien herunter. Mach vorher ein Backup bzw. einen Snapshot und teste mit einer kleinen Bibliothek. Die Skripte wurden für einen sehr bestimmten Aufbau geschrieben (siehe unten) und sind **kein fertiges Produkt**; rechne mit Anpassungen.

## Erwarteter Aufbau

Im Container wird die Medienwurzel als `/data` eingehängt, mit deutschen Ordnernamen:

```
/data/Filme/<Titel> (<Jahr>)/...        Filme
/data/Serien/<Titel> (<Jahr>)/Season NN/...
/data/Musik/...                         Musik (nur musicvideos.py / musicfix.py)
/data/Musikvideos/                      wird angelegt
```

Andere Namen oder Pfade: in den Skripten anpassen (`MOVIES`, `LIBRARIES`, `ROOT`, `MUSIC` am Dateianfang).

## Was die Teile tun

| Datei | Aufgabe | Läuft automatisch? |
|---|---|---|
| `trailers.py` | Hauptdienst. Fragt Jellyfin nach Filmen/Serien mit YouTube-Trailer-Link, lädt jeden Trailer einmal mit yt-dlp (bis `MAX_HEIGHT`) als `-trailer.mp4` neben die Datei, schneidet Kanal-Intros und schwarze Ränder, holt `theme.mp3` für Serien/Filme, ruft die anderen Teile auf, schläft `INTERVAL_HOURS` und startet neu. | ja (Einstiegspunkt) |
| `movie_folders.py` | Lose Filme in `/data/Filme` bekommen einen eigenen Ordner (Jellyfin ignoriert Trailer in gemeinsamen Ordnern). | ja, bei jedem Lauf |
| `av1fix.py` | AV1-Videos werden zu HEVC umgewandelt (der Fire-TV-4K-Max-Decoder zeigt AV1 oft nur schwarz), Original wird verschoben. | ja, bei jedem Lauf |
| `musicvideos.py` | Sucht offizielle HQ-Musikvideos für deine Musikbibliothek und legt sie in `/data/Musikvideos`. Täglich in Portionen. | ja, bei jedem Lauf |
| `library_tidy.py` | Benennt Filme/Serien nach Jellyfins Schema (`Titel (Jahr)`, `Season NN`). Trockenlauf erzeugt nur einen Plan; schreibt ein Undo-Skript. | nein, nur von Hand oder mit der Flag-Datei `tidy-apply` |
| `mediafix.py` | Vereinheitlicht alle Videos (MKV, H.264/HEVC, Fire-TV-taugliche Tonspur). Nicht in `trailers.py` eingebunden. | nein, von Hand |
| `musicfix.py` | Repariert Tags und Liedtexte der Musikbibliothek (MusicBrainz, LRCLIB), Standard ist Trockenlauf. | nein, von Hand |
| `compose.yaml` | Beispiel für TrueNAS SCALE / Docker Compose. | |

Jedes Skript hat oben eine Beschreibung; `python3 <datei>.py` ohne Argumente führt bei den meisten einen Selbsttest aus.

## Umgebungsvariablen

| Variable | Bedeutung | Standard |
|---|---|---|
| `JELLYFIN_URL` | Adresse deines Jellyfin, z. B. `http://jellyfin.local:8096` (aus Sicht des Containers erreichbar) | nötig |
| `JELLYFIN_API_KEY` | Jellyfin → Dashboard → API-Schlüssel → neu. Wird nie geloggt. | nötig |
| `MAX_HEIGHT` | maximale Trailer-Auflösung | `1080` |
| `INTERVAL_HOURS` | Pause zwischen zwei Läufen | `24` |
| `OWNER` | `uid:gid` für neu angelegte Dateien (der Benutzer, der Jellyfin ausführt) | `568:568` (TrueNAS „apps“) |
| `MV_SEARCHES_PER_RUN`, `MV_DOWNLOADS_PER_RUN` | Obergrenzen für Musikvideos pro Lauf | `6000` / `1000` |
| `MEDIA_ROOT` | Medienwurzel für `library_tidy.py`, wenn kein Pfad angegeben wird | `/data` |

Der API-Schlüssel gehört nur in deine eigene (nicht eingecheckte) Compose-Datei bzw. App-Konfiguration.

## Beispiel: TrueNAS-SCALE-App

1. Auf dem NAS einen Ordner `fire-free-trailers` in deiner Medienwurzel anlegen und alle `*.py` aus diesem Ordner dorthin kopieren. Besitzer setzen: `chown -R 568:568 <Medienwurzel>/fire-free-trailers`.
2. In Jellyfin einen API-Schlüssel erzeugen.
3. TrueNAS → Apps → Discover Apps → ⋮ → **Install via YAML**, Inhalt von [`compose.yaml`](compose.yaml) einfügen und die mit `CHANGE-ME` markierten Werte ersetzen (Jellyfin-Adresse, API-Schlüssel, Medienpfad).
4. Beim ersten Start installiert der Container yt-dlp, deno und ffmpeg (imageio-ffmpeg) in ein `venv` im Ordner `fire-free-trailers`; das dauert ein paar Minuten und wird danach wiederverwendet. Fortschritt im App-Log.

Mit Docker Compose geht dasselbe: `docker compose up -d` in diesem Ordner, nach Anpassen der Datei.

## Hinweise

- Trailer, Titelmusik und Musikvideos kommen aus YouTube und anderen Quellen. Beachte die Nutzungsbedingungen dieser Dienste und das Urheberrecht in deinem Land; nutze es nur für deine eigene Bibliothek.
- Der Dienst legt Zustandsdateien (`*.json`) neben die Skripte, damit nichts doppelt geladen wird. Sie gehören nicht ins Repository (`.gitignore`).
- Läuft als normaler Benutzer, nicht als root.

---

**English:** optional Python service for the machine that hosts your Jellyfin (e.g. a NAS with Docker). `trailers.py` downloads YouTube trailers and theme songs next to your media so Fire Free can play them; it also calls `movie_folders.py` (one folder per movie), `av1fix.py` (AV1 to HEVC, originals moved aside) and `musicvideos.py`. `library_tidy.py`, `mediafix.py`, `musicfix.py` are manual tools. It **modifies your media files**: back up first. It expects `/data/Filme`, `/data/Serien`, `/data/Musik` inside the container (German folder names; edit the constants at the top of the scripts). Configure through `JELLYFIN_URL`, `JELLYFIN_API_KEY` and the other variables above; see `compose.yaml` for a TrueNAS/Docker example.
