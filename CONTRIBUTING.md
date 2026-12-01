# Mitmachen

Danke für dein Interesse an Fire Free. Kurz und knapp:

- **Fehler melden / Wünsche äußern:** über die Vorlagen unter *Issues*. Bitte Fire-TV-Modell, Fire-OS-Version und Fire-Free-Version angeben.
- **Sicherheitslücken:** nicht öffentlich melden, siehe [SECURITY.md](SECURITY.md).
- **Pull Requests:** klein halten, ein Thema pro PR. Bei größeren Änderungen vorher ein Issue anlegen.

## Entwickeln

Voraussetzungen und Bauen: siehe [README](README.md#selbst-bauen) (JDK 11+, Android SDK build-tools, kein Gradle).

```powershell
cd launcher
.\build.ps1        # launcher\build\fire-free.apk, mit Debug-Schlüssel signiert
```

Der Code ist bewusst schlicht: wenige Java-Dateien, keine Bibliotheken, keine Werbung, kein Tracking. Neue Abhängigkeiten oder Netzwerkziele bitte nur mit guter Begründung.

## Regeln

- Keine Schlüssel, Passwörter, Serveradressen oder persönlichen Daten committen (`*.jks`, `signing.local.ps1` stehen in `.gitignore`).
- Die App spricht nur mit dem Jellyfin-Server, den der Nutzer selbst einträgt.
- Skripte laden nichts aus dem Netz herunter; Debloat schaltet nur ab und bleibt rückgängig machbar.
- Oberfläche und Beschriftungen sind Deutsch.
- Mit dem Einreichen stimmst du zu, dass dein Beitrag unter der [MIT-Lizenz](LICENSE) steht.
