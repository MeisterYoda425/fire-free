# Fire Free Server: Einrichtung

Ein Dienst für dein NAS, der deine Jellyfin-Bibliothek pflegt. **Die Fire-Free-App braucht ihn nicht.** Du entscheidest über jede Funktion einzeln.

Nach der Einrichtung sind nur vier Dinge an: **Trailer laden, Titelmusik, Wächter, Status-Seite**. Sie laden fehlende Dateien dazu und ersetzen nichts. Alles, was Dateien verschiebt, umbenennt, umschreibt oder umwandelt, ist aus und beginnt mit einem **Probelauf**, der nur ins Protokoll schreibt. Mach trotzdem vorher eine Sicherung.

## Synology in sechs Schritten (fertiges Image)

1. **Vorbereiten.** Paket-Zentrum: „Container Manager“ installieren. In der File Station den leeren Ordner `docker/fire-free` anlegen.
2. **Jellyfin-Schlüssel.** In Jellyfin: Dashboard > API-Schlüssel > **+**, Name „Fire Free“. Den Schlüssel nur in die YAML eintragen, nie in Chats, Foren oder Screenshots. Ist er doch irgendwo gelandet: neuen anlegen, alten löschen.
3. **Benutzernummer.** Systemsteuerung > Terminal & SNMP > SSH einschalten, am PC `ssh DEINNAME@IP-DEINES-NAS`, dann `id`. Merke `uid` und `gid` (z. B. 1026 und 100), SSH wieder ausschalten. Dieser Benutzer braucht in der File Station (Rechtsklick > Eigenschaften > Berechtigung) „Lesen/Schreiben“ für `docker/fire-free` und deine Medien.
4. **Pfade herausfinden.** Zwei Namen zählen, und beide müssen stimmen:
   - **Auf dem NAS:** File Station > Rechtsklick auf deinen Medienordner > Eigenschaften > *Speicherort*, z. B. `/volume2/Freigabe 2/Medien`. Achte auf die Nummer hinter `volume`.
   - **In Jellyfin:** Dashboard > Bibliotheken > bei jeder Bibliothek die Ordner. Im Synology-Paket in der Regel derselbe Pfad wie oben.
5. **Projekt anlegen.** Container Manager > Projekt > Erstellen, Name `fire-free`, Pfad `docker/fire-free`, Quelle „compose.yaml erstellen“, den Text aus [compose.image.yaml](compose.image.yaml) einfügen und die Zeilen mit `<--` anpassen. Am einfachsten bindest du den **gemeinsamen Oberordner** aller Bibliotheken ein und nennst ihn unter `PATH_MAP` noch einmal (Beispiel unten). Weiter > Fertig.
6. **Passwort festlegen.** `http://IP-DEINES-NAS:8095` öffnen (die Adresse, mit der du DSM öffnest, ohne `:5000`) und **innerhalb von 30 Minuten nach dem Start** ein Passwort festlegen. Danach alles auf der Seite einstellen. Unter „Prüfungen“ muss alles grün sein.

**Beispiel** (Medien liegen unter `/volume2/Freigabe 2/Medien`, Jellyfin nennt sie genauso):

```yaml
    environment:
      PATH_MAP: "/volume2/Freigabe 2/Medien=/data/medien"
    volumes:
      - /volume1/docker/fire-free:/config
      - "/volume2/Freigabe 2/Medien:/data/medien"
```

Links vom Doppelpunkt steht der Ordner auf dem NAS, rechts der Name im Container. Pfade mit Leerzeichen in Anführungszeichen setzen.

**Wenn es hakt**

| Meldung oder Zeichen | Ursache und Lösung |
|---|---|
| `Bind mount failed: '/volume1/...' does not exist` | Der Ordner links vom Doppelpunkt existiert so nicht. Pfad aus Schritt 4 übernehmen, Volume-Nummer prüfen. |
| Seite `:8095` lädt nicht | Container läuft nicht (Container Manager > Container > fire-free > Protokoll) oder die **Firewall** blockiert: Systemsteuerung > Sicherheit > Firewall > Regel „Zulassen“ für Port 8095 aus dem eigenen Netz. |
| `API-Schlüssel ist ungültig` | Schlüssel falsch kopiert, gelöscht oder Platzhalter stehen geblieben. Neuen anlegen, in Anführungszeichen eintragen. |
| `Ordner … ist hier nicht vorhanden` | Jellyfin nennt den Ordner anders, als er eingebunden ist. Den vollen Pfad zeigt das Protokoll des Containers. Fehlt der Ordner im Container: einbinden. Heißt er nur anders: `PATH_MAP` setzen. |
| `Musikvideos: keine solche Bibliothek` | Normal, solange es in Jellyfin keine gibt. Für Musikvideos: Ordner anlegen, in Jellyfin eine Bibliothek vom Typ **Musikvideos** darauf anlegen, Projekt neu starten, Schalter „Musikvideos“ einschalten. |
| `Permission denied` im Protokoll | Dem Benutzer aus Schritt 3 fehlen Rechte, oft auf `docker/fire-free`. |
| Passwort-Feld fehlt | Die 30 Minuten sind vorbei oder es ist schon eines gesetzt. Projekt neu starten und gleich öffnen. Vergessen: `passwort.json` in `docker/fire-free` löschen, neu starten. |

**Von Hand aktualisieren:** Container Manager > Image > `fire-free-server` > Aktualisieren, danach Projekt > `fire-free` > Aktion > Neu starten. Das Image wird jede Woche neu gebaut (Intel/AMD und ARM).

**Automatisch aktualisieren (empfohlen):**

1. Systemsteuerung > Aufgabenplanung > Erstellen > Geplante Aufgabe > Benutzerdefiniertes Script.
2. *Allgemein:* Name „Fire Free aktualisieren“, Benutzer **root**.
3. *Zeitplan:* wöchentlich, Montag, 06:30.
4. *Aufgabeneinstellungen*, Benutzerdefiniertes Script (den Pfad anpassen, wenn `docker` nicht auf volume1 liegt):

   ```sh
   cd /volume1/docker/fire-free && docker compose pull && docker compose up -d
   ```

5. OK. Die Aufgabe einmal markieren und **Ausführen**: Danach zeigt Container Manager > Image ein neues Datum und der Container läuft wieder. Meldet sie „docker: command not found“, statt `docker` den vollen Pfad `/usr/local/bin/docker` schreiben.

Einstellungen, Passwort und Stand bleiben bei jedem Update erhalten (sie liegen in `docker/fire-free`).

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

## Jellyfin geht vor

Umwandeln braucht viel Rechenzeit. Die Zeile `cpu_shares: 128` in der `compose.yaml` gibt dem Dienst nur einen kleinen Anteil, sobald Jellyfin selbst rechnet; ist sonst nichts los, nutzt er weiter alle Kerne. Schon eingerichtet? Die Zeile unter `restart:` ergänzen und das Projekt (TrueNAS: die App) neu erstellen lassen, am besten gleich nach einer fertigen Umwandlung, denn eine laufende beginnt danach von vorn. Meldet Docker „does not support CPU shares“, ignoriert dein NAS die Zeile, sonst ändert sich nichts.

## Anderes Docker

Den Ordner `server` kopieren, `env.example` als `.env` ausfüllen, darin `docker compose up -d`. Intel/AMD und ARM mit 64 Bit werden unterstützt.

## Funktionen einschalten

**Auf der Status-Seite** (mit Passwort; der Benutzername ist egal): Schalter umstellen. Gefährliche Schalter stehen erst auf **Probelauf**. Der nächste Durchlauf schreibt, was er tun würde. Passt das, auf **an** stellen und bestätigen. Änderungen gelten ab dem nächsten Durchlauf, nie mitten in einer Arbeit.

**Durchlauf von Hand:** Der Knopf **Jetzt kompletten Durchlauf starten** startet sofort alles, auch die wortgenauen Liedtexte. Stellst du **Durchläufe automatisch** auf aus, läuft nur noch, was du so startest.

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
| Eigene Stimme für den KI-DJ | schreibt nur in den Ordner des Dienstes (`stimme`; gesprochene Sätze höchstens 2 GB, einstellbar). Lädt einmalig etwa 6 GB (14 GB müssen frei sein) und braucht beim Sprechen etwa 10 GB Arbeitsspeicher und bis zu 8 Kerne: `MEM_LIMIT` in der `.env` auf mindestens `13g` setzen. Rechnet etwa fünfmal so lange, wie der Ton dauert, deshalb spricht der Dienst im Hintergrund vor; beim Videoschauen nur, worauf eine App gerade wartet. Endet nach 3 Minuten Ruhe. Qwen3-TTS 1.7B Base, Apache-2.0; die Vorlage `dj-stimme.wav` ist eine künstliche Stimme, keine echte Person |
| Hintergründe zu Liedern für den KI-DJ | schreibt nur `geschichten.db` und `gemini.key` im Ordner des Dienstes. An Wikipedia gehen Titel, Interpret und Album, an Gemini zusätzlich kurze Auszüge der gefundenen Artikel. Ohne Schlüssel gibt es nur belegte Jahreszahlen. Höchstens 40 Anfragen am Tag (einstellbar), Pause beim Videoschauen. Was noch fehlt, darf ein Gerät mit seinem eigenen Schlüssel schreiben; der Dienst prüft den Text und speichert ihn |
| Tempo und Tonart messen | liest die Lieder nur, Ergebnisse im Ordner des Dienstes; braucht die Pakete der wortgenauen Liedtexte |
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
