# make_console_art.ps1 - render the desktop pet's artwork into ASCII/ANSI shading art.
#
# Default output is tools\console_art_shaded.txt, NOT the file the console shows: that
# one (tools\console_art.txt) holds the hand-drawn simple line art, which people edit by
# hand and which this generator must not clobber. Pass -OutFile to target it explicitly.
#
# Why pre-render at all: drawing an image with System.Drawing costs a second or two, and
# the console must not pay that on every launch, so the art is generated once into a text
# file and merely printed afterwards.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\tools\make_console_art.ps1
#   ... -Name happy -Width 48 -Style HalfBlock
#   ... -OutFile tools\console_art.txt   # replace the line art with a rendered one
#   ... -Style Ascii -Width 40          # safest: no special glyphs at all
#
# Styles:
#   Ascii     - ramp of " .:-=+*#%@" only. Renders in every font and colour depth.
#   HalfBlock - U+2580 per cell (two pixel rows per text row): twice the detail at the
#               same height, but the glyph is missing from some monospace fonts, where
#               Windows font-links it and the grid shears (see 13.1 in the docs).
#
# The subject is auto-cropped: the artwork has a large empty margin, and without the
# crop the character would shrink into the middle of the frame.

[CmdletBinding()]
param(
    [string]$Name = "neutral",
    [ValidateSet("Ascii", "HalfBlock")]
    [string]$Style = "Ascii",
    [int]$Width = 44,
    [int]$Contrast = 130,
    [string]$Source = "",
    [string]$OutFile = "",
    [string]$Root = "",
    [switch]$Quiet
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing

if ([string]::IsNullOrWhiteSpace($Root)) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = $Root.Trim().Trim('"').TrimEnd('\')

if ([string]::IsNullOrWhiteSpace($Source)) {
    $Source = Join-Path $Root "desktop_agent\Unnameko.Desktop\Assets\Expressions\$Name.png"
}
if (-not (Test-Path -LiteralPath $Source)) {
    throw "找不到立绘：$Source"
}
if ([string]::IsNullOrWhiteSpace($OutFile)) {
    # Default to a DEDICATED file, never tools\console_art.txt: that one holds the
    # hand-drawn line art the console actually shows, and running this generator with
    # default arguments must not silently overwrite it.
    $OutFile = Join-Path $Root "tools\console_art_shaded.txt"
}
if ($Width -lt 16 -or $Width -gt 160) { throw "-Width 要在 16..160 之间" }

# ── 读图 ────────────────────────────────────────────────
$image = [System.Drawing.Image]::FromFile($Source)
$bitmapSrc = New-Object System.Drawing.Bitmap($image.Width, $image.Height, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$graphics = [System.Drawing.Graphics]::FromImage($bitmapSrc)
try {
    $graphics.Clear([System.Drawing.Color]::Black)
    $graphics.DrawImage($image, 0, 0, $image.Width, $image.Height)
} finally {
    $graphics.Dispose()
    $image.Dispose()
}

# ── 自动裁出主体 ────────────────────────────────────────
# Sample the four corners for the backdrop colour, then take the bounding box of
# everything that differs from it. A tolerance keeps JPEG-ish noise and soft shadows
# from expanding the box to the whole frame.
function Get-CornerColor {
    param($Bitmap)
    $samples = @(
        $Bitmap.GetPixel(2, 2),
        $Bitmap.GetPixel($Bitmap.Width - 3, 2),
        $Bitmap.GetPixel(2, $Bitmap.Height - 3),
        $Bitmap.GetPixel($Bitmap.Width - 3, $Bitmap.Height - 3)
    )
    $r = [int](($samples | Measure-Object -Property R -Average).Average)
    $g = [int](($samples | Measure-Object -Property G -Average).Average)
    $b = [int](($samples | Measure-Object -Property B -Average).Average)
    return [System.Drawing.Color]::FromArgb($r, $g, $b)
}

$backdrop = Get-CornerColor -Bitmap $bitmapSrc
$tolerance = 46
$minX = $bitmapSrc.Width; $minY = $bitmapSrc.Height; $maxX = -1; $maxY = -1
# Step by 3: a 1254px image does not need per-pixel precision to find its subject.
for ($y = 0; $y -lt $bitmapSrc.Height; $y += 3) {
    for ($x = 0; $x -lt $bitmapSrc.Width; $x += 3) {
        $pixel = $bitmapSrc.GetPixel($x, $y)
        $diff = [Math]::Abs([int]$pixel.R - $backdrop.R) + [Math]::Abs([int]$pixel.G - $backdrop.G) + [Math]::Abs([int]$pixel.B - $backdrop.B)
        if ($diff -gt $tolerance) {
            if ($x -lt $minX) { $minX = $x }
            if ($x -gt $maxX) { $maxX = $x }
            if ($y -lt $minY) { $minY = $y }
            if ($y -gt $maxY) { $maxY = $y }
        }
    }
}
if ($maxX -lt 0) {
    # Nothing differs from the backdrop: do not crop rather than produce an empty frame.
    $minX = 0; $minY = 0; $maxX = $bitmapSrc.Width - 1; $maxY = $bitmapSrc.Height - 1
}
$cropWidth = $maxX - $minX + 1
$cropHeight = $maxY - $minY + 1

# ── 缩放到字符网格 ──────────────────────────────────────
# A character cell is roughly twice as tall as it is wide, so the sampled height is
# half the row count (Ascii) or that again halved for two-pixel block cells.
$rows = if ($Style -eq "HalfBlock") { [int][Math]::Round($Width * ($cropHeight / $cropWidth) * 0.55) } else { [int][Math]::Round($Width * ($cropHeight / $cropWidth) * 0.5) }
if ($rows -lt 6) { $rows = 6 }
$pixelHeight = if ($Style -eq "HalfBlock") { $rows * 2 } else { $rows }

$small = New-Object System.Drawing.Bitmap($Width, $pixelHeight, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
$smallGraphics = [System.Drawing.Graphics]::FromImage($small)
try {
    $smallGraphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    # Half is the pixel-centre offset (the enum has no "High"); it keeps the downscale
    # from drifting half a pixel and producing a doubled edge.
    $smallGraphics.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::Half
    $smallGraphics.Clear($backdrop)
    $smallGraphics.DrawImage(
        $bitmapSrc,
        (New-Object System.Drawing.Rectangle(0, 0, $Width, $pixelHeight)),
        (New-Object System.Drawing.Rectangle($minX, $minY, $cropWidth, $cropHeight)),
        [System.Drawing.GraphicsUnit]::Pixel
    )
} finally {
    $smallGraphics.Dispose()
    $bitmapSrc.Dispose()
}

# ── 灰度 → 字符 ─────────────────────────────────────────
function Get-Luma {
    param($Pixel)
    # Rec.601 luma: close enough for shading, and cheap.
    return (0.299 * $Pixel.R) + (0.587 * $Pixel.G) + (0.114 * $Pixel.B)
}

# The backdrop is near-white for these portraits; invert so the character is drawn in
# ink. Contrast acts as a black point: anything darker than (255 - Contrast) becomes
# full ink and the rest is stretched across the ramp. A plain multiply either washed the
# line art out or crushed it to noise depending on the image - the first attempt looked
# like static for exactly that reason.
$ramp = ' .:-=+*#%@'
$blackPoint = 255 - $Contrast
$scale = 255 / [Math]::Max(1, $Contrast)
$artLines = New-Object System.Collections.Generic.List[string]

function Get-Ink {
    # 0 = paper, 255 = full ink.
    param($Pixel)
    $value = (255 - (Get-Luma -Pixel $Pixel) - $blackPoint) * $scale
    if ($value -lt 0) { return 0 }
    if ($value -gt 255) { return 255 }
    return [int]$value
}

if ($Style -eq "HalfBlock") {
    for ($row = 0; $row -lt $rows; $row++) {
        $line = New-Object System.Text.StringBuilder
        for ($x = 0; $x -lt $Width; $x++) {
            $fg = Get-Ink -Pixel $small.GetPixel($x, $row * 2)
            $bg = Get-Ink -Pixel $small.GetPixel($x, ($row * 2) + 1)
            # Foreground = upper pixel, background = lower pixel => one glyph, two rows.
            $line.Append(("{0}[38;2;{1};{1};{1}m{0}[48;2;{2};{2};{2}m{3}" -f [char]27, $fg, $bg, [char]0x2580)) | Out-Null
        }
        $line.Append(("{0}[0m" -f [char]27)) | Out-Null
        $artLines.Add($line.ToString())
    }
} else {
    for ($row = 0; $row -lt $rows; $row++) {
        $line = New-Object System.Text.StringBuilder
        for ($x = 0; $x -lt $Width; $x++) {
            $value = Get-Ink -Pixel $small.GetPixel($x, $row)
            $index = [int][Math]::Round(($value / 255) * ($ramp.Length - 1))
            $line.Append($ramp[$index]) | Out-Null
        }
        $artLines.Add($line.ToString())
    }
}
$small.Dispose()

# Trim fully blank leading/trailing rows so the art sits flush against the frame.
while ($artLines.Count -gt 0 -and $artLines[0].Trim().Length -eq 0) { $artLines.RemoveAt(0) }
while ($artLines.Count -gt 0 -and $artLines[$artLines.Count - 1].Trim().Length -eq 0) { $artLines.RemoveAt($artLines.Count - 1) }

# ── 写出 ────────────────────────────────────────────────
$header = "未名子 · 控制台字符画（{0}，宽 {1}，{2} 行，风格 {3}）" -f $Name, $Width, $artLines.Count, $Style
$content = New-Object System.Collections.Generic.List[string]
$content.Add("# generated by tools\make_console_art.ps1 - do not edit by hand")
$content.Add("# source: $Source")
$content.Add("# generated: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')")
$content.Add("# style: $Style")
$content.Add("# header: $header")
$content.AddRange($artLines)

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllLines($OutFile, $content, $utf8NoBom)

if (-not $Quiet) {
    Write-Host ("已生成：{0}" -f $OutFile)
    Write-Host ("  来源：{0}" -f $Source)
    Write-Host ("  裁剪：{0}x{1} @ ({2},{3})  网格：{4}x{5}" -f $cropWidth, $cropHeight, $minX, $minY, $Width, $artLines.Count)
    Write-Host ""
    Write-Host $header
    foreach ($line in $artLines) { Write-Host $line }
}
