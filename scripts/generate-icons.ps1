# Generates the 1024x1024 source PNG for the Allice app icon.
#
# There is no ImageMagick/Pillow on this machine, so the placeholder mark is drawn
# with System.Drawing (Windows PowerShell 5.1). Replace `assets/icon-source.png`
# with the real brand artwork and re-run:
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/generate-icons.ps1
#   pnpm tauri icon assets/icon-source.png -o assets/icons
#
# Tauri needs at least 32x32.png, 128x128.png and icon.ico; the CLI emits those
# plus the Windows Store logo set. It also creates android/ and ios/ folders —
# this project is desktop-only, so they are removed after generation.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Drawing

$repoRoot = Split-Path -Parent $PSScriptRoot
$outFile = Join-Path $repoRoot 'assets/icon-source.png'
$size = 1024

New-Item -ItemType Directory -Force -Path (Split-Path -Parent $outFile) | Out-Null

$bitmap = New-Object System.Drawing.Bitmap($size, $size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)

try {
  $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
  $graphics.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
  $graphics.Clear([System.Drawing.Color]::Transparent)

  # Rounded-square background (Windows tile silhouette).
  $radius = 232
  $diameter = $radius * 2
  $background = New-Object System.Drawing.Drawing2D.GraphicsPath
  $background.AddArc(0, 0, $diameter, $diameter, 180, 90)
  $background.AddArc($size - $diameter - 1, 0, $diameter, $diameter, 270, 90)
  $background.AddArc($size - $diameter - 1, $size - $diameter - 1, $diameter, $diameter, 0, 90)
  $background.AddArc(0, $size - $diameter - 1, $diameter, $diameter, 90, 90)
  $background.CloseFigure()

  $gradient = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
    (New-Object System.Drawing.Point(0, 0)),
    (New-Object System.Drawing.Point($size, $size)),
    [System.Drawing.Color]::FromArgb(255, 124, 108, 255),
    [System.Drawing.Color]::FromArgb(255, 42, 160, 255))
  $graphics.FillPath($gradient, $background)

  # Letter "A" drawn as round-capped strokes so it stays legible at 32x32.
  $stroke = New-Object System.Drawing.Pen([System.Drawing.Color]::White, 92)
  $stroke.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
  $stroke.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
  $stroke.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
  $graphics.DrawLines($stroke, @(
    (New-Object System.Drawing.PointF(332, 748)),
    (New-Object System.Drawing.PointF(512, 300)),
    (New-Object System.Drawing.PointF(692, 748))
  ))

  $crossbar = New-Object System.Drawing.Pen([System.Drawing.Color]::White, 78)
  $crossbar.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
  $crossbar.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
  $graphics.DrawLine($crossbar, 404, 624, 620, 624)
}
finally {
  $graphics.Dispose()
}

try {
  $bitmap.Save($outFile, [System.Drawing.Imaging.ImageFormat]::Png)
}
finally {
  $bitmap.Dispose()
}

Write-Output "wrote $outFile"
