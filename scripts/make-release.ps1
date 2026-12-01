<#
.SYNOPSIS
  Builds a Fire Free release: sync launcher sources, apply release-only patch, check for personal data, build, package, checksums.
.DESCRIPTION
  1. Mirrors ..\..\launcher\{src,res,AndroidManifest.xml} (the working project) into launcher\ of this repo (LF line endings).
  2. Removes the hard-coded server line from Jf.java and applies scripts\release-only.patch (server-address dialog, cleartext flag).
     If the patch no longer applies, the working sources changed near those spots: regenerate the patch.
  3. Sets versionName / versionCode in the manifest.
  4. Scans the release tree (and later the APK) for personal data and fails if anything is found.
  5. Builds with launcher\build.ps1. Release key: %USERPROFILE%\.firefree\fire-free-release.jks (or $env:FIREFREE_KEYSTORE),
     the password is asked by launcher\signing.local.ps1. Without that keystore the build falls back to the DEBUG key (loud warning,
     output files get "-debug" in their name and no publish command is printed).
  6. Writes dist\fire-free-<v>.apk, dist\fire-free-<v>.zip (apk as fire-free.apk + installer scripts + LIES-MICH.txt), dist\SHA256SUMS.txt.
  7. Prints the gh command to run later. Nothing is uploaded or pushed.
.EXAMPLE
  .\scripts\make-release.ps1 -Version 1.0.0
#>
param(
    [Parameter(Mandatory)][ValidatePattern('^\d+\.\d+\.\d+$')][string]$Version,
    [ValidateRange(2, 2100000000)][int]$VersionCode,   # default: major*10000 + minor*100 + patch (must stay above older releases)
    [string]$Source,                                    # working launcher dir; default ..\..\launcher relative to this repo
    [switch]$DebugSign                                  # force the debug key even if a release keystore exists
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path "$PSScriptRoot\..").Path
$launcher = Join-Path $repo 'launcher'
$dist = Join-Path $repo 'dist'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$utf8bom = New-Object System.Text.UTF8Encoding($true)

if (-not $PSBoundParameters.ContainsKey('VersionCode')) {
    $p = $Version.Split('.') | ForEach-Object { [int]$_ }
    $VersionCode = $p[0] * 10000 + $p[1] * 100 + $p[2]
}
if (-not $Source) { $Source = Join-Path $repo '..\..\launcher' }
if (-not (Test-Path "$Source\src") -or -not (Test-Path "$Source\res") -or -not (Test-Path "$Source\AndroidManifest.xml")) {
    throw "Working launcher not found at '$Source' (needs src, res, AndroidManifest.xml). Pass -Source."
}
$Source = (Resolve-Path $Source).Path
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw 'git not found in PATH.' }

function Write-Lf([string]$path, [string]$text) { [IO.File]::WriteAllText($path, ($text -replace "`r`n", "`n"), $utf8) }

# --- 1. sync (mirror, not overlay) ------------------------------------------------------------------------------------
Write-Host "== Sync $Source -> $launcher"
Remove-Item "$launcher\src", "$launcher\res", "$launcher\AndroidManifest.xml" -Recurse -Force -ErrorAction SilentlyContinue
$textExt = '.java', '.xml', '.txt', '.md'
Get-ChildItem "$Source\src", "$Source\res" -Recurse -File | ForEach-Object {
    $rel = $_.FullName.Substring($Source.Length + 1)
    $to = Join-Path $launcher $rel
    New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
    if ($textExt -contains $_.Extension.ToLower()) { Write-Lf $to ([IO.File]::ReadAllText($_.FullName)) }
    else { Copy-Item $_.FullName $to }
}
Write-Lf "$launcher\AndroidManifest.xml" ([IO.File]::ReadAllText("$Source\AndroidManifest.xml"))

# --- 2. release-only changes -------------------------------------------------------------------------------------------
$jf = Join-Path $launcher 'src\de\firefree\launcher\Jf.java'
$jfText = [IO.File]::ReadAllText($jf)
$stripped = [regex]::Replace($jfText, '(?m)^[ \t]*static final String SERVER = "[^"]*";\n', '')
if ($stripped -eq $jfText) { Write-Warning 'No hard-coded SERVER line found in Jf.java (expected one in the working copy).' }
Write-Lf $jf $stripped

$patchTmp = Join-Path ([IO.Path]::GetTempPath()) ('release-only-' + [guid]::NewGuid().ToString('N') + '.patch')
Write-Lf $patchTmp ([IO.File]::ReadAllText("$PSScriptRoot\release-only.patch"))
try {
    & git -C $repo apply --check --whitespace=nowarn $patchTmp
    if ($LASTEXITCODE) { throw 'scripts\release-only.patch does not apply to the synced sources. The working launcher changed around the release-only spots (Jf.java server handling, MainActivity.quickConnect, manifest). Regenerate the patch.' }
    & git -C $repo apply --whitespace=nowarn $patchTmp
    if ($LASTEXITCODE) { throw 'git apply failed.' }
} finally { Remove-Item $patchTmp -ErrorAction SilentlyContinue }
Write-Host 'release-only.patch applied.'

# --- 3. version ----------------------------------------------------------------------------------------------------------
$mf = "$launcher\AndroidManifest.xml"
$m = [IO.File]::ReadAllText($mf)
$m2 = [regex]::Replace($m, 'android:versionCode="\d+"', "android:versionCode=`"$VersionCode`"")
$m2 = [regex]::Replace($m2, 'android:versionName="[^"]*"', "android:versionName=`"$Version`"")
if ($m2 -notmatch "android:versionCode=`"$VersionCode`"" -or $m2 -notmatch "android:versionName=`"$([regex]::Escape($Version))`"") { throw 'Could not set version in AndroidManifest.xml.' }
Write-Lf $mf $m2
Write-Host "Version $Version (versionCode $VersionCode)"

# --- 4. personal-data check ----------------------------------------------------------------------------------------------
# Generic patterns are built in. Private ones (hostnames, user names, ...) live in the untracked scripts\leak-patterns.local.txt,
# one regex per line, so that this public script does not spell them out.
$patterns = @('duckdns', '172\.16\.', 'OneDrive', 'C:\\Users\\', '/mnt/HDDs')
$local = "$PSScriptRoot\leak-patterns.local.txt"
if (Test-Path $local) { $patterns += Get-Content $local | Where-Object { $_.Trim() -and -not $_.StartsWith('#') } }
else { Write-Warning 'scripts\leak-patterns.local.txt is missing: only the generic personal-data checks run.' }
$rx = ($patterns | ForEach-Object { "(?:$_)" }) -join '|'

function Test-Leak {
    Write-Host '== Personal-data check'
    $skipExt = '.png', '.apk', '.jks', '.keystore', '.zip', '.jar', '.dex', '.class'
    $files = & git -C $repo ls-files -co --exclude-standard
    $hits = @()
    foreach ($f in $files) {
        if ($f -eq 'scripts/make-release.ps1' -or $skipExt -contains [IO.Path]::GetExtension($f).ToLower()) { continue }
        $full = Join-Path $repo $f
        if (-not (Test-Path $full -PathType Leaf)) { continue }
        $n = 0
        foreach ($line in [IO.File]::ReadLines($full)) {
            $n++
            if ([regex]::IsMatch($line, $rx, 'IgnoreCase')) { $hits += "${f}:${n}" }
        }
    }
    if ($hits) { throw ("Personal data found (pattern list not shown here). Fix before releasing:`n  " + ($hits -join "`n  ")) }
    Write-Host ("OK: {0} files checked, nothing found." -f @($files).Count)
}
Test-Leak

# --- 5. build ---------------------------------------------------------------------------------------------------------------
$ksPath = if ($env:FIREFREE_KEYSTORE) { $env:FIREFREE_KEYSTORE } else { "$env:USERPROFILE\.firefree\fire-free-release.jks" }
$debug = $DebugSign -or -not (Test-Path $ksPath)
$saved = @{}
foreach ($n in 'FIREFREE_KEYSTORE', 'FIREFREE_KEYSTORE_PASS', 'FIREFREE_KEY_ALIAS', 'FIREFREE_KEY_PASS', 'FIREFREE_DEBUG_SIGN') { $saved[$n] = [Environment]::GetEnvironmentVariable($n) }
if ($debug) {
    Write-Host ''
    Write-Host '################################################################################' -ForegroundColor Red
    Write-Host '#  DEBUG-SIGNATUR: kein Release-Schluessel gefunden (oder -DebugSign).            #' -ForegroundColor Red
    Write-Host "#  Erwartet: $ksPath" -ForegroundColor Red
    Write-Host '#  Diese APK ist NUR zum Testen. Nicht veroeffentlichen.                         #' -ForegroundColor Red
    Write-Host '################################################################################' -ForegroundColor Red
    if (-not (Test-Path "$HOME\.android\debug.keystore")) { Write-Host "Hinweis: $HOME\.android\debug.keystore existiert nicht und wird vom Build angelegt." -ForegroundColor Yellow }
    foreach ($n in 'FIREFREE_KEYSTORE', 'FIREFREE_KEYSTORE_PASS', 'FIREFREE_KEY_ALIAS', 'FIREFREE_KEY_PASS') { Remove-Item "Env:$n" -ErrorAction SilentlyContinue }
    $env:FIREFREE_DEBUG_SIGN = '1'
} else {
    Write-Host "Release key: $ksPath (the password is asked by launcher\signing.local.ps1)"
}
Push-Location $launcher
try { & "$launcher\build.ps1" } finally {
    Pop-Location
    foreach ($n in $saved.Keys) { if ($null -eq $saved[$n]) { Remove-Item "Env:$n" -ErrorAction SilentlyContinue } else { Set-Item "Env:$n" $saved[$n] } }
}
$apk = "$launcher\build\fire-free.apk"
if (-not (Test-Path $apk)) { throw 'build did not produce launcher\build\fire-free.apk' }

# APK check: the dex must not contain personal data either
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($apk)
try {
    foreach ($e in $zip.Entries | Where-Object { $_.Name -like '*.dex' }) {
        $ms = New-Object IO.MemoryStream; $s = $e.Open(); $s.CopyTo($ms); $s.Dispose()
        $txt = [Text.Encoding]::GetEncoding(28591).GetString($ms.ToArray())
        if ([regex]::IsMatch($txt, $rx, 'IgnoreCase')) { throw "Personal data found inside $($e.Name) of the APK." }
    }
} finally { $zip.Dispose() }
Write-Host 'OK: APK contains no personal data.'

# --- 6. dist -------------------------------------------------------------------------------------------------------------------
$tag = if ($debug) { "$Version-debug" } else { $Version }
if (Test-Path $dist) { Remove-Item "$dist\*" -Recurse -Force }
New-Item -ItemType Directory -Force "$dist\stage" | Out-Null
Copy-Item $apk "$dist\fire-free-$tag.apk"
Copy-Item $apk "$dist\stage\fire-free.apk"   # install-firetv.ps1 looks for exactly this name
foreach ($f in 'install-firetv.ps1', 'uninstall-firetv.ps1', 'firetv-common.ps1', 'packages-debloat.txt') {
    if (-not (Test-Path "$repo\$f")) { throw "$f missing in repo root" }
    Copy-Item "$repo\$f" "$dist\stage\$f"
}
$readme = @"
Fire Free $Version - Startbildschirm ohne Werbung fuer den Amazon Fire TV
=========================================================================

Installation (Windows, PowerShell 5.1 oder 7)
1. ADB-Debugging am Fire TV einschalten: Einstellungen > Mein Fire TV > Info > siebenmal auf den Geraetenamen klicken >
   zurueck > Entwickleroptionen > ADB-Debugging: An. Die IP steht unter Info > Netzwerk.
2. Android platform-tools (adb) laden: https://developer.android.com/tools/releases/platform-tools
   Den Ordner "platform-tools" in diesen Ordner entpacken (die Skripte laden selbst nichts herunter).
3. Dieses ZIP entpacken. Rechtsklick im Ordner > "In Terminal oeffnen":
     powershell -ExecutionPolicy Bypass -File .\install-firetv.ps1
4. IP des Fire TV eingeben, am Fernseher "USB-Debugging zulassen?" mit "Immer zulassen" bestaetigen.
5. Am Ende fragt das Skript, ob Amazons Werbe-Apps ABGESCHALTET werden sollen (nichts wird deinstalliert).
   Rueckgaengig: .\undo-debloat.ps1 oder .\uninstall-firetv.ps1

Deinstallieren:  powershell -ExecutionPolicy Bypass -File .\uninstall-firetv.ps1
Nie "pm clear" auf dem Fire TV ausfuehren. Ohne Jellyfin ist Fire Free ein reiner Launcher; Jellyfin ist optional.

Pruefsummen: SHA256SUMS.txt auf der Release-Seite. MIT-Lizenz. Nicht mit Amazon verbunden.
Mehr: README.md im Repository (GitHub).
"@
[IO.File]::WriteAllText("$dist\stage\LIES-MICH.txt", ($readme -replace "`r?`n", "`r`n"), $utf8bom)
Compress-Archive -Path "$dist\stage\*" -DestinationPath "$dist\fire-free-$tag.zip" -CompressionLevel Optimal
Remove-Item "$dist\stage" -Recurse -Force

$sums = foreach ($f in "fire-free-$tag.zip", "fire-free-$tag.apk") { "{0}  {1}" -f (Get-FileHash "$dist\$f" -Algorithm SHA256).Hash.ToLower(), $f }
[IO.File]::WriteAllText("$dist\SHA256SUMS.txt", (($sums -join "`n") + "`n"), $utf8)

Write-Host ''
Write-Host "== dist (signed with $(if ($debug) { 'DEBUG key' } else { 'release key' }))"
Get-ChildItem $dist | ForEach-Object { Write-Host ("  {0,-34} {1,10:N0} bytes" -f $_.Name, $_.Length) }
Write-Host '== SHA256SUMS.txt (paste into the release notes)'
$sums | ForEach-Object { Write-Host "  $_" }

# --- 7. command for later (not run) ---------------------------------------------------------------------------------------
Write-Host ''
if ($debug) {
    Write-Host 'Debug build: no publish command printed. Create the release key and run again.' -ForegroundColor Yellow
} else {
    if (-not (Test-Path "$repo\docs\release-notes\v$Version.md")) { Write-Warning "docs\release-notes\v$Version.md does not exist yet." }
    Write-Host 'Run this yourself when the notes are final and the checksums are filled in (the script does not publish):'
    Write-Host "  gh release create v$Version dist\fire-free-$Version.zip dist\fire-free-$Version.apk dist\SHA256SUMS.txt --title `"Fire Free $Version`" --notes-file docs\release-notes\v$Version.md" -ForegroundColor Cyan
}
