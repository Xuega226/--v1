# Compatibility entry point; state and mutations share the console runtime.
[CmdletBinding()]
param(
    [ValidateSet('status','stop','check','restart-napcat','dedupe')][string]$Action='status',
    [string]$Root=$PSScriptRoot, [int]$Port=0, [int]$StartupWindowSec=3,
    [switch]$IncludeNapcat, [switch]$ConfirmConflict
)
$ErrorActionPreference='Stop'
try {
    if ([string]::IsNullOrWhiteSpace($Root)) { $Root=$PSScriptRoot }
    $Root=(Resolve-Path -LiteralPath $Root.Trim('"')).Path
    Import-Module (Join-Path $Root 'module/Unnameko/Runtime.psm1') -Force -DisableNameChecking
    $context=New-UnnamekoContext -Root $Root -Port $Port
    if ($Action -eq 'check') {
        Get-UnnamekoDiagnostics $context | Format-Table Check,Success,Detail -AutoSize
    } elseif ($Action -eq 'status') {
        Get-UnnamekoSnapshot $context | ConvertTo-Json -Depth 6
    } else {
        $operation=if ($Action -eq 'restart-napcat') { 'restart' } else { $Action }
        $result=Invoke-UnnamekoAction $context -Action $operation -Target qqbot -IncludeNapcat:$IncludeNapcat -ConfirmConflict:$ConfirmConflict
        if ($result.NeedsConfirmation -and -not [Console]::IsInputRedirected) {
            Write-Host $result.Message
            if ((Read-Host '输入 yes 确认') -eq 'yes') {
                $result=Invoke-UnnamekoAction $context -Action $operation -Target qqbot -IncludeNapcat:$IncludeNapcat -ConfirmConflict
            }
        }
        Write-Output $result.Message
        if (-not $result.Success) { exit 1 }
    }
} catch { Write-Error $_ -ErrorAction Continue; exit 1 }
