# Generates the tray icon family under assets/icons/.
#
# Five 32x32 PNGs, one per thing the tray can be showing:
#
#   tray-camera-32x32.png     the camera is held (a still, a clip or a watch) - GR-027
#   tray-listening-32x32.png  a turn is capturing the utterance
#   tray-thinking-32x32.png   the model is working on the turn
#   tray-speaking-32x32.png   the reply is being voiced
#   tray-pending-32x32.png    a confirmation is waiting for the person (/control/pending)
#
# They are *generated* rather than hand-drawn so the shape can be adjusted in one place, exactly
# like the app icon in generate-icons.ps1, and so the four state variants cannot drift apart.
#
# Two constraints come from how the shell embeds them:
#
#   * `tauri::include_image!` decodes the PNG at COMPILE time and **panics unless it is 8-bit RGBA**
#     (colour type 6), so the bitmap is Format32bppArgb and saved as PNG with no palette step;
#   * the tray slot is 32x32 - `tauri-codegen` stores it as raw pixels in the executable, so a
#     larger file would only bloat the binary and then be downscaled by Windows anyway.
#
# `tray.rs`'s tests read the files back and assert both properties, so a bad regeneration fails
# `cargo test` instead of panicking the build.
#
# Run it after changing the drawing:
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/generate-tray-icon.ps1
#
# `pnpm tauri icon` cannot be used here: it regenerates the whole app-icon set into an output
# folder, and these are variants that must land beside it under fixed names.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Drawing

$repoRoot = Split-Path -Parent $PSScriptRoot
$outDir = Join-Path $repoRoot 'assets/icons'
$size = 32

# The app icon's own blue (measured from `icon.png`: 91,129,255). The state variants reuse it as a
# tile, so the tray keeps one identity and only the glyph says what the shell is doing - a tray
# that changed colour as well would read as a different product in every state.
$brand = [System.Drawing.Color]::FromArgb(255, 91, 129, 255)
# The camera variant keeps its own white-bodied look: it is not a shell state but an indicator
# that hardware is in use, and a white body with a near-black outline is the shape that has always
# read on both the light and the dark taskbar.
$ink = [System.Drawing.Color]::FromArgb(255, 26, 26, 26)
$paper = [System.Drawing.Color]::White
# A waiting confirmation is the one state that needs the person, so it is the one glyph that is not
# white. Bright amber stays legible on the blue tile.
$amber = [System.Drawing.Color]::FromArgb(255, 255, 205, 90)

New-Item -ItemType Directory -Force -Path $outDir | Out-Null

function New-TrayCanvas {
  $bitmap = New-Object System.Drawing.Bitmap($size, $size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
  $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
  $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
  $graphics.CompositingQuality = [System.Drawing.Drawing2D.CompositingQuality]::HighQuality
  $graphics.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
  $graphics.Clear([System.Drawing.Color]::Transparent)
  return @{ Bitmap = $bitmap; Graphics = $graphics }
}

# A rounded rectangle as a GraphicsPath, so the tile can be filled and the camera body outlined
# with the same shape.
function New-RoundedRect {
  param(
    [single]$Left,
    [single]$Top,
    [single]$Right,
    [single]$Bottom,
    [single]$Radius
  )
  $path = New-Object System.Drawing.Drawing2D.GraphicsPath
  $diameter = $Radius * 2
  $path.AddArc($Left, $Top, $diameter, $diameter, 180, 90)
  $path.AddArc($Right - $diameter, $Top, $diameter, $diameter, 270, 90)
  $path.AddArc($Right - $diameter, $Bottom - $diameter, $diameter, $diameter, 0, 90)
  $path.AddArc($Left, $Bottom - $diameter, $diameter, $diameter, 90, 90)
  $path.CloseFigure()
  return $path
}

# The blue tile every shell state sits on, 2,2 -> 30,30 with an 8px corner radius: the same
# silhouette as the app icon, large enough that a 6px glyph still reads when Windows draws the
# tray at 16px.
function Add-BrandTile {
  param([System.Drawing.Graphics]$Graphics)
  $tile = New-RoundedRect 2 2 30 30 8
  $brush = New-Object System.Drawing.SolidBrush($brand)
  $Graphics.FillPath($brush, $tile)
}

# Listening: a microphone - capsule, cradle, stem and base.
function Add-MicrophoneGlyph {
  param([System.Drawing.Graphics]$Graphics)
  $glyph = New-Object System.Drawing.SolidBrush($paper)
  $capsule = New-RoundedRect 13 6 19 17 3
  $Graphics.FillPath($glyph, $capsule)

  $pen = New-Object System.Drawing.Pen($paper, 2)
  $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
  $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
  # The cradle: the bottom half of an ellipse, opening upward around the capsule.
  $Graphics.DrawArc($pen, [single]9.5, [single]13, [single]13, [single]10, 0, 180)
  $Graphics.DrawLine($pen, [single]16, [single]23, [single]16, [single]26)
  $Graphics.DrawLine($pen, [single]12, [single]26, [single]20, [single]26)
}

# Thinking: an ellipsis. Three dots read as "working on it" at any size and stay distinct from the
# speaker's curved waves, which is the only other glyph that could be mistaken for them.
function Add-ThinkingGlyph {
  param([System.Drawing.Graphics]$Graphics)
  $glyph = New-Object System.Drawing.SolidBrush($paper)
  foreach ($x in @(11, 16, 21)) {
    $Graphics.FillEllipse($glyph, [single]($x - 2.3), [single]13.7, [single]4.6, [single]4.6)
  }
}

# Speaking: a speaker cone with two sound waves.
function Add-SpeakingGlyph {
  param([System.Drawing.Graphics]$Graphics)
  $glyph = New-Object System.Drawing.SolidBrush($paper)
  $cone = @(
    (New-Object System.Drawing.PointF(8, 13)),
    (New-Object System.Drawing.PointF(12, 13)),
    (New-Object System.Drawing.PointF(17, 8.5)),
    (New-Object System.Drawing.PointF(17, 23.5)),
    (New-Object System.Drawing.PointF(12, 19)),
    (New-Object System.Drawing.PointF(8, 19))
  )
  $Graphics.FillPolygon($glyph, $cone)

  $pen = New-Object System.Drawing.Pen($paper, 2)
  $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
  $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
  # Two arcs opening rightward, drawn only over their right-hand 110 degrees.
  $Graphics.DrawArc($pen, [single]13.5, [single]11.5, [single]8, [single]9, -55, 110)
  $Graphics.DrawArc($pen, [single]13.5, [single]8, [single]13, [single]16, -55, 110)
}

# Confirmation pending: an exclamation mark, the one glyph in amber. It is the only state that is
# asking the person for something, so it is the only one allowed to shout.
function Add-PendingGlyph {
  param([System.Drawing.Graphics]$Graphics)
  $glyph = New-Object System.Drawing.SolidBrush($amber)
  $bar = New-RoundedRect 14.4 6.5 17.6 18.5 1.6
  $Graphics.FillPath($glyph, $bar)
  $Graphics.FillEllipse($glyph, [single]14.2, [single]20.8, [single]3.6, [single]3.6)
}

# The camera variant, unchanged from the version node 5.1 shipped (GR-027): a white camera body
# with a red recording dot, so it never looks like one of the shell's own states.
function Add-CameraGlyph {
  param([System.Drawing.Graphics]$Graphics)
  $outline = New-Object System.Drawing.Pen($ink, 1.6)
  $outline.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round

  # Camera body: rounded rectangle 4,10 -> 28,26 (a 3px corner radius, i.e. the 6px arc box the
  # original drawing used).
  $body = New-RoundedRect 4 10 28 26 3
  $paperBrush = New-Object System.Drawing.SolidBrush($paper)
  $Graphics.FillPath($paperBrush, $body)
  $Graphics.DrawPath($outline, $body)

  # Viewfinder bump on the shoulder, so the glyph is a camera and not a suitcase.
  $bump = @(
    (New-Object System.Drawing.PointF(10, 10)),
    (New-Object System.Drawing.PointF(12, 6)),
    (New-Object System.Drawing.PointF(19, 6)),
    (New-Object System.Drawing.PointF(21, 10))
  )
  $Graphics.FillPolygon($paperBrush, $bump)
  $Graphics.DrawLines($outline, $bump)

  # Lens: an ink ring around a paper centre (a solid disc would read as a blob at 16px).
  $lens = New-Object System.Drawing.Pen($ink, 2.6)
  $Graphics.DrawEllipse($lens, 11, 13, 10, 10)
  $Graphics.FillEllipse((New-Object System.Drawing.SolidBrush($ink)), 14.5, 16.5, 3, 3)

  # Recording dot: the state the icon exists for. Drawn last so nothing covers it.
  $red = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 214, 40, 40))
  $Graphics.FillEllipse($red, 22, 4, 7, 7)
  $edge = New-Object System.Drawing.Pen($paper, 1.2)
  $Graphics.DrawEllipse($edge, 22, 4, 7, 7)
}

$variants = @(
  @{ File = 'tray-camera-32x32.png'; Glyph = 'Camera' },
  @{ File = 'tray-listening-32x32.png'; Glyph = 'Microphone' },
  @{ File = 'tray-thinking-32x32.png'; Glyph = 'Thinking' },
  @{ File = 'tray-speaking-32x32.png'; Glyph = 'Speaking' },
  @{ File = 'tray-pending-32x32.png'; Glyph = 'Pending' }
)

foreach ($variant in $variants) {
  $canvas = New-TrayCanvas
  try {
    if ($variant.Glyph -ne 'Camera') {
      Add-BrandTile $canvas.Graphics
    }
    switch ($variant.Glyph) {
      'Camera' { Add-CameraGlyph $canvas.Graphics }
      'Microphone' { Add-MicrophoneGlyph $canvas.Graphics }
      'Thinking' { Add-ThinkingGlyph $canvas.Graphics }
      'Speaking' { Add-SpeakingGlyph $canvas.Graphics }
      'Pending' { Add-PendingGlyph $canvas.Graphics }
      default { throw "no drawing for $($variant.Glyph)" }
    }
    $target = Join-Path $outDir $variant.File
    $canvas.Bitmap.Save($target, [System.Drawing.Imaging.ImageFormat]::Png)
    Write-Output "wrote $target"
  }
  finally {
    $canvas.Graphics.Dispose()
    $canvas.Bitmap.Dispose()
  }
}
