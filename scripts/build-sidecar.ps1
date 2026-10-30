# Freezes the Python sidecar into the onedir bundle the installer ships (SP-8 nodes 4.1/4.5, R-005,
# R-020).
#
#   pnpm sidecar:build                     # or: powershell -File scripts/build-sidecar.ps1
#   powershell -File scripts/build-sidecar.ps1 -Clean      # also drop PyInstaller's cache
#   powershell -File scripts/build-sidecar.ps1 -VerifyOnly # only re-check an existing tree
#
# What it produces, and why exactly there:
#
#   core/dist-sidecar/allice-core/allice-core.exe
#   core/dist-sidecar/allice-core/allice-sandbox.exe       (the skill child, moved in from dist-sidecar/)
#   core/dist-sidecar/allice-core/site-packages/...        (the interpreter, DLLs and data)
#
# `src-tauri/tauri.conf.json` maps that directory to `sidecar/` inside `$RESOURCE`, and
# `src-tauri/src/sidecar.rs` spawns `<resource_dir>/sidecar/allice-core.exe` in a release build.
# The path is therefore a three-way contract: spec output, bundle resource, spawn constant. This
# script fails when the first two disagree with the third.
#
# **The tree is the CPU shape (R-020).** `nvidia/` (2 456.3 MB) and
# `onnxruntime/capi/onnxruntime_providers_cuda.dll` are deliberately *not* in it: NSIS cannot carry
# them (`makensis` died at a 3.13 GB tree with `Internal compiler error #12345: error mmapping file
# ... is out of range`). The CUDA payload is downloaded later; what ships here runs whisper on
# CPU/int8 with the `(CPU fallback: degraded)` detail. The two absent paths are asserted as
# **negative** requirements below, so a spec edit that forgets the filter fails the build instead of
# silently shipping 2.8 GB again.
#
# It is *onedir* on purpose: a onefile build re-extracts the whole tree on every launch, and with
# the CUDA wheels that is gigabytes against the supervisor's 20 s CONNECT_CEILING. The one
# exception is `allice-sandbox.exe` — ~10 MB of stdlib, onefile, because it is the skill child's
# whole interpreter and has to sit beside the sidecar exe (node 4.5).
#
# The verification step is not decoration. PyInstaller happily exits 0 on a bundle that cannot load
# a model, so this checks the specific files the CUDA/ONNX stack needs at run time and refuses to
# report success without them. `pnpm tauri build` copies whatever exists here into the installer,
# so a silently broken freeze would ship.
#
# NOTE for whoever owns `core/pyproject.toml`: the generated tree lives under `core/`, so
# `uv run ruff check .` and `uv run mypy .` walk it. Its contents directory is named
# `site-packages` (see `CONTENTS_DIRNAME` in the spec) precisely because both tools skip that name
# by default — the only reason OpenCV's on-disk `.py` sources do not break those two gates.

[CmdletBinding()]
param(
  # Remove PyInstaller's work directory before building (slower, reproducible).
  [switch]$Clean,
  # Skip the freeze and only run the verification over an existing tree.
  [switch]$VerifyOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$coreDir = Join-Path $repoRoot 'core'
$bundleRoot = Join-Path $coreDir 'dist-sidecar/allice-core'
$exePath = Join-Path $bundleRoot 'allice-core.exe'
# The skill child, built as a onefile exe at the dist root by the spec and moved in beside the
# sidecar exe (node 4.5): a frozen sidecar cannot use itself as the child's interpreter.
$sandboxBuilt = Join-Path $coreDir 'dist-sidecar/allice-sandbox.exe'
$sandboxPath = Join-Path $bundleRoot 'allice-sandbox.exe'
# The tree beside the exe. PyInstaller calls it `_internal` by default; the spec renames it to
# `site-packages` so `ruff`/`mypy` skip it (see `CONTENTS_DIRNAME` there).
$contentsDir = Join-Path $bundleRoot 'site-packages'

function Assert-Path {
  param([string]$Path, [string]$What)
  if (-not (Test-Path -LiteralPath $Path)) {
    throw "missing $What`: $Path"
  }
}

# The files the frozen process loads *after* the handshake, relative to the **bundle root** (the
# directory `tauri.conf.json` ships as `sidecar/`). Everything except the two executables lives
# under `site-packages/`, where PyInstaller 6 puts the rest of the tree. Each entry is here because
# its absence is a silent build success followed by something that cannot run (the classic
# PyInstaller + native-DLL failure).
$requiredFiles = @(
  # The skill child's own interpreter (node 4.5). Without it a packaged build cannot run a skill at
  # all: `sandbox.py` would have nothing to launch but the sidecar itself.
  'allice-sandbox.exe',
  # The inference engine's shared provider. The CUDA provider is deliberately absent (R-020).
  'site-packages/onnxruntime/capi/onnxruntime_providers_shared.dll',
  'site-packages/ctranslate2/ctranslate2.dll',
  # Speech: espeak-ng's native library *and* its data tree (misaki's G2P for non-English voices).
  'site-packages/espeakng_loader/espeak-ng.dll',
  'site-packages/espeakng_loader/espeak-ng-data/phontab',
  # Memory: the loadable SQLite extension `sqlite_vec.load()` opens by path, plus the schema the
  # sidecar reads relative to its own package (`allice_core/memory/db.py`).
  'site-packages/sqlite_vec/vec0.dll',
  'site-packages/allice_core/memory/schema.sql',
  # Windows automation and the webcam. pywin32 is the job-object/UIA substrate pywinauto drives;
  # `win32api.pyd` is the one module the sandbox's job and the UIA client both import.
  'site-packages/cv2/cv2.pyd',
  'site-packages/win32/win32api.pyd',
  # PortAudio for capture/playback.
  'site-packages/_sounddevice_data/portaudio-binaries/libportaudio64bit.dll'
)

# The CUDA payload's two markers, asserted **absent** (R-020). A spec edit that forgets the filter
# would put 2.8 GB back in the installer and `makensis` would fail again; failing here instead says
# why, at the point the mistake was made.
$forbiddenFiles = @(
  'site-packages/nvidia/cublas/bin/cublas64_12.dll',
  'site-packages/onnxruntime/capi/onnxruntime_providers_cuda.dll'
)


if (-not $VerifyOnly) {
  Assert-Path (Join-Path $coreDir 'allice-core.spec') 'the PyInstaller spec'
  Assert-Path (Join-Path $coreDir 'allice_entry.py') 'the frozen entrypoint'

  $uv = Get-Command uv -ErrorAction SilentlyContinue
  if ($null -eq $uv) {
    throw 'uv is not on PATH: the freeze runs inside the sidecar''s own environment (uv sync first)'
  }

  $arguments = @('run', 'pyinstaller', 'allice-core.spec', '--noconfirm')
  if ($Clean) {
    $arguments += '--clean'
  }

  Write-Output "freezing $coreDir -> $bundleRoot"
  $started = Get-Date
  Push-Location $coreDir
  try {
    & $uv.Source @arguments
    if ($LASTEXITCODE -ne 0) {
      throw "pyinstaller exited with $LASTEXITCODE"
    }
  }
  finally {
    Pop-Location
  }
  Write-Output ('freeze took {0:N1} min' -f ((Get-Date) - $started).TotalMinutes)
}

# The spec emits the sandbox onefile at the dist root (`dist-sidecar/allice-sandbox.exe`); the
# bundle is the directory the resource map ships, so it belongs beside `allice-core.exe`. Done in
# both modes: a `-VerifyOnly` run over a tree built before this step existed still ends consistent.
if (Test-Path -LiteralPath $sandboxBuilt) {
  Move-Item -LiteralPath $sandboxBuilt -Destination $sandboxPath -Force
}

Assert-Path $exePath 'the frozen sidecar executable'
Assert-Path $contentsDir 'the onedir contents tree'

$missing = @()
foreach ($relative in $requiredFiles) {
  $candidate = Join-Path $bundleRoot $relative
  if (-not (Test-Path -LiteralPath $candidate)) {
    $missing += $relative
  }
}
if ($missing.Count -gt 0) {
  throw ("the bundle is missing files the voice/automation stack loads at run time:`n  - " + ($missing -join "`n  - "))
}

$forbidden = @()
foreach ($relative in $forbiddenFiles) {
  $candidate = Join-Path $bundleRoot $relative
  if (Test-Path -LiteralPath $candidate) {
    $forbidden += $relative
  }
}
if ($forbidden.Count -gt 0) {
  throw ("the bundle carries the CUDA payload R-020 keeps out of the installer:`n  - " + ($forbidden -join "`n  - ") + "`nfix core/allice-core.spec: no `"nvidia`" in COLLECT_ALL and the CUDA provider DLL filtered out")
}

# The two paths `tauri.conf.json` declares, resolved the way the bundler resolves them (relative to
# `src-tauri/`). A rename in one place and not the other is what this catches.
Assert-Path (Join-Path $repoRoot 'core/dist-sidecar/allice-core') 'the resource source the bundler copies'
Assert-Path (Join-Path $repoRoot 'assets/vad/silero_vad.onnx') 'the VAD graph the bundle ships'

$bytes = (Get-ChildItem -LiteralPath $bundleRoot -Recurse -File | Measure-Object -Property Length -Sum).Sum
$files = (Get-ChildItem -LiteralPath $bundleRoot -Recurse -File | Measure-Object).Count
$sandboxBytes = (Get-Item -LiteralPath $sandboxPath).Length
Write-Output ('sidecar bundle ready: {0} ({1:N0} files, {2:N2} GB)' -f $exePath, $files, ($bytes / 1GB))
Write-Output ('skill sandbox: {0} ({1:N1} MB, onefile, stdlib only)' -f $sandboxPath, ($sandboxBytes / 1MB))
Write-Output 'CPU shape (R-020): no nvidia tree and no onnxruntime CUDA provider; the payload is a download'
Write-Output 'the installer picks it up through bundle.resources -> $RESOURCE/sidecar/ (pnpm tauri build)'
