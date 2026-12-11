# qqbot_watchdog.ps1 - keep NapCat (QQ) and qq_bot.py alive.
#
# Why: when the QQ account goes offline (NapCat exits, QQ auto-updated and the
# hook no longer matches, or the process got killed), the bot never comes back
# by itself and looks "dead" with no error at all. This watchdog restarts it.
#
# What it does:
#   1. NapCat is not listening on port 3001 -> start it through the configured
#      profile (tools\napcat_profiles.json; default "bootmain" = F:\bootmain\napcat.bat)
#   2. qq_bot.py process is gone -> start it with .venv python, logs redirected
#   3. Writes tools\qqbot_health.txt every minute as a heartbeat
#   4. If NapCat cannot come up, says so loudly and names the real suspect: an
#      already-running QQ (injection is a no-op), not just "QQ version mismatch"
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\qqbot_watchdog.ps1
#   powershell -ExecutionPolicy Bypass -File .\qqbot_watchdog.ps1 -Once       # one check round
#   powershell -ExecutionPolicy Bypass -File .\qqbot_watchdog.ps1 -NoNapcat   # bot process only
#   powershell -ExecutionPolicy Bypass -File .\qqbot_watchdog.ps1 -DryRun     # report only
#   ... -NapcatProfile shell        # use the legacy NapCat.Shell launcher instead
#   ... -KillConflictingQQ          # stop QQ processes that would block the injection
#
# Quick login: the profile's launcher forwards extra arguments (%*) to NapCat, and
# NapCat only attempts a scan-free quick login when it receives "-q <QQ_NUMBER>"
# (see the REM comment in launcher-win10-user.bat and the login branch in
# napcat.mjs). Without it NapCat always renders a QR code and waits, so an
# offline account never comes back on its own. This script therefore passes
# -q <QuickLoginAccount> by default.
#
# Auto re-login: a logged-out account behind a still-listening OneBot port is
# useless - the bot connects and then receives nothing. After -ReloginAfterSec of
# confirmed offline state this watchdog restarts the NapCat login session through
# the same authenticated WebUI API the console's "r" uses; quick login then runs
# again without a QR scan. A broken kernel state ("account already logged in") can
# survive quick login, which is why the restart comes first. If restarting keeps
# failing, the optional .env password fallback is tried next
# (NAPCAT_QUICK_PASSWORD_MD5 / NAPCAT_QUICK_PASSWORD), then restarts continue with
# a growing interval. -NoAutoRelogin restores the old alert-only behaviour.
#
# ASCII only on purpose: Windows PowerShell 5.1 reads BOM-less files as ANSI.

[CmdletBinding()]
param(
    [string]$Root = "",
    [string]$NapcatDir = "F:\NapCat.Shell",
    [string]$QuickLoginAccount = "",
    [string]$NapcatProfile = "",
    [int]$Port = 3001,
    [int]$HttpPort = 3000,
    [int]$IntervalSec = 30,
    [int]$StartupGraceSec = 150,
    [int]$StartupWindowSec = 3,
    [int]$ReloginAfterSec = 90,
    [int]$ReloginIntervalSec = 300,
    [switch]$NoAutoRelogin,
    [switch]$NoQuickLogin,
    [switch]$SkipStrayCleanup,
    [switch]$KillConflictingQQ,
    [switch]$Elevated,
    [switch]$Once,
    [switch]$NoNapcat,
    [switch]$DryRun
)

$ErrorActionPreference = "Continue"

# Normalize -Root: callers such as .bat pass "%~dp0", which ends with a
# backslash and can arrive with a stray trailing quote. Both are stripped here so
# the script survives being launched either way.
if ($null -eq $Root) { $Root = "" }
$Root = $Root.Trim()
$Root = $Root.Trim('"')
if ($Root.EndsWith("\")) { $Root = $Root.TrimEnd("\") }
if ([string]::IsNullOrWhiteSpace($Root)) {
    $Root = $PSScriptRoot
    if ([string]::IsNullOrWhiteSpace($Root)) {
        $Root = Split-Path -Parent $MyInvocation.MyCommand.Path
    }
}
if ([string]::IsNullOrWhiteSpace($Root)) {
    throw "Cannot determine project root. Pass it explicitly: -Root 'F:\agent_unnameko'"
}
$resolved = Resolve-Path -LiteralPath $Root -ErrorAction SilentlyContinue
if (-not $resolved) {
    throw "Project root does not exist: '$Root'"
}
$Root = $resolved.Path

$BotScript  = Join-Path $Root "qq_bot.py"
$Python     = Join-Path $Root ".venv\Scripts\python.exe"
$LogDir     = Join-Path $Root "tools\logs"
$WatchLog   = Join-Path $LogDir "qqbot_watchdog.log"
$HealthFile = Join-Path $Root "tools\qqbot_health.txt"
$BotOutLog  = Join-Path $Root "qqbot.out.log"
$BotErrLog  = Join-Path $Root "qqbot.err.log"
$NapcatLog  = Join-Path $LogDir "napcat_launcher.out.log"
$LockFile   = Join-Path $LogDir "qqbot_watchdog.lock"
$BotPidFile = Join-Path $LogDir "qqbot.pid"
$NapPidFile = Join-Path $LogDir "napcat_launcher.pid"
$MaxLogBytes = 5MB

# Shared OneBot websocket probe. The account-online check used to POST get_status
# to http://127.0.0.1:3000, but the shipped NapCat config only serves OneBot on the
# websocket port, so that call always failed and "account state" was permanently
# unknown - which the health file then reported as "online". The probe answers over
# the socket that actually exists.
$NapcatProbe = Join-Path $Root "tools\napcat_probe.ps1"
if (Test-Path -LiteralPath $NapcatProbe) { . $NapcatProbe }

# How this machine starts NapCat, in one shared definition. The launcher used to be
# hard-coded to NapCat.Shell\launcher-user.bat, which reads the QQ path from the
# registry; on this machine the launcher that actually produces a listener on 3001 is
# F:\bootmain\napcat.bat (portable QQ + its own NapCat home), so the watchdog kept
# injecting into an already-running QQ and the user had to start NapCat by hand.
$NapcatProfileLib = Join-Path $Root "tools\napcat_profile.ps1"
if (Test-Path -LiteralPath $NapcatProfileLib) { . $NapcatProfileLib }
$script:Napcat = $null
if (Get-Command Get-NapcatProfile -ErrorAction SilentlyContinue) {
    # NOTE: the resolved profile must NOT be stored in a variable called
    # $NapcatProfile: the [string]$NapcatProfile parameter's type constraint also
    # applies to $script:NapcatProfile, so the object was silently stringified and
    # every field read back as empty.
    $profileName = [string]$NapcatProfile
    if ([string]::IsNullOrWhiteSpace($profileName)) {
        # -NapcatDir stays supported: it maps onto the legacy "shell" profile so old
        # callers (qqbot_control -NapcatDir X) keep working.
        $profileName = if ($NapcatDir -eq "F:\NapCat.Shell") { "" } else { "shell" }
    }
    if ([string]::IsNullOrWhiteSpace($profileName)) {
        $profileFile = Join-Path $Root "tools\napcat_profiles.json"
        try {
            $profileName = [string](Get-Content -LiteralPath $profileFile -Raw -Encoding UTF8 | ConvertFrom-Json).defaultProfile
        } catch { }
        if ([string]::IsNullOrWhiteSpace($profileName)) { $profileName = "bootmain" }
    }
    $script:Napcat = Get-NapcatProfile -Name $profileName
    $script:NapcatProfileName = $profileName
}
if ($script:Napcat) {
    $NapcatBat = $script:Napcat.Launcher
    $NapcatDir = $script:Napcat.LauncherDir
    $NapcatHome = $script:Napcat.ConfigRoot
} else {
    # No profile library available: fall back to the legacy layout.
    $NapcatBat = Join-Path $NapcatDir "launcher-user.bat"
    $NapcatHome = $NapcatDir
}

. (Join-Path $Root 'tools/unnameko_detect.ps1')
if (-not $PSBoundParameters.ContainsKey('Port')) { $Port=([uri](Get-NapcatWsUrl -ProjectRoot $Root)).Port }
if (-not $PSBoundParameters.ContainsKey('Elevated') -and $script:Napcat) { $Elevated=[bool]$script:Napcat.RequiresElevation }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-WLog {
    param([string]$Message, [string]$Level = "INFO")
    $line = "{0} [{1}] {2}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Level, $Message
    Write-Host $line
    try { Add-Content -LiteralPath $WatchLog -Value $line -Encoding utf8 } catch { }
}

function Invoke-RotateLog {
    param([string]$Path)
    try {
        if ((Test-Path -LiteralPath $Path) -and ((Get-Item -LiteralPath $Path).Length -gt $MaxLogBytes)) {
            $bak = "$Path.1"
            if (Test-Path -LiteralPath $bak) { Remove-Item -LiteralPath $bak -Force }
            Move-Item -LiteralPath $Path -Destination $bak -Force
        }
    } catch { }
}

function Get-PortOwner {
    param([int]$LocalPort)
    $owners = @()
    try {
        $owners = @(Get-NetTCPConnection -State Listen -LocalPort $LocalPort -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess -Unique)
    } catch { }
    if ($owners.Count -eq 0) {
        # fallback for restricted environments
        try {
            foreach ($line in (Get-UnnamekoTcpText)) {
                if ($line -match "[:.]$LocalPort\s" -and $line -match "LISTENING\s+(\d+)$") {
                    $owners += [int]$Matches[1]
                }
            }
            $owners = @($owners | Select-Object -Unique)
        } catch { }
    }
    return @($owners | Where-Object { $_ -gt 0 })
}

function Test-PortListening {
    param([int]$LocalPort)
    return @([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() | Where-Object Port -eq $LocalPort).Count -gt 0
}

function Test-ProcessAlive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Test-IsElevated {
    # Needed because the NapCat profile on this machine lives under a directory only
    # an elevated process can write (the normal-user launch fails with "Access is
    # denied." inside the launcher).
    try {
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
        return (New-Object System.Security.Principal.WindowsPrincipal($identity)).IsInRole(
            [System.Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

function Read-PidFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return 0 }
    try {
        $value = (Get-Content -LiteralPath $Path -First 1).Trim()
        if ($value -match '^\d+$') { return [int]$value }
    } catch { }
    return 0
}

function Save-PidFile {
    param([string]$Path, [int]$ProcessId)
    try { Set-Content -LiteralPath $Path -Value $ProcessId -Encoding ascii } catch { }
}

function Remove-PidFile {
    param([string]$Path)
    try { if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force } } catch { }
}

function Resolve-QuickLoginAccount {
    <#
      Work out which QQ number should be used for scan-free quick login.

      Order: explicit -QuickLoginAccount, then the profile's webui.json
      autoLoginAccount, then the single account-specific config present in the
      profile's config dir. Resolution lives in tools\napcat_profile.ps1 so the
      console and this watchdog always agree.
    #>
    if (Get-Command Resolve-NapcatQuickLoginAccount -ErrorAction SilentlyContinue) {
        return Resolve-NapcatQuickLoginAccount -Profile $script:Napcat -Explicit $QuickLoginAccount
    }
    # Legacy fallback (no profile library): read from the NapCat dir itself.
    if (-not [string]::IsNullOrWhiteSpace($QuickLoginAccount)) { return $QuickLoginAccount.Trim() }
    $webui = Join-Path $NapcatHome "config\webui.json"
    if (Test-Path -LiteralPath $webui) {
        try {
            $cfg = Get-Content -LiteralPath $webui -Raw -Encoding UTF8 | ConvertFrom-Json
            $account = [string]$cfg.autoLoginAccount
            if (-not [string]::IsNullOrWhiteSpace($account)) { return $account.Trim() }
        } catch { }
    }
    $configs = @(Get-ChildItem -LiteralPath (Join-Path $NapcatHome "config") -Filter "napcat_*.json" -ErrorAction SilentlyContinue)
    if ($configs.Count -eq 1 -and $configs[0].BaseName -match '^napcat_(\d+)$') {
        return $Matches[1]
    }
    return ""
}

function Get-NapcatReloginAction {
    <#
      One decision for the offline auto-recovery loop. Pure on purpose: the caller
      supplies the clock and state, so the policy can be unit-tested without
      touching a live NapCat.

        login   - try the scan-free credentials (quick login first, then the
                  optional .env password). Fast and harmless while the local login
                  token is still valid.
        restart - rebuild the login session through the authenticated WebUI API.
                  Needed when the QQ kernel is stuck in "already logged in" or the
                  quick-login token went stale, so the next login attempt is
                  authoritative again.
        none    - not due yet, disabled, login service unavailable, or paused
                  after a captcha / new-device challenge
    #>
    param(
        [bool]$Offline,
        [bool]$LoginServiceReady,
        [datetime]$Now,
        $DownSince,
        $LastActionAt,
        [string]$LastAction = '',
        [int]$AfterSec = 90,
        [int]$IntervalSec = 300,
        $HoldUntil = $null,
        [switch]$NoAutoRelogin
    )
    if ($NoAutoRelogin -or -not $Offline -or -not $LoginServiceReady -or $null -eq $DownSince) { return 'none' }
    if (($Now - [datetime]$DownSince).TotalSeconds -lt $AfterSec) { return 'none' }
    if ($null -ne $HoldUntil -and $Now -lt [datetime]$HoldUntil) { return 'none' }
    if ($null -ne $LastActionAt -and ($Now - [datetime]$LastActionAt).TotalSeconds -lt $IntervalSec) { return 'none' }
    # Alternate the two harmless attempts: first prove whether the saved login
    # token/password works, then rebuild the session. Never restart twice in a row.
    if ($LastAction -eq 'login') { return 'restart' }
    return 'login'
}

function Get-ConflictingQqProcess {
    <#
      QQ processes that would swallow a NapCat injection.

      NapCat is injected into QQ.exe, and QQ only runs one instance per installation:
      when QQ from the profile's folder is already running, the launcher starts,
      NapCat's hook never loads, and port 3001 never appears - which the watchdog used
      to report as "probably a QQ version mismatch".
    #>
    param($Profile)
    if (-not (Get-Command Get-NapcatQqProcess -ErrorAction SilentlyContinue)) { return @() }
    $exe = if ($Profile) { $Profile.QqExe } else { "" }
    return @(Get-NapcatQqProcess -ExePath $exe)
}

function Start-Napcat {
    # The launcher batch ends in pause and may remain alive even without a port.
    # Starting it again only creates another CMD/UAC window and cannot repair QQ.
    if (Test-ProcessAlive -ProcessId (Read-PidFile -Path $NapPidFile)) {
        Write-WLog 'NapCat launcher is still running; no duplicate launcher will be opened.' 'WARN'
        return
    }
    $quickAccount = ""
    if (-not $NoQuickLogin) { $quickAccount = Resolve-QuickLoginAccount }

    # cmd /c <launcher> [args]: the launchers are .bat files that forward %* to
    # NapCatWinBootMain.exe, which is where -q <account> has to end up.
    $arguments = @("/c", "`"$NapcatBat`"")
    if ($quickAccount) {
        $arguments += @("-q", $quickAccount)
    }

    $how = if ($quickAccount) { "quick login -q $quickAccount" } else { "QR code login" }
    if ($script:Napcat) {
        Write-WLog "NapCat profile '$($script:Napcat.Name)': $($script:Napcat.Label)"
    }
    Write-WLog "NapCat is not listening on $Port, starting ($how): $NapcatBat"
    Write-WLog ("Launch command: cmd /c `"{0}`" {1}" -f $NapcatBat, (($arguments | Select-Object -Skip 2) -join ' '))
    if ($DryRun) { Write-WLog "[DryRun] would start NapCat" "WARN"; return }
    if (-not (Test-Path -LiteralPath $NapcatBat)) {
        Write-WLog "Cannot find $NapcatBat" "ERROR"
        return
    }

    # An already-running QQ silently eats the injection. Stop those (only when asked),
    # otherwise say exactly what will happen so the failure is not a mystery.
    $conflicts = @(Get-ConflictingQqProcess -Profile $script:Napcat)
    if ($conflicts.Count -gt 0) {
        $ids = ($conflicts | ForEach-Object { $_.Id }) -join ','
        if ($KillConflictingQQ) {
            Write-WLog "Stopping $($conflicts.Count) QQ process(es) that would block the NapCat injection: $ids" "WARN"
            if (-not $DryRun) {
                try {
                    foreach ($conflict in $conflicts) { Stop-Process -Id $conflict.Id -Force -ErrorAction Stop }
                } catch {
                    Write-WLog "taskkill failed: $($_.Exception.Message)" "ERROR"
                }
                Start-Sleep -Seconds 2
            }
        } else {
            Write-WLog "QQ is already running (PID $ids); NapCat injection will most likely be a no-op and $Port will stay closed." "WARN"
            Write-WLog "Fix: close those QQ windows, or start the watchdog with -KillConflictingQQ." "WARN"
            return
        }
    }

    try {
        Invoke-RotateLog -Path $NapcatLog
        if ($Elevated) {
            # Verified on this machine: the bootmain launcher cannot write its own
            # NapCat marker as a normal user (it reports "Access is denied."), and the
            # profile's home is only writable elevated. Start-Process -Verb RunAs
            # raises one UAC prompt; without a user to answer it, tell them what to do
            # instead of failing silently.
            if (-not (Test-IsElevated)) {
                if ($script:ElevationAttempted) {
                    Write-WLog 'Automatic elevation was already attempted; waiting for explicit user recovery instead of repeating UAC.' 'WARN'
                    return
                }
                $script:ElevationAttempted=$true
                Write-WLog "Launching NapCat elevated (UAC prompt); the launcher needs admin rights on this machine." "WARN"
                try {
                    $proc = Start-Process -FilePath "cmd.exe" `
                        -ArgumentList $arguments `
                        -WorkingDirectory $NapcatDir `
                        -Verb RunAs `
                        -WindowStyle Hidden `
                        -PassThru `
                        -ErrorAction Stop
                    Save-PidFile -Path $NapPidFile -ProcessId $proc.Id
                    $script:NapcatLaunchCount = $script:NapcatLaunchCount + 1
                    Write-WLog "Elevated NapCat launcher started (PID $($proc.Id))."
                } catch {
                    Write-WLog "Elevated launch refused or failed: $($_.Exception.Message)" "ERROR"
                    Write-WLog "Start NapCat yourself (double-click $NapcatBat), then the watchdog will keep it alive." "ERROR"
                }
                return
            }
            Write-WLog "Already elevated; launching NapCat directly." "WARN"
        }
        $proc = Start-Process -FilePath "cmd.exe" `
            -ArgumentList $arguments `
            -WorkingDirectory $NapcatDir `
            -WindowStyle Hidden `
            -RedirectStandardOutput $NapcatLog `
            -RedirectStandardError "$NapcatLog.err" `
            -PassThru
        Save-PidFile -Path $NapPidFile -ProcessId $proc.Id
        $script:NapcatLaunchCount = $script:NapcatLaunchCount + 1
        Write-WLog "NapCat launcher started (PID $($proc.Id)); its output: $NapcatLog"
    } catch {
        Write-WLog "Failed to start NapCat: $($_.Exception.Message)" "ERROR"
    }
}

function Test-BotScriptMatch {
    param([int]$ProcessId)
    return Test-UnnamekoBotScriptMatch -ProcessId $ProcessId -ProjectRoot $Root
}

function Get-NapcatClientPid {
    <#
      PIDs holding an established TCP connection to NapCat's OneBot port.

      This is the authoritative "who is actually the bot" signal: an instance can
      only answer messages if it holds that socket. Both directions are collected
      because netstat lists the connection twice - server side (local :3001) and
      client side (remote :3001) - and only the client side is the bot.

      netstat is parsed instead of using Get-NetTCPConnection because the managed
      cmdlet is denied in hardened environments.
    #>
    param([int]$LocalPort = 3001)
    $pids = @()
    $listeners = @(Get-PortOwner -LocalPort $LocalPort)
    $needle = ":$LocalPort"
    try {
        foreach ($line in (Get-UnnamekoTcpText)) {
            if ($line -notmatch 'ESTABLISHED') { continue }
            if ($line -notmatch [regex]::Escape($needle)) { continue }
            if ($line -match 'ESTABLISHED\s+(\d+)\s*$') {
                $pids += [int]$Matches[1]
            }
        }
    } catch { }
    # The process holding the LISTENING socket is NapCat itself, not a bot client.
    return @($pids | Select-Object -Unique | Where-Object { $listeners -notcontains $_ })
}

function Get-StrayBot {
    param([int]$LocalPort = $Port)
    @(Get-UnnamekoStrayBot -BotPidFile $BotPidFile -ProjectRoot $Root -LocalPort $LocalPort -StartupWindowSec $StartupWindowSec)
}

function Remove-StrayBot {
    # $Groups lets a caller pass an already-collected list (avoids re-scanning).
    param([string]$Reason, $Groups = $null)

    $strays = if ($null -ne $Groups) { @($Groups) } else { @(Get-StrayBot) }
    if ($strays.Count -eq 0) { return 0 }

    foreach ($group in $strays) {
        $started = "?"
        try { $started = $group.Started.ToString("HH:mm:ss") } catch { }
        $pidList = ($group.Pids -join ',')
        $socketNote = if ($group.HoldsSocket) { "holds a NapCat socket" } else { "no NapCat socket (orphaned)" }
        Write-WLog "Untracked qq_bot.py instance (PIDs $pidList, started $started, $socketNote) - $Reason" "WARN"
        if ($DryRun) { Write-WLog "[DryRun] would stop PIDs $pidList" "WARN"; continue }
        foreach ($processId in $group.Pids) {
            try {
                $candidate=Get-CimInstance Win32_Process -Filter "ProcessId=$processId" -ErrorAction Stop
                if (Test-UnnamekoProcessIdentity $candidate $Root 'qq_bot.py') {
                    Stop-UnnamekoVerifiedProcess $candidate
                }
                Write-WLog "Stopped stray PID $processId"
            } catch {
                Write-WLog "Failed to stop PID $processId : $($_.Exception.Message)" "ERROR"
            }
        }
    }
    return $strays.Count
}

function Start-Bot {
    param([string]$Reason)
    if (Test-ProcessAlive -ProcessId (Read-PidFile -Path $BotPidFile)) {
        Write-WLog "Bot process still alive, skip start."
        return
    }
    if (-not (Test-Path -LiteralPath $Python)) {
        Write-WLog "Missing interpreter: $Python" "ERROR"
        return
    }
    if (-not (Test-Path -LiteralPath $BotScript)) {
        Write-WLog "Missing bot script: $BotScript" "ERROR"
        return
    }
    # Clear untracked instances first, otherwise both of them answer every message.
    if ($SkipStrayCleanup) {
        $strays = Get-StrayBot
        if ($strays.Count -gt 0) {
            Write-WLog "SkipStrayCleanup is set; $($strays.Count) untracked instance(s) left running (duplicate replies likely)." "WARN"
        }
    } else {
        [void](Remove-StrayBot -Reason "removing before starting a tracked instance" -Groups $strays)
    }
    Write-WLog "Starting bot (reason: $Reason)"
    if ($DryRun) { Write-WLog "[DryRun] would start the bot" "WARN"; return }
    try {
        Invoke-RotateLog -Path $BotOutLog
        Invoke-RotateLog -Path $BotErrLog
        $proc = Start-Process -FilePath $Python `
            -ArgumentList "`"$BotScript`"" `
            -WorkingDirectory $Root `
            -WindowStyle Hidden `
            -RedirectStandardOutput $BotOutLog `
            -RedirectStandardError $BotErrLog `
            -PassThru
        Save-PidFile -Path $BotPidFile -ProcessId $proc.Id
        Write-WLog "Bot started (PID $($proc.Id)); logs: $BotOutLog / $BotErrLog"
    } catch {
        Write-WLog "Failed to start bot: $($_.Exception.Message)" "ERROR"
    }
}

function Get-LoginState {
    <#
      Ask OneBot whether the QQ account is actually online.

      A listening port only proves NapCat is up: its OneBot websocket starts
      before the account logs in, so a logged-out NapCat still accepts the bot
      connection and then silently stops relaying messages. The websocket probe
      (tools\napcat_probe.ps1) reports the account's own online flag.

      Returns $true online, $false logged out, $null when NapCat cannot be asked.
      The $HttpPort parameter is kept only so existing callers that pass it keep
      working; the dead HTTP endpoint is never used.
    #>
    param([int]$HttpPort = 3000)
    if (-not (Get-Command Get-NapcatAccountState -ErrorAction SilentlyContinue)) { return $null }
    return Get-NapcatAccountState -Port $Port
}

$script:NapcatDownSince = $null
$script:LastNapcatStart = $null
$script:NapcatStartCount = 0
$script:NapcatLaunchCount = 0
$script:LastHealthWrite = $null
$script:LoginDownSince = $null
$script:LoggedOfflineWarning = $false
$script:ElevationAttempted = $false
$script:LoginApiSession = $null
$script:LoginContext = if ($script:Napcat) { New-UnnamekoContext -Root $Root -Profile $script:Napcat.Name -Port $Port } else { $null }
# Offline auto-recovery state. ReloginInterval grows after failed attempts and
# returns to the configured value once the account is online again.
$script:ReloginAttempts = 0
$script:LastReloginAt = $null
$script:LastReloginAction = ''
$script:ReloginHoldUntil = $null
$script:ReloginInterval = $ReloginIntervalSec
$script:ReloginConfigSignature = ''
$script:LoginRestartGraceUntil = $null
# Growing gap between launch attempts. The old fixed 450 s wait meant a launch that
# could never work (QQ already running) looked like a 15-minute silence, so the user
# gave up and started NapCat by hand - the exact complaint this profile rework fixes.
$script:NapcatRetryWaitSec = 60

function Invoke-CheckOnce {
    $now = Get-Date
    $botPid = Read-PidFile -Path $BotPidFile
    $botAlive = Test-ProcessAlive -ProcessId $botPid
    $napcatListening = Test-PortListening -LocalPort $Port
    $loginState = $null
    $loginServiceReady = $false
    if ($napcatListening) { $loginState = Get-LoginState -HttpPort $HttpPort }
    if ($script:LoginContext) {
        # WebUI also works while OneBot has not yet opened its port for login.
        $loginApi=Get-UnnamekoLoginSession -Context $script:LoginContext -Session $script:LoginApiSession
        $script:LoginApiSession=$loginApi.Session
        if ($null -ne $loginApi.Online) { $loginState=$loginApi.Online; $loginServiceReady=$true }
        if (-not $DryRun) {
            try {
                $alert=Update-UnnamekoLoginAlert -Context $script:LoginContext -Online $loginState -Now $now
                if ($alert) { Write-WLog $alert.Message $(if ($alert.Success) {'INFO'} else {'WARN'}) }
            } catch { Write-WLog 'Login alert failed; use console v to open the login window manually.' 'WARN' }
        }
    }

    if (-not $botAlive -and $botPid -gt 0) {
        Remove-PidFile -Path $BotPidFile
        Write-WLog "Bot process exited (was PID $botPid)." "WARN"
    }

    # Collected once per round: used both for reporting and stray cleanup.
    $strayBots = @(Get-StrayBot)

    if (-not $NoNapcat) {
        # An automatic login-session restart briefly takes the WebUI down. Do not
        # mistake that gap for a dead NapCat and launch a second instance.
        $restartGrace = ($null -ne $script:LoginRestartGraceUntil -and $now -lt $script:LoginRestartGraceUntil)
        if (-not $napcatListening -and -not $loginServiceReady -and -not $restartGrace) {
            if ($null -eq $script:NapcatDownSince) { $script:NapcatDownSince = $now }
            $downSec = [int]($now - $script:NapcatDownSince).TotalSeconds

            # Retry on the growing interval, not on a fixed grace window.
            $recentStart = $false
            if ($null -ne $script:LastNapcatStart) {
                $recentStart = (($now - $script:LastNapcatStart).TotalSeconds -lt $script:NapcatRetryWaitSec)
            }
            if ($script:NapcatStartCount -ge 3 -and $downSec -gt 300) {
                Write-WLog "NapCat still has not listened on $Port after $($script:NapcatStartCount) launch attempts ($downSec s)." "ERROR"
                $conflicts = @(Get-ConflictingQqProcess -Profile $script:Napcat)
                if ($conflicts.Count -gt 0) {
                    $ids = ($conflicts | ForEach-Object { $_.Id }) -join ','
                    Write-WLog "A QQ process is already running (PID $ids). NapCat injects into QQ, and QQ is single-instance, so the injection is a no-op and $Port never opens." "ERROR"
                    Write-WLog "Fix: close that QQ, or restart with -KillConflictingQQ (control console: press s and answer y)." "ERROR"
                } else {
                    Write-WLog "No blocking QQ process seen. Next suspects: the QQ build no longer matches NapCat, or the login failed. Read $NapcatLog" "ERROR"
                }
                $script:NapcatRetryWaitSec = [Math]::Min(600, $script:NapcatRetryWaitSec * 2)
            } elseif (-not $recentStart) {
                $script:LastNapcatStart = $now
                $script:NapcatStartCount++
                Start-Napcat
                Start-Sleep -Seconds 5
                if (Test-PortListening -LocalPort $Port) {
                    Write-WLog "NapCat is now listening on $Port."
                    $script:NapcatDownSince = $null
                } else {
                    Write-WLog "NapCat starting; waiting for port $Port (login may need a QR scan)." "WARN"
                }
            }
        } else {
            if ($null -ne $script:NapcatDownSince) {
                Write-WLog $(if ($napcatListening) {"NapCat is listening on $Port again."} else {'NapCat login service is available; waiting for QR login.'})
            }
            $script:NapcatDownSince = $null
            $script:NapcatStartCount = 0
        }
    }

    # A listening port does not mean the account is logged in: after a logout
    # NapCat keeps serving OneBot, so the bot connects and then silently stops
    # receiving. That false-healthy state is exactly the "no response" symptom.
    if ($loginState -eq $false) {
        $account = Resolve-QuickLoginAccount
        if ($null -eq $script:LoginDownSince) {
            $script:LoginDownSince = $now
            Write-WLog 'QQ account needs login (confirmed by the login service).' 'WARN'
            Write-WLog "The bot looks connected but no message can flow." "ERROR"
            if ($account) {
                if ($NoAutoRelogin) {
                    Write-WLog "Manual retry of scan-free quick login: powershell -ExecutionPolicy Bypass -File qqbot_control.ps1 -Action restart-napcat" "ERROR"
                } else {
                    Write-WLog "Automatic re-login will try the scan-free login in $ReloginAfterSec s." 'WARN'
                }
            }
            Write-WLog 'A system notification and login window will open once after offline state is confirmed. Console v reopens it manually.' 'WARN'
        } elseif (-not $script:LoggedOfflineWarning -and ($now - $script:LoginDownSince).TotalSeconds -ge 120) {
            $script:LoggedOfflineWarning = $true
            $offlineMin = [int]($now - $script:LoginDownSince).TotalMinutes
            Write-WLog "QQ account has been offline for $offlineMin min. Waiting for login; automatic popup will not repeat." "WARN"
        }

        # Offline auto-recovery: try quick login / the optional .env password first,
        # then rebuild the login session. See Get-NapcatReloginAction for the policy
        # and its unit tests.
        if (-not $NoAutoRelogin -and -not $DryRun -and $script:LoginContext -and $loginServiceReady) {
            $fallback = $null
            if (Get-Command Get-UnnamekoNapcatFallbackCredential -ErrorAction SilentlyContinue) {
                $fallback = Get-UnnamekoNapcatFallbackCredential -EnvPath (Join-Path $Root '.env')
            }
            $passwordConfigured = [bool]($fallback -and $fallback.Configured)
            # Editing .env while the watchdog runs must take effect immediately, not
            # after the captcha/token hold expires. The signature stays in memory.
            $signature = if ($fallback) { '{0}|{1}|{2}|{3}' -f $passwordConfigured, $fallback.Source, $fallback.PasswordMd5, $fallback.Account } else { 'none' }
            if ($signature -ne $script:ReloginConfigSignature) {
                if ($script:ReloginConfigSignature) {
                    Write-WLog 'Auto re-login: login fallback configuration changed; retrying immediately.' 'INFO'
                    $script:ReloginHoldUntil = $null
                    $script:LastReloginAt = $null
                    $script:LastReloginAction = ''
                    $script:ReloginInterval = $ReloginIntervalSec
                }
                $script:ReloginConfigSignature = $signature
            }
            $reloginAction = Get-NapcatReloginAction -Offline $true -LoginServiceReady $true -Now $now `
                -DownSince $script:LoginDownSince -LastActionAt $script:LastReloginAt `
                -LastAction $script:LastReloginAction -AfterSec $ReloginAfterSec `
                -IntervalSec $script:ReloginInterval -HoldUntil $script:ReloginHoldUntil
            if ($reloginAction -eq 'login') {
                $script:LastReloginAt = $now
                $script:LastReloginAction = 'login'
                $script:ReloginAttempts++
                $fallbackKind = if ($passwordConfigured) { 'configured' } else { 'not configured' }
                Write-WLog "Auto re-login: trying scan-free login (attempt $($script:ReloginAttempts), password fallback: $fallbackKind)." 'WARN'
                $attempt = Get-UnnamekoLoginSession -Context $script:LoginContext -QuickLogin -Account $account -PasswordLogin:$passwordConfigured
                $script:LoginApiSession = $null
                if ($attempt.Online -eq $true) {
                    Write-WLog 'Auto re-login: scan-free login restored the account.' 'INFO'
                } elseif ($attempt.NeedCaptcha -or $attempt.NeedNewDevice) {
                    $script:ReloginHoldUntil = $now.AddMinutes(30)
                    $script:ReloginInterval = [Math]::Min(900, [Math]::Max($ReloginIntervalSec, [int]($script:ReloginInterval * 2)))
                    Write-WLog ('Auto re-login paused for 30 min: ' + $attempt.Message) 'WARN'
                } elseif (-not $passwordConfigured -and $attempt.Message -match '身份已失效|重新登录') {
                    # Restarting NapCat cannot recreate an invalid quick-login token.
                    # Stop the churn and ask for one scan, which refreshes it.
                    $script:ReloginHoldUntil = $now.AddMinutes(30)
                    Write-WLog 'Auto re-login paused: the saved quick-login token is invalid and no password fallback is configured; scan the QR code once (console v) to refresh it.' 'WARN'
                } else {
                    $script:ReloginInterval = [Math]::Min(900, [Math]::Max($ReloginIntervalSec, [int]($script:ReloginInterval * 2)))
                    Write-WLog ('Auto re-login: scan-free login failed: ' + $attempt.Message) 'WARN'
                }
            } elseif ($reloginAction -eq 'restart') {
                $script:LastReloginAt = $now
                $script:LastReloginAction = 'restart'
                $script:ReloginAttempts++
                $offlineSec = [int]($now - $script:LoginDownSince).TotalSeconds
                Write-WLog "Auto re-login: rebuilding the NapCat login session (offline ${offlineSec}s, attempt $($script:ReloginAttempts))." 'WARN'
                $restartResult = Get-UnnamekoLoginSession -Context $script:LoginContext -Restart
                $script:LoginApiSession = $null
                if ($restartResult.Restarted) {
                    $script:LoginRestartGraceUntil = $now.AddSeconds(90)
                    $script:ReloginInterval = 120
                    Write-WLog 'Auto re-login: restart accepted; the next attempt will retry scan-free login.' 'WARN'
                } else {
                    Write-WLog ('Auto re-login: restart was not accepted: ' + $restartResult.Message) 'ERROR'
                    $script:ReloginInterval = [Math]::Min(900, [Math]::Max($ReloginIntervalSec, [int]($script:ReloginInterval * 2)))
                }
            }
        }
    } elseif ($loginState -eq $true) {
        if ($null -ne $script:LoginDownSince) {
            Write-WLog "QQ account is back online."
            if ($script:ReloginAttempts -gt 0) {
                Write-WLog "Auto re-login recovered the account after $($script:ReloginAttempts) attempt(s)." 'INFO'
            }
        }
        $script:LoginDownSince = $null
        $script:LoggedOfflineWarning = $false
        $script:ReloginAttempts = 0
        $script:LastReloginAt = $null
        $script:LastReloginAction = ''
        $script:ReloginHoldUntil = $null
        $script:ReloginInterval = $ReloginIntervalSec
        $script:LoginRestartGraceUntil = $null
    }

    if (-not $botAlive) {
        if ($NoNapcat -or $napcatListening) {
            $reason = "process not running"
            if (-not $napcatListening) { $reason = "NapCat not managed by this watchdog" }
            Start-Bot -Reason $reason
        } else {
            Write-WLog $(if ($loginServiceReady -and $loginState -eq $false) {'NapCat is ready for QR login; bot will start automatically after login.'} else {"OneBot port $Port is not ready; bot start postponed."}) 'WARN'
        }
    } elseif ($strayBots.Count -gt 0 -and -not $SkipStrayCleanup) {
        # The tracked bot is healthy but something else also runs qq_bot.py: every
        # message would be answered twice. Report it loudly, then clean up.
        Write-WLog "Duplicate bot detected: $($strayBots.Count) untracked qq_bot.py instance(s) alongside PID $botPid." "WARN"
        Write-WLog "Duplicate instances answer every message twice; stopping the untracked one(s)." "WARN"
        [void](Remove-StrayBot -Reason "duplicate of the tracked instance" -Groups $strayBots)
        Write-WLog "Bot PID $botPid alive, NapCat listening on $Port, duplicates removed."
    } elseif ($strayBots.Count -gt 0) {
        Write-WLog "Duplicate bot detected but SkipStrayCleanup is set; $($strayBots.Count) untracked instance(s) left running." "WARN"
    } elseif ($napcatListening -and $loginState -eq $true) {
        Write-WLog "OK: bot PID $botPid alive, NapCat listening on $Port, account online."
    } elseif ($napcatListening -and $null -eq $loginState) {
        # Never call this healthy: unknown is the state that used to hide a
        # logged-out account behind an "account online" line.
        Write-WLog "Bot PID $botPid alive, NapCat listening on $Port, but the account state could not be read (websocket probe got no reply)." "WARN"
    } elseif ($napcatListening) {
        Write-WLog "Bot PID $botPid alive and NapCat is listening, but the QQ account is offline." "WARN"
    } elseif ($loginServiceReady) {
        Write-WLog "NapCat login service is running; waiting for QQ login before OneBot port $Port opens." 'WARN'
    } else {
        Write-WLog "Bot PID $botPid alive but NapCat is not listening on $Port (bot keeps reconnecting)." "WARN"
    }

    if ($null -eq $script:LastHealthWrite -or ($now - $script:LastHealthWrite).TotalSeconds -ge 60) {
        $script:LastHealthWrite = $now
        $text = @(
            "time=$($now.ToString('yyyy-MM-dd HH:mm:ss'))"
            "watchdog_pid=$PID"
            "profile_name=$($script:NapcatProfileName)"
            "login_service_ready=$loginServiceReady"
            "bot_pid=$botPid"
            "bot_alive=$botAlive"
            "napcat_port_$($Port)=$napcatListening"
            "account_online=$loginState"
            "auto_relogin_attempts=$($script:ReloginAttempts)"
        ) -join "`r`n"
        try { Set-Content -LiteralPath $HealthFile -Value $text -Encoding utf8 } catch { }
    }
}

# Atomic per-project guard; retain PID file for older status tools.
$watchMutex=$null; $watchOwnsMutex=$false
if (-not $Once) {
    $watchMutex=New-Object Threading.Mutex($false, (Get-UnnamekoMutexName $Root 'Watchdog'))
    try { $watchOwnsMutex=$watchMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $watchOwnsMutex=$true }
    if (-not $watchOwnsMutex) { $watchMutex.Dispose(); return }
    # Also honor an already-running watchdog loaded before the mutex migration.
    $lockPid=Read-PidFile -Path $LockFile
    if ($lockPid -gt 0 -and $lockPid -ne $PID) {
        $legacy=Get-CimInstance Win32_Process -Filter "ProcessId=$lockPid" -ErrorAction SilentlyContinue
        if (Test-UnnamekoProcessIdentity $legacy $Root 'qqbot_watchdog.ps1') {
            $watchMutex.ReleaseMutex(); $watchMutex.Dispose(); return
        }
    }
    Set-Content -LiteralPath $LockFile -Value $PID -Encoding ascii
}

Write-WLog "========== watchdog start =========="
Write-WLog "root=$Root napcat=$NapcatDir port=$Port interval=${IntervalSec}s once=$([bool]$Once) dryrun=$([bool]$DryRun) skipstray=$([bool]$SkipStrayCleanup)"
if ($script:Napcat) {
    Write-WLog "napcat profile=$($script:Napcat.Name) launcher=$($script:Napcat.Launcher) home=$($script:Napcat.ConfigRoot)"
    if (-not $script:Napcat.Exists) {
        Write-WLog "The profile's launcher does not exist: $($script:Napcat.Launcher) - edit tools\napcat_profiles.json" "ERROR"
    }
}
# Report the QQ-single-instance hazard up front instead of 15 minutes later. Only
# worth shouting about when NapCat is not already up: with the port listening the
# injection clearly worked.
# Start-Napcat checks conflicts only after both OneBot and the login service
# prove unavailable. A closed OneBot port alone is normal before QR login.

try {
    if ($Once) {
        Invoke-CheckOnce
    } else {
        while ($true) {
            try { Invoke-CheckOnce } catch { Write-WLog "check round failed: $($_.Exception.Message)" "ERROR" }
            Start-Sleep -Seconds ([Math]::Max(5, $IntervalSec))
        }
    }
} finally {
    if (-not $Once) {
        if ((Read-PidFile -Path $LockFile) -eq $PID) { Remove-PidFile -Path $LockFile }
        if ($watchMutex) { if ($watchOwnsMutex) { $watchMutex.ReleaseMutex() }; $watchMutex.Dispose() }
    }
    Write-WLog "========== watchdog exit =========="
}
