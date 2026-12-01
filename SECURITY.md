# Sicherheit

## Lücke melden

Bitte **nicht** als öffentliches Issue. Nutze GitHubs private Meldung: im Repository auf **Security** → **Report a vulnerability** (Private vulnerability reporting). So bleibt die Meldung nur für die Betreuer sichtbar.

Hilfreich: betroffene Version, Fire-OS-Version, Schritte zum Nachstellen, mögliche Auswirkung.

## Was uns interessiert

- Die App und der Home-Dienst (Bedienungshilfe, `WRITE_SECURE_SETTINGS`)
- Umgang mit dem Jellyfin-Token und der Serveradresse
- Die Skripte `install-firetv.ps1`, `uninstall-firetv.ps1`, `firetv-common.ps1`
- Der optionale Server-Teil unter `server/`

## Gut zu wissen

- Fire Free hat keine Konten und keine Telemetrie; das Quick-Connect-Token liegt lokal in den App-Einstellungen des Fire TV.
- Unverschlüsselte `http://`-Adressen sind für Heimserver bewusst erlaubt.
- Unterstützt wird jeweils die neueste Version.
- Release-APKs sind mit einem eigenen Schlüssel signiert; Prüfsummen stehen in `SHA256SUMS.txt` der Release.
