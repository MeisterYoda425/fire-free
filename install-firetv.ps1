<#
.SYNOPSIS
  Installs Fire Free on a Fire TV over ADB (Wi-Fi), makes it the Home screen and optionally disables Amazon's ads/bloat.
.DESCRIPTION
  Needs adb (Android platform-tools) and fire-free.apk next to this script. Downloads nothing.
  Steps: connect -> install APK -> grant WRITE_SECURE_SETTINGS -> enable the Home service -> open Fire Free -> press Home and check
  -> optional debloat (asks first; writes undo-debloat.ps1).
.EXAMPLE
  .\install-firetv.ps1
  .\install-firetv.ps1 -Device 192.168.1.50 -Debloat
#>
param(
    [string]$Device,            # Fire TV IP, e.g. 192.168.1.50 (port 5555 is added); asked if missing
    [string]$Apk,               # default: fire-free.apk next to this script
    [string]$AdbPath,           # default: adb from PATH / Android SDK / .\platform-tools
    [switch]$Debloat,           # debloat without asking
    [switch]$SkipDebloat        # no debloat, do not ask
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\firetv-common.ps1"

$script:FFAdb = Find-Adb $AdbPath
Write-Host "adb: $script:FFAdb"

if (-not $Apk) {
    foreach ($c in @("$PSScriptRoot\fire-free.apk", "$PSScriptRoot\launcher\build\fire-free.apk")) { if (Test-Path $c) { $Apk = $c; break } }
}
if (-not $Apk -or -not (Test-Path $Apk)) { throw 'fire-free.apk nicht gefunden (es muss neben diesem Skript liegen, oder -Apk Pfad angeben).' }

$dev = Read-DeviceAddress $Device
Connect-Device $dev
Write-Host "Verbunden mit $dev" -ForegroundColor Green

# A sleeping TV is not woken and nothing is installed on it without asking: the install presses keys and opens screens.
$wake = Get-TvWakefulness
if ($wake -ne 'Awake') {
    Write-Host "Der Fernseher ist nicht eingeschaltet (Zustand: $(if ($wake) { $wake } else { 'unbekannt' }))." -ForegroundColor Yellow
    $answer = (Read-Host 'Trotzdem jetzt installieren? Das Gerät wird dabei nicht geweckt, der Abschlusstest entfällt (j/N)').Trim()
    if ($answer -notmatch '^(j|ja|y|yes)$') { Write-Host 'Abgebrochen. Bitte den Fernseher einschalten und das Skript erneut starten.'; return }
}
$tvAwake = ($wake -eq 'Awake')

# --- install -------------------------------------------------------------------------------------------------------
Write-Host 'Installiere Fire Free ...'
$out = Invoke-Adb -s $dev install -r $Apk
if ($out -notmatch 'Success') { # adb's exit code is 0 even on failure
    if ($out -match 'UPDATE_INCOMPATIBLE|signatures do not match') {
        throw "Auf dem Fire TV ist Fire Free mit einem anderen Schlüssel signiert. Erst .\uninstall-firetv.ps1 ausführen (löscht die Fire-Free-Einstellungen) und dann neu installieren.`n$out"
    }
    throw "Installation fehlgeschlagen: $out"
}

# Lets Fire Free switch its Home service back on after updates. NEVER use "pm clear" on Fire OS: it wipes app data and permissions.
Invoke-Tv "pm grant $script:FFPackage android.permission.WRITE_SECURE_SETTINGS" | Out-Null
Invoke-Tv "cmd package compile -m speed -f $script:FFPackage" | Out-Null

# --- accessibility service (merged with existing entries) -----------------------------------------------------------
$list = @(Get-AccessibilityList)
if ($list -notcontains $script:FFService) { $list += $script:FFService }
Invoke-Tv ("settings put secure enabled_accessibility_services " + (ConvertTo-ShSingleQuoted ($list -join ':'))) | Out-Null
Invoke-Tv 'settings put secure accessibility_enabled 1' | Out-Null

# --- open Fire Free, press Home, check ---------------------------------------------------------------------------------
# Fire OS drops the Home service on every update and does not tell the app; opening Fire Free once lets it notice and switch it on.
if (-not $tvAwake) {
    # Opening an app and pressing keys could wake the sleeping TV: skipped on purpose.
    Write-Host 'Der Fernseher schläft: Fire Free wird nicht geöffnet und Home nicht geprüft. Beim nächsten Einschalten Fire Free einmal öffnen (Apps) und Home drücken.' -ForegroundColor Yellow
} else {
    Invoke-Tv "am start -n $script:FFPackage/.MainActivity" | Out-Null
    Start-Sleep 6
    Invoke-Tv 'input keyevent KEYCODE_HOME' | Out-Null
    Start-Sleep 3
    $front = Invoke-Tv 'dumpsys activity activities | grep mResumedActivity | head -1'
    if ($front -match 'de\.firefree\.launcher') {
        Write-Host 'OK: Fire Free ist installiert, die Home-Taste führt zu Fire Free.' -ForegroundColor Green
    } else {
        Write-Host "Achtung: Nach Home ist nicht Fire Free vorn ($front)." -ForegroundColor Yellow
        Write-Host '  Öffne Fire Free einmal von Hand (Apps) und drücke Home erneut; hilft das nicht, starte den Fire TV neu.'
    }
}

# --- optional debloat ---------------------------------------------------------------------------------------------------
$doDebloat = $false
if ($Debloat) { $doDebloat = $true }
elseif (-not $SkipDebloat) {
    Write-Host ''
    Write-Host 'Optional: Amazons Werbe-, Tracking- und überflüssige Apps ABSCHALTEN (nicht deinstallieren).' -ForegroundColor Cyan
    Write-Host '  Liste: packages-debloat.txt. Fire-OS-Updates bleiben an. Rückgängig: undo-debloat.ps1 oder uninstall-firetv.ps1.'
    $doDebloat = ((Read-Host 'Jetzt abschalten? (j/N)') -match '^(j|y)')
}
if ($doDebloat) {
    $packages = Get-Packages "$PSScriptRoot\packages-debloat.txt"
    $alreadyOff = @((Invoke-Tv 'pm list packages -d') -split "`n" | ForEach-Object { $_.Trim() -replace '^package:', '' })
    $installed  = @((Invoke-Tv 'pm list packages') -split "`n" | ForEach-Object { $_.Trim() -replace '^package:', '' })
    $undoFile = "$PSScriptRoot\undo-debloat.ps1"
    $done = New-Object System.Collections.Generic.List[string]
    if (Test-Path $undoFile) { # keep what an earlier run disabled
        foreach ($m in [regex]::Matches((Get-Content $undoFile -Raw), "'([a-z0-9._]+)'")) { if (-not $done.Contains($m.Groups[1].Value)) { $done.Add($m.Groups[1].Value) } }
    }
    foreach ($p in $packages) {
        if ($installed -notcontains $p) { Write-Host ("{0,-45} nicht vorhanden" -f $p); continue }
        if ($alreadyOff -contains $p) { Write-Host ("{0,-45} war schon aus (bleibt bei Undo unberührt)" -f $p); continue }
        $r = Invoke-Tv "pm disable-user --user 0 $p"
        $ok = $r -match 'new state: disabled'
        Write-Host ("{0,-45} {1}" -f $p, $(if ($ok) { 'abgeschaltet' } else { "nicht möglich ($r)" }))
        if ($ok -and -not $done.Contains($p)) { $done.Add($p) }
    }
    $lines = ($done | ForEach-Object { "    '$_'" }) -join "`r`n"
    $undo = @"
# Written by install-firetv.ps1: switches back on exactly the packages that were disabled. Run:  .\undo-debloat.ps1 [-Device 192.168.1.50]
param([string]`$Device, [string]`$AdbPath)
`$ErrorActionPreference = 'Stop'
. "`$PSScriptRoot\firetv-common.ps1"
`$script:FFAdb = Find-Adb `$AdbPath
`$dev = Read-DeviceAddress `$Device
Connect-Device `$dev
`$packages = @(
$lines
)
foreach (`$p in `$packages) { "{0,-45} {1}" -f `$p, (Invoke-Tv "pm enable `$p") }
"@
    [System.IO.File]::WriteAllText($undoFile, $undo, (New-Object System.Text.UTF8Encoding($true)))
    Write-Host "Fertig. Rückgängig machen: .\undo-debloat.ps1  (geschrieben nach $undoFile)" -ForegroundColor Green
}
Write-Host ''
Write-Host 'Hinweis: Nach einem Fire-OS-Update oder Fire-Free-Update einmal Fire Free öffnen, damit die Home-Taste wieder hierher führt.'
