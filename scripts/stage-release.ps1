# Stages the folder a person actually ships (SP-10 node 2.1, GR-037).
#
#   pnpm release:stage                                    # or: powershell -File scripts/stage-release.ps1
#   powershell -File scripts/stage-release.ps1 -RepoRoot D:\some\tree   # point it at another checkout
#
# What it produces, and why exactly there:
#
#   release/Allice_<version>_x64-setup.exe    the bundler's own artifact, copied byte for byte
#   release/payload/<version>/...               core/dist-payload/<version>, copied as a directory
#   release/SHA256SUMS.txt                    <lowercase sha256>  <relative path>, one line per file
#
# The shape is a contract, not a preference. The finish page offers the GPU install only when
# `<setup dir>\payload\<version>\manifest.json` exists next to the setup (`allice-finish.nsh`), and
# `install_cuda()` reads the same `<source>/<version>/` layout (`allice_core/voice/payload.py`).
# Copying `core/dist-payload/1` to `release/payload/1` is therefore the whole of the packaging
# step: nothing is compressed, nothing is archived, and no compressed size is claimed anywhere.
#
# **copy, never move.** `src-tauri/target/` is the build system's business and keeps its own
# artifact; `release/` is a derived folder that can be deleted and re-created at any time. A
# rebuild replaces its three entries wholesale - a second run leaves exactly the same set, with no
# version-suffixed leftovers (the previous `payload/`, `SHA256SUMS.txt` and every
# `Allice_*-setup.exe` are removed first, and nothing outside `release/` is ever touched).
#
# **measure, never assume.** The payload's identity is asserted three ways before a single byte is
# staged: the on-disk tree against `manifest.json`, the manifest's `totalBytes`/`files` against the
# numbers this release records, and `ALLICE_PAYLOAD_VERSION`/`ALLICE_PAYLOAD_MB` in the NSIS hook
# against `payload.py`'s `PAYLOAD_VERSION`/`CUDA_PAYLOAD_MB`. The finish page's "(2474 MB)" and the
# bytes on the disk cannot disagree without this script failing first. After the copy, every staged
# file is re-hashed and compared with its manifest `sha256`, so `SHA256SUMS.txt` is a proof of what
# landed in `release/`, not a transcription of what was meant to.
#
# It refuses by name. A missing setup names the full path and `pnpm tauri build`; a missing payload
# manifest names the full path and `pnpm payload:build`. `pnpm bundle` deliberately never chains
# that payload build: it is 2.47 GB of CUDA wheels and a release machine stages it once, on purpose.

[CmdletBinding()]
param(
  # The checkout to stage from. Defaults to this script's parent (the project root); the parameter
  # exists so the failure paths can be exercised against a scratch tree without touching artifacts.
  [string]$RepoRoot = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
  $RepoRoot = Split-Path -Parent $PSScriptRoot
}
if (-not (Test-Path -LiteralPath $RepoRoot -PathType Container)) {
  throw "the repository root does not exist: $RepoRoot"
}
$root = (Resolve-Path -LiteralPath $RepoRoot).Path
$separator = [System.IO.Path]::DirectorySeparatorChar

# The payload this release ships. Both numbers are tripwires, not conveniences: a payload rebuild
# that changes either one must move this record, `payload.py` `PAYLOAD_VERSION` and
# `CUDA_PAYLOAD_MB`, and `allice-finish.nsh` `ALLICE_PAYLOAD_VERSION` and `ALLICE_PAYLOAD_MB`,
# together - the constants are named, never their line numbers, because a header paragraph moves
# the lines and a stale reference is worse than none. This is exactly the drift the three-way guard
# below refuses to let through.
$RECORDED_PAYLOAD_FILES = 22
$RECORDED_PAYLOAD_BYTES = [int64]2474120478

function Get-Sha256 {
  param([string]$Path)
  return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Read-JsonFile {
  param([string]$Path)
  # Explicit UTF-8, no BOM assumptions: `payload.py` parses the manifest with
  # `json.loads(raw.decode("utf-8"))` and `build-payload.ps1` writes it BOM-less.
  $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
  return $raw | ConvertFrom-Json
}

# `!define NAME "value"` from the NSIS hook file - the only place the finish page's numbers live.
function Read-NsisDefine {
  param([string]$Path, [string]$Name)
  $pattern = '^\s*!define\s+' + [regex]::Escape($Name) + '\s+"([^"]*)"'
  $hit = Select-String -LiteralPath $Path -Pattern $pattern | Select-Object -First 1
  if ($null -eq $hit) {
    throw "missing !define ${Name} in $Path - the finish page's numbers are read from there, never guessed"
  }
  return $hit.Matches[0].Groups[1].Value
}

# A module-level constant from `allice_core/voice/payload.py`: string (`PAYLOAD_VERSION`) or int
# (`CUDA_PAYLOAD_MB`), both annotated `: Final`.
function Read-PythonConstant {
  param([string]$Path, [string]$Name)
  $pattern = '^\s*' + [regex]::Escape($Name) + '\s*:\s*Final\s*=\s*(?:"([^"]*)"|(\d+))(?=\s|$)'
  $hit = Select-String -LiteralPath $Path -Pattern $pattern | Select-Object -First 1
  if ($null -eq $hit) {
    throw "missing ${Name} in $Path - the payload version and size are read from the app, never duplicated here"
  }
  $quoted = $hit.Matches[0].Groups[1].Value
  if (-not [string]::IsNullOrEmpty($quoted)) {
    return $quoted
  }
  return $hit.Matches[0].Groups[2].Value
}

try {
  # --- inputs: named, resolved, never globbed ------------------------------------------------
  $tauriConfig = Join-Path $root ('src-tauri' + $separator + 'tauri.conf.json')
  if (-not (Test-Path -LiteralPath $tauriConfig -PathType Leaf)) {
    throw "missing the Tauri configuration: $tauriConfig"
  }
  $config = Read-JsonFile $tauriConfig
  $version = [string]$config.version
  if ([string]::IsNullOrWhiteSpace($version)) {
    throw "src-tauri/tauri.conf.json declares no version (the installer's name comes from there)"
  }

  # The resolved name, not `Allice_*-setup.exe`: a leftover `Allice_0.1.0_x64-setup.exe` sitting
  # beside the new build must never make this match ambiguous.
  $setupName = "Allice_${version}_x64-setup.exe"
  $setupSource = Join-Path $root ('src-tauri' + $separator + 'target' + $separator + 'release' + $separator + 'bundle' + $separator + 'nsis' + $separator + $setupName)
  if (-not (Test-Path -LiteralPath $setupSource -PathType Leaf)) {
    throw "missing the installer the bundler writes: $setupSource - run pnpm tauri build (the version is read from src-tauri/tauri.conf.json and currently reads $version)"
  }

  $payloadPy = Join-Path $root ('core' + $separator + 'allice_core' + $separator + 'voice' + $separator + 'payload.py')
  if (-not (Test-Path -LiteralPath $payloadPy -PathType Leaf)) {
    throw "missing the payload module: $payloadPy"
  }
  $payloadVersion = [string](Read-PythonConstant $payloadPy 'PAYLOAD_VERSION')
  $payloadSource = Join-Path $root ('core' + $separator + 'dist-payload' + $separator + $payloadVersion)
  $manifestSource = Join-Path $payloadSource 'manifest.json'
  if (-not (Test-Path -LiteralPath $manifestSource -PathType Leaf)) {
    throw "missing the payload manifest: $manifestSource - run pnpm payload:build (pnpm bundle never chains the 2.47 GB payload build, so this folder has to exist already)"
  }

  $nsisHook = Join-Path $root ('src-tauri' + $separator + 'nsis' + $separator + 'allice-finish.nsh')
  if (-not (Test-Path -LiteralPath $nsisHook -PathType Leaf)) {
    throw "missing the NSIS hook file: $nsisHook"
  }

  $manifest = Read-JsonFile $manifestSource
  $manifestFiles = @($manifest.files)

  # --- the three-way drift guard -------------------------------------------------------------
  # The finish page, the app and the artifact must agree before anything is copied, or the copied
  # folder ships a label that lies about its own bytes.
  $nsisVersion = Read-NsisDefine $nsisHook 'ALLICE_PAYLOAD_VERSION'
  $nsisMegabytes = Read-NsisDefine $nsisHook 'ALLICE_PAYLOAD_MB'
  $pythonMegabytes = [string](Read-PythonConstant $payloadPy 'CUDA_PAYLOAD_MB')
  $manifestVersion = [string]$manifest.version
  $manifestTotalBytes = [int64]$manifest.totalBytes
  $expectedMegabytes = [string][int]([math]::Round($manifestTotalBytes / 1e6))

  if ($nsisVersion -ne $payloadVersion -or $payloadVersion -ne $manifestVersion) {
    throw ("PAYLOAD_VERSION drifts across three values: src-tauri/nsis/allice-finish.nsh ALLICE_PAYLOAD_VERSION = '$nsisVersion', core/allice_core/voice/payload.py PAYLOAD_VERSION = '$payloadVersion', ${manifestSource} version = '$manifestVersion' - all three must read the same value")
  }
  if ($nsisMegabytes -ne $pythonMegabytes -or $nsisMegabytes -ne $expectedMegabytes) {
    throw ("PAYLOAD_MB drifts across three values: src-tauri/nsis/allice-finish.nsh ALLICE_PAYLOAD_MB = '$nsisMegabytes', core/allice_core/voice/payload.py CUDA_PAYLOAD_MB = '$pythonMegabytes', round(totalBytes/1e6) of ${manifestSource} = '$expectedMegabytes' (totalBytes $manifestTotalBytes) - the finish page's label must be the artifact's own size")
  }

  # --- the payload on disk against its manifest ----------------------------------------------
  # manifest.json describes the 22 files it lists and nothing else; it is not itself payload.
  $payloadOnDisk = @(Get-ChildItem -LiteralPath $payloadSource -Recurse -File | Where-Object { $_.FullName -ne $manifestSource })
  $recorded = [System.Collections.Generic.Dictionary[string, object]]::new([System.StringComparer]::Ordinal)
  foreach ($entry in $manifestFiles) {
    $recorded[[string]$entry.path] = $entry
  }

  $diskBytes = [int64]0
  $diskRelative = [System.Collections.Generic.Dictionary[string, object]]::new([System.StringComparer]::Ordinal)
  foreach ($file in $payloadOnDisk) {
    $relative = $file.FullName.Substring($payloadSource.Length + 1).Replace('\', '/')
    $diskRelative[$relative] = $file
    if (-not $recorded.ContainsKey($relative)) {
      throw "the payload carries a file its manifest does not describe: $relative ($($file.FullName)) - run pnpm payload:build"
    }
    $declaredSize = [int64]$recorded[$relative].size
    if ($declaredSize -ne $file.Length) {
      throw "payload size drift: $relative is $($file.Length) bytes on disk but $manifestSource records $declaredSize"
    }
    $diskBytes += [int64]$file.Length
  }
  $unlisted = @($recorded.Keys | Where-Object { -not $diskRelative.ContainsKey($_) })
  if ($unlisted.Count -ne 0) {
    throw ("payload count drift: $manifestSource lists $($recorded.Count) file(s), $payloadSource holds $($payloadOnDisk.Count) - missing from the tree: " + ($unlisted -join ', ') + ' (run pnpm payload:build)')
  }
  if ($diskBytes -ne $manifestTotalBytes) {
    throw "payload bytes drift: the $($payloadOnDisk.Count) files under $payloadSource total $diskBytes bytes, but $manifestSource records totalBytes $manifestTotalBytes - run pnpm payload:build"
  }
  if ($payloadOnDisk.Count -ne $RECORDED_PAYLOAD_FILES -or $diskBytes -ne $RECORDED_PAYLOAD_BYTES) {
    throw ("the payload is not the one this release records: measured $($payloadOnDisk.Count) file(s) / $diskBytes bytes, the release record says $RECORDED_PAYLOAD_FILES file(s) / $RECORDED_PAYLOAD_BYTES bytes - move the record, payload.py PAYLOAD_VERSION/CUDA_PAYLOAD_MB and allice-finish.nsh ALLICE_PAYLOAD_VERSION/ALLICE_PAYLOAD_MB together")
  }

  # --- recreate release/ in place -------------------------------------------------------------
  $releaseRoot = Join-Path $root 'release'
  if (Test-Path -LiteralPath $releaseRoot -PathType Container) {
    foreach ($stale in @('payload', 'SHA256SUMS.txt')) {
      $target = Join-Path $releaseRoot $stale
      if (Test-Path -LiteralPath $target) {
        Remove-Item -LiteralPath $target -Recurse -Force
      }
    }
    # Any version-suffixed setup from an earlier run, so a rebuild cannot leave two installers.
    Get-ChildItem -LiteralPath $releaseRoot -Filter 'Allice_*-setup.exe' -File | Remove-Item -Force
  }
  else {
    New-Item -ItemType Directory -Path $releaseRoot -Force | Out-Null
  }

  # --- copy: setup (byte for byte), payload (<source>/<version>/...), nothing moved -------------
  $setupStaged = Join-Path $releaseRoot $setupName
  $setupSha = Get-Sha256 $setupSource
  $setupBytes = (Get-Item -LiteralPath $setupSource).Length
  Copy-Item -LiteralPath $setupSource -Destination $setupStaged -Force
  $stagedSetupSha = Get-Sha256 $setupStaged
  if ($stagedSetupSha -ne $setupSha -or (Get-Item -LiteralPath $setupStaged).Length -ne $setupBytes) {
    throw "the staged setup is not byte-identical to the bundler's artifact: $setupSource ($setupSha) vs $setupStaged ($stagedSetupSha) - the copy was corrupted, so nothing here can be trusted"
  }

  $payloadParent = Join-Path $releaseRoot 'payload'
  $payloadStaged = Join-Path $payloadParent $payloadVersion
  New-Item -ItemType Directory -Path $payloadParent -Force | Out-Null
  Copy-Item -LiteralPath $payloadSource -Destination $payloadStaged -Recurse -Force

  # --- verify the copy against the manifest, and hash it in the same pass ---------------------
  # One pass over the staged tree: each file's sha256 is compared with the manifest entry that
  # describes it, and the same digest becomes its SHA256SUMS line. Nothing is written from memory.
  $stagedManifest = Join-Path $payloadStaged 'manifest.json'
  if (-not (Test-Path -LiteralPath $stagedManifest -PathType Leaf)) {
    throw "the staged payload has no manifest: $stagedManifest"
  }
  $stagedManifestSha = Get-Sha256 $stagedManifest

  $sums = [System.Collections.Generic.Dictionary[string, string]]::new([System.StringComparer]::Ordinal)
  $sums[$setupName] = $stagedSetupSha
  $sums['payload/' + $payloadVersion + '/manifest.json'] = $stagedManifestSha

  $stagedBytes = [int64]0
  $stagedCount = 0
  foreach ($file in Get-ChildItem -LiteralPath $payloadStaged -Recurse -File) {
    if ($file.FullName -eq $stagedManifest) {
      continue
    }
    $tail = $file.FullName.Substring($payloadStaged.Length + 1).Replace('\', '/')
    if (-not $recorded.ContainsKey($tail)) {
      throw "the staged payload carries a file its manifest does not describe: payload/$payloadVersion/$tail - $payloadStaged"
    }
    $sha = Get-Sha256 $file.FullName
    $declared = [string]$recorded[$tail].sha256
    if ($sha -ne $declared.ToLowerInvariant()) {
      throw "the staged copy does not match the manifest: payload/$payloadVersion/$tail has sha256 $sha, $manifestSource records $declared - the copy was corrupted"
    }
    $sums['payload/' + $payloadVersion + '/' + $tail] = $sha
    $stagedBytes += [int64]$file.Length
    $stagedCount += 1
  }
  if ($stagedCount -ne $payloadOnDisk.Count -or $stagedBytes -ne $diskBytes) {
    throw "the staged payload is not the source payload: $payloadStaged holds $stagedCount file(s) / $stagedBytes bytes, $payloadSource holds $($payloadOnDisk.Count) file(s) / $diskBytes bytes"
  }

  # --- SHA256SUMS.txt: sorted by relative path, lowercase, sha256sum-shaped -------------------
  $paths = [string[]]@($sums.Keys)
  [Array]::Sort($paths, [System.StringComparer]::Ordinal)
  $lines = foreach ($path in $paths) {
    '{0}  {1}' -f $sums[$path], $path
  }
  $sumsPath = Join-Path $releaseRoot 'SHA256SUMS.txt'
  # UTF-8 without a BOM, LF-terminated: the format `sha256sum -c` reads on any machine, and a BOM
  # would become part of the first line's hash.
  $text = ($lines -join "`n") + "`n"
  [System.IO.File]::WriteAllText($sumsPath, $text, (New-Object System.Text.UTF8Encoding($false)))

  Write-Output ('release ready: {0}' -f $releaseRoot)
  Write-Output ('  setup:    {0} ({1:N0} bytes, sha256 {2})' -f $setupName, $setupBytes, $stagedSetupSha)
  Write-Output ('  payload:  payload/{0} ({1} files, {2:N0} bytes, manifest sha256 {3})' -f $payloadVersion, $stagedCount, $stagedBytes, $stagedManifestSha)
  Write-Output ('  record:   {0} files / {1:N0} bytes - version nsh ''{2}'' / payload.py ''{3}'' / manifest ''{4}''; size nsh ''{5}'' MB / payload.py ''{6}'' MB / totalBytes ''{7}'' MB' -f $RECORDED_PAYLOAD_FILES, $RECORDED_PAYLOAD_BYTES, $nsisVersion, $payloadVersion, $manifestVersion, $nsisMegabytes, $pythonMegabytes, $expectedMegabytes)
  Write-Output ('  sums:     {0} lines in {1}' -f @($lines).Count, $sumsPath)
  Write-Output '  the finish page needs payload/ beside the setup: copy the whole release folder'
  exit 0
}
catch {
  [Console]::Error.WriteLine('stage-release: ' + $_.Exception.Message)
  exit 1
}
