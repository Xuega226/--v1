# Dependency-free regression suite. No real service is started or stopped.
$ErrorActionPreference='Stop'
$root=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $root 'module/Unnameko/Private/State.ps1')
. (Join-Path $root 'module/Unnameko/Private/Actions.ps1')
. (Join-Path $root 'module/Unnameko/Private/Terminal.ps1')
. (Join-Path $root 'module/Unnameko/Private/Login.ps1')
. (Join-Path $root 'module/Unnameko/Private/LoginAlerts.ps1')
$script:passed=0
$null=New-Item -ItemType Directory -Force -Path (Join-Path $root '.test_tmp/console-refactor')
function Assert($Condition, [string]$Message) {
    if (-not $Condition) { throw "FAIL: $Message" }
    $script:passed++
}
$process=[pscustomobject]@{ProcessId=101;ParentProcessId=1;Name='python.exe';CommandLine='"C:\Python\python.exe" "F:\sample project\qq_bot.py"';ExecutablePath='C:\Python\python.exe';CreationDate=[datetime]'2026-01-01'}
Assert (Test-UnnamekoProcessIdentity $process 'F:\sample project' 'qq_bot.py') 'absolute script with spaces belongs to root'
Assert (-not (Test-UnnamekoProcessIdentity $process 'F:\sample' 'qq_bot.py')) 'root prefix is not ownership'
$process.CommandLine='python "D:\other\qq_bot.py"';$process.ExecutablePath='F:\sample project\.venv\Scripts\python.exe'
Assert (-not (Test-UnnamekoProcessIdentity $process 'F:\sample project' 'qq_bot.py')) 'venv alone cannot claim a script from another checkout'
$process.CommandLine='python qq_bot.py'
Assert (Test-UnnamekoProcessIdentity $process 'F:\sample project' 'qq_bot.py') 'relative script with project venv is recognized'
$process.CommandLine=$null
Assert (-not (Test-UnnamekoProcessIdentity $process 'F:\sample project' 'qq_bot.py')) 'unreadable command line is never owned'
$process.CommandLine='python "F:\sample project\GPT-SoVITS\api_v2.py" -p 9880';$process.ExecutablePath='C:\Python\python.exe'
Assert (Test-UnnamekoProcessIdentity $process 'F:\sample project' 'GPT-SoVITS\api_v2.py') 'TTS base interpreter remains identifiable'

$tcp=@(ConvertFrom-UnnamekoNetstat @(' TCP 127.0.0.1:3001 0.0.0.0:0 LISTENING 42',' TCP 127.0.0.1:50000 127.0.0.1:3001 ESTABLISHED 101',' TCP [::1]:50001 [::1]:30010 ESTABLISHED 102'))
Assert ($tcp.Count -eq 3) 'parse IPv4 and IPv6 connections'
Assert (@($tcp | Where-Object RemotePort -eq 3001).Count -eq 1) 'port 30010 does not match 3001'
Assert ((Format-UnnamekoCell '中文abc' 5) -ceq '中文a') 'CJK clipping uses terminal cells'
Assert ((Format-UnnamekoCell '中' 5 -Pad) -ceq '中   ') 'CJK padding uses terminal cells'
Assert ((Format-UnnamekoCell ("x`n`r"+[char]27+'[31my') 20) -notmatch '[\r\n\x1b]') 'logs cannot inject newlines or terminal escapes'

$snapshot=[pscustomobject]@{
    Time=[datetime]'2026-09-24T12:00:00';DurationMs=300;Errors=@();Logs=@('line one','line two')
    Qq=[pscustomobject]@{Status='ready';Detail='机器人已连接 · QQ 在线';Watchdog=$true;Bot=$true;Napcat=$true;Port=3001}
    Pet=[pscustomobject]@{Status='ready';Core=$true;Window=$true}
    Tts=[pscustomobject]@{Status='stopped';Health=$false;Port=9880}
}
foreach ($size in @(@(120,30),@(80,25),@(60,20),@(40,12))) {
    $frame=@(New-UnnamekoFrame $snapshot $size[0] $size[1] -Logs -Notice '完成')
    Assert ($frame.Count -eq $size[1]-1) "reserve bottom row at $size"
    Assert (@($frame | Where-Object { $_.Text -match '[\r\n\x1b]' }).Count -eq 0) "no linefeeds in frame at $size"
}
$frame=@(New-UnnamekoFrame $snapshot 80 25 -Logs -Paused -Notice '停止已完成')
Assert (($frame.Text -join '') -match '已暂停') 'pause state is visible'
Assert (($frame.Text -join '') -match '停止已完成') 'action result remains in frame'
$fixture=Join-Path $root '.test_tmp/console-refactor/frame-80x25.txt'
$frame.Text | Set-Content -LiteralPath $fixture -Encoding UTF8

# A PID reused since enumeration must not reach Stop-Process.
& {
    $script:killed=@()
    function Stop-Process { param($Id,[switch]$Force) $script:killed+=@($Id) }
    function Get-CimInstance { param($Filter,$OperationTimeoutSec) [pscustomobject]@{ProcessId=101;CreationDate=[datetime]'2026-02-01';ExecutablePath='C:\Python\python.exe'} }
    $rejected=$false
    try { Stop-UnnamekoVerifiedProcess $process } catch { $rejected=$true }
    Assert ($rejected -and $script:killed.Count -eq 0) 'PID reuse never kills the replacement process'
}
# Only a QQ process with the configured executable can be restarted.
& {
    function Get-CimInstance {
        @([pscustomobject]@{ProcessId=1;ExecutablePath='F:\bootmain\QQ.exe'},[pscustomobject]@{ProcessId=2;ExecutablePath='D:\QQ\QQ.exe'},[pscustomobject]@{ProcessId=3;ExecutablePath=$null})
    }
    $c=[pscustomobject]@{Profile=[pscustomobject]@{QqExe='F:\bootmain\QQ.exe'}}
    $owned=@(Get-UnnamekoProfileQq $c)
    Assert ($owned.Count -eq 1 -and $owned[0].ProcessId -eq 1) 'profile restart excludes other and unknown QQ installs'
}
# A late or unavailable probe must not block the caller / UI runspace.
$fakeModule=Join-Path $root '.test_tmp/console-refactor/SlowProbe.psm1'
@'
function New-UnnamekoContext { param($Root) [pscustomobject]@{Root=$Root} }
function Get-UnnamekoSnapshot { param($Context,[switch]$IncludeLogs) Start-Sleep -Milliseconds 1200; [pscustomobject]@{Marker='done'} }
Export-ModuleMember -Function New-UnnamekoContext,Get-UnnamekoSnapshot
'@ | Set-Content -LiteralPath $fakeModule -Encoding UTF8
$timer=[Diagnostics.Stopwatch]::StartNew()
$worker=Start-UnnamekoWorker $fakeModule $root
Assert ($timer.ElapsedMilliseconds -lt 1000 -and -not $worker.Handle.IsCompleted) 'slow probe starts asynchronously'
$null=$worker.Handle.AsyncWaitHandle.WaitOne(5000)
$value=Receive-UnnamekoWorker $worker
Assert ($value.Marker -eq 'done') 'background results are collected'

# No PID file is required for a positively identified connected bot to be ready.
& {
    function Get-CimInstance { @([pscustomobject]@{Name='python.exe';ProcessId=101;CommandLine='python "F:\sample project\qq_bot.py"';ExecutablePath='C:\Python\python.exe'}) }
    function ConvertFrom-UnnamekoNetstat { $tcp }
    function Get-NapcatLoginInfo { [pscustomobject]@{Online=$true;SelfId='';Error=''} }
    $c=[pscustomobject]@{Root='F:\sample project';Port=3001;WsUrl='ws://127.0.0.1:3001';TtsPort=9880}
    $state=Get-UnnamekoSnapshot $c
    Assert ($state.Qq.Status -eq 'ready' -and $state.Qq.Bot) 'missing pid file does not hide a connected bot'
}
& {
    function Get-CimInstance { throw 'access denied' }
    function ConvertFrom-UnnamekoNetstat { @() }
    $c=[pscustomobject]@{Root='F:\sample project';Port=3001;WsUrl='ws://127.0.0.1:3001';TtsPort=9880}
    $state=Get-UnnamekoSnapshot $c
    Assert ($state.Qq.Status -eq 'unknown' -and $state.Pet.Status -eq 'unknown') 'permission failures remain unknown'
}
# All includes TTS, failures survive aggregation, and no action is implicitly retried.
& {
    $script:actions=@()
    function Start-UnnamekoManagedQq { $script:actions+='qqbot'; New-UnnamekoResult $true 'QQ started' }
    function Invoke-UnnamekoPet { $script:actions+='pet'; New-UnnamekoResult $false 'pet failed' }
    function Invoke-UnnamekoTts { $script:actions+='tts'; New-UnnamekoResult $true 'TTS started' }
    $c=[pscustomobject]@{Root=(Join-Path $root '.test_tmp/console-refactor');LogDir=(Join-Path $root '.test_tmp/console-refactor')}
    $result=Invoke-UnnamekoAction $c -Action start -Target all
    Assert (($script:actions -join ',') -eq 'qqbot,pet,tts') 'all invokes each component exactly once'
    Assert (-not $result.Success -and $result.Message -match 'pet failed') 'aggregate reports partial failure'
}
# Restart confirmation must precede every stop or launch.
& {
    $script:mutations=0
    function Get-UnnamekoProfileQq { [pscustomobject]@{ProcessId=123} }
    function Stop-UnnamekoManagedQq { $script:mutations++ }
    function Start-UnnamekoManagedQq { $script:mutations++; New-UnnamekoResult $true 'started' }
    $c=[pscustomobject]@{Root=(Join-Path $root '.test_tmp/console-refactor');LogDir=(Join-Path $root '.test_tmp/console-refactor')}
    $result=Invoke-UnnamekoAction $c -Action restart
    Assert ($result.NeedsConfirmation -and $script:mutations -eq 0) 'QQ restart confirmation is before all mutations'
}
# Preserve a tracked interpreter and its parent; another process born at the same
# time is still a separate instance. Load only the pure function under test.
& {
    $tokens=$null;$parseErrors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'tools/unnameko_detect.ps1'),[ref]$tokens,[ref]$parseErrors)
    $fn=$ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-UnnamekoStrayBot'},$true)
    . ([scriptblock]::Create($fn.Extent.Text))
    function Read-UnnamekoPidFile { 6 }
    function Get-UnnamekoClientPid { 6;7 }
    function Get-UnnamekoOwnedProcess {
        @([pscustomobject]@{ProcessId=5;ParentProcessId=1;CreationDate=[datetime]'2026-01-01'},
          [pscustomobject]@{ProcessId=6;ParentProcessId=5;CreationDate=[datetime]'2026-01-01'},
          [pscustomobject]@{ProcessId=7;ParentProcessId=1;CreationDate=[datetime]'2026-01-01'})
    }
    $strays=@(Get-UnnamekoStrayBot -BotPidFile 'unused' -ProjectRoot 'F:\sample')
    Assert ($strays.Count -eq 1 -and $strays[0].Pids[0] -eq 7) 'ancestry protects tracked venv pair without hiding simultaneous duplicate'
}
& {
    $qrFile=Join-Path $root '.test_tmp/console-refactor/qr-fixture.png'
    [IO.File]::WriteAllBytes($qrFile,[byte[]]@(137,80,78,71))
    $fresh=Get-UnnamekoQrInfo $qrFile
    Assert ($fresh.Fresh -and $fresh.Exists) 'new QR file is detected before OneBot listens'
    $future=Get-UnnamekoQrInfo $qrFile -Now (Get-Date).AddMinutes(5)
    Assert (-not $future.Fresh) 'old QR is not automatically presented as current'
    Assert (-not (Get-UnnamekoQrInfo ($qrFile+'.missing')).Exists) 'missing QR remains a waiting state'
    $snap=[pscustomobject]@{Qr=$fresh;Qq=[pscustomobject]@{Account=$null;Watchdog=$true;Napcat=$false;Bot=$false}}
    Assert (Test-UnnamekoAutoLogin $snap $false) 'pending startup can auto-open QR before login port appears'
    Assert (-not (Test-UnnamekoAutoLogin $snap $true)) 'closing the login window suppresses repeated popups'
    $snap.Qq.Account=$true
    Assert (-not (Test-UnnamekoAutoLogin $snap $false)) 'online account does not trigger QR popup'
    $snap.Qq.Account=$null;$snap.Qr=$future
    Assert (-not (Test-UnnamekoAutoLogin $snap $false)) 'stale QR does not trigger popup'
    $snap.Qq.Account=$false
    Assert (Test-UnnamekoAutoLogin $snap $false) 'confirmed offline account opens recovery even with stale QR'
    [IO.File]::WriteAllBytes($qrFile,[byte[]]@(137,80,78,71,1))
    Assert ((Get-UnnamekoQrInfo $qrFile).Stamp -ne $fresh.Stamp) 'rewritten QR triggers a new image load'
}
# The WebUI generates a new QR instead of merely re-reading the old file.
& {
    $script:requests=@(); $script:loginOnline=$false; $script:rejectRestart=$false
    function Get-Content { '{"port":6099,"token":"test-only"}' }
    function Invoke-RestMethod {
        param($Uri,$Method,$ContentType,$Body,$TimeoutSec,$MaximumRedirection,$Headers)
        $script:requests+=@($Uri)
        Assert ($Uri -notmatch 'test-only|token=|Credential') 'credentials never appear in request URL'
        if ($Uri -like '*/auth/login') {
            return [pscustomobject]@{code=0;data=[pscustomobject]@{Credential='fixture-credential'}}
        }
        Assert ($Headers.Authorization -eq 'Bearer fixture-credential') 'authenticated local API request'
        if ($Uri -like '*/CheckLoginStatus') {
            return [pscustomobject]@{code=0;data=[pscustomobject]@{isLogin=$script:loginOnline}}
        }
        return [pscustomobject]@{code=$(if ($script:rejectRestart) {-1} else {0})}
    }
    $c=[pscustomobject]@{Profile=[pscustomobject]@{ConfigDir='F:\fixture'}}
    $first=Get-UnnamekoLoginSession $c -RequestQr
    Assert ($first.Refreshed -and -not $first.Online) 'offline session invokes actual QR refresh endpoint'
    Assert ($script:requests[-1] -like '*/RefreshQRcode') 'refresh reaches NapCat QR generator'
    $script:requests=@(); $script:loginOnline=$true
    $second=Get-UnnamekoLoginSession $c -Session $first.Session -RequestQr
    Assert ($second.Online -and -not $second.Refreshed -and $script:requests.Count -eq 1) 'online account is not refreshed and cached auth is reused'
    $script:requests=@()
    $restart=Get-UnnamekoLoginSession $c -Session $first.Session -Restart
    Assert ($restart.Restarted -and $script:requests[-1] -like '*/RestartNapCat') 'explicit restart invokes self-restart even when online'
    $script:rejectRestart=$true
    $rejected=Get-UnnamekoLoginSession $c -Session $first.Session -Restart
    Assert (-not $rejected.Restarted -and $rejected.Message) 'backend rejection is not reported as restart success'
}
& {
    function Get-Content { '{"port":6099,"token":"test-only"}' }
    function Invoke-RestMethod { throw 'test-only private detail must not leak' }
    $c=[pscustomobject]@{Profile=[pscustomobject]@{ConfigDir='F:\fixture'}}
    $r=Get-UnnamekoLoginSession $c -RequestQr
    Assert ($null -eq $r.Online -and -not $r.Refreshed -and $r.Message -notmatch 'test-only') 'unavailable service remains unknown and errors omit credentials'
}
# Elevated QQ is restarted by its authenticated API, never by unknown PID.
& {
    $script:actions=@()
    function Get-UnnamekoProfileQq { @() }
    function Get-UnnamekoLoginSession { param($Context,[switch]$Restart) $script:actions+='api'; [pscustomobject]@{Restarted=$true;Message='restarting';Online=$false} }
    function Get-UnnamekoOwnedProcess { @() }
    function Stop-UnnamekoManagedQq { throw 'must not terminate unknown QQ' }
    function Start-UnnamekoManagedQq { $script:actions+='watchdog'; New-UnnamekoResult $true 'started' }
    function Open-UnnamekoLoginWindow { $script:actions+='window'; New-UnnamekoResult $true 'opened' }
    $c=[pscustomobject]@{Root=(Join-Path $root '.test_tmp/console-refactor');LogDir=(Join-Path $root '.test_tmp/console-refactor')}
    $r=Invoke-UnnamekoAction $c -Action restart
    Assert ($r.Success -and $r.LoginOpened -and ($script:actions -join ',') -eq 'api,watchdog,window') 'restart opens login window before any QR file exists'
}
# Automatic alerts survive polling, closure, guard restart and online flapping.
& {
    $script:alertCalls=@()
    function Open-UnnamekoLoginWindow {
        param($Context,[switch]$Automatic,[string]$NotifyKind)
        $script:alertCalls+=@([pscustomobject]@{Automatic=[bool]$Automatic;Kind=$NotifyKind})
        New-UnnamekoResult $true 'fixture opened'
    }
    $c=[pscustomobject]@{Root=$root;LogDir=(Join-Path $root ('.test_tmp/console-refactor/alerts-'+[guid]::NewGuid().ToString('N')));Profile=[pscustomobject]@{Name='fixture'}}
    $start=[datetime]'2026-09-24T12:00:00Z'
    $null=Update-UnnamekoLoginAlert $c -Online $false -Now $start
    Assert ($script:alertCalls.Count -eq 0) 'startup gives quick login a grace period'
    $null=Update-UnnamekoLoginAlert $c -Online $false -Now $start.AddSeconds(30)
    Assert ($script:alertCalls.Count -eq 1 -and $script:alertCalls[0].Automatic -and $script:alertCalls[0].Kind -eq 'offline') 'confirmed offline produces one notification and window'
    foreach ($second in @(60,90,120)) { $null=Update-UnnamekoLoginAlert $c -Online $false -Now $start.AddSeconds($second) }
    Assert ($script:alertCalls.Count -eq 1) 'continued offline does not reopen a closed window'
    # Re-read the saved file through a new context, as a new watchdog would.
    $restored=[pscustomobject]@{Root=$c.Root;LogDir=$c.LogDir;Profile=$c.Profile}
    $null=Update-UnnamekoLoginAlert $restored -Online $null -Now $start.AddSeconds(150)
    $null=Update-UnnamekoLoginAlert $restored -Online $false -Now $start.AddSeconds(180)
    $null=Update-UnnamekoLoginAlert $restored -Online $true -Now $start.AddSeconds(210)
    $null=Update-UnnamekoLoginAlert $restored -Online $false -Now $start.AddSeconds(240)
    Assert ($script:alertCalls.Count -eq 1) 'restart unknown probes and transient online do not re-arm alerts'
    $null=Update-UnnamekoLoginAlert $c -Online $true -Now $start.AddSeconds(270)
    $null=Update-UnnamekoLoginAlert $c -Online $true -Now $start.AddSeconds(301)
    $null=Update-UnnamekoLoginAlert $c -Online $false -Now $start.AddSeconds(330)
    $null=Update-UnnamekoLoginAlert $c -Online $false -Now $start.AddSeconds(360)
    Assert ($script:alertCalls.Count -eq 2) 'stable recovery followed by a new outage triggers a new alert'
    $c.Profile=[pscustomobject]@{Name='unreachable-fixture'}
    $null=Update-UnnamekoLoginAlert $c -Online $null -Now $start
    $null=Update-UnnamekoLoginAlert $c -Online $null -Now $start.AddSeconds(30)
    Assert ($script:alertCalls.Count -eq 2) 'transient service startup does not produce an offline alert'
    $null=Update-UnnamekoLoginAlert $c -Online $null -Now $start.AddSeconds(61)
    Assert ($script:alertCalls.Count -eq 3 -and $script:alertCalls[2].Kind -eq 'unavailable') 'persistent unknown state reports service unavailable instead of claiming logout'
}
# Exercise the watchdog launcher without starting any real process.
& {
    $tokens=$null; $errors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'qqbot_watchdog.ps1'),[ref]$tokens,[ref]$errors)
    $fn=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Start-Napcat'},$true)
    . ([scriptblock]::Create($fn.Extent.Text))
    $script:launches=0; $script:launcherAlive=$true; $script:conflict=$false; $script:ElevationAttempted=$false
    $script:NapcatLaunchCount=0; $script:Napcat=[pscustomobject]@{Name='fixture';Label='fixture'}
    $Elevated=$true; $NoQuickLogin=$true; $DryRun=$false; $KillConflictingQQ=$false
    $NapcatBat='F:\fixture\napcat.bat'; $NapcatDir='F:\fixture'
    function Test-ProcessAlive { $script:launcherAlive }
    function Read-PidFile { 123 }
    function Write-WLog { }
    function Test-Path { $true }
    function Get-ConflictingQqProcess { if ($script:conflict) { [pscustomobject]@{Id=456} } }
    function Test-IsElevated { $false }
    function Save-PidFile { }
    function Invoke-RotateLog { }
    function Start-Process {
        param($FilePath,$ArgumentList,$WorkingDirectory,$Verb,$WindowStyle,[switch]$PassThru)
        Assert ($WindowStyle -eq 'Hidden') 'background elevated launcher requests a hidden window'
        $script:launches++; [pscustomobject]@{Id=123}
    }
    Start-Napcat
    Assert ($script:launches -eq 0) 'existing launcher blocks duplicate CMD windows'
    $script:launcherAlive=$false; $script:conflict=$true
    Start-Napcat
    Assert ($script:launches -eq 0) 'existing QQ conflict blocks futile injection'
    $script:conflict=$false
    Start-Napcat
    Start-Napcat
    Assert ($script:launches -eq 1) 'one guard cannot repeatedly request UAC after a failed startup'
}
& {
    $c=[pscustomobject]@{Root=($root+'\notification-fixture-'+[guid]::NewGuid().ToString('N'));Profile=[pscustomobject]@{Name='fixture'}}
    $name=Get-UnnamekoMutexName ($c.Root+'\'+$c.Profile.Name) 'Login'
    $focus=New-Object Threading.EventWaitHandle($false,[Threading.EventResetMode]::AutoReset,($name+'.Focus'))
    $notify=New-Object Threading.EventWaitHandle($false,[Threading.EventResetMode]::AutoReset,($name+'.Notify.offline'))
    try {
        $null=Open-UnnamekoLoginWindow $c -Automatic -NotifyKind offline
        Assert (-not $focus.WaitOne(0) -and $notify.WaitOne(0)) 'automatic notification reuses a window without stealing focus'
        $null=Open-UnnamekoLoginWindow $c
        Assert ($focus.WaitOne(0)) 'manual login command can still focus the window'
    } finally { $focus.Dispose(); $notify.Dispose() }
}
# A reachable login service without OneBot is a normal pre-login state.
& {
    $tokens=$null; $errors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'qqbot_watchdog.ps1'),[ref]$tokens,[ref]$errors)
    $fn=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-CheckOnce'},$true)
    . ([scriptblock]::Create($fn.Extent.Text))
    $script:unexpectedLaunches=0; $script:alertChecks=0; $NoNapcat=$false; $DryRun=$false; $NoAutoRelogin=$true
    $script:LoginContext=[pscustomobject]@{Root=$root}; $script:LoginDownSince=$null
    $script:LoginRestartGraceUntil=$null
    $script:LastHealthWrite=(Get-Date).AddSeconds(1); $script:NapcatDownSince=$null
    function Read-PidFile { 123 }
    function Test-ProcessAlive { $true }
    function Test-PortListening { $false }
    function Get-UnnamekoLoginSession { [pscustomobject]@{Online=$false;Session=$null} }
    function Update-UnnamekoLoginAlert { $script:alertChecks++ }
    function Get-StrayBot { @() }
    function Start-Napcat { $script:unexpectedLaunches++ }
    function Resolve-QuickLoginAccount { '' }
    function Write-WLog { }
    Invoke-CheckOnce
    Assert ($script:unexpectedLaunches -eq 0 -and $script:alertChecks -eq 1) 'pre-login WebUI routes to alerts instead of another NapCat launcher'
}
& {
    $script:opened=0; $script:started=0; $script:hasGuard=$true
    function Get-UnnamekoOwnedProcess { if ($script:hasGuard) { [pscustomobject]@{ProcessId=123} } }
    function Get-UnnamekoLoginSession { [pscustomobject]@{Online=$false} }
    function Open-UnnamekoLoginWindow { $script:opened++; New-UnnamekoResult $true 'login window' }
    function Get-UnnamekoProfileQq { throw 'a working login service is not a QQ conflict' }
    function Start-Process { $script:started++ }
    $c=[pscustomobject]@{Root=$root;Port=65432;Engine='unused';Profile=[pscustomobject]@{Exists=$true;Name='fixture';RequiresElevation=$false}}
    $result=Start-UnnamekoManagedQq $c
    Assert ($result.Success -and $result.LoginOpened -and $script:opened -eq 1 -and $script:started -eq 0) 's on an existing offline guard opens login instead of a waiting message'
    $script:hasGuard=$false
    $result=Start-UnnamekoManagedQq $c
    Assert ($result.Success -and $result.LoginOpened -and $script:opened -eq 2 -and $script:started -eq 1) 's attaches to an existing pre-login NapCat without killing QQ or asking to reinject'
}
& {
    $fixtureRoot=Join-Path $root ('.test_tmp/console-refactor/health-'+[guid]::NewGuid().ToString('N'))
    $null=New-Item -ItemType Directory -Path (Join-Path $fixtureRoot 'tools') -Force
    $healthPath=Join-Path $fixtureRoot 'tools/qqbot_health.txt'
    $qrPath=Join-Path $fixtureRoot 'qrcode.png'
    [IO.File]::WriteAllBytes($qrPath,[byte[]]@(137,80,78,71))
    $script:fixtureGuard=[pscustomobject]@{ProcessId=321;Name='pwsh.exe';ExecutablePath='C:\fixture\pwsh.exe';CommandLine=('pwsh -File "{0}\qqbot_watchdog.ps1"' -f $fixtureRoot)}
    function Get-CimInstance { $script:fixtureGuard }
    function Get-UnnamekoTcpText { @() }
    $c=[pscustomobject]@{Root=$fixtureRoot;Port=3001;TtsPort=9880;WsUrl='ws://127.0.0.1:3001';Profile=[pscustomobject]@{Name='fixture';QrPath=$qrPath}}
    $now=Get-Date
    $body="time=$($now.ToString('yyyy-MM-dd HH:mm:ss'))`nwatchdog_pid=321`nprofile_name=fixture`nlogin_service_ready=True`naccount_online=False"
    [IO.File]::WriteAllText($healthPath,$body)
    $snapshot=Get-UnnamekoSnapshot $c
    Assert ($snapshot.Qq.Status -eq 'login' -and $snapshot.Qq.Account -eq $false -and $snapshot.Qq.LoginService -and -not $snapshot.Qq.Napcat -and -not $snapshot.Qq.Bot) 'pre-login state is shown even when OneBot and bot have not started'
    [IO.File]::WriteAllText($healthPath,$body.Replace('account_online=False','account_online=True'))
    $snapshot=Get-UnnamekoSnapshot $c
    Assert ($snapshot.Qq.Status -eq 'degraded' -and $snapshot.Qq.Account -eq $true) 'online account with missing OneBot is not shown as ready or awaiting QR'
    Assert ($null -eq (Get-UnnamekoWatchdogLoginState $c @($script:fixtureGuard) -Now $now.AddSeconds(90))) 'expired heartbeat cannot determine login status'
    $script:fixtureGuard.ProcessId=999
    Assert ($null -eq (Get-UnnamekoWatchdogLoginState $c @($script:fixtureGuard))) 'heartbeat from an old watchdog is ignored'
}
# Optional password fallback credentials: hashed in memory, MD5 wins, never plaintext.
& {
    $fixture=Join-Path $root '.test_tmp/console-refactor/fallback-plain.env'
    @('# comment','NAPCAT_QUICK_ACCOUNT="3876695839"','NAPCAT_QUICK_PASSWORD=test123') | Set-Content -LiteralPath $fixture -Encoding UTF8
    $cred=Get-UnnamekoNapcatFallbackCredential -EnvPath $fixture
    Assert ($cred.Configured -and $cred.Account -eq '3876695839' -and $cred.PasswordMd5 -eq 'cc03e747a6afbbcbf8be7668acfebee5' -and $cred.Source -eq 'password') 'plaintext fallback is hashed in memory'
    Assert ($cred.PSObject.Properties.Name -notcontains 'Password') 'fallback object never carries the plaintext password'
    $fixtureMd5=Join-Path $root '.test_tmp/console-refactor/fallback-md5.env'
    @('NAPCAT_QUICK_PASSWORD_MD5=CC03E747A6AFBBCBF8BE7668ACFEBEE5','NAPCAT_QUICK_PASSWORD=wrong') | Set-Content -LiteralPath $fixtureMd5 -Encoding UTF8
    $credMd5=Get-UnnamekoNapcatFallbackCredential -EnvPath $fixtureMd5
    Assert ($credMd5.PasswordMd5 -eq 'cc03e747a6afbbcbf8be7668acfebee5' -and $credMd5.Source -eq 'md5') 'MD5 wins over plaintext and is normalized'
    $fixtureBad=Join-Path $root '.test_tmp/console-refactor/fallback-bad.env'
    'NAPCAT_QUICK_PASSWORD_MD5=not-a-md5' | Set-Content -LiteralPath $fixtureBad -Encoding UTF8
    $credBad=Get-UnnamekoNapcatFallbackCredential -EnvPath $fixtureBad
    Assert (-not $credBad.Configured -and $credBad.Error) 'invalid MD5 is reported instead of used'
    $missing=Join-Path $root '.test_tmp/console-refactor/fallback-missing.env'
    Assert (-not (Get-UnnamekoNapcatFallbackCredential -EnvPath $missing).Configured) 'missing .env simply disables the fallback'
}
# Scan-free login ladder: quick login first, then the optional password fallback.
& {
    $script:requests=@(); $script:quickOk=$true; $script:passwordResponse=$null
    function Invoke-RestMethod {
        param($Uri,$Method,$ContentType,$Body,$TimeoutSec,$MaximumRedirection,$Headers)
        $script:requests+=@($Uri)
        if ($Uri -notmatch '127\.0\.0\.1:6099') { throw "unexpected host: $Uri" }
        if ($Uri -like '*/auth/login') { return [pscustomobject]@{code=0;data=[pscustomobject]@{Credential='fixture-credential'}} }
        if ($Uri -like '*/CheckLoginStatus') { return [pscustomobject]@{code=0;data=[pscustomobject]@{isLogin=$false}} }
        if ($Uri -like '*/SetQuickLogin') {
            Assert ($Body -match '"uin":"3876695839"') 'quick login carries the account'
            return [pscustomobject]@{code=$(if ($script:quickOk) {0} else {-1});message='fixture quick login'}
        }
        if ($Uri -like '*/PasswordLogin') {
            Assert ($Body -match '"passwordMd5":"cc03e747a6afbbcbf8be7668acfebee5"') 'only the password MD5 reaches the API'
            Assert ($Body -notmatch 'test123') 'plaintext password never appears in a request'
            return $script:passwordResponse
        }
        throw "unexpected request: $Uri"
    }
    $fixtureRoot=Join-Path $root '.test_tmp/console-refactor/login-fixture'
    $null=New-Item -ItemType Directory -Force -Path $fixtureRoot
    @('NAPCAT_QUICK_ACCOUNT=3876695839','NAPCAT_QUICK_PASSWORD_MD5=cc03e747a6afbbcbf8be7668acfebee5') | Set-Content -LiteralPath (Join-Path $fixtureRoot '.env') -Encoding UTF8
    '{"port":6099,"token":"test-only"}' | Set-Content -LiteralPath (Join-Path $fixtureRoot 'webui.json') -Encoding UTF8
    $c=[pscustomobject]@{Profile=[pscustomobject]@{ConfigDir=$fixtureRoot};Root=$fixtureRoot}
    $quick=Get-UnnamekoLoginSession $c -QuickLogin -Account '3876695839'
    Assert ($quick.Online -and $quick.QuickLogin -and $script:requests[-1] -like '*/SetQuickLogin') 'quick login is tried before any QR refresh'
    $script:requests=@(); $script:quickOk=$false
    $script:passwordResponse=[pscustomobject]@{code=0;data=[pscustomobject]@{needCaptcha=$true;proofWaterUrl='http://fixture/captcha'}}
    $challenge=Get-UnnamekoLoginSession $c -QuickLogin -Account '3876695839' -PasswordLogin
    Assert ($challenge.NeedCaptcha -and -not $challenge.Online -and $challenge.Message -match '验证码') 'captcha challenge is surfaced instead of being reported as success'
    $script:requests=@(); $script:passwordResponse=[pscustomobject]@{code=0;data=$null}
    $password=Get-UnnamekoLoginSession $c -PasswordLogin
    Assert ($password.Online -and $password.PasswordLogin -and $script:requests[-1] -like '*/PasswordLogin') 'password fallback can restore a logged-out session'
}
# Offline auto-recovery policy: rebuild the session first, then try the password,
# then keep alternating with a growing interval.
& {
    $tokens=$null; $parseErrors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'qqbot_watchdog.ps1'),[ref]$tokens,[ref]$parseErrors)
    $fn=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Get-NapcatReloginAction'},$true)
    . ([scriptblock]::Create($fn.Extent.Text))
    $now=[datetime]'2026-10-20T12:00:00'
    $base=@{Offline=$true;LoginServiceReady=$true;Now=$now;DownSince=$now.AddSeconds(-200);AfterSec=90;IntervalSec=300}
    Assert ((Get-NapcatReloginAction @base -LastActionAt $null) -eq 'login') 'first confirmed outage tries scan-free login before any restart'
    Assert ((Get-NapcatReloginAction @base -LastActionAt $null -NoAutoRelogin) -eq 'none') 'switch disables automatic re-login'
    Assert ((Get-NapcatReloginAction @base -LastActionAt $null -Offline $false) -eq 'none') 'an online account is left alone'
    Assert ((Get-NapcatReloginAction @base -LastActionAt $null -LoginServiceReady $false) -eq 'none') 'an unreachable login service is not acted on'
    Assert ((Get-NapcatReloginAction @base -LastActionAt $now.AddSeconds(-120)) -eq 'none') 'recovery attempts are rate limited'
    Assert ((Get-NapcatReloginAction @base -LastActionAt $now.AddSeconds(-400) -LastAction 'login') -eq 'restart') 'a failed scan-free login is followed by one session rebuild'
    Assert ((Get-NapcatReloginAction @base -LastActionAt $now.AddSeconds(-400) -LastAction 'restart') -eq 'login') 'after a rebuild the next attempt is scan-free login again'
    Assert ((Get-NapcatReloginAction @base -LastActionAt $now.AddSeconds(-400) -HoldUntil $now.AddMinutes(10)) -eq 'none') 'a captcha hold pauses recovery'
    Assert ((Get-NapcatReloginAction @base -DownSince $now.AddSeconds(-30) -LastActionAt $null) -eq 'none') 'short outages wait out the grace period'
}
# A confirmed outage tries scan-free login, then alternates with a session rebuild.
& {
    $tokens=$null; $errors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'qqbot_watchdog.ps1'),[ref]$tokens,[ref]$errors)
    foreach ($name in @('Get-NapcatReloginAction','Invoke-CheckOnce')) {
        $fn=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$true)
        . ([scriptblock]::Create($fn.Extent.Text))
    }
    $script:logins=0; $script:restarts=0; $script:alerts=0; $script:starts=0
    $Root=$root; $Port=3001; $HttpPort=3000; $NoNapcat=$false; $NoAutoRelogin=$false; $DryRun=$false
    $ReloginAfterSec=90; $ReloginIntervalSec=300; $StartupGraceSec=150; $SkipStrayCleanup=$false
    $script:LoginDownSince=(Get-Date).AddSeconds(-200); $script:LoggedOfflineWarning=$false; $script:LastReloginAt=$null
    $script:ReloginAttempts=0; $script:LastReloginAction=''; $script:ReloginHoldUntil=$null
    $script:ReloginInterval=$ReloginIntervalSec; $script:LoginRestartGraceUntil=$null
    $script:LastHealthWrite=(Get-Date).AddSeconds(1); $script:NapcatDownSince=$null; $script:LoginApiSession=$null
    $script:LoginContext=[pscustomobject]@{Root=$root}
    function Read-PidFile { 123 }
    function Test-ProcessAlive { $true }
    function Test-PortListening { $true }
    function Get-LoginState { param([int]$HttpPort=3000) $false }
    function Get-UnnamekoLoginSession {
        param($Context,$Session,[switch]$RequestQr,[switch]$Restart,[switch]$QuickLogin,[switch]$PasswordLogin,[string]$Account)
        if ($Restart) {
            $script:restarts++
            return [pscustomobject]@{Online=$false;Restarted=$true;Message='fixture restart';NeedCaptcha=$false;NeedNewDevice=$false}
        }
        if ($QuickLogin -or $PasswordLogin) { $script:logins++ }
        [pscustomobject]@{Online=$false;Restarted=$false;Message='fixture quick login failed';NeedCaptcha=$false;NeedNewDevice=$false}
    }
    function Update-UnnamekoLoginAlert { $script:alerts++ }
    function Get-StrayBot { @() }
    function Start-Napcat { $script:starts++ }
    function Resolve-QuickLoginAccount { '3876695839' }
    function Write-WLog { }
    Invoke-CheckOnce
    Assert ($script:logins -eq 1 -and $script:restarts -eq 0) 'offline recovery first probes scan-free login without restarting anything'
    # A later round (interval elapsed) rebuilds the login session once.
    $script:LastReloginAt=(Get-Date).AddSeconds(-2000)
    Invoke-CheckOnce
    Assert ($script:restarts -eq 1 -and $null -ne $script:LoginRestartGraceUntil) 'failed scan-free login is followed by one session rebuild'
}
Write-Output "PASS: $script:passed assertions; PowerShell $($PSVersionTable.PSVersion)"
