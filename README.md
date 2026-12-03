# Fire Free

[![Release](https://img.shields.io/github/v/release/MeisterYoda425/fire-free)](https://github.com/MeisterYoda425/fire-free/releases/latest)
[![Lizenz: MIT](https://img.shields.io/github/license/MeisterYoda425/fire-free)](LICENSE)
[![Downloads](https://img.shields.io/github/downloads/MeisterYoda425/fire-free/total)](https://github.com/MeisterYoda425/fire-free/releases)

Ein ruhiger, werbefreier Startbildschirm für den **Amazon Fire TV** (entwickelt und getestet auf dem Fire TV 4K Max, Fire OS 8), bedient mit der Fernbedienung aus etwa drei Metern Abstand. Apps und eigene Filme stehen im Mittelpunkt, Amazons Werbung nicht.

Fire Free funktioniert **ohne Server und ohne Konto** als reiner Launcher. Wer einen eigenen [Jellyfin](https://jellyfin.org)-Server hat, kann ihn koppeln und bekommt dazu Weiterschauen, Vorschläge, Trailer, Titelmusik und Musik-Reihen.

> English summary at the end of this file.

## Screenshots

![Startseite: Trailer läuft groß im Vorschlagsrad](docs/screenshots/home-wheel.png)

| | |
|---|---|
| ![Startseite mit Apps und Weiterschauen](docs/screenshots/home-apps.png)<br>Startseite: Apps und „Weiterschauen“ | ![Musik-Reihen](docs/screenshots/music-row.png)<br>Musik-Reihen, die gewählte Karte klappt auf |
| ![Aufgeklappte Filmkarte](docs/screenshots/unfold-film.png)<br>Filmkarte mit Infos, unten der Musikvideo-Kanal | |
| ![Karten-Menü](docs/screenshots/card-menu.png)<br>Menü-Taste auf einer Karte: Merken, gehört/gesehen | ![Schnellmenü](docs/screenshots/quick-menu.png)<br>Schnellmenü: Einschlaftimer, Ruhemodus, Überrasch mich |
| ![Alle Apps](docs/screenshots/all-apps.png)<br>Alle Apps | ![Einstellungen](docs/screenshots/settings-home.png)<br>Einstellungen |
| ![Suche](docs/screenshots/search.png)<br>Suche mit Genres | ![Ruhemodus](docs/screenshots/ambient.png)<br>Ruhemodus |

<sub>Die Inhalte auf den Bildern stammen aus einer privaten Jellyfin-Bibliothek; Fire Free bringt selbst keine Medien mit.</sub>
## Was es kann

- **Startseite ohne Werbung**: Apps-Reihe (Favoriten vorne, App-Kacheln in der Farbe ihres Symbols), eine Seite „Alle Apps“, Suche, Verknüpfungen zu den Fire-TV-Einstellungen. Glas-Optik, schwarzer Hintergrund, große Schrift.
- **Home-Taste führt zu Fire Free**: Fire OS ignoriert fremde Launcher. Ein kleiner Bedienungshilfen-Dienst („Home-Dienst“) fängt die Home-Taste ab und leitet sie an Fire Free um. Nach Updates schaltet Fire Free ihn selbst wieder ein.
- **Rad mit Trailern** (mit Jellyfin): großes Bild über den ganzen Schirm, Titel wechseln von selbst, nach ein paar Sekunden läuft der Trailer, mit Ton einstellbar.
- **Titelmusik**: Theme-Songs der Serien und Filme, nur wenn du einen Titel auswählst, leise und mit Ein- und Ausblenden.
- **Reihen** (mit Jellyfin): Weiterschauen, Neu, Vorschläge, Merkliste, **Musik für dich** (zufällige Alben), Zuletzt gehört, Oft gehört. Jede Reihe lässt sich einzeln ausschalten.
- **Karten-Menü** (Menü-Taste auf einem Titel): Merken / Aus Merkliste, Als gesehen markieren, Nicht mehr vorschlagen, Trailer abspielen. Bei Apps: Favorit, Ausblenden, Deinstallieren.
- **Schnellmenü** (Menü-Taste in der oberen Leiste): Einschlaftimer, Titelmusik und Trailer an/aus, Ruhemodus, Aktualisieren.
- **Einschlaftimer** (15 bis 90 Minuten): hält die Wiedergabe an und zeigt danach eine schwarze Uhr.
- **Ruhemodus**: nach einer einstellbaren Zeit werden Bilder aus deiner Bibliothek abgedunkelt mit Uhr gezeigt (oder nur die Uhr), die Uhr wandert gegen Einbrennen.
- **Karten klappen auf** und zeigen Infos zum gewählten Titel; auf Wunsch öffnet OK eine **Detailseite** (Besetzung, Reihe, Staffeln, Ähnliches).
- **Musikvideo-Kanal**, **Filmabend** (drei Vorschläge nach Zeit und Stimmung) und **Jahresrückblick**.
- **Musik im Ruhemodus** mit Cover und Liedtext; mit dem optionalen Server sogar Wort für Wort.
- **Updates am Fernseher**: Einstellungen › Update lädt die neue Version von GitHub, geprüft mit Prüfsumme und Signatur; die Installation bestätigst du selbst.
- **Medien-App wählbar**: Moonfin, Jellyfin oder eine andere installierte App.
- **Datenrate live**: aktuelle Netzwerkgeschwindigkeit in der oberen Leiste (abschaltbar).
- **Einstellungen**: Gruppe „Startseite“ (Reihen, Rad, Trailer-Verzögerung und -Ton, Musik-Lautstärke, Uhr, Ruhemodus ...) und Gruppe „Fire Free“.
- Bewegung wird abgeschaltet, wenn das System Animationen entfernt.

## Voraussetzungen

- Amazon Fire TV (getestet auf dem 4K Max mit Fire OS 8; andere Modelle ungetestet). Fire TV und PC im selben Netzwerk.
- Windows-PC mit PowerShell 5.1 oder 7.
- **Android Platform-Tools** (`adb`), Download: <https://developer.android.com/tools/releases/platform-tools>. Entpacken, der Ordner `platform-tools` kann neben die Skripte gelegt werden. Die Skripte laden selbst nichts herunter.
- Die Datei `fire-free.apk` (aus den GitHub-Releases, oder selbst gebaut, siehe unten) im selben Ordner wie `install-firetv.ps1`.
- Optional: ein Jellyfin-Server (10.9 oder neuer) mit aktiviertem Quick Connect; optional eine Jellyfin-App zum Abspielen (z. B. Moonfin, die offizielle Jellyfin-App, Wholphin) und [SmartTube](https://github.com/yuliskov/SmartTube) für YouTube-Trailer.

## Installation

1. **ADB-Debugging am Fire TV einschalten** (einmalig):
   Einstellungen → Mein Fire TV → Info → siebenmal auf den Gerätenamen klicken → zurück → Entwickleroptionen → **ADB-Debugging: An**.
   Die IP-Adresse steht unter Einstellungen → Mein Fire TV → Info → Netzwerk.
2. Ordner mit den Skripten und `fire-free.apk` öffnen, Rechtsklick → „In Terminal öffnen“ (PowerShell) und starten:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-firetv.ps1
   ```

   (oder `-Device 192.168.1.50`, wenn du die IP direkt angeben willst). Beim ersten Verbinden fragt der Fernseher „USB-Debugging zulassen?“ → **Immer zulassen**.
3. Das Skript installiert die App, erlaubt ihr das Einschalten des Home-Dienstes (`WRITE_SECURE_SETTINGS`), schaltet den Home-Dienst ein (bestehende Einträge bleiben erhalten), öffnet Fire Free, drückt Home und prüft, dass Fire Free vorne ist.
4. Danach fragt es, ob Amazons Werbe-Apps abgeschaltet werden sollen (siehe nächster Abschnitt).

## Debloat: Amazons Werbung abschalten (optional) und rückgängig machen

`install-firetv.ps1` fragt am Ende **j/N** (Standard: Nein). Bei „j“ werden die Pakete aus [`packages-debloat.txt`](packages-debloat.txt) mit `pm disable-user --user 0` **abgeschaltet**: Werbung, Tracking, Empfehlungen, Shop-Apps und ein paar ungenutzte Amazon-Apps.

- Es wird **nichts deinstalliert**. Pakete, die für Fire-OS-Updates und Einstellungen nötig sind (zum Beispiel `com.amazon.device.software.ota`), stehen bewusst **nicht** in der Liste. Updates bleiben an.
- Das Skript schreibt `undo-debloat.ps1` mit genau den Paketen, die es abgeschaltet hat. Rückgängig machen:

  ```powershell
  powershell -ExecutionPolicy Bypass -File .\undo-debloat.ps1
  ```

- Ohne Nachfrage: `.\install-firetv.ps1 -Debloat` bzw. `-SkipDebloat`.
- Welche Pakete es gibt, hängt von der Fire-OS-Version ab; fehlende werden übersprungen. Amazons Startseite selbst lässt sich nicht abschalten (Fire OS schützt sie); Fire Free umgeht sie mit dem Home-Dienst.

> **Nie `pm clear` auf dem Fire TV ausführen.** Unter Fire OS löscht es die App-Daten und kann Einstellungen und Berechtigungen (auch die des Home-Dienstes) mitnehmen. Die Skripte benutzen es nicht.

## Mit Jellyfin verbinden (optional)

Startseite → Karte „Jellyfin verbinden“ (oder Einstellungen → Fire Free → „Jellyfin verbinden“):

1. Adresse deines Servers eingeben, zum Beispiel `http://192.168.1.20:8096` (http und https gehen, ohne Schema wird `http://` ergänzt).
2. Fire Free zeigt einen Code. In Jellyfin (Handy oder Browser): Profil → **Quick Connect** → Code eingeben. Kein Passwort auf dem Fernseher nötig.
3. „Jellyfin abmelden“ in den Einstellungen trennt wieder und vergisst auch die Adresse.

Ohne Verbindung bleibt Fire Free ein normaler Launcher (Apps, Suche, Einstellungen, Ruhemodus, Einschlaftimer).

Trailer und Titelmusik kommen aus deiner Jellyfin-Bibliothek (lokale Trailer-Dateien und `theme.mp3`). Wie man sie automatisch bekommt, steht im optionalen [Server-Teil](server/README.md).

## Update

1. Neue `fire-free.apk` neben die Skripte legen, `install-firetv.ps1` erneut ausführen (installiert drüber, Einstellungen bleiben).
2. Fire OS schaltet den Home-Dienst bei jedem Update ab, ohne es der App zu sagen. Das Skript öffnet Fire Free deshalb einmal; Fire Free schaltet den Dienst wieder ein.
3. Updates **müssen mit demselben Schlüssel signiert** sein. Eine mit dem Debug-Schlüssel gebaute APK lässt sich nicht über eine Release-APK installieren (und umgekehrt); dann erst deinstallieren.

## Deinstallieren

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall-firetv.ps1
```

Schaltet die abgeschalteten Amazon-Apps wieder ein, entfernt nur den Fire-Free-Eintrag aus den Bedienungshilfen (andere bleiben), deinstalliert Fire Free. Danach führt Home wieder zu Amazons Startseite.

## Selbst bauen

Nötig: JDK 11+ (`javac`, `jar`, `keytool` im PATH) und das Android SDK mit `build-tools` und einer `platforms`-Version (kein Gradle).

```powershell
cd launcher
.\build.ps1          # erzeugt launcher\build\fire-free.apk
```

**Signatur.** Ohne weitere Angaben signiert `build.ps1` mit dem normalen Android-Debug-Schlüssel (`~\.android\debug.keystore`, wird bei Bedarf angelegt). Für Releases:

```powershell
keytool -genkeypair -keystore C:\sicherer\ort\fire-free-release.jks -alias firefree -keyalg RSA -keysize 2048 -validity 10000
copy launcher\signing.local.ps1.example launcher\signing.local.ps1   # Pfad und Passwort eintragen
```

Oder die Umgebungsvariablen `FIREFREE_KEYSTORE`, `FIREFREE_KEYSTORE_PASS` (optional `FIREFREE_KEY_ALIAS`, `FIREFREE_KEY_PASS`) setzen. `signing.local.ps1`, `*.jks` und `*.keystore` stehen in `.gitignore`. Den Schlüssel gut sichern: ohne ihn lässt sich keine App-Aktualisierung mehr über die alte installieren.

Für ein Release (Betreuer): `scripts\make-release.ps1 -Version 1.0.0` gleicht die Quellen mit dem Arbeitsprojekt ab, baut mit dem Release-Schlüssel und legt ZIP, APK und `SHA256SUMS.txt` in `dist\` (nichts wird hochgeladen).

Zum Verteilen `launcher\build\fire-free.apk` als `fire-free.apk` zusammen mit `install-firetv.ps1`, `uninstall-firetv.ps1`, `firetv-common.ps1` und `packages-debloat.txt` bereitstellen.

## FAQ

**Die Home-Taste führt nach einem Update wieder zu Amazon.**
Fire OS hat den Home-Dienst abgeschaltet. Fire Free einmal öffnen (Apps → Fire Free), dann schaltet es ihn wieder ein. Hilft das nicht: `install-firetv.ps1` erneut laufen lassen.

**Brauche ich Jellyfin?** Nein. Ohne Jellyfin sind Rad, Trailer, Titelmusik und Reihen leer bzw. aus; Apps, Suche, Einstellungen, Ruhemodus und Einschlaftimer funktionieren.

**Warum „Bedienungshilfen“?** Nur so kann eine App die Home-Taste auf dem Fire TV umleiten. Der Dienst liest keine Bildschirminhalte (`canRetrieveWindowContent=false`); er reagiert auf Fensterwechsel und die Home-Taste.

**Verbindung schlägt fehl / „unauthorized“.** ADB-Debugging an? Am Fernseher „Immer zulassen“ bestätigt? Gleiches Netzwerk? IP geprüft? Manche Fire-OS-Versionen schalten ADB nach einem Neustart oder Update ab.

**Wo sind meine Daten?** Alles bleibt auf dem Fire TV; Fire Free spricht nur mit deinem eigenen Jellyfin-Server (das Quick-Connect-Token liegt lokal in den App-Einstellungen). Keine Werbung, kein Tracking, kein Konto.

## Bekannte Grenzen

- Nur Fire TV mit Fire OS getestet (4K Max). Andere Geräte: ungetestet.
- Der Home-Dienst hängt von einem Fire-OS-Verhalten ab; Amazon kann es mit einem Update ändern.
- Amazons Startseite ist geschützt und bleibt installiert; Fire Free leitet nur um. Sie taucht auf, wenn der Home-Dienst aus ist.
- Oberfläche und Beschriftungen sind auf Deutsch.
- Jellyfin: Quick Connect muss am Server aktiv sein. Abgespielt wird in der gewählten Medien-App (Fire Free ist kein Videoplayer für Filme). Trailer werden von Fire Free selbst abgespielt.
- Unverschlüsselte `http://`-Adressen im lokalen Netz sind erlaubt (für die meisten Heimserver nötig); nutze `https://`, wenn du von außen verbindest.
- Nicht mit Amazon verbunden; „Fire TV“ und „Fire OS“ sind Marken von Amazon.

## Lizenz

MIT, siehe [LICENSE](LICENSE).

---

## English summary

**Fire Free** is an ad-free home screen for the Amazon Fire TV (built on a Fire TV 4K Max, Fire OS 8). It works as a plain launcher with no server and no account; with your own Jellyfin server (Quick Connect, server address typed on the TV) it adds continue-watching, suggestions, a trailer wheel, theme songs and music rows. A small accessibility service redirects the Home button to Fire Free, and Fire Free re-enables it after updates.

**Install (Windows, PowerShell 5.1/7):** enable *ADB debugging* on the TV (Settings → My Fire TV → About: click the device name 7 times, then Developer options → ADB debugging), download Google's [platform-tools](https://developer.android.com/tools/releases/platform-tools), put `fire-free.apk` next to the scripts and run `.\install-firetv.ps1` (enter the TV's IP, accept the prompt on the TV). The installer optionally *disables* (never uninstalls) Amazon's ad/tracking apps listed in `packages-debloat.txt` (OTA/system update packages are deliberately left alone) and writes `undo-debloat.ps1`. `.\uninstall-firetv.ps1` reverts everything.

**Notes:** never run `pm clear` on Fire OS (it wipes app data). If Home goes back to Amazon after an update, open Fire Free once. Build with `launcher\build.ps1` (no Gradle; debug-signed unless you set `FIREFREE_KEYSTORE`/`FIREFREE_KEYSTORE_PASS` or create `signing.local.ps1`). The UI is in German. The optional NAS service in [`server/`](server/README.md) fetches trailers and theme songs for Jellyfin. MIT licensed; not affiliated with Amazon.
