# set_napcat_login.ps1 - store the optional NapCat password fallback in .env.
#
# Why: the watchdog already retries the saved quick-login token and a session
# rebuild, but an invalid quick-login token cannot be recreated from code - only a
# password login or one QR scan recovers the account. This helper keeps the
# password out of shell history: it prompts without echo and writes ONLY the MD5
# to .env (which is gitignored).
#
# Usage:
#   pwsh -NoProfile -ExecutionPolicy Bypass -File tools\set_napcat_login.ps1
#   ... -Account 3876695839          # pin the account explicitly
#   ... -PasswordMd5 <32 hex>        # non-interactive, e.g. from a password manager
#   ... -EnvPath .env -DryRun        # inspect without writing
#
# The running watchdog notices the changed .env on its next check and retries the
# fallback immediately (no restart needed).

[CmdletBinding()]
param(
    [string]$Account = '',
    [string]$PasswordMd5 = '',
    [string]$EnvPath = '',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

function ConvertTo-NapcatMd5 {
    param([Parameter(Mandatory)][string]$Text)
    $md5 = [Security.Cryptography.MD5]::Create()
    try { return ([BitConverter]::ToString($md5.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text)))).Replace('-', '').ToLowerInvariant() }
    finally { $md5.Dispose() }
}

$root = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($EnvPath)) { $EnvPath = Join-Path $root '.env' }
if ([string]::IsNullOrWhiteSpace($Account)) {
    # Optional: the watchdog can infer the account from the NapCat profile, so an
    # empty NAPCAT_QUICK_ACCOUNT is valid. Reuse the shared resolver for a nicer
    # default when it is unambiguous.
    try {
        $profileLib = Join-Path $root 'tools\napcat_profile.ps1'
        if (Test-Path -LiteralPath $profileLib) {
            . $profileLib
            $resolved = Get-NapcatProfile
            if ($resolved) { $Account = [string](Resolve-NapcatQuickLoginAccount -Profile $resolved) }
        }
    } catch { }
}

if ([string]::IsNullOrWhiteSpace($PasswordMd5)) {
    $secure = Read-Host '输入 QQ 密码（不回显、不进入命令历史；只保存 MD5）' -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringUni($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    if ([string]::IsNullOrEmpty($plain)) { throw '密码为空，未修改 .env' }
    $PasswordMd5 = ConvertTo-NapcatMd5 -Text $plain
}
if ($PasswordMd5 -notmatch '^[a-fA-F0-9]{32}$') { throw 'NAPCAT_QUICK_PASSWORD_MD5 必须是 32 位十六进制 MD5' }
$PasswordMd5 = $PasswordMd5.ToLowerInvariant()

$lines = @()
if (Test-Path -LiteralPath $EnvPath) { $lines = @(Get-Content -LiteralPath $EnvPath -Encoding UTF8) }
# Replace the three fallback keys in place; never keep an old plaintext password.
$kept = @($lines | Where-Object { $_ -notmatch '^\s*NAPCAT_QUICK_(ACCOUNT|PASSWORD|PASSWORD_MD5)\s*=' })
$block = @(
    '# NapCat 掉线自动重登的密码兜底（tools/set_napcat_login.ps1 写入，只保存 MD5）'
    "NAPCAT_QUICK_ACCOUNT=$Account"
    "NAPCAT_QUICK_PASSWORD_MD5=$PasswordMd5"
)
$text = ((@($kept) + $block) -join "`r`n") + "`r`n"

Write-Output "目标文件：$EnvPath"
Write-Output "QQ 账号：$(if ($Account) { $Account } else { '（留空，由 NapCat profile 推断）' })"
Write-Output "密码回退 MD5：$PasswordMd5"
if ($DryRun) {
    Write-Output 'DryRun：未写入任何文件。去掉 -DryRun 才会写入。'
    return
}

$encoding = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText($EnvPath, $text, $encoding)
Write-Output '已写入 .env（只保存 MD5，不保存明文密码）。'
Write-Output '运行中的守护会在下一轮检查时发现配置变化并立即重试密码登录。'
Write-Output '如果密码登录触发验证码/新设备验证，守护会暂停 30 分钟，请在 NapCat WebUI（http://127.0.0.1:6099）完成验证。'
