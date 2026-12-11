# make_icon.ps1 - build a multi-size Windows .ico from a PNG.
#
# Why a generator instead of a checked-in binary: the pet artwork already exists
# as Assets\unnameko.png and is the natural icon source. Embedding PNG frames
# directly (Vista+ supports PNG-compressed icon frames) keeps a 1254px original
# from turning into a multi-megabyte icon file.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\tools\make_icon.ps1
#   powershell -ExecutionPolicy Bypass -File .\tools\make_icon.ps1 -Source <png> -Destination <ico>

[CmdletBinding()]
param(
    [string]$Source = "",
    [string]$Destination = "",
    [int[]]$Sizes = @(256, 128, 64, 48, 32, 16)
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($Source)) {
    $Source = Join-Path $projectRoot "desktop_agent\Unnameko.Desktop\Assets\unnameko.png"
}
if ([string]::IsNullOrWhiteSpace($Destination)) {
    $Destination = Join-Path $projectRoot "unnameko.ico"
}

if (-not (Test-Path -LiteralPath $Source)) { throw "Source image not found: $Source" }

Add-Type -AssemblyName System.Drawing

$sourceImage = [System.Drawing.Image]::FromFile((Resolve-Path -LiteralPath $Source).Path)
$frames = New-Object System.Collections.ArrayList

try {
    foreach ($size in ($Sizes | Sort-Object -Descending)) {
        $bitmap = New-Object System.Drawing.Bitmap($size, $size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        try {
            $graphics.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
            $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
            $graphics.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
            $graphics.Clear([System.Drawing.Color]::Transparent)

            # Preserve aspect ratio and centre the artwork inside the square.
            $scale = [Math]::Min($size / $sourceImage.Width, $size / $sourceImage.Height)
            $drawWidth = [int][Math]::Round($sourceImage.Width * $scale)
            $drawHeight = [int][Math]::Round($sourceImage.Height * $scale)
            $offsetX = [int](($size - $drawWidth) / 2)
            $offsetY = [int](($size - $drawHeight) / 2)
            $graphics.DrawImage($sourceImage, $offsetX, $offsetY, $drawWidth, $drawHeight)
        } finally {
            $graphics.Dispose()
        }

        $stream = New-Object System.IO.MemoryStream
        $bitmap.Save($stream, [System.Drawing.Imaging.ImageFormat]::Png)
        [void]$frames.Add(@{ Size = $size; Bytes = $stream.ToArray() })
        $stream.Dispose()
        $bitmap.Dispose()
    }
} finally {
    $sourceImage.Dispose()
}

# ICO container: 6-byte header, one 16-byte directory entry per frame, then the
# PNG payloads. Width/height 0 means 256.
$output = New-Object System.IO.MemoryStream
$writer = New-Object System.IO.BinaryWriter($output)
try {
    $writer.Write([UInt16]0)                 # reserved
    $writer.Write([UInt16]1)                 # type: icon
    $writer.Write([UInt16]$frames.Count)

    $offset = 6 + (16 * $frames.Count)
    foreach ($frame in $frames) {
        $dimension = if ($frame.Size -ge 256) { 0 } else { $frame.Size }
        $writer.Write([Byte]$dimension)      # width
        $writer.Write([Byte]$dimension)      # height
        $writer.Write([Byte]0)               # palette colours
        $writer.Write([Byte]0)               # reserved
        $writer.Write([UInt16]1)             # colour planes
        $writer.Write([UInt16]32)            # bits per pixel
        $writer.Write([UInt32]$frame.Bytes.Length)
        $writer.Write([UInt32]$offset)
        $offset += $frame.Bytes.Length
    }
    foreach ($frame in $frames) {
        $writer.Write($frame.Bytes)
    }
    $writer.Flush()
    [System.IO.File]::WriteAllBytes($Destination, $output.ToArray())
} finally {
    $writer.Dispose()
    $output.Dispose()
}

$written = (Get-Item -LiteralPath $Destination).Length
Write-Host ("Icon written: {0}" -f $Destination)
Write-Host ("  source : {0}" -f $Source)
Write-Host ("  frames : {0}" -f (($frames | ForEach-Object { $_.Size }) -join ", "))
Write-Host ("  size   : {0:N1} KB" -f ($written / 1KB))
