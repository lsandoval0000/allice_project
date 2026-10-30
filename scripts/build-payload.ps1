# Stages the CUDA runtime payload the installer deliberately leaves out (SP-8 node 4.2, R-020).
#
#   pnpm payload:build                                        # stage + hash + write the manifest
#   powershell -File scripts/build-payload.ps1 -VerifyOnly    # re-hash an existing stage
#   powershell -File scripts/build-payload.ps1 -Clean         # re-stage from scratch
#
# What it produces, and why exactly there:
#
#   core/dist-payload/1/manifest.json
#   core/dist-payload/1/nvidia/<package>/bin/<dll>
#
# `<source>/<version>/manifest.json` is the layout `allice_core/voice/payload.py` reads, so this
# directory is a valid `ALLICE_PAYLOAD_SOURCE` exactly as it sits: a development run falls back to
# `core/dist-payload` (the same constant, resolved from `payload.py`), and a release build copies
# it next to the installer's resources (node 4.3). Nothing here is fetched from a host — this
# project has no hosting — so "the source" is this tree, a USB stick or any static file server that
# serves it under the same paths.
#
# **The six subtrees are not listed here.** They are read from
# `allice_core.voice.stt._CUDA_DLL_SUBDIRS`, which is the walk `register_cuda_libraries` performs;
# a second copy of that list in PowerShell is exactly how a payload ends up missing the one
# directory the loader needs. `uv` is therefore required (it is, for any build of this project).
#
# Only `<package>/bin` is staged: that is what ctranslate2 and ONNX Runtime load by name, and it is
# what R-020 measured at 2 456.3 MB inside the 3 364 975 347 B bundle. `nvidia/nvjitlink` is not
# in `_CUDA_DLL_SUBDIRS` and is therefore not shipped.
#
# The manifest is the trust root: every file carries `size` and `sha256`, the app verifies both
# before it moves a file into place, and `.complete` records the manifest's own digest. This script
# never writes `.complete` — that marker belongs to the install, not to the source.
#
# The manifest is written as UTF-8 **without a BOM**: `payload.py` parses it with
# `json.loads(raw.decode("utf-8"))`, which rejects a BOM.

[CmdletBinding()]
param(
  # Payload version: the directory name under the source and under `%APPDATA%\Allice\payload\cuda`.
  [string]$Version = '1',
  # The venv's `nvidia` tree (the wheels a build machine has installed).
  [string]$Source = '',
  # The staged source tree, by default `core/dist-payload`.
  [string]$Output = '',
  # Drop the staged version directory before copying.
  [switch]$Clean,
  # Skip the copy and only re-hash the staged tree against its manifest.
  [switch]$VerifyOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$coreDir = Join-Path $repoRoot 'core'
if ([string]::IsNullOrWhiteSpace($Source)) {
  $Source = Join-Path $coreDir '.venv/Lib/site-packages/nvidia'
}
if ([string]::IsNullOrWhiteSpace($Output)) {
  $Output = Join-Path $coreDir 'dist-payload'
}
$versionDir = Join-Path $Output $Version
$manifestPath = Join-Path $versionDir 'manifest.json'
# Decimal megabytes, the unit the Voice tab's "2 456 MB" label uses.
$megabytes = 1000 * 1000
$separator = [System.IO.Path]::DirectorySeparatorChar

function Assert-Path {
  param([string]$Path, [string]$What)
  if (-not (Test-Path -LiteralPath $Path)) {
    throw "missing $What`: $Path"
  }
}

# Every file the payload carries under `$Root/<package>/<leaf>`, as posix-relative paths.
# `$Root` is the `nvidia` tree itself — the venv's `site-packages/nvidia` or the staged
# `<version>/nvidia` — and the recorded path keeps the `nvidia/` prefix the destination needs.
function Get-PayloadFiles {
  param([string]$Root, [string]$MissingHint)
  $found = @()
  foreach ($pair in $pairs) {
    $directory = Join-Path $Root ($pair.Replace('/', $separator))
    if (-not (Test-Path -LiteralPath $directory)) {
      throw "missing $pair in $Root ($MissingHint)"
    }
    foreach ($file in Get-ChildItem -LiteralPath $directory -Recurse -File) {
      $tail = $file.FullName.Substring($directory.Length + 1).Replace('\', '/')
      $found += [pscustomobject]@{
        Relative = 'nvidia/' + $pair + '/' + $tail
        FullName = $file.FullName
        Length = $file.Length
      }
    }
  }
  if ($found.Count -eq 0) {
    throw "no files under $Root for $($pairs -join ', ')"
  }
  return @($found | Sort-Object -Property Relative)
}

function Get-Sha256 {
  param([string]$Path)
  return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

# The loader's own list of `<package>/<leaf>` pairs, one per line.
$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($null -eq $uv) {
  throw 'uv is not on PATH: the subtree list is read from allice_core.voice.stt (never duplicated here)'
}
$reader = @'
from allice_core.voice.stt import _CUDA_DLL_SUBDIRS

for package, leaf in _CUDA_DLL_SUBDIRS:
    print(package, leaf)
'@
Push-Location $coreDir
try {
  # No quotes in the snippet: Windows PowerShell 5.1 strips them when it passes a multi-line
  # string to a native command, so the two columns are printed bare and joined here.
  $rows = & $uv.Source run python -c $reader
  if ($LASTEXITCODE -ne 0) {
    throw "reading _CUDA_DLL_SUBDIRS exited with $LASTEXITCODE"
  }
}
finally {
  Pop-Location
}
$pairs = @(
  $rows |
    Where-Object { $_ -match '\S' } |
    ForEach-Object {
      $parts = $_ -split '\s+', 2
      "$($parts[0])/$($parts[1])"
    }
)
if ($pairs.Count -eq 0) {
  throw 'allice_core.voice.stt._CUDA_DLL_SUBDIRS came back empty'
}

if (-not $VerifyOnly) {
  Assert-Path $Source 'the venv nvidia tree'
  if ($Clean -and (Test-Path -LiteralPath $versionDir)) {
    Remove-Item -LiteralPath $versionDir -Recurse -Force
  }

  $sourceFiles = Get-PayloadFiles -Root $Source -MissingHint 'is the CUDA wheel installed? run "uv sync" in core/'
  Write-Output "staging $($sourceFiles.Count) file(s) from $Source -> $versionDir"
  $started = Get-Date
  foreach ($file in $sourceFiles) {
    $target = Join-Path $versionDir ($file.Relative.Replace('/', $separator))
    $parent = Split-Path -Parent $target
    if (-not (Test-Path -LiteralPath $parent)) {
      New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Copy-Item -LiteralPath $file.FullName -Destination $target -Force
  }
  Write-Output ('copy took {0:N1} s' -f ((Get-Date) - $started).TotalSeconds)
}

Assert-Path $versionDir 'the staged payload directory'

# Verify-and-hash pass: one loop for both modes, so `-VerifyOnly` proves the manifest the app will
# trust rather than a second implementation of it.
$staged = Get-PayloadFiles -Root (Join-Path $versionDir 'nvidia') -MissingHint 'run the script without -VerifyOnly first'
$entries = @()
$totalBytes = [int64]0
foreach ($file in $staged) {
  $entries += [pscustomobject]@{
    path = $file.Relative
    size = [int64]$file.Length
    sha256 = Get-Sha256 $file.FullName
  }
  $totalBytes += [int64]$file.Length
}

if ($VerifyOnly) {
  Assert-Path $manifestPath 'the payload manifest'
  $existing = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
  if ($existing.version -ne $Version) {
    throw "the manifest declares version $($existing.version), expected $Version"
  }
  if ([int64]$existing.totalBytes -ne $totalBytes) {
    throw "the manifest declares $($existing.totalBytes) bytes, the staged tree has $totalBytes"
  }
  $recordedFiles = @($existing.files)
  if ($recordedFiles.Count -ne $entries.Count) {
    throw "the manifest lists $($recordedFiles.Count) file(s), the staged tree has $($entries.Count)"
  }
  foreach ($entry in $entries) {
    $recorded = @($recordedFiles | Where-Object { $_.path -eq $entry.path })
    if ($recorded.Count -ne 1) {
      throw "the manifest does not list $($entry.path) exactly once"
    }
    if ([int64]$recorded[0].size -ne $entry.size -or $recorded[0].sha256 -ne $entry.sha256) {
      throw "the manifest disagrees with the staged file: $($entry.path)"
    }
  }
  Write-Output ('payload verified: {0} ({1} files, {2:N1} MB)' -f $versionDir, $entries.Count, ($totalBytes / $megabytes))
  Write-Output "manifest sha256: $(Get-Sha256 $manifestPath)"
  exit 0
}

# Windows PowerShell 5.1 collapses a one-element array in ConvertTo-Json, so the entries are
# serialised one by one and joined: the `files` key is always an array, whatever the count.
$fileJson = ($entries | ForEach-Object { $_ | ConvertTo-Json -Compress }) -join ",`n"
$manifest = @"
{
  "version": "$Version",
  "totalBytes": $totalBytes,
  "files": [
$fileJson
  ]
}
"@
[System.IO.File]::WriteAllText($manifestPath, $manifest, (New-Object System.Text.UTF8Encoding($false)))

Write-Output ('payload ready: {0} ({1} files, {2:N1} MB)' -f $versionDir, $entries.Count, ($totalBytes / $megabytes))
Write-Output "manifest: $manifestPath"
Write-Output "manifest sha256: $(Get-Sha256 $manifestPath)"
Write-Output "source for the app: ALLICE_PAYLOAD_SOURCE=$Output (the dev fallback resolves to the same path)"
