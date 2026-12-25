# Changelog

## 1.0.9

- Rebuilt in the look of the Fire Free Player: full-bleed app tiles without names, the same rows, colors and corners.
- Smooth transition into the player, with direct entry points for films, series, music, music videos, radio, DJ and search.
- The Appstore opens again for installing apps; channel keys skip songs; the Home button always returns to the top.

## 1.0.7

- The own [Fire Free Player](https://github.com/MeisterYoda425/fire-free-app) is the preferred media app: when it is installed, OK on a film or episode opens its title page directly (an explicit choice in the settings stays).
- After an app update the launcher drops the old tile picture, so a new banner shows at once.

## 1.0.6

- OK gives immediate feedback (a short press) before an app, title or page opens; nothing replays when you come back.
- Card info panels and side panels stay inside the screen; long setting values are shortened instead of cut.

## 1.0.5

- Music video channel: the picture goes straight to the display hardware, so 4K videos no longer pass through the GPU.

## Unreleased (server)

- Ready-made image `ghcr.io/meisteryoda425/fire-free-server` (amd64, arm64, rebuilt weekly): paste one compose file, no copying of scripts.
- The password for the settings page can be set on the page itself, within 30 minutes after a start.

## 1.0.4

- Quiet mode with lyrics: the text no longer runs over the cover, the light fields no longer slow it down, and new songs appear sooner.
- Einstellungen › Fire Free: uninstall entry.

## 1.0.3

- Updates on the TV (Einstellungen › Fire Free): download from GitHub, checked by checksum and signature, confirmed by you.
- Focused media cards unfold with details; optional detail page; film evening picker; music video channel; year review; collections row; time-of-day home.
- Quiet mode: cards can be selected and opened, Back twice leaves; music with cover and lyrics, word by word with the optional server.
- Moving light-field background on settings, search, all apps and the film evening.
- The media app can be chosen (Moonfin, Jellyfin, ...); nothing is fixed to one app. The address of the optional Fire Free server is found or can be typed in.
- Trailers: no dark side shade any more, the logo always sits bottom left, browsing keeps the big view.
- Uses less memory in the background (video apps were closed by Fire OS when memory ran out).
- Home scrolling ends at the last row; safer PIN lock and server change; several crash fixes.

### Server (since 1.0.2)

- The server is one configurable package: every feature has its own switch (settings file or status page with password), folders can be chosen per area, and a "do not touch" list always wins. New installations start with harmless features only; everything that changes files needs a dry run first.
- Runs on Synology (Container Manager), TrueNAS and any Docker host, amd64 and arm64: see `server/README-Server.md`. Not yet tried on a real Synology.
- New: music videos named "Artist - Title" and found by artist, official videos in the best quality available, lossless VP9 mp4 to mkv, word-by-word lyrics, detection of mix folders, health watch.
- Safer file changes: copies are verified before they replace anything, originals are kept.
- `install-firetv.ps1` asks before waking a sleeping TV.

## 1.0.2

- New quiet mode (Ruhemodus): slowly drifting light fields in the brand colours over black, big thin clock and date, and calm cards: weather (with max/min), "Als Nächstes" / "Läuft gerade", "Neu in deiner Bibliothek" and an optional server status card. Every card can be switched off; the whole layout drifts a little every minute against burn-in. Without cards the clock sits in the centre.
- Clock, date and accent line share one optical left edge.
- The suggestion wheel mixes better: every refresh adds a fresh random draw from the whole library, and titles shown lately go to the back.
- Trailer big mode: the bottom shade is shorter and no longer ends in solid black, so the video runs down to the apps row without a black band.

## 1.0.1

- New top bar: line icons, focus disc with a soft sheen, underline marker, centred status row (network rate, weather, clock), readable on bright images.
- Weather in the bar with an animated line-style icon and a temperature tint.
- All menus are right-side panels (card menu, quick menu, pickers); settings are a grouped list.
- New search field with genre chips.
- Trailer big mode: new layout (logo, meta line and progress as one block) and the video now runs full width, edge to edge, with a soft dark gradient behind the text.
- Position dashes under the title: one dash per title (wheel dots fix).
- "Jellyfin verbinden" is a panel: enter the server address, it is checked (`/System/Info/Public`) before Quick Connect starts. Reachable from the home card and from Settings > Fire Free; "Jellyfin abmelden" forgets the address.
- Home key always shows the start view (closes pages and panels, scrolls to the top, folds a running trailer).
- Cleartext http to local servers allowed (`usesCleartextTraffic`).
- Release build: the working launcher is the release; the patch step in `scripts\make-release.ps1` is gone.

## 1.0.0 - first public release

- Ad-free home screen for the Fire TV 4K Max: apps, favourites, all-apps page, search, Fire TV settings shortcuts, glass look.
- Home service (accessibility service) that sends the Home button to Fire Free instead of Amazon's home screen; switched back on automatically after updates and reboots.
- Optional Jellyfin connection via Quick Connect: continue watching, new, suggestions, bookmark list (Merkliste), music rows, trailer wheel, trailers and theme songs.
- Server address of Jellyfin is entered on the device (no address is built into the app).
- Quiet mode (Ruhemodus) with clock and pictures, quick menu (Menu key), sleep timer, live network rate.
- `install-firetv.ps1` / `uninstall-firetv.ps1` for Windows, optional reversible debloat of Amazon ad/tracking packages.
- Optional NAS service in `server/` (trailers, theme songs, music videos, format conversion, library tidy).
