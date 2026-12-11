# napcat_probe.ps1 - ask NapCat over its OneBot *websocket* whether the QQ account
# is actually logged in, and (with -Probe) print one compact machine-readable line.
#
# Why this exists: the "account online" checks used to POST get_status to
# http://127.0.0.1:3000, but the shipped NapCat config serves OneBot only on the
# websocket port (3001): the httpServers entry is dead, so every HTTP probe failed
# and the console reported "QQ 账号: 未知（NapCat 未响应）" even while the bot was
# healthy. A websocket probe answers the one question that matters - is the account
# logged in and good - and works against either transport NapCat exposes.
#
# Dot-source it to get Get-NapcatAccountState / Get-NapcatLoginInfo, or run it:
#   powershell -ExecutionPolicy Bypass -File .\tools\napcat_probe.ps1 -Probe
#   -> "state=online|offline|unreachable port=3001 self_id=3876695839 good=True"
#
# NOTE: deliberately no [CmdletBinding()] and no param() block, so dot-sourcing it
# from qqbot_watchdog.ps1 / unnameko_console.ps1 cannot disturb the caller's own
# parameter binding. Standalone arguments are read from $args at the bottom.
# Stored as UTF-8 WITH BOM: Windows PowerShell 5.1 misreads BOM-less files as ANSI.

function Get-NapcatWsUrl {
    # .env wins (QQ_BOT_WS_URL), then config.py's default. Keep this cheap: the
    # caller may run it on every refresh.
    param([string]$ProjectRoot)
    if ([string]::IsNullOrWhiteSpace($ProjectRoot)) { $ProjectRoot = $PSScriptRoot }
    if ([string]::IsNullOrWhiteSpace($ProjectRoot)) { $ProjectRoot = (Get-Location).Path }
    $ProjectRoot = $ProjectRoot.TrimEnd('\')
    $envFile = Join-Path $ProjectRoot ".env"
    if (Test-Path -LiteralPath $envFile) {
        try {
            foreach ($line in (Get-Content -LiteralPath $envFile -ErrorAction Stop)) {
                if ($line -match '^\s*QQ_BOT_WS_URL\s*=\s*(.+?)\s*$') {
                    $value = $Matches[1].Trim().Trim('"').Trim("'")
                    if ($value) { return $value }
                }
            }
        } catch { }
    }
    return "ws://127.0.0.1:3001"
}

function Read-WsExact {
    # Fill the whole buffer or fail: a partial handshake/frame read would desync the
    # parser. ReceiveTimeout makes a silent server fail instead of hang.
    param([System.IO.Stream]$Stream, [int]$Count)
    $buffer = New-Object byte[] $Count
    $offset = 0
    while ($offset -lt $Count) {
        $read = $Stream.Read($buffer, $offset, $Count - $offset)
        if ($read -le 0) { throw "NapCat websocket closed during read." }
        $offset += $read
    }
    return $buffer
}

function Read-WsFrame {
    # Minimal RFC6455 server-frame reader: OneBot action replies are text frames well
    # under 64 KiB, so only the three length forms and continuation frames matter.
    param([System.IO.Stream]$Stream)
    $first = [int](Read-WsExact -Stream $Stream -Count 1)[0]
    $second = [int](Read-WsExact -Stream $Stream -Count 1)[0]
    $fin = (($first -band 0x80) -ne 0)
    $opcode = $first -band 0x0F
    $masked = (($second -band 0x80) -ne 0)
    $length = $second -band 0x7F
    if ($length -eq 126) {
        $extended = Read-WsExact -Stream $Stream -Count 2
        $length = ([int]$extended[0] -shl 8) -bor [int]$extended[1]
    } elseif ($length -eq 127) {
        $length = 0
        foreach ($byte in (Read-WsExact -Stream $Stream -Count 8)) { $length = ($length * 256) + [int]$byte }
    }
    $maskKey = $null
    if ($masked) { $maskKey = Read-WsExact -Stream $Stream -Count 4 }
    $payload = New-Object byte[] $length
    $offset = 0
    while ($offset -lt $length) {
        $read = $Stream.Read($payload, $offset, $length - $offset)
        if ($read -le 0) { throw "NapCat websocket closed during payload read." }
        $offset += $read
    }
    if ($masked) {
        for ($i = 0; $i -lt $length; $i++) { $payload[$i] = $payload[$i] -bxor $maskKey[$i % 4] }
    }
    return [pscustomobject]@{ Fin = $fin; Opcode = $opcode; Payload = $payload }
}

function Send-WsText {
    # Client frames must be masked (RFC6455 5.3). Only short payloads are needed.
    param([System.IO.Stream]$Stream, [string]$Text)
    $payload = [System.Text.Encoding]::UTF8.GetBytes($Text)
    if ($payload.Length -ge 126) { throw "probe payload too long" }
    $mask = New-Object byte[] 4
    (New-Object System.Random).NextBytes($mask)
    $frame = New-Object byte[] (6 + $payload.Length)
    $frame[0] = 0x81                                 # FIN + text
    $frame[1] = [byte](0x80 -bor $payload.Length)    # MASK + length
    [Array]::Copy($mask, 0, $frame, 2, 4)
    for ($i = 0; $i -lt $payload.Length; $i++) { $frame[6 + $i] = $payload[$i] -bxor $mask[$i % 4] }
    $Stream.Write($frame, 0, $frame.Length)
    $Stream.Flush()
}

function Open-NapcatWs {
    # Handshake with an explicit read timeout instead of NetworkStream.Read's, so a
    # stalled server cannot outlive the caller's tolerance.
    param([uri]$Uri, [int]$TimeoutMs)
    $socket = New-Object System.Net.Sockets.TcpClient
    try {
        $connect = $socket.BeginConnect($Uri.Host, $Uri.Port, $null, $null)
        if (-not $connect.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) { throw "connect timeout" }
        $socket.EndConnect($connect)
        $socket.SendTimeout = $TimeoutMs
        $socket.ReceiveTimeout = $TimeoutMs
        $stream = $socket.GetStream()
        if ($stream.CanTimeout) { try { $stream.ReadTimeout = $TimeoutMs } catch { } }

        $keyBytes = New-Object byte[] 16
        (New-Object System.Random).NextBytes($keyBytes)
        $handshake = @(
            "GET $($Uri.PathAndQuery) HTTP/1.1"
            "Host: $($Uri.Host):$($Uri.Port)"
            "Upgrade: websocket"
            "Connection: Upgrade"
            "Sec-WebSocket-Key: $([Convert]::ToBase64String($keyBytes))"
            "Sec-WebSocket-Version: 13"
            ""
            ""
        ) -join "`r`n"
        $handshakeBytes = [System.Text.Encoding]::ASCII.GetBytes($handshake)
        $stream.Write($handshakeBytes, 0, $handshakeBytes.Length)
        $stream.Flush()

        $header = New-Object System.Text.StringBuilder
        while ($true) {
            $header.Append([char]([int](Read-WsExact -Stream $stream -Count 1)[0])) | Out-Null
            $text = $header.ToString()
            if ($text.EndsWith("`r`n`r`n")) { break }
            if ($text.Length -gt 8192) { throw "handshake header too long" }
        }
        if ($header.ToString() -notmatch 'HTTP/1\.1\s+101') { throw "unexpected handshake reply" }
        return [pscustomobject]@{ Socket = $socket; Stream = $stream }
    } catch {
        try { $socket.Close() } catch { }
        try { $socket.Dispose() } catch { }
        throw
    }
}

function Get-WsProperty {
    # Strict-mode-safe property read. module\Unnameko\Unnameko.psm1 runs
    # Set-StrictMode -Version Latest, where touching a missing property throws instead
    # of returning $null - which silently turned every probe into "unknown" when this
    # file was dot-sourced there.
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    $property = $Object.PSObject.Properties[$Name]
    if ($null -eq $property) { return $null }
    return $property.Value
}

function Invoke-NapcatWsAction {
    # Send one OneBot action and return its reply, or $null when it never arrives.
    param([System.IO.Stream]$Stream, [string]$Action, [int]$TimeoutMs, [string]$Echo = "unnameko-probe")
    Send-WsText -Stream $Stream -Text (@{ action = $Action; echo = $Echo } | ConvertTo-Json -Compress)
    $deadline = (Get-Date).AddMilliseconds($TimeoutMs)
    $pending = New-Object System.Text.StringBuilder
    while ((Get-Date) -lt $deadline) {
        $frame = Read-WsFrame -Stream $Stream
        if ($frame.Opcode -eq 0x8) { return $null }                  # close
        if ($frame.Opcode -ne 0x1 -and $frame.Opcode -ne 0x0) { continue }
        if ($frame.Payload.Length -gt 0) {
            $pending.Append([System.Text.Encoding]::UTF8.GetString($frame.Payload)) | Out-Null
        }
        if (-not $frame.Fin) { continue }                            # wait for the rest
        $raw = $pending.ToString()
        $pending.Clear() | Out-Null
        if ([string]::IsNullOrWhiteSpace($raw)) { continue }
        $message = $null
        try { $message = $raw | ConvertFrom-Json } catch { continue }
        # NapCat pushes lifecycle/heartbeat events too; the action reply carries our echo.
        if ((Get-WsProperty -Object $message -Name "echo") -ne $Echo) { continue }
        return $message
    }
    return $null
}

function Get-NapcatLoginInfo {
    <#
      One websocket round trip, both answers:
        Reachable - NapCat accepted the probe and answered get_status
        Online    - $true / $false / $null (null when Reachable is false)
        Good      - account's own "good" flag from get_login_info
        SelfId    - logged-in QQ number, "" when unknown
        Error     - why the probe failed, "" when it worked

      Distinguishing "offline" from "unreachable" matters: a listening port only
      proves NapCat is up. Its OneBot endpoint accepts the bot's connection before
      login and then stops relaying messages, which is the "no reply" symptom.
    #>
    param([string]$WsUrl = "", [int]$TimeoutMs = 4000, [int]$Port = 0)

    $result = [pscustomobject]@{
        Reachable = $false; Online = $null; Good = $null; SelfId = ""; Error = ""
    }
    if ([string]::IsNullOrWhiteSpace($WsUrl)) {
        if ($Port -le 0) { $Port = 3001 }
        $WsUrl = "ws://127.0.0.1:$Port"
    }
    $uri = $null
    if (-not [uri]::TryCreate($WsUrl, [System.UriKind]::Absolute, [ref]$uri)) {
        $result.Error = "bad ws url: $WsUrl"
        return $result
    }

    $connection = $null
    try {
        $connection = Open-NapcatWs -Uri $uri -TimeoutMs $TimeoutMs
        $reply = Invoke-NapcatWsAction -Stream $connection.Stream -Action "get_status" -TimeoutMs $TimeoutMs
        if ($null -eq $reply) { $result.Error = "no reply to get_status"; return $result }
        $replyStatus = Get-WsProperty -Object $reply -Name "status"
        if ($replyStatus -ne "ok") { $result.Error = "get_status status=$replyStatus"; return $result }
        $result.Reachable = $true
        $result.Online = [bool](Get-WsProperty -Object (Get-WsProperty -Object $reply -Name "data") -Name "online")

        $login = Invoke-NapcatWsAction -Stream $connection.Stream -Action "get_login_info" -TimeoutMs $TimeoutMs
        if ($null -ne $login -and (Get-WsProperty -Object $login -Name "status") -eq "ok") {
            $loginData = Get-WsProperty -Object $login -Name "data"
            $result.Good = [bool](Get-WsProperty -Object $loginData -Name "good")
            $userId = Get-WsProperty -Object $loginData -Name "user_id"
            if ($userId) { $result.SelfId = [string]$userId }
        }
        return $result
    } catch {
        $result.Error = $_.Exception.Message
        return $result
    } finally {
        if ($connection) {
            try { $connection.Socket.Close() } catch { }
            try { $connection.Socket.Dispose() } catch { }
        }
    }
}

function Get-NapcatAccountState {
    # Back-compat wrapper: $true online, $false logged out, $null unreachable.
    param([string]$WsUrl = "", [int]$TimeoutMs = 4000, [int]$Port = 0)
    $info = Get-NapcatLoginInfo -WsUrl $WsUrl -TimeoutMs $TimeoutMs -Port $Port
    if (-not $info.Reachable) { return $null }
    return [bool]$info.Online
}

# ── standalone CLI: powershell -File tools\napcat_probe.ps1 -Probe [-Port 3001] ──
$ProbeRequested = $false
$ProbeRoot = ""
$ProbePort = 0
$ProbeTimeoutMs = 4000
for ($i = 0; $i -lt $args.Count; $i++) {
    # $args may be empty (dot-sourced, or -File with no arguments): read the value with
    # a bounds check so strict mode cannot turn a missing argument into a throw.
    $next = if (($i + 1) -lt $args.Count) { [string]$args[$i + 1] } else { "" }
    switch -Regex ([string]$args[$i]) {
        '^-Probe$'     { $ProbeRequested = $true; continue }
        '^-Port$'      { $ProbePort = [int]$next; $i++; continue }
        '^-Root$'      { $ProbeRoot = $next; $i++; continue }
        '^-TimeoutMs$' { $ProbeTimeoutMs = [int]$next; $i++; continue }
    }
}

if ($ProbeRequested) {
    $wsUrl = Get-NapcatWsUrl -ProjectRoot $ProbeRoot
    if ($ProbePort -gt 0) { $wsUrl = "ws://127.0.0.1:$ProbePort" }
    $info = Get-NapcatLoginInfo -WsUrl $wsUrl -TimeoutMs $ProbeTimeoutMs
    $state = if (-not $info.Reachable) { "unreachable" } elseif ($info.Online) { "online" } else { "offline" }
    $portNumber = 3001
    $parsed = $null
    if ([uri]::TryCreate($wsUrl, [System.UriKind]::Absolute, [ref]$parsed)) { $portNumber = $parsed.Port }
    Write-Output ("state={0} port={1} self_id={2} good={3}" -f $state, $portNumber, $info.SelfId, $info.Good)
}
