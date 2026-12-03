# Builds launcher\build\fire-free.apk without Gradle (SDK build-tools + JDK only).
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$sdk = @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT, "$env:LOCALAPPDATA\Android\Sdk") | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $sdk) { throw "Android SDK not found. Install it (Android Studio or command-line tools: build-tools + one platform) or set ANDROID_HOME." }
$bt  = (Get-ChildItem "$sdk\build-tools" | Sort-Object Name | Select-Object -Last 1).FullName
$jar = (Get-ChildItem "$sdk\platforms" | Sort-Object Name | Select-Object -Last 1).FullName + "\android.jar"

Remove-Item build -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force build\classes, build\dex, build\gen | Out-Null

# Optional build-time default Jellyfin address: launcher\jellyfin.local (one line, untracked). Absent = empty = the app asks.
$def = ''
if (Test-Path "$PSScriptRoot\jellyfin.local") {
    $line = Get-Content "$PSScriptRoot\jellyfin.local" | Where-Object { $_.Trim() -and -not $_.TrimStart().StartsWith('#') } | Select-Object -First 1
    if ($line) { $def = $line.Trim().TrimEnd('/') }
}
New-Item -ItemType Directory -Force "build\gen\de\firefree\launcher" | Out-Null
$esc = $def.Replace('\', '\').Replace('"', '\"')
# Optional server status page for the quiet screen: launcher\status.local (one line, untracked). Absent = empty = no status card.
$stat = ''
if (Test-Path "$PSScriptRoot\status.local") {
    $line = Get-Content "$PSScriptRoot\status.local" | Where-Object { $_.Trim() -and -not $_.TrimStart().StartsWith('#') } | Select-Object -First 1
    if ($line) { $stat = $line.Trim().Replace('"', '\"') }
}
[IO.File]::WriteAllText("$PSScriptRoot\build\gen\de\firefree\launcher\Local.java",
    "package de.firefree.launcher;`nfinal class Local { static final String DEFAULT_SERVER = `"$esc`", STATUS_URL = `"$stat`"; }`n",
    (New-Object System.Text.UTF8Encoding($false)))

& "$bt\aapt2.exe" compile --dir res -o build\res.zip
if ($LASTEXITCODE) { throw "aapt2 compile failed (see the resource error above)" }
& "$bt\aapt2.exe" link -o build\base.apk -I $jar --manifest AndroidManifest.xml --java build\gen build\res.zip
if ($LASTEXITCODE) { throw "aapt2 failed" }

$src = Get-ChildItem src, build\gen -Recurse -Filter *.java | ForEach-Object FullName
javac -source 11 -target 11 -Xlint:-options -encoding UTF-8 -classpath $jar -d build\classes $src
if ($LASTEXITCODE) { throw "javac failed" }

# one jar instead of a list of class paths: with a long project path the .bat command line grew past the Windows limit
Remove-Item build\classes.jar -ErrorAction SilentlyContinue
jar -c -0 -M -f build\classes.jar -C build\classes .
& "$bt\d8.bat" --release --min-api 25 --lib $jar --output build\dex build\classes.jar
if ($LASTEXITCODE) { throw "d8 failed" }

jar -u -0 -M -f build\base.apk -C build\dex classes.dex
& "$bt\zipalign.exe" -f 4 build\base.apk build\aligned.apk

# --- Signing ---------------------------------------------------------------------------------------------------
# Release key: FIREFREE_KEYSTORE (path) + FIREFREE_KEYSTORE_PASS, optional FIREFREE_KEY_ALIAS (default firefree) and
# FIREFREE_KEY_PASS (default = store password). Set them in the environment or in an untracked signing.local.ps1
# next to this script (copy signing.local.ps1.example). Passwords go to apksigner via environment, not the command line.
# Without them the build is signed with the standard Android debug key (~/.android/debug.keystore, created if missing):
# fine for trying it out, but such an APK can only be updated by another build signed with the same key.
if ((Test-Path "$PSScriptRoot\signing.local.ps1") -and -not $env:FIREFREE_DEBUG_SIGN) { . "$PSScriptRoot\signing.local.ps1" } # FIREFREE_DEBUG_SIGN=1: skip it (scripts\make-release.ps1 dry runs)
if ($env:FIREFREE_KEYSTORE) {
    if (-not (Test-Path $env:FIREFREE_KEYSTORE)) { throw "FIREFREE_KEYSTORE points to a missing file: $env:FIREFREE_KEYSTORE" }
    if (-not $env:FIREFREE_KEYSTORE_PASS) { throw "FIREFREE_KEYSTORE_PASS is not set" }
    $ks = $env:FIREFREE_KEYSTORE
    $alias = if ($env:FIREFREE_KEY_ALIAS) { $env:FIREFREE_KEY_ALIAS } else { 'firefree' }
    $env:FF_KS_PASS = $env:FIREFREE_KEYSTORE_PASS
    $env:FF_KEY_PASS = if ($env:FIREFREE_KEY_PASS) { $env:FIREFREE_KEY_PASS } else { $env:FIREFREE_KEYSTORE_PASS }
    $mode = 'release key'
} else {
    $ks = "$HOME\.android\debug.keystore"; $alias = 'androiddebugkey'
    $env:FF_KS_PASS = 'android'; $env:FF_KEY_PASS = 'android'
    if (-not (Test-Path $ks)) {
        New-Item -ItemType Directory -Force (Split-Path $ks) | Out-Null
        keytool -genkeypair -keystore $ks -alias $alias -keyalg RSA -keysize 2048 -validity 10000 `
            -storepass android -keypass android -dname "CN=Android Debug,O=Android,C=US" | Out-Null
    }
    $mode = 'DEBUG key (set FIREFREE_KEYSTORE for a release build)'
}
& "$bt\apksigner.bat" sign --ks $ks --ks-key-alias $alias --ks-pass env:FF_KS_PASS --key-pass env:FF_KEY_PASS --out build\fire-free.apk build\aligned.apk
$rc = $LASTEXITCODE
Remove-Item Env:FF_KS_PASS, Env:FF_KEY_PASS -ErrorAction SilentlyContinue
if ($rc) { throw "apksigner failed" }
Write-Host "OK: $PSScriptRoot\build\fire-free.apk  (signed with $mode)"
