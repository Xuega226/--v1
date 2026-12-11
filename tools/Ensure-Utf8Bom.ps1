# Ensure-Utf8Bom.ps1 - make sure the PowerShell files that contain Chinese text carry
# a UTF-8 BOM, because Windows PowerShell 5.1 reads BOM-less files as ANSI and turns
# every label into mojibake - or, for these scripts, into a parse error that stops the
# console from starting at all.
#
# Why this exists: editing tools (and git checkouts on some machines) silently drop the
# BOM. unnameko_console.ps1, tools\unnameko_detect.ps1, tools\napcat_probe.ps1,
# tools\napcat_profile.ps1 and module\Unnameko\Unnameko.psm1 all hold Chinese text and
# all need it. This has already broken the console twice.
#
# Usage (called by start_console.bat and unnameko.ps1, and safe to run by hand):
#   powershell -ExecutionPolicy Bypass -File tools\Ensure-Utf8Bom.ps1 -Root F:\agent_unnameko
#
# ASCII output only on purpose: this runs BEFORE the console fixes its code page, so
# anything non-ASCII printed here could itself be mojibake.

[CmdletBinding()]
param(
    [string]$Root = "",
    [switch]$Quiet
)

$ErrorActionPreference = "Continue"

if ([string]::IsNullOrWhiteSpace($Root)) {
    $Root = Split-Path -Parent $PSScriptRoot
}
$Root = $Root.Trim().Trim('"')
if ($Root.EndsWith("\")) { $Root = $Root.TrimEnd("\") }
if (-not (Test-Path -LiteralPath $Root)) { throw "Project root not found: $Root" }

# Every script in the console chain that contains non-ASCII text.
$targets = @(
    "unnameko_console.ps1",
    "unnameko.ps1",
    "tools\unnameko_detect.ps1",
    "tools\napcat_probe.ps1",
    "tools\napcat_profile.ps1",
    "tools\make_console_art.ps1",
    "module\Unnameko\Unnameko.psm1",
    "module\Unnameko\Runtime.psm1",
    "module\Unnameko\Private\State.ps1",
    "module\Unnameko\Private\Actions.ps1",
    "module\Unnameko\Private\Terminal.ps1",
    "module\Unnameko\Private\Login.ps1",
    "module\Unnameko\Private\LoginAlerts.ps1",
    "tools\show_login.ps1",
    "qqbot_control.ps1",
    "qqbot_watchdog.ps1"

)

$bom = [byte[]](0xEF, 0xBB, 0xBF)
$fixed = 0
$checked = 0

foreach ($relative in $targets) {
    $path = Join-Path $Root $relative
    if (-not (Test-Path -LiteralPath $path)) { continue }
    $checked++

    $bytes = [System.IO.File]::ReadAllBytes($path)
    $hasBom = ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
    if ($hasBom) { continue }

    try {
        # Read as UTF-8 (no BOM present), write back with one. The text itself is
        # unchanged: only the encoding marker is added.
        $text = [System.IO.File]::ReadAllText($path, (New-Object System.Text.UTF8Encoding($false)))
        [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($true)))
        $fixed++
        if (-not $Quiet) { Write-Host ("[fixed] {0} - UTF-8 BOM restored" -f $relative) }
    } catch {
        Write-Host ("[warn ] {0} - could not add BOM: {1}" -f $relative, $_.Exception.Message)
    }
}

if (-not $Quiet) {
    Write-Host ("[bom  ] checked {0} file(s), fixed {1}" -f $checked, $fixed)
}
exit 0
