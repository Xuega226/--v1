# make_shortcut.ps1 - create a double-clickable Windows shortcut for the console.
#
# Two shortcuts are produced on purpose:
#   * "未名子控制台.lnk"   -> runs start_console.bat; its UTF-8 output (Chinese text
#                            and box drawing) renders correctly in a real console.
#   * "未名子控制台(直接).lnk" -> launches powershell with the .ps1 directly, which
#                            avoids one extra cmd.exe hop and closes instantly on exit.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\tools\make_shortcut.ps1
#   powershell -ExecutionPolicy Bypass -File .\tools\make_shortcut.ps1 -Desktop   # also copy to Desktop

[CmdletBinding()]
param(
    [string]$Root = "",
    [switch]$Desktop,
    [string]$Icon = ""
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($Root)) {
    $Root = Split-Path -Parent $PSScriptRoot
}
$Root = $Root.Trim().Trim('"')
if ($Root.EndsWith("\")) { $Root = $Root.TrimEnd("\") }
$Root = (Resolve-Path -LiteralPath $Root).Path

$ConsolePs1 = Join-Path $Root "unnameko_console.ps1"
$StartBat   = Join-Path $Root "start_console.bat"
if ([string]::IsNullOrWhiteSpace($Icon)) { $Icon = Join-Path $Root "unnameko.ico" }

foreach ($required in @($ConsolePs1, $StartBat)) {
    if (-not (Test-Path -LiteralPath $required)) { throw "Missing required file: $required" }
}
if (-not (Test-Path -LiteralPath $Icon)) {
    Write-Host "Icon not found, generating it first: $Icon"
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "make_icon.ps1") -Destination $Icon | Out-Null
}

function New-ConsoleShortcut {
    param(
        [string]$Path,
        [string]$Target,
        [string]$Arguments,
        [string]$Description
    )

    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force }

    $shell = New-Object -ComObject WScript.Shell
    try {
        $shortcut = $shell.CreateShortcut($Path)
        $shortcut.TargetPath = $Target
        $shortcut.Arguments = $Arguments
        $shortcut.WorkingDirectory = $Root
        $shortcut.Description = $Description
        $shortcut.IconLocation = "$Icon,0"
        # 7 = minimized: hides the brief cmd.exe window; the console itself stays visible.
        $shortcut.WindowStyle = 7
        $shortcut.Save()
    } finally {
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
    }

    $check = New-Object -ComObject WScript.Shell
    try {
        $saved = $check.CreateShortcut($Path)
        Write-Host ("Created: {0}" -f $Path)
        Write-Host ("  target   : {0}" -f $saved.TargetPath)
        Write-Host ("  arguments: {0}" -f $saved.Arguments)
        Write-Host ("  workdir  : {0}" -f $saved.WorkingDirectory)
        Write-Host ("  icon     : {0}" -f $saved.IconLocation)
    } finally {
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($check)
    }
}

Write-Host "===== 未名子控制台快捷方式 ====="

# Preferred entry: the .bat, so Chinese output goes through a real UTF-8 console.
New-ConsoleShortcut `
    -Path (Join-Path $Root "未名子控制台.lnk") `
    -Target $StartBat `
    -Arguments "" `
    -Description "未名子一键控制台：启动/停止 QQBot 与桌宠，查看真实运行状态"

# Direct entry: one less process hop.
New-ConsoleShortcut `
    -Path (Join-Path $Root "未名子控制台(直接).lnk") `
    -Target "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -Arguments ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`" -Root `"{1}`"" -f $ConsolePs1, $Root) `
    -Description "未名子一键控制台（直接调用 PowerShell）"

if ($Desktop) {
    $desktopDir = [Environment]::GetFolderPath("Desktop")
    if (-not [string]::IsNullOrWhiteSpace($desktopDir) -and (Test-Path -LiteralPath $desktopDir)) {
        $source = Join-Path $Root "未名子控制台.lnk"
        $target = Join-Path $desktopDir "未名子控制台.lnk"
        Copy-Item -LiteralPath $source -Destination $target -Force
        Write-Host ("Copied to Desktop: {0}" -f $target)
    } else {
        Write-Host "Desktop folder not found; skipped the copy." -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "也可以把 .lnk 拖到任务栏或开始菜单固定。" -ForegroundColor DarkGray
