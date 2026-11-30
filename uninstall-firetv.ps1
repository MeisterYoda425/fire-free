<#
.SYNOPSIS
  Removes Fire Free from the Fire TV and puts everything back: re-enables the disabled Amazon apps, removes the Home service
  entry from the accessibility settings (other entries stay), uninstalls Fire Free. Amazon's home screen is back afterwards.
.EXAMPLE
  .\uninstall-firetv.ps1 -Device 192.168.1.50
#>
param(
    [string]$Device,
    [string]$AdbPath,
    [switch]$Yes            # do not ask for confirmation
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\firetv-common.ps1"

$script:FFAdb = Find-Adb $AdbPath
$dev = Read-DeviceAddress $Device
if (-not $Yes -and ((Read-Host 'Fire Free entfernen und abgeschaltete Amazon-Apps wieder einschalten? (j/N)') -notmatch '^(j|y)')) { Write-Host 'Abgebrochen.'; return }
Connect-Device $dev

# 1. re-enable: what undo-debloat.ps1 lists, else the whole list (enabling an app that was never disabled changes nothing)
$undoFile = "$PSScriptRoot\undo-debloat.ps1"
if (Test-Path $undoFile) {
    $packages = @([regex]::Matches((Get-Content $undoFile -Raw), "'([a-z0-9._]+)'") | ForEach-Object { $_.Groups[1].Value })
} else {
    $packages = Get-Packages "$PSScriptRoot\packages-debloat.txt"
}
foreach ($p in $packages) { Write-Host ("{0,-45} {1}" -f $p, (Invoke-Tv "pm enable $p")) }

# 2. take only our entry out of the accessibility list
$list = @(Get-AccessibilityList | Where-Object { $_ -ne $script:FFService })
if ($list.Count -gt 0) {
    Invoke-Tv ("settings put secure enabled_accessibility_services " + ($list -join ':')) | Out-Null
} else {
    Invoke-Tv 'settings delete secure enabled_accessibility_services' | Out-Null
    Invoke-Tv 'settings put secure accessibility_enabled 0' | Out-Null
}

# 3. uninstall Fire Free (deletes its settings; never "pm clear" other apps)
Write-Host (Invoke-Adb -s $dev uninstall $script:FFPackage)
Invoke-Tv 'input keyevent KEYCODE_HOME' | Out-Null
Write-Host 'Fertig. Die Home-Taste führt wieder zu Amazons Startseite.' -ForegroundColor Green
