# show_qr.ps1 - render NapCat's login QR code as console art.
#
# Why this exists: NapCat only writes the QR to cache\qrcode.png and prints a URL,
# so logging in meant opening a file manager and finding the image.
#
# Three styles, because terminals differ. The default is the one that cannot be
# broken by the environment:
#
#   Ascii (default) - two characters per pixel ("##" / "  "). No colour, no special
#                     glyphs, so it renders in any font at any colour depth. It is
#                     twice as wide on screen, hence the smaller default Width.
#   Space           - one pixel per cell drawn as a space with a truecolor
#                     BACKGROUND. Compact and safe (a space exists in every font at
#                     exactly one cell width) but needs truecolor support.
#   HalfBlock       - two pixels per cell via "▀" (upper pixel as foreground, lower
#                     as background). Densest, but U+2580 is missing from many
#                     monospace fonts (Consolas among them): Windows then font-links
#                     it from a proportional font, the grid shears, and the screen
#                     fills with "?" blocks. Observed in practice, so it is opt-in.
#
# Sizing: the login code is a 41x41 module grid. Width 73 with the Ascii style puts
# ~1.7 render pixels on each module; go wider if scanning is unreliable.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\tools\show_qr.ps1
#   powershell -ExecutionPolicy Bypass -File .\tools\show_qr.ps1 -Open
#   powershell -ExecutionPolicy Bypass -File .\tools\show_qr.ps1 -Style Space -Width 121

[CmdletBinding()]
param(
    [string]$Source = "F:\NapCat.Shell\cache\qrcode.png",
    [ValidateSet('Space', 'Ascii', 'HalfBlock')]
    [string]$Style = 'Ascii',
    [int]$Width = 73,
    [int]$QuietZone = 0,
    [switch]$NoClear,
    [switch]$Wait,
    [switch]$PassThru,
    [switch]$Open,
    [int]$Port = 3001
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing

if (-not (Test-Path -LiteralPath $Source)) {
    Write-Host "找不到二维码文件：$Source" -ForegroundColor Red
    Write-Host "先启动 NapCat（unnameko start qqbot），等它生成二维码后再试。" -ForegroundColor Yellow
    exit 1
}

# Cell counts differ per style: HalfBlock packs two pixel rows into one text row,
# the others use one text row per pixel row.
$rows = if ($Style -eq 'HalfBlock') { [int]($Width / 2) } else { $Width }
$escape = [char]27

$image = [System.Drawing.Image]::FromFile((Resolve-Path -LiteralPath $Source).Path)
try {
    # NapCat's PNG carries its own white margin. Keeping that AND adding a quiet zone
    # both wastes width and pushes the code off centre, so the useful content is
    # located first and then re-margined uniformly.
    $probe = New-Object System.Drawing.Bitmap($image.Width, $image.Height, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
    $probeGraphics = [System.Drawing.Graphics]::FromImage($probe)
    try {
        $probeGraphics.Clear([System.Drawing.Color]::White)
        $probeGraphics.DrawImage($image, 0, 0, $image.Width, $image.Height)
    } finally {
        $probeGraphics.Dispose()
    }
    $minX = $image.Width; $minY = $image.Height; $maxX = -1; $maxY = -1
    for ($py = 0; $py -lt $probe.Height; $py++) {
        for ($px = 0; $px -lt $probe.Width; $px++) {
            if ($probe.GetPixel($px, $py).R -lt 128) {
                if ($px -lt $minX) { $minX = $px }
                if ($px -gt $maxX) { $maxX = $px }
                if ($py -lt $minY) { $minY = $py }
                if ($py -gt $maxY) { $maxY = $py }
            }
        }
    }
    $probe.Dispose()
    if ($maxX -lt 0) {
        Write-Host "二维码图片里找不到内容（整张是白的？）：$Source" -ForegroundColor Red
        exit 1
    }
    $contentWidth = $maxX - $minX + 1
    $contentHeight = $maxY - $minY + 1

    # Square canvas with a uniform quiet zone: a QR needs the white margin to scan.
    $quiet = if ($QuietZone -gt 0) { $QuietZone } else { [Math]::Max(3, [int][Math]::Round($Width * 0.08)) }
    $inner = $Width - (2 * $quiet)
    $canvas = New-Object System.Drawing.Bitmap($Width, $Width, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
    $graphics = [System.Drawing.Graphics]::FromImage($canvas)
    try {
        $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::NearestNeighbor
        $graphics.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::Half
        $graphics.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighSpeed
        $graphics.Clear([System.Drawing.Color]::White)
        $graphics.DrawImage(
            $image,
            (New-Object System.Drawing.Rectangle($quiet, $quiet, $inner, $inner)),
            (New-Object System.Drawing.Rectangle($minX, $minY, $contentWidth, $contentHeight)),
            [System.Drawing.GraphicsUnit]::Pixel
        )
    } finally {
        $graphics.Dispose()
    }

    # PassThru never clears: the caller owns the screen and composes our output.
    if (-not $NoClear -and -not $PassThru) { try { Clear-Host } catch { } }

    if ($Open) {
        # Most reliable path: let the default image viewer show the PNG. No font,
        # no colour codes, no cell grid - a phone can always scan this.
        try {
            Start-Process -FilePath (Resolve-Path -LiteralPath $Source).Path | Out-Null
            Write-Host ""
            Write-Host "  已用系统图片查看器打开二维码，直接用手机扫那个窗口即可。" -ForegroundColor Green
            Write-Host ("  文件：{0}" -f (Resolve-Path -LiteralPath $Source).Path) -ForegroundColor DarkGray
        } catch {
            Write-Host ("  打开图片失败：{0}" -f $_.Exception.Message) -ForegroundColor Red
        }
        Write-Host ""
    }

    if (-not $PassThru) {
        Write-Host ""
        Write-Host "  ===== 用手机 QQ 扫描下面的二维码登录 =====" -ForegroundColor Cyan
        Write-Host ("  （渲染样式：{0}；扫不出来就试 -Style Ascii）" -f $Style) -ForegroundColor DarkGray
        Write-Host ""
    }

    for ($y = 0; $y -lt $rows; $y++) {
        $line = New-Object System.Text.StringBuilder
        for ($x = 0; $x -lt $Width; $x++) {
            $top = $canvas.GetPixel($x, [Math]::Min($y * $(if ($Style -eq 'HalfBlock') { 2 } else { 1 }), $Width - 1))
            $topBlack = ($top.R -lt 128)

            if ($Style -eq 'Ascii') {
                [void]$line.Append($(if ($topBlack) { "##" } else { "  " }))
                continue
            }

            if ($Style -eq 'HalfBlock') {
                $bottom = $canvas.GetPixel($x, [Math]::Min($y * 2 + 1, $Width - 1))
                $bottomBlack = ($bottom.R -lt 128)
                $fg = if ($topBlack) { 0 } else { 255 }
                $bg = if ($bottomBlack) { 0 } else { 255 }
                [void]$line.Append(
                    $escape.ToString() + "[38;2;$fg;$fg;$fg" + "m" +
                    $escape.ToString() + "[48;2;$bg;$bg;$bg" + "m" + [char]0x2580
                )
                continue
            }

            # Space style: the colour IS the pixel, and the glyph is a space so the
            # cell width can never disagree with the font.
            $v = if ($topBlack) { 0 } else { 255 }
            [void]$line.Append($escape.ToString() + "[48;2;$v;$v;$v" + "m" + " ")
        }
        if ($Style -ne 'Ascii') { [void]$line.Append($escape.ToString() + "[0m") }

        # -PassThru emits the artwork as data so callers (e.g. the CLI module) can
        # compose it with their own prompt instead of watching it scroll by.
        if ($PassThru) {
            Write-Output ($line.ToString())
        } else {
            Write-Host ("  " + $line.ToString())
        }
    }

    if (-not $PassThru) {
        Write-Host ""
        Write-Host "  二维码文件：$Source" -ForegroundColor DarkGray
        Write-Host "  扫不出来时：调大 -Width（每模块像素更多）、试 -Style Ascii，或用下面的链接" -ForegroundColor DarkGray
    }
} finally {
    $image.Dispose()
    if ($canvas) { $canvas.Dispose() }
}

# NapCat prints the same code as a URL; it is a useful fallback when the terminal
# font mangles the block characters.
$logPath = "F:\agent_unnameko\tools\logs\napcat_launcher.out.log"
if (Test-Path -LiteralPath $logPath) {
    $url = Select-String -Path $logPath -Pattern 'https://txz\.qq\.com/\S+' -Encoding UTF8 |
        Select-Object -Last 1
    if ($url) {
        if ($PassThru) {
            Write-Output ("链接：" + $url.Matches[0].Value)
        } else {
            Write-Host ("  备用链接：{0}" -f $url.Matches[0].Value) -ForegroundColor DarkGray
        }
    }
}

if ($Wait -and -not $PassThru) {
    Write-Host ""
    Write-Host "  正在等待扫码结果..." -ForegroundColor Yellow
    # Account state comes from the shared websocket probe. The old
    # http://127.0.0.1:3000/get_status call always failed against this NapCat setup,
    # so a successful scan was never detected and this loop span forever.
    $probe = Join-Path $PSScriptRoot "napcat_probe.ps1"
    if (Test-Path -LiteralPath $probe) { . $probe }
    $consecutiveErrors = 0
    while ($true) {
        Start-Sleep -Seconds 3
        if (-not (Get-Command Get-NapcatAccountState -ErrorAction SilentlyContinue)) {
            Write-Host "  找不到 tools\napcat_probe.ps1，无法确认登录状态。" -ForegroundColor Red
            break
        }
        $state = Get-NapcatAccountState -Port $Port -TimeoutMs 4000
        if ($state -eq $true) {
            Write-Host "  已登录成功。" -ForegroundColor Green
            break
        }
        if ($null -eq $state) {
            $consecutiveErrors++
            if ($consecutiveErrors -ge 3) {
                Write-Host "  连续问不到 NapCat（$Port 没回话），停止等待。登录后可用 unnameko status 确认。" -ForegroundColor Red
                break
            }
        } else {
            $consecutiveErrors = 0
        }
        Write-Host "  还没扫到，继续等待..." -ForegroundColor DarkGray
    }
}
