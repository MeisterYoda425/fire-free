# Fire Free Server: Einrichtung

Ein Dienst für dein NAS, der deine Jellyfin-Bibliothek pflegt. **Die Fire-Free-App braucht ihn nicht.** Du entscheidest über jede Funktion einzeln.

Nach der Einrichtung sind nur vier Dinge an: **Trailer laden, Titelmusik, Wächter, Status-Seite**. Sie laden fehlende Dateien dazu und ersetzen nichts. Alles, was Dateien verschiebt, umbenennt, umschreibt oder umwandelt, ist aus und beginnt mit einem **Probelauf**, der nur ins Protokoll schreibt. Mach trotzdem vorher eine Sicherung.

## Synology in fünf Schritten (fertiges Image)

1. Paket-Zentrum: „Container Manager“ installieren. In der File Station den leeren Ordner `docker/fire-free` anlegen.
2. In Jellyfin: Dashboard > API-Schlüssel > **+**, Name „Fire Free“.
3. Benutzernummer finden: Systemsteuerung > Terminal & SNMP > SSH einschalten, am PC `ssh DEINNAME@IP-DEINES-NAS`, dann `id`. Merke `uid` und `gid`, SSH wieder ausschalten. Dieser Benutzer braucht „Lesen/Schreiben“ für `docker`, `video` und `music`.
4. Container Manager > Projekt > Erstellen, Name `fire-free`, Pfad `docker/fire-free`, Quelle „compose.yaml erstellen“: den Text aus [compose.image.yaml](compose.image.yaml) einfügen und die Zeilen mit `<--` anpassen. Weiter > Fertig.
5. `http://IP-DEINES-NAS:8095` öffnen und **innerhalb von 30 Minuten ein Passwort festlegen**. Danach alles auf der Seite einstellen.

Aktualisieren: Container Manager > Image > `fire-free-server` > Aktualisieren, danach das Projekt neu starten. Das Image wird jede Woche neu gebaut (Intel/AMD und ARM). Es wurde noch auf keinem echten Synology erprobt.

Passwort vergessen: `passwort.json` im Ordner `docker/fire-free` löschen, Projekt neu starten.

## Synology ohne fertiges Image

1. **Ordner anlegen.** Paket-Zentrum: „Container Manager“ installieren. In der File Station unter `docker` den Ordner `fire-free` anlegen.
2. **Dateien holen.** Auf GitHub „Code > Download ZIP“, entpacken und den **Inhalt** des Ordners `server` nach `docker/fire-free` kopieren. (Oder per SSH: `git clone`.)
3. **Jellyfin-Schlüssel anlegen.** In Jellyfin: Dashboard > API-Schlüssel > **+**, Name „Fire Free“. Den Schlüssel gibst du gleich selbst ein; zeig ihn niemandem.
4. **Benutzernummer finden.** Systemsteuerung > Terminal & SNMP > SSH einschalten. Am PC: `ssh DEINNAME@IP-DEINES-NAS`, dann `id`. Merke dir `uid` (oft 1026) und `gid` (oft 100). SSH danach wieder ausschalten.
5. **Rechte geben.** Systemsteuerung > Freigegebener Ordner > `video`, `music` und `docker` > Bearbeiten > Berechtigungen: dieser Benutzer braucht „Lesen/Schreiben“. Bei Synology zählen diese Berechtigungen (ACL), nicht die Unix-Rechte; `chmod` hilft nicht.
6. **.env ausfüllen.** Die Datei `env.example` in `.env` umbenennen und mit dem Text-Editor ausfüllen: Adresse von Jellyfin, Schlüssel, `PUID`/`PGID`, deine Ordner (z. B. `/volume1/video`), ein Passwort für die Status-Seite.
7. **Starten.** Container Manager > Projekt > Erstellen > Pfad `docker/fire-free` > „vorhandene compose.yaml verwenden“ > Weiter > Fertig. Der erste Start lädt Werkzeuge und dauert einige Minuten. Für die Status-Seite reicht der Port 8095; gib ihn nicht ins Internet frei.
8. **Prüfen.** Im Browser `http://IP-DEINES-NAS:8095` öffnen. Unter „Prüfungen“ muss stehen: Jellyfin erreichbar, Schlüssel gültig. Was rot ist, sagt dir, was fehlt.

**„Ordner … ist hier nicht vorhanden“?** Dann nennt Jellyfin den Ordner anders als dieser Dienst. Beispiel: Jellyfin sagt `/media/Filme`, hier heißt er `/data/video/Filme`. In `.env` eintragen: `PATH_MAP=/media=/data/video`, Projekt neu starten.

Ordner wie `@eaDir` und `#recycle` fasst der Dienst nie an, ebenso die `._`-Dateien von Macs.

## TrueNAS

Einen Ordner (Dataset) für den Dienst anlegen, den Inhalt von `server` hineinkopieren, dem Benutzer `apps` (568:568) Schreibrechte geben. Apps > Discover Apps > ⋮ > Install via YAML: den Inhalt von `compose.yaml` einfügen. TrueNAS liest keine `.env`: ersetze dort jedes `${...}` durch deinen Wert und `./` durch den vollen Pfad des Ordners.

## Anderes Docker

Den Ordner `server` kopieren, `env.example` als `.env` ausfüllen, darin `docker compose up -d`. Intel/AMD und ARM mit 64 Bit werden unterstützt.

## Funktionen einschalten

**Auf der Status-Seite** (mit Passwort; der Benutzername ist egal): Schalter umstellen. Gefährliche Schalter stehen erst auf **Probelauf**. Der nächste Durchlauf schreibt, was er tun würde. Passt das, auf **an** stellen und bestätigen. Änderungen gelten ab dem nächsten Durchlauf, nie mitten in einer Arbeit.

**Ohne Passwort:** die Datei `settings.ini` im Ordner des Dienstes bearbeiten. Dort steht zu jeder Zeile eine Erklärung. Schreibfehler stehen auf der Status-Seite und schalten die Funktion zur Sicherheit aus.

**Ordner auswählen:** Knopf „Ordner auswählen“. Voreingestellt sind die Bibliotheken, die Jellyfin meldet. Nur gewählte Ordner werden gelesen und geändert. „Nicht anfassen“ gewinnt immer, auch für Unterordner.

| Funktion | Was passiert mit deinen Dateien? |
|---|---|
| Trailer, Titelmusik | fehlende Dateien kommen dazu |
| Vorhandene ersetzen, Trailer schneiden | vorhandene Trailer und Titelmusik werden neu gemacht |
| Filmordner, Aufräumen | Verschieben und Umbenennen |
| Musikvideos laden | neue Videos; eine Jellyfin-Bibliothek „Musikvideos“ wird angelegt, wenn sie fehlt |
| Musikvideos 4K, ordnen, umpacken | vorhandene Musikvideos werden ersetzt oder neu beschrieben |
| Musik-Tags, Genres | Tags und Liedtexte werden geändert, alte Werte liegen in `sicherung` |
| Mix-Playlists | Songs aus Mix-Ordnern werden zu Wiedergabelisten und ziehen um |
| Wortgenaue Liedtexte | schreibt nur in den Ordner des Dienstes; braucht etwa 3 GB Speicher (`MEM_LIMIT=5g`) und viel Zeit. Modelle (400 MB) lädt ein eigener Schalter; das Sprachmodell ist CC-BY-NC, also nur privat |
| Videos umwandeln | Videos werden umgepackt oder neu kodiert, Originale bleiben in `.originale` (doppelter Platz) |

**Schwache NAS:** „Bild neu kodieren“ aus lassen. Ein Film kann dort Tage dauern.

## Aktualisieren

Neue ZIP laden und den Inhalt von `server` darüber kopieren (oder `git pull`). Container Manager > Projekt > fire-free > Aktion > Neu starten. Deine `settings.ini`, `.env` und der Stand bleiben.

## Rückgängig

- **Alles anhalten:** Projekt im Container Manager stoppen. Löschen entfernt keine Medien.
- **Umbenennungen:** Skript `undo-library-tidy.sh` im Ordner des Dienstes; Filmordner: `undo-movie-folders.sh` im Filmordner.
- **Musik-Tags:** im Container (Terminal im Container Manager): `/app/venv/bin/python /app/musicfix.py --restore --root /data/music`. Die alten Werte liegen in `sicherung`.
- **Mix-Playlists:** `/app/venv/bin/python /app/mixfind.py --undo`; die Wiedergabeliste löschst du in Jellyfin.
- **Musikvideos umpacken:** im Ordner des Dienstes eine leere Datei `musicvideos-remux-undo` anlegen; der nächste Durchlauf holt die mp4 zurück (Schalter muss dabei an sein).
- **Umgewandelte Videos:** das Original aus `.originale` zurückschieben.

Trailer, Musik und Videos kommen aus YouTube und anderen Quellen. Beachte deren Bedingungen und das Urheberrecht; nutze es nur für deine eigene Bibliothek.

---

**English:** optional service that looks after a Jellyfin library. Copy `env.example` to `.env`, fill it in, `docker compose up -d`, open port 8095. Only harmless features are on (missing trailers, theme music, watchdog, status page). Everything that changes files is off and starts as a dry run ("Probelauf"). Choose folders and features on the status page (needs `STATUS_PASSWORD`) or in `settings.ini`.
