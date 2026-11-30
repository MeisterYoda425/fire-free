# Fire Free: Design

Startbildschirm für den Fire TV 4K Max, bedient mit der Fernbedienung aus etwa 3 m Abstand.
Ziel: Apps und eigene Filme im Mittelpunkt, ruhig, schnell, ohne Werbung.

Design Read: TV-Startseite für eine Person im Wohnzimmer, Fire-TV-nahe Bildsprache, Regler ENERGY 2 / RHYTHM 2 / MOTION 2.

## Entscheidungen (je eine Zeile Grund)

- **Hintergrund Schwarz (#000000):** Fernseher steht im dunklen Raum, Schwarz blendet nicht und passt zu den Fire-OS-Menüs, in die man wechselt.
- **Text Weiß (#F2F2F4), Nebentext Grau (#B0B0B8):** zwei Stufen reichen für die Hierarchie; das Grau hält auch auf abgedunkelten Bildern WCAG AA.
- **Kachelfläche (#1C1C21):** knapp über Schwarz, damit Kacheln ohne Schatten als Fläche lesbar sind.
- **Akzent = das Werk selbst:** Farbe kommt aus Filmbildern und App-Symbolen (App-Kacheln in der Farbe ihres Symbols), es gibt keine eigene Markenfarbe, die mit den Bildern konkurriert.
- **Fokus = weißer Rahmen + 10 % Zoom:** auf 3 m Abstand das deutlichste Signal, das auf jedem Bild funktioniert.
- **Systemschrift:** dieselbe Schrift wie die Fire-TV-Menüs, kein Bruch beim Wechsel in die Einstellungen.
- **Mindestschrift 13 sp:** auf 3 m Abstand noch lesbar.
- **Großes Bild über den ganzen Schirm, Abdunklung eingebacken:** Kino-Gefühl, und nur eine Vollbild-Ebene für die schwache GPU.
- **Textspalte max. 470 dp:** bleibt im dunklen Teil des Bildes.
- **Glas nur bei der Navi:** die einzige Fläche, die über wechselnden Bildern schwebt.
- **Ecken 8 dp (Kacheln), 12 dp (Eingabefeld), Kapsel nur für die Navi:** Kapsel markiert das einzige globale Element.
- **Reihen fester Breite (6 Apps, 4 breite Kacheln, 8 Poster):** ganze Kacheln zwischen den Rändern, nichts wird abgeschnitten.
- **Bewegung:** Überblenden und Zoom nur bei Fokus- und Bildwechsel; automatische Trailer und Titelwechsel sind abschaltbar und aus, wenn das System Animationen entfernt.

## Identitätsmotiv

Der Titel als Logo-Bild aus der Bibliothek, unten links, über dem eigenen Filmbild. Jede Ansicht gehört dadurch sichtbar zum jeweiligen Film oder zur App.

## Glas (30.11.2026)
- **Glas überall** (Owner-Override zu R-10, Wunsch des Nutzers): Navi, Chip, Suchfeld, Kacheln, Karten. Ohne Bitmap und ohne Live-Blur (Android 11 hat kein RenderEffect): nur Tönung und ein schwacher Lichtschein oben. Ränder und Glanz auf Bildern wieder entfernt: der Nutzer fand sie klobig. Kostet keinen RAM.
- **Ecken 6 dp**, Seiten reines Schwarz: näher am scharfen Amazon-Look.
- **App-Kacheln** deckend in der App-Farbe, Bildkarten ohne Überlagerung.
- **Musik für dich**: zufällige Alben aus Jellyfin, quadratische Cover, öffnen in Moonfin.
- **Abwechslung**: oben neu gemischt nach 30 Min. Abwesenheit, Vorschläge alle 6 h neu.

- **Keine Bedienungshinweise** auf dem Schirm (Wunsch des Nutzers): der Fokus selbst zeigt, wo man ist; beim Vorschlagrad leuchten dann die Strich-Punkte voll.
- **Navi auf jeder Seite**, damit man immer sieht, wo man ist. Einstellungen in zwei Gruppen: Fire TV und Fire Free.
- **Titelmusik** nur, wenn du einen Titel auswählst (Karte oder Rad), leise unter 35 %, mit Ein- und Ausblenden; das selbst drehende Rad bleibt still, damit der Startbildschirm kein Radio wird.
