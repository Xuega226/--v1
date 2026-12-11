# unnameko.ps1 - load the Unnameko CLI and hand you a prompt.
#
# Module manifests cannot be dot-sourced, so loading = Import-Module. This wrapper
# exists so there is one obvious file to run/double-click, and so the module path
# does not have to be configured globally.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\unnameko.ps1
#   powershell -ExecutionPolicy Bypass -File .\unnameko.ps1 -Command "status"
#   powershell -ExecutionPolicy Bypass -File .\unnameko.ps1 -Command "logs -Follow"
#
# To get `unnameko` in every PowerShell session, add this to your $PROFILE:
#   Import-Module "F:\agent_unnameko\module\Unnameko\Unnameko.psd1"

[CmdletBinding()]
param(
    [string]$Command = "",
    [string]$ModuleRoot = ""
)

$ErrorActionPreference = "Stop"

# Same two startup hazards the console has, handled the same way:
#   * in-process UTF-8 so Chinese output is not mojibake on a GBK code page;
#   * the module contains Chinese text and Windows PowerShell 5.1 misreads it
#     without a UTF-8 BOM, so restore the markers before importing.
try {
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [Console]::OutputEncoding = $utf8
    [Console]::InputEncoding = $utf8
    $OutputEncoding = $utf8
} catch { }

$projectRoot = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($projectRoot)) { $projectRoot = (Get-Location).Path }
$bomFix = Join-Path $projectRoot "tools\Ensure-Utf8Bom.ps1"
if (Test-Path -LiteralPath $bomFix) {
    try { & powershell -NoProfile -ExecutionPolicy Bypass -File $bomFix -Root $projectRoot -Quiet } catch { }
}

if ([string]::IsNullOrWhiteSpace($ModuleRoot)) {
    $ModuleRoot = Join-Path $projectRoot "module"
}
$manifest = Join-Path $ModuleRoot "Unnameko\Unnameko.psd1"
if (-not (Test-Path -LiteralPath $manifest)) {
    throw "找不到模块清单：$manifest"
}

Import-Module $manifest -Force

if (-not [string]::IsNullOrWhiteSpace($Command)) {
    # Pass the string through so "-Follow" style arguments work unchanged.
    Invoke-Expression ("unnameko " + $Command)
    return
}

Write-Host ""
Write-Host "未名子 CLI 已就绪。常用命令：" -ForegroundColor Cyan
Write-Host ("  引擎: PowerShell {0} ({1})" -f $PSVersionTable.PSVersion.ToString(),
    $(if ($PSVersionTable.PSEdition) { $PSVersionTable.PSEdition } else { "Desktop" })) -ForegroundColor DarkGray
Write-Host "  unnameko status      查看状态" -ForegroundColor White
Write-Host "  unnameko start qqbot 启动她（含 NapCat）" -ForegroundColor White
Write-Host "  unnameko login       扫码登录（二维码直接画在终端里）" -ForegroundColor White
Write-Host "  unnameko logs -Follow 实时看她在做什么（Ctrl+C 退出）" -ForegroundColor White
Write-Host "  unnameko doctor      环境体检" -ForegroundColor White
Write-Host "  unnameko help        全部命令" -ForegroundColor White
Write-Host ""
