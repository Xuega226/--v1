# Native login window. No browser, file association, or terminal font is required.
[CmdletBinding()]
param([string]$Root='', [string]$Profile='',
    [string]$Source='', [string]$PreviewPath='', [switch]$Automatic,
    [ValidateSet('','offline','unavailable')][string]$NotifyKind='')
$ErrorActionPreference='Stop'
$mutex=$null; $owns=$false; $focusEvent=$null; $probe=$null; $timer=$null
$notifyIcon=$null; $notifyEvents=@{}
try {
    if (-not $Root) { $Root=Split-Path -Parent $PSScriptRoot }
    Import-Module (Join-Path $Root 'module/Unnameko/Runtime.psm1') -Force -DisableNameChecking
    $context=New-UnnamekoContext -Root $Root -Profile $Profile
    if (-not $Source) { $Source=$context.Profile.QrPath }
    $name=Get-UnnamekoMutexName ($context.Root+'\'+$context.Profile.Name) 'Login'
    if (-not $PreviewPath) {
        $mutex=New-Object Threading.Mutex($false,$name)
        try { $owns=$mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owns=$true }
        if (-not $owns) {
            # A simultaneous second launch may arrive before the first window is ready.
            for ($attempt=0;$attempt -lt 40;$attempt++) {
                try {
                    $existing=[Threading.EventWaitHandle]::OpenExisting($name+'.Focus')
                    if (-not $Automatic) { $null=$existing.Set() }; $existing.Dispose()
                    if ($NotifyKind) {
                        $existing=[Threading.EventWaitHandle]::OpenExisting($name+'.Notify.'+$NotifyKind)
                        $null=$existing.Set(); $existing.Dispose()
                    }
                    break
                }
                catch [Threading.WaitHandleCannotBeOpenedException] { Start-Sleep -Milliseconds 100 }
            }
            return
        }
    }
    Add-Type -AssemblyName PresentationFramework,PresentationCore,WindowsBase
    [xml]$xaml=@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
 Title="未名子 · QQ 扫码登录" Width="480" Height="700" ResizeMode="NoResize" WindowStartupLocation="CenterScreen"
 Background="#101827" Foreground="#E8EFF7" FontFamily="Microsoft YaHei UI" UseLayoutRounding="True" SnapsToDevicePixels="True">
 <Grid Margin="28,22" TextElement.FontFamily="Microsoft YaHei UI" TextElement.Foreground="#E8EFF7">
  <Grid.RowDefinitions><RowDefinition Height="Auto"/><RowDefinition Height="Auto"/><RowDefinition Height="*"/><RowDefinition Height="Auto"/><RowDefinition Height="Auto"/></Grid.RowDefinitions>
  <StackPanel Grid.Row="0"><TextBlock Text="UNNAMEKO / QQ LOGIN" Foreground="#76DCCC" FontSize="11"/><TextBlock Text="拿起手机，扫一扫" FontSize="25" FontWeight="SemiBold" Margin="0,8,0,8"/></StackPanel>
  <TextBlock Grid.Row="1" Text="打开手机 QQ → 右上角 + → 扫一扫" FontSize="13" Foreground="#A7B5CA" Margin="0,0,0,18"/>
  <Border Grid.Row="2" Background="White" CornerRadius="12" Padding="24" HorizontalAlignment="Center" VerticalAlignment="Center" Width="384" Height="384">
   <Grid><Image x:Name="QrImage" Stretch="None" HorizontalAlignment="Center" VerticalAlignment="Center" RenderOptions.BitmapScalingMode="NearestNeighbor"/>
    <TextBlock x:Name="Placeholder" Text="正在等待二维码…" Foreground="#43516A" FontSize="16" TextWrapping="Wrap" TextAlignment="Center" VerticalAlignment="Center"/>
   </Grid>
  </Border>
  <StackPanel Grid.Row="3" Margin="0,16,0,14"><TextBlock x:Name="StatusText" Text="正在等待 NapCat 生成二维码" Foreground="#76DCCC" FontSize="14" TextWrapping="Wrap"/>
   <TextBlock x:Name="HintText" Text="二维码生成后会自动出现，无需打开文件或复制链接。" Foreground="#A7B5CA" FontSize="12" TextWrapping="Wrap" Margin="0,6,0,0"/></StackPanel>
  <Grid Grid.Row="4"><Grid.ColumnDefinitions><ColumnDefinition/><ColumnDefinition/></Grid.ColumnDefinitions>
   <Button x:Name="RefreshButton" Content="获取新二维码" Height="34" Margin="0,0,6,0" Background="#20334B" Foreground="#E8EFF7" BorderThickness="0"/>
   <Button x:Name="CloseButton" Grid.Column="1" Content="稍后登录" Height="34" Margin="6,0,0,0" Background="#20334B" Foreground="#E8EFF7" BorderThickness="0"/>
  </Grid>
 </Grid>
</Window>
'@
    $window=[Windows.Markup.XamlReader]::Load((New-Object Xml.XmlNodeReader($xaml)))
    $qrImage=$window.FindName('QrImage'); $placeholder=$window.FindName('Placeholder')
    $statusText=$window.FindName('StatusText'); $hintText=$window.FindName('HintText')
    $state=@{Stamp='';NextProbe=[datetime]::MinValue;Probe=$null;CloseAt=$null;Online=$false;
        Session=$null;NextRefresh=[datetime]::MinValue;ForceRefresh=$false;BackendMessage='';AwaitingStamp='';RequestedAt=$null}
    function Update-LoginImage {
        $info=Get-UnnamekoQrInfo -Path $Source
        if ($state.Online) { return }
        if (-not $info.Fresh -or ($state.AwaitingStamp -and $info.Stamp -eq $state.AwaitingStamp)) {
            $qrImage.Source=$null; $state.Stamp=''; $placeholder.Visibility='Visible'
            $placeholder.Text=if ($info.Exists) {'等待新的二维码'} else {'正在等待二维码…'}
            $statusText.Text=if ($info.Exists) {'这张二维码较旧，已暂时隐藏'} else {'正在等待 NapCat 生成二维码'}
            $hintText.Text=if ($state.BackendMessage) {$state.BackendMessage} else {'正在连接 NapCat 请求新码，无需重启或打开文件。'}
            if ($state.RequestedAt -and ((Get-Date)-$state.RequestedAt).TotalSeconds -gt 20) {
                $hintText.Text='NapCat 尚未生成新码；可回控制台按 r 重建登录会话，窗口会自动接收新码。'
            }
            return
        }
        if ($info.Stamp -eq $state.Stamp) { return }
        try {
            # CacheOption.OnLoad releases the file immediately so NapCat can replace it.
            $stream=[IO.File]::Open($Source,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::ReadWrite)
            try {
                $bitmap=New-Object Windows.Media.Imaging.BitmapImage
                $bitmap.BeginInit(); $bitmap.CacheOption='OnLoad'; $bitmap.StreamSource=$stream; $bitmap.EndInit(); $bitmap.Freeze()
            } finally { $stream.Dispose() }
            $factor=[Math]::Max(1,[Math]::Floor(328/[Math]::Max($bitmap.PixelWidth,$bitmap.PixelHeight)))
            # Integer scaling preserves sharp QR modules; white padding supplies a quiet zone.
            $qrImage.Stretch='Fill'; $qrImage.Width=$bitmap.PixelWidth*$factor; $qrImage.Height=$bitmap.PixelHeight*$factor
            if ($qrImage.Width -gt 328 -or $qrImage.Height -gt 328) { $qrImage.Width=328; $qrImage.Height=328; $qrImage.Stretch='Uniform' }
            $qrImage.Source=$bitmap; $placeholder.Visibility='Collapsed'; $state.Stamp=$info.Stamp
            $state.AwaitingStamp=''; $state.RequestedAt=$null
            $statusText.Text='请扫码，并在手机上确认登录'
            $hintText.Text='二维码会跟随 NapCat 自动更新；登录成功后此窗口自动关闭。'
        } catch {
            $qrImage.Source=$null; $placeholder.Visibility='Visible'; $placeholder.Text='二维码正在更新…'; $state.Stamp=''
        }
    }
    $window.FindName('RefreshButton').Add_Click({
        $state.ForceRefresh=$true; $state.NextProbe=[datetime]::MinValue
        $hintText.Text='正在请求新的二维码…'
    })
    $window.FindName('CloseButton').Add_Click({$window.Close()})
    $window.Add_KeyDown({param($sender,$eventArgs) if ($eventArgs.Key -eq 'Escape') {$window.Close()}})
    Update-LoginImage
    if ($PreviewPath) {
        # Offline visual test: render the same WPF tree, without a live login/probe.
        $content=$window.Content; $window.Content=$null
        $surface=New-Object Windows.Controls.Border
        $surface.Background=[Windows.Media.BrushConverter]::new().ConvertFromString('#101827'); $surface.Child=$content
        $surface.Measure((New-Object Windows.Size(464,661))); $surface.Arrange((New-Object Windows.Rect(0,0,464,661))); $surface.UpdateLayout()
        $render=New-Object Windows.Media.Imaging.RenderTargetBitmap(464,661,96,96,[Windows.Media.PixelFormats]::Pbgra32)
        $render.Render($surface)
        $encoder=New-Object Windows.Media.Imaging.PngBitmapEncoder
        $encoder.Frames.Add([Windows.Media.Imaging.BitmapFrame]::Create($render))
        $file=[IO.File]::Create($PreviewPath); try {$encoder.Save($file)} finally {$file.Dispose()}
        return
    }
    $window.Add_ContentRendered({
        if (-not $script:focusEvent) {
            foreach ($kind in @('offline','unavailable')) {
                $notifyEvents[$kind]=New-Object Threading.EventWaitHandle($false,[Threading.EventResetMode]::AutoReset,($name+'.Notify.'+$kind))
            }
            $script:focusEvent=New-Object Threading.EventWaitHandle($false,[Threading.EventResetMode]::AutoReset,($name+'.Focus'))
            if ($NotifyKind) { Show-LoginNotification $NotifyKind }
        }
    })
    function Show-LoginNotification([string]$Kind) {
        try {
            if (-not $script:notifyIcon) {
                Add-Type -AssemblyName System.Windows.Forms,System.Drawing
                $script:notifyIcon=New-Object Windows.Forms.NotifyIcon
                $script:notifyIcon.Icon=[Drawing.SystemIcons]::Information
                $script:notifyIcon.Text='未名子 QQBot'; $script:notifyIcon.Visible=$true
                $script:notifyIcon.Add_Click({$window.WindowState='Normal'; $null=$window.Activate()})
            }
            $title=if ($Kind -eq 'offline') {'QQBot 已掉线，需要重新登录'} else {'QQBot 登录服务暂未连接'}
            $message=if ($Kind -eq 'offline') {'已打开扫码窗口，请使用手机 QQ 扫码。同一次掉线只提醒一次。'} else {'已打开登录窗口等待服务恢复。请检查 NapCat；不会反复弹出启动窗口。'}
            $script:notifyIcon.ShowBalloonTip(10000,$title,$message,[Windows.Forms.ToolTipIcon]::Info)
        } catch { $hintText.Text='系统通知不可用，请在此窗口完成登录。' }
    }
    $timer=New-Object Windows.Threading.DispatcherTimer
    $timer.Interval=[timespan]::FromMilliseconds(500)
    $timer.Add_Tick({
        try {
            if ($focusEvent -and $focusEvent.WaitOne(0)) { $window.WindowState='Normal'; $null=$window.Activate() }
            foreach ($kind in @('offline','unavailable')) {
                if ($notifyEvents.ContainsKey($kind) -and $notifyEvents[$kind].WaitOne(0)) { Show-LoginNotification $kind }
            }
            if ($state.CloseAt -and (Get-Date) -ge $state.CloseAt) { $window.Close(); return }
            Update-LoginImage
            if ($state.Probe -and $state.Probe.Handle.IsCompleted) {
                try { $answer=@($state.Probe.PowerShell.EndInvoke($state.Probe.Handle)) | Select-Object -Last 1 }
                finally { $state.Probe.PowerShell.Dispose(); $state.Probe=$null }
                $state.Session=$answer.Session; $state.BackendMessage=$answer.Message
                if ($answer.Refreshed -and -not $state.RequestedAt) { $state.RequestedAt=Get-Date }
                if ($answer.Message) { $hintText.Text=$answer.Message }
                if ($answer.Online -eq $true) {
                    $state.Online=$true; $qrImage.Source=$null; $placeholder.Visibility='Visible'; $placeholder.Text='登录成功'
                    $statusText.Text='QQ 已在线'; $hintText.Text='可以回到控制台了，这个窗口即将自动关闭。'
                    $state.CloseAt=(Get-Date).AddSeconds(2)
                }
                $delay=if ($null -eq $answer.Online -and -not $answer.Session) {15} else {3}
                $state.NextProbe=(Get-Date).AddSeconds($delay)
            }
            if (-not $state.Online -and -not $state.Probe -and (Get-Date) -ge $state.NextProbe) {
                $info=Get-UnnamekoQrInfo -Path $Source
                $waiting=(-not $info.Fresh -or ($state.AwaitingStamp -and $info.Stamp -eq $state.AwaitingStamp))
                $requestQr=$state.ForceRefresh -or ($waiting -and (Get-Date) -ge $state.NextRefresh)
                if ($requestQr) {
                    $state.NextRefresh=(Get-Date).AddSeconds(15); $state.ForceRefresh=$false
                    $state.AwaitingStamp=$info.Stamp
                    $qrImage.Source=$null; $state.Stamp=''; $placeholder.Visibility='Visible'; $placeholder.Text='正在获取新二维码…'
                }
                $ps=[PowerShell]::Create()
                $null=$ps.AddScript({param($root,$profile,$session,$requestQr)
                    Import-Module (Join-Path $root 'module/Unnameko/Runtime.psm1') -Force -DisableNameChecking
                    $context=New-UnnamekoContext -Root $root -Profile $profile
                    $answer=Get-UnnamekoLoginSession -Context $context -Session $session -RequestQr:$requestQr
                    if ($null -eq $answer.Online) {
                        . (Join-Path $root 'tools/napcat_probe.ps1')
                        $answer.Online=(Get-NapcatLoginInfo -WsUrl $context.WsUrl -TimeoutMs 1000).Online
                    }
                    $answer
                }).AddArgument($Root).AddArgument($context.Profile.Name).AddArgument($state.Session).AddArgument($requestQr)
                $state.Probe=[pscustomobject]@{PowerShell=$ps;Handle=$ps.BeginInvoke()}
            }
        } catch { $hintText.Text='登录状态暂时无法确认，二维码仍会自动更新。' }
    })
    $timer.Start()
    $null=$window.ShowDialog()
} catch {
    $logDir=Join-Path $Root 'tools/logs'
    $null=New-Item -ItemType Directory -Force -Path $logDir
    Add-Content -LiteralPath (Join-Path $logDir 'login-window.log') -Value ("{0:o} {1}" -f (Get-Date),$_) -Encoding UTF8
    if ($PreviewPath) { throw }
} finally {
    if ($timer) {$timer.Stop()}
    if ($state -and $state.Probe) {$state.Probe.PowerShell.Stop();$state.Probe.PowerShell.Dispose()}
    if ($focusEvent) {$focusEvent.Dispose()}
    foreach ($event in $notifyEvents.Values) { $event.Dispose() }
    if ($notifyIcon) { $notifyIcon.Visible=$false; $notifyIcon.Dispose() }
    if ($mutex) {if ($owns) {$mutex.ReleaseMutex()};$mutex.Dispose()}
}
