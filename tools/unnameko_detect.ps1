Import-Module (Join-Path (Split-Path -Parent $PSScriptRoot) 'module/Unnameko/Runtime.psm1') -DisableNameChecking
# unnameko_detect.ps1 - shared detection helpers for the console, the CLI module
# and the control script.
#
# Why a shared file: these helpers were copy-pasted between scripts twice, and both
# times a definition was left behind while its call site moved (Get-StrayBot needing
# $BotPidFile, then Test-PortListening/Get-LoginState). Dot-source this instead of
# copying.
#
# Everything here is READ-ONLY: it inspects ports, processes and NapCat's HTTP API.
# Starting and stopping stays in the entry-point scripts.
#
# Convention: every result distinguishes "no" ($false) from "cannot tell" ($null),
# because a hardened environment denies process enumeration and reporting that as
# "not running" would be a lie.

function Get-UnnamekoPortOwner {
    # PIDs holding a LISTENING socket on the port. Get-NetTCPConnection is tried
    # first, netstat is the fallback for environments that deny the cmdlet.
    param([int]$LocalPort)
    $owners = @()
    try {
        $owners = @(Get-NetTCPConnection -State Listen -LocalPort $LocalPort -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess -Unique)
    } catch { }
    if ($owners.Count -eq 0) {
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

function Test-UnnamekoPortListening {
    param([int]$LocalPort)
    # @() matters: with a single listener the helper returns a scalar, and a scalar
    # has no .Count under Set-StrictMode.
    return (@(Get-UnnamekoPortOwner -LocalPort $LocalPort).Count -gt 0)
}

function Get-UnnamekoClientPid {
    # Processes actually connected to NapCat's OneBot port - i.e. the ones that can
    # receive messages. netstat lists each connection twice (server side local
    # :PORT, client side remote :PORT), so the LISTENING owner is filtered out.
    param([int]$LocalPort = 3001)
    $listeners = @(Get-UnnamekoPortOwner -LocalPort $LocalPort)
    $pids = @()
    try {
        foreach ($line in (Get-UnnamekoTcpText)) {
            if ($line -notmatch 'ESTABLISHED') { continue }
            if ($line -notmatch [regex]::Escape(":$LocalPort")) { continue }
            if ($line -match 'ESTABLISHED\s+(\d+)\s*$') { $pids += [int]$Matches[1] }
        }
    } catch { }
    return @($pids | Select-Object -Unique | Where-Object { $listeners -notcontains $_ })
}

function Find-UnnamekoProjectFile {
    <#
      Locate a project file that sits next to THIS script.

      $PSScriptRoot cannot be trusted here: this file is dot-sourced by the console,
      by the control script and by module\Unnameko\Unnameko.psm1, and inside a module
      scope $PSScriptRoot still points at the caller's directory. Resolving from the
      module's own root (the psm1 sets $script:ProjectRoot before dot-sourcing this
      file) or from this file's real location covers every entry point.
    #>
    param([Parameter(Mandatory)][string]$RelativePath)

    # Deliberately NOT $MyInvocation.MyCommand.Path: inside a module under
    # Set-StrictMode that property reads as missing and throws. $PSCommandPath works.
    $candidateRoots = @()
    $rootVar = Get-Variable -Name UnnamekoProjectRoot -Scope Script -ErrorAction SilentlyContinue
    if ($rootVar -and $rootVar.Value) { $candidateRoots += [string]$rootVar.Value }
    if (-not [string]::IsNullOrWhiteSpace($PSScriptRoot)) { $candidateRoots += $PSScriptRoot }
    if (-not [string]::IsNullOrWhiteSpace($PSCommandPath)) {
        $candidateRoots += (Split-Path -Parent $PSCommandPath)
    }
    if (-not [string]::IsNullOrWhiteSpace($env:UNNAMEKO_ROOT)) { $candidateRoots += $env:UNNAMEKO_ROOT }
    $candidateRoots += (Get-Location).Path

    foreach ($candidateRoot in $candidateRoots) {
        if ([string]::IsNullOrWhiteSpace($candidateRoot)) { continue }
        $candidate = Join-Path $candidateRoot $RelativePath
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return $null
}

function Get-UnnamekoLoginState {
    # OneBot account state: $true online, $false logged out, $null unreachable.
    # The distinction matters - NapCat keeps serving OneBot while logged out, so a
    # listening port alone looks healthy while no message can flow.
    #
    # The probe goes over NapCat's OneBot *websocket* (tools\napcat_probe.ps1), not
    # HTTP: this project's NapCat serves OneBot on 3001 only, so the previous
    # http://127.0.0.1:3000/get_status call never succeeded and every caller saw
    # "unknown" no matter what the account was doing. -HttpPort is kept for existing
    # call sites but ignored.
    param([int]$HttpPort = 3000, [int]$TimeoutSec = 5, [int]$Port = 3001)

    if (-not (Get-Command Get-NapcatAccountState -ErrorAction SilentlyContinue)) {
        $probe = Find-UnnamekoProjectFile -RelativePath (Join-Path "tools" "napcat_probe.ps1")
        if ($probe) { . $probe }
    }
    if (-not (Get-Command Get-NapcatAccountState -ErrorAction SilentlyContinue)) { return $null }
    return Get-NapcatAccountState -Port $Port -TimeoutMs ([Math]::Max(1000, $TimeoutSec * 1000))
}

function Test-UnnamekoBotScriptMatch {
    param([int]$ProcessId, [string]$ProjectRoot = '')
    if (-not $ProjectRoot) { $ProjectRoot=Split-Path -Parent $PSScriptRoot }
    try {
        $process=Get-CimInstance Win32_Process -Filter "ProcessId=$ProcessId" -OperationTimeoutSec 3 -ErrorAction Stop
        return Test-UnnamekoProcessIdentity $process $ProjectRoot 'qq_bot.py'
    } catch { return $false }
}

function Read-UnnamekoPidFile {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return 0 }
    if (-not (Test-Path -LiteralPath $Path)) { return 0 }
    try {
        $value = (Get-Content -LiteralPath $Path -First 1).Trim()
        if ($value -match '^\d+$') { return [int]$value }
    } catch { }
    return 0
}

function Test-UnnamekoProcessAlive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Get-UnnamekoStrayBot {
    param([Parameter(Mandatory)][string]$BotPidFile, [Parameter(Mandatory)][string]$ProjectRoot,
        [int]$LocalPort = 3001, [int]$StartupWindowSec = 3)
    $context=[pscustomobject]@{Root=$ProjectRoot}
    $bots=@(Get-UnnamekoOwnedProcess $context 'qq_bot.py')
    $tracked=Read-UnnamekoPidFile $BotPidFile
    $keep=@($tracked)
    # A venv shim and its interpreter are related by ancestry, not launch time.
    do {
        $related=@($bots | Where-Object { $keep -notcontains [int]$_.ProcessId -and ($keep -contains [int]$_.ParentProcessId -or @($bots | Where-Object { $keep -contains [int]$_.ProcessId } | ForEach-Object ParentProcessId) -contains [int]$_.ProcessId) })
        $keep+=@($related | ForEach-Object { [int]$_.ProcessId })
    } while ($related.Count -gt 0)
    $connected=@(Get-UnnamekoClientPid -LocalPort $LocalPort)
    foreach ($process in $bots) {
        if ($keep -contains [int]$process.ProcessId) { continue }
        [pscustomobject]@{Pids=@([int]$process.ProcessId);Started=$process.CreationDate;HoldsSocket=($connected -contains [int]$process.ProcessId)}
    }
}

function Get-UnnamekoDesktopCoreState {
    # $true running, $false not found, $null undeterminable. The core answers on its
    # named pipe, which works even when CIM is denied.
    param([Parameter(Mandatory)][string]$ProjectRoot, [Parameter(Mandatory)][string]$Python)
    try {
        $match = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction Stop |
            Where-Object { $_.CommandLine -and $_.CommandLine -match 'desktop_agent_core\.py' })
        if ($match.Count -gt 0) { return $true }
    } catch { }
    if (Test-Path -LiteralPath $Python) {
        $core = Join-Path $ProjectRoot "desktop_agent_core.py"
        if (Test-Path -LiteralPath $core) {
            try {
                # Exit code 0 means the core answered on its named pipe. Output is
                # swallowed via capture rather than *> redirection, which is less
                # predictable across hosts.
                $null = & $Python $core --status 2>&1
                if ($LASTEXITCODE -eq 0) { return $true }
            } catch { }
        }
    }
    return $null
}

function Get-UnnamekoDesktopWindowState {
    try {
        $match = @(Get-Process -Name "Unnameko.Desktop" -ErrorAction SilentlyContinue)
        if ($match.Count -gt 0) { return $true }
    } catch { }
    return $null
}

function Get-UnnamekoTtsState {
    param([int]$HttpPort = 9880, [int]$TimeoutSec = 3)
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:$HttpPort/health" -TimeoutSec $TimeoutSec
        return $true
    } catch {
        return $false
    }
}

function Get-UnnamekoConsoleSize {
    # Defaults are used when there is no real console (redirected output).
    $width = 120
    $height = 30
    try { if ([Console]::WindowWidth -gt 20) { $width = [Console]::WindowWidth } } catch { }
    try { if ([Console]::WindowHeight -gt 10) { $height = [Console]::WindowHeight } } catch { }
    return [pscustomobject]@{ Width = $width; Height = $height }
}

function Open-UnnamekoFile {
    <#
      Hand a file to the shell's default handler (an image viewer, for a PNG).

      This is the most reliable way to show a QR code: no terminal font, no
      truecolor and no cell-grid alignment involved - the image is displayed as an
      image, which a phone camera can always scan.
    #>
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    try {
        Start-Process -FilePath $Path | Out-Null
        return $true
    } catch {
        return $false
    }
}
