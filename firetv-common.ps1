# Shared helpers for install-firetv.ps1 and uninstall-firetv.ps1 (dot-sourced; not meant to be run alone).
# Works in Windows PowerShell 5.1 and PowerShell 7.

$script:FFPackage   = 'de.firefree.launcher'
$script:FFService   = 'de.firefree.launcher/de.firefree.launcher.HomeService'
$script:FFAdb       = $null
$script:FFDevice    = $null

function Find-Adb([string]$Hint) {
    $candidates = @()
    if ($Hint) { $candidates += $Hint }
    $cmd = Get-Command adb -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
    foreach ($root in @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT, "$env:LOCALAPPDATA\Android\Sdk")) {
        if ($root) { $candidates += (Join-Path $root 'platform-tools\adb.exe') }
    }
    $candidates += (Join-Path $PSScriptRoot 'platform-tools\adb.exe')
    foreach ($c in $candidates) { if ($c -and (Test-Path $c -PathType Leaf)) { return (Resolve-Path $c).Path } }
    Write-Host ''
    Write-Host 'adb wurde nicht gefunden.' -ForegroundColor Red
    Write-Host '  1. "SDK Platform-Tools for Windows" von Google herunterladen:'
    Write-Host '     https://developer.android.com/tools/releases/platform-tools'
    Write-Host '  2. ZIP entpacken, am einfachsten so, dass der Ordner "platform-tools" neben diesem Skript liegt.'
    Write-Host '     (Oder: -AdbPath "C:\Pfad\zu\platform-tools\adb.exe" angeben.)'
    Write-Host '  3. Skript erneut starten.'
    throw 'adb not found'
}

# Runs adb, returns stdout+stderr as one string. adb prints progress to stderr; that must not abort the script.
function Invoke-Adb {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { return ((& $script:FFAdb @args 2>&1 | ForEach-Object { "$_" }) -join "`n").Trim() }
    finally { $ErrorActionPreference = $old }
}

function Invoke-Tv {
    return (Invoke-Adb -s $script:FFDevice shell @args)
}

function Read-DeviceAddress([string]$Device) {
    if (-not $Device) {
        Write-Host ''
        Write-Host 'Fire TV vorbereiten (einmalig):' -ForegroundColor Cyan
        Write-Host '  1. Einstellungen > Mein Fire TV > Info: siebenmal auf den Gerätenamen klicken (schaltet die Entwickleroptionen frei).'
        Write-Host '  2. Einstellungen > Mein Fire TV > Entwickleroptionen > "ADB-Debugging" einschalten.'
        Write-Host '  3. Die IP-Adresse steht unter Einstellungen > Mein Fire TV > Info > Netzwerk. Fernseher und PC müssen im selben WLAN/LAN sein.'
        Write-Host '  4. Beim ersten Verbinden fragt der Fernseher "USB-Debugging zulassen?" -> "Immer zulassen" und OK.'
        Write-Host ''
        $Device = (Read-Host 'IP-Adresse des Fire TV (z. B. 192.168.1.50)').Trim()
    }
    if ($Device -notmatch '^\d{1,3}(\.\d{1,3}){3}(:\d+)?$') { throw "Das ist keine IP-Adresse: '$Device'" }
    if ($Device -notmatch ':') { $Device = "${Device}:5555" }
    return $Device
}

function Connect-Device([string]$Device) {
    $script:FFDevice = $Device
    $r = Invoke-Adb connect $Device
    Write-Host $r
    for ($i = 0; $i -lt 10; $i++) {
        $state = Invoke-Adb -s $Device get-state
        if ($state -eq 'device') { return }
        if ($state -match 'unauthorized') { Write-Host 'Bitte am Fernseher "USB-Debugging zulassen?" mit "Immer zulassen" bestätigen ...' -ForegroundColor Yellow }
        Start-Sleep 3
    }
    throw "Keine Verbindung zu $Device. ADB-Debugging am Fire TV an? IP richtig? Fernseher im selben Netzwerk? ($state)"
}

function Get-AccessibilityList {
    $cur = Invoke-Tv 'settings get secure enabled_accessibility_services'
    if (-not $cur -or $cur -eq 'null') { return @() }
    return @($cur -split ':' | Where-Object { $_ })
}

function Get-Packages([string]$ListFile) {
    if (-not (Test-Path $ListFile)) { throw "Paketliste fehlt: $ListFile" }
    return @(Get-Content $ListFile | ForEach-Object { ($_ -replace '#.*$', '').Trim() } | Where-Object { $_ -match '^[a-z0-9._]+$' })
}

# "Awake" / "Asleep" / "Dozing" from the power service; $null if it cannot be read. Only reads: never wakes the TV.
function Get-TvWakefulness {
    $w = Invoke-Tv 'dumpsys power | grep mWakefulness='
    if ($w -match 'mWakefulness=(\w+)') { return $Matches[1] }
    return $null
}

# Wraps a value in single quotes for the TV's shell (adb shell hands the line to a shell: ; $ | & would otherwise act).
function ConvertTo-ShSingleQuoted([string]$Text) {
    return "'" + ($Text -replace "'", "'\''") + "'"
}
