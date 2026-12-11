# Thin entry point. Runtime owns control; Terminal owns rendering and input.
[CmdletBinding()]
param(
    [string]$Root = $PSScriptRoot,
    [switch]$Status, [switch]$Live, [switch]$Hero,
    [ValidateRange(2,60)][int]$LiveIntervalSec = 5,
    [switch]$NoColor, [switch]$Json
)
$ErrorActionPreference = 'Stop'
try {
    if ([string]::IsNullOrWhiteSpace($Root)) { $Root=$PSScriptRoot }
    $Root=(Resolve-Path -LiteralPath $Root.Trim('"')).Path
    $utf8=New-Object Text.UTF8Encoding($false)
    [Console]::OutputEncoding=$utf8; $OutputEncoding=$utf8
    $modulePath=Join-Path $Root 'module/Unnameko/Runtime.psm1'
    Import-Module $modulePath -Force -DisableNameChecking
    . (Join-Path $Root 'module/Unnameko/Private/Terminal.ps1')
    $context=New-UnnamekoContext -Root $Root
    $interactive=$false
    try { $interactive=-not [Console]::IsInputRedirected -and -not [Console]::IsOutputRedirected; if ($interactive) { $null=[Console]::KeyAvailable } } catch { $interactive=$false }
    if ($Status -or $Live -or $Hero -or $Json -or -not $interactive) {
        $snapshot=Get-UnnamekoSnapshot $context -IncludeLogs:$Live
        if ($Json) { $snapshot | ConvertTo-Json -Depth 8 }
        else {
            $frame=@(New-UnnamekoFrame $snapshot -Width 100 -Height 26 -Logs:$Live -Profile $context.Profile.Name -Notice '只读快照；交互窗口会原位刷新')
            foreach ($row in $frame) {
                if ($NoColor) { Write-Output $row.Text.TrimEnd() }
                else { Write-Host $row.Text.TrimEnd() -ForegroundColor $row.Color }
            }
        }
    } else { Show-UnnamekoTerminal -Root $Root -ModulePath $modulePath -IntervalSec $LiveIntervalSec -NoColor:$NoColor }
    exit 0
} catch { Write-Error $_ -ErrorAction Continue; exit 1 }
