# Publishes the CUDA runtime payload as a GitHub Release an installed app can download (S1, R-020).
#
#   pnpm payload:publish                                        # verify, create, upload, re-read
#   powershell -File scripts/publish-payload.ps1 -DryRun         # everything except the network
#   powershell -File scripts/publish-payload.ps1 -VerifyHashes   # also download and re-hash assets
#   powershell -File scripts/publish-payload.ps1 -RepoRoot D:\some\tree
#
# What it publishes, and why exactly like that:
#
#   <repo>/releases/tag/payload-<version>
#     manifest.json
#     nvidia--cublas--bin--cublas64_12.dll
#     nvidia--cudnn--bin--cudnn_ops64_9.dll
#     ...
#
# The installer ships no `payload/` folder, so a build installed from a Release has no payload source
# beside it and voice stays on the CPU fallback. `allice_core/voice/payload.py` therefore grew a
# `github://<owner>/<repo>` source kind, and this script is its publishing counterpart: the Release
# tagged `payload-<version>` carries `manifest.json` plus one **flat** asset per manifest entry,
# because Release assets have no directory layout.
#
# **The flat name is the one cross-language agreement in this feature.** `github_asset_name()` in
# payload.py writes an entry's `/` as `--`, and `install_cuda()` downloads
# `releases/download/payload-<version>/<that name>`. This script performs the same substitution and
# refuses a tree in which a path segment already contains `--`: only then is the mapping one-to-one,
# and two entries that collapsed into a single asset would install a payload with a missing file and
# no way for the app to say why. The client's destination layout is untouched - only the URL an
# entry comes from changed.
#
# **Zero bytes cannot be published.** GitHub's asset upload answers `Bad Content-Length` for a
# 0-byte file (measured on the real `payload-1` upload, not assumed). The payload carries exactly
# one - `nvidia/curand/bin/__init__.py` - and for a GitHub source the app writes that file itself
# from the manifest, because the digest of no bytes is the digest the manifest records. This script
# therefore plans, uploads and post-verifies `manifest.json` plus every *non-empty* entry, and says
# on one line which entries it left out and why.
#
# **Never overwrite.** A published asset cannot be replaced, and delete-and-reupload would change
# bytes an installed app has already recorded in its `.complete` marker. An existing
# `payload-<version>` tag is therefore a refusal that prints the one destructive command an operator
# may run on purpose, together with what it costs.
#
# **Measure, never assume.** The staged tree is verified against its own manifest (size and sha256,
# hashed in the same pass that reads it) before a byte leaves the machine, and the Release is
# re-read afterwards: every expected asset present exactly once, with the exact byte size.
# `-DryRun` performs all of that plus the name mapping and prints the gh commands it would run; the
# 2.47 GB upload is the only step that cannot be rehearsed, so a dry run reads clean before one.

[CmdletBinding()]
param(
  # The checkout to publish from. Defaults to this script's parent (the project root); the parameter
  # exists so the guards can be exercised against a scratch tree without touching the real payload.
  [string]$RepoRoot = '',
  # Verify, map and plan, then stop before any network call. This is the rehearsal.
  [switch]$DryRun,
  # After uploading, download every asset again and compare its sha256 with the manifest entry.
  # 2.47 GB of download: off by default, where the check is size plus count.
  [switch]$VerifyHashes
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

# The flat Release asset name for a manifest path. `payload.py`'s `github_asset_name()` replaces `/`
# with the same separator; the two agree by name, never by intent.
$ASSET_PATH_SEPARATOR = '--'
$RELEASE_TAG_PREFIX = 'payload-'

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

# A module-level constant from `allice_core/voice/payload.py`, read the way `stage-release.ps1` reads
# it: the app owns the payload version, so this script never spells "1" anywhere.
function Read-PythonConstant {
  param([string]$Path, [string]$Name)
  $pattern = '^\s*' + [regex]::Escape($Name) + '\s*:\s*Final\s*=\s*"([^"]*)"(?=\s|$)'
  $hit = Select-String -LiteralPath $Path -Pattern $pattern | Select-Object -First 1
  if ($null -eq $hit) {
    throw "missing ${Name} in $Path - the payload version is read from the app, never duplicated here"
  }
  return $hit.Matches[0].Groups[1].Value
}

# The repository the app downloads the payload from. `OFFICIAL_PAYLOAD_REPO` is an f-string built
# from `GITHUB_SCHEME`, so only the trailing `owner/repo` is fixed text.
function Read-OfficialRepo {
  param([string]$Path)
  $hit = Select-String -LiteralPath $Path -Pattern '^\s*OFFICIAL_PAYLOAD_REPO\s*:\s*Final\s*=' | Select-Object -First 1
  if ($null -eq $hit) {
    throw "missing OFFICIAL_PAYLOAD_REPO in $Path - the app names the repository it downloads from, and this script publishes to that one and no other"
  }
  $match = [regex]::Match($hit.Line, '([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"\s*$')
  if (-not $match.Success) {
    throw "could not read owner/repo from the OFFICIAL_PAYLOAD_REPO line in ${Path}: $($hit.Line.Trim())"
  }
  return $match.Groups[1].Value
}

# `owner/repo` of this checkout, from the git remote: no network, so `-DryRun` can print the URL it
# would publish to. `$null` when the tree has no origin (a scratch tree, a shallow copy).
function Resolve-GitHubSlug {
  param([string]$Root)
  try {
    $origin = & git -C $Root remote get-url origin 2>$null
  }
  catch {
    return $null
  }
  if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($origin)) {
    return $null
  }
  $match = [regex]::Match(([string]$origin).Trim(), 'github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$')
  if (-not $match.Success) {
    return $null
  }
  return $match.Groups[1].Value
}

function Format-GhArgument {
  param([string]$Value)
  if ($Value -match '\s') {
    return '"' + $Value + '"'
  }
  return $Value
}

# The command as an operator would type it. Printed before every call, so the log is the recipe.
function Format-GhCommand {
  param([string[]]$Arguments)
  return 'gh ' + (($Arguments | ForEach-Object { Format-GhArgument $_ }) -join ' ')
}

# Run gh and return its exit code plus output, without ever throwing. Windows PowerShell 5.1 turns a
# native command's stderr into a *terminating* error while `$ErrorActionPreference` is `Stop`, which
# is why the preference is lowered for the call: `gh release view` on a missing tag is an answer, not
# a failure.
function Invoke-GhRaw {
  param([string[]]$Arguments)
  $previous = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    $output = & gh @Arguments 2>&1
    $code = $LASTEXITCODE
  }
  finally {
    $ErrorActionPreference = $previous
  }
  return [pscustomobject]@{ ExitCode = $code; Output = @($output) }
}

# The gh call the script cannot continue without: its failure names the step and echoes gh's own
# words, because "gh exited with 1" alone tells an operator nothing actionable. Each item is rendered
# with "$_" (an ErrorRecord's message) instead of Out-String, which would prepend PowerShell's
# "At line:..." decoration to stderr gh already worded for a human.
function Invoke-Gh {
  param([string[]]$Arguments, [string]$What)
  $result = Invoke-GhRaw $Arguments
  if ($result.ExitCode -ne 0) {
    $detail = (@($result.Output | ForEach-Object { "$_" }) -join ' ').Trim()
    throw ("$What failed (gh exited with $($result.ExitCode)): " + (Format-GhCommand $Arguments) + ' -> ' + $detail)
  }
  return $result.Output
}

try {
  if ($DryRun) {
    Write-Output 'publish-payload: dry run - no network, nothing uploaded'
  }
  else {
    Write-Output 'publish-payload: publishing the CUDA payload release'
  }

  # --- inputs: named, resolved, never globbed ------------------------------------------------
  $payloadPy = Join-Path $root ('core' + $separator + 'allice_core' + $separator + 'voice' + $separator + 'payload.py')
  if (-not (Test-Path -LiteralPath $payloadPy -PathType Leaf)) {
    throw "missing the payload module: $payloadPy"
  }
  $version = [string](Read-PythonConstant $payloadPy 'PAYLOAD_VERSION')
  $officialRepo = [string](Read-OfficialRepo $payloadPy)
  $payloadRoot = Join-Path $root ('core' + $separator + 'dist-payload')
  $versionDir = Join-Path $payloadRoot $version
  $manifestPath = Join-Path $versionDir 'manifest.json'
  if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
    throw "missing the payload manifest: $manifestPath - run pnpm payload:build (the 2.47 GB payload is staged once, on purpose; nothing here downloads it)"
  }

  $manifest = Read-JsonFile $manifestPath
  $entries = @($manifest.files)
  if ($entries.Count -eq 0) {
    throw "$manifestPath lists no files - run pnpm payload:build"
  }
  $manifestVersion = [string]$manifest.version
  if ($manifestVersion -ne $version) {
    throw "the manifest declares version '$manifestVersion', payload.py PAYLOAD_VERSION is '$version' - run pnpm payload:build"
  }

  # --- the flat-name guard, before 2.47 GB of hashing ----------------------------------------
  # The separator must appear in no segment of any entry path: that is exactly the condition under
  # which this script's mapping and `github_asset_name()` are one-to-one. A tree that breaks it is
  # refused here, in milliseconds and by name, rather than after hashing - or, worse, after two
  # assets that resolve to the same name have been published.
  $planned = [System.Collections.Generic.List[object]]::new()
  $flatOwners = [System.Collections.Generic.Dictionary[string, string]]::new([System.StringComparer]::Ordinal)
  foreach ($entry in $entries) {
    $relative = [string]$entry.path
    if ([string]::IsNullOrWhiteSpace($relative)) {
      throw "$manifestPath has an entry without a path - run pnpm payload:build"
    }
    foreach ($segment in $relative.Split('/')) {
      if ($segment.Contains($ASSET_PATH_SEPARATOR)) {
        throw ("the payload path '$relative' has a segment containing '$ASSET_PATH_SEPARATOR' ('$segment') - Release asset names write '/' as '$ASSET_PATH_SEPARATOR', so two entries could collapse into one asset and the app could never resolve it; rename the file in the payload tree (payload.py github_asset_name stays in agreement with this script)")
      }
    }
    $flat = $relative.Replace('/', $ASSET_PATH_SEPARATOR)
    if ($flatOwners.ContainsKey($flat)) {
      throw "two entries flatten to the same Release asset '$flat': '$($flatOwners[$flat])' and '$relative' - the payload cannot be published as flat assets"
    }
    $flatOwners[$flat] = $relative
    $planned.Add([pscustomobject]@{
        Relative = $relative
        Flat = $flat
        Path = (Join-Path $versionDir ($relative.Replace('/', $separator)))
        Size = [int64]0
        Sha256 = ''
      })
  }

  # --- verify the tree against its manifest: one pass, hashing in the same loop ----------------
  # Nothing is uploaded from memory or from the manifest: each file is measured on disk, hashed
  # once, and the digest that verified it becomes the digest the post-upload check compares.
  $verifiedBytes = [int64]0
  $index = 0
  foreach ($entry in $entries) {
    $asset = $planned[$index]
    $index += 1
    if (-not (Test-Path -LiteralPath $asset.Path -PathType Leaf)) {
      throw "missing the payload file: $($asset.Path) (listed by $manifestPath) - run pnpm payload:build"
    }
    $length = [int64](Get-Item -LiteralPath $asset.Path).Length
    $declaredSize = [int64]$entry.size
    if ($length -ne $declaredSize) {
      throw "payload size drift: $($asset.Path) is $length bytes on disk but $manifestPath records $declaredSize - run pnpm payload:build"
    }
    $sha = Get-Sha256 $asset.Path
    $declaredSha = ([string]$entry.sha256).ToLowerInvariant()
    if ($sha -ne $declaredSha) {
      throw "payload sha256 drift: $($asset.Path) hashes to $sha but $manifestPath records $declaredSha - run pnpm payload:build"
    }
    $asset.Size = $length
    $asset.Sha256 = $sha
    $verifiedBytes += $length
  }

  $declaredTotal = [int64]$manifest.totalBytes
  if ($verifiedBytes -ne $declaredTotal) {
    throw "payload bytes drift: the $($entries.Count) entries listed by $manifestPath total $verifiedBytes bytes, the manifest records totalBytes $declaredTotal - run pnpm payload:build"
  }
  # A file the manifest does not describe would be silently left out of the Release, and
  # `pnpm release:stage` would refuse the same tree: name it now, where the fix is obvious.
  $unlisted = @(
    Get-ChildItem -LiteralPath $versionDir -Recurse -File |
      Where-Object { $_.FullName -ne $manifestPath } |
      Where-Object { -not $flatOwners.ContainsValue($_.FullName.Substring($versionDir.Length + 1).Replace('\', '/')) } |
      ForEach-Object { $_.FullName.Substring($versionDir.Length + 1).Replace('\', '/') }
  )
  if ($unlisted.Count -ne 0) {
    throw ("the payload carries file(s) its manifest does not describe: " + ($unlisted -join ', ') + " (in $versionDir) - run pnpm payload:build")
  }

  $manifestSize = [int64](Get-Item -LiteralPath $manifestPath).Length
  $manifestSha = Get-Sha256 $manifestPath
  $assets = [System.Collections.Generic.List[object]]::new()
  # `manifest.json` keeps its own name and goes first: it is the trust root the app reads before it
  # fetches a single DLL.
  $assets.Add([pscustomobject]@{
      Relative = 'manifest.json'
      Flat = 'manifest.json'
      Path = $manifestPath
      Size = $manifestSize
      Sha256 = $manifestSha
    })
  # GitHub refuses 0-byte Release assets, so those entries are not published at all: the app writes
  # the file itself from the manifest (`payload.py _copy_entry`). What the Release must contain is
  # therefore manifest.json plus every non-empty entry - 22 assets today, not 23 - and that is the
  # set the post-upload check below compares against, so re-reading a real Release passes.
  $skipped = [System.Collections.Generic.List[object]]::new()
  $assetBytes = $manifestSize
  foreach ($asset in $planned) {
    if ($asset.Size -eq 0) {
      $skipped.Add($asset)
      continue
    }
    $assets.Add($asset)
    $assetBytes += $asset.Size
  }

  # --- the Release it publishes to ------------------------------------------------------------
  $tag = $RELEASE_TAG_PREFIX + $version
  $title = "CUDA payload $version"
  $notes = 'CUDA payload ' + $version + ' - the nvidia/ runtime the installer leaves out, published ' +
    'as flat assets: each asset name is its manifest path with / written as --, and manifest.json is ' +
    'the trust root. Downloaded by Allice''s Voice settings when GPU acceleration is added.'
  $slug = Resolve-GitHubSlug $root
  if ($null -ne $slug -and $slug -ne $officialRepo) {
    throw "this checkout's git origin is $slug, but the app downloads the payload from $officialRepo (payload.py OFFICIAL_PAYLOAD_REPO) - a Release published here would never be fetched; publish from the official checkout, or move OFFICIAL_PAYLOAD_REPO and every installed app's expectation with it"
  }
  if ($null -ne $slug) {
    $releaseUrl = "https://github.com/$slug/releases/tag/$tag"
    $downloadPrefix = "https://github.com/$slug/releases/download/$tag/"
    $repoLabel = $slug
  }
  else {
    # A tree without a remote is not publishable, but it is exactly what a guard rehearsal looks
    # like: name the repository the app would read from and let gh resolve the real one.
    $releaseUrl = "(unknown: this tree has no GitHub origin - gh will use the current checkout)"
    $downloadPrefix = "https://github.com/$officialRepo/releases/download/$tag/"
    $repoLabel = $officialRepo
  }

  $flatWidth = [int](($assets | ForEach-Object { $_.Flat.Length } | Measure-Object -Maximum).Maximum)
  Write-Output ('  version:  {0} (payload.py PAYLOAD_VERSION)' -f $version)
  Write-Output ('  source:   {0}' -f $versionDir)
  Write-Output ('  manifest: {0:N0} bytes, sha256 {1}' -f $manifestSize, $manifestSha)
  Write-Output ('  release:  {0} on {1}' -f $tag, $repoLabel)
  Write-Output ('  verified: {0} entries against manifest.json - size and sha256, one hash per file' -f $entries.Count)
  Write-Output ('  assets:   {0} planned (manifest.json + {1} non-empty entries), {2:N0} bytes ({3:N0} payload + {4:N0} manifest)' -f $assets.Count, ($assets.Count - 1), $assetBytes, $verifiedBytes, $manifestSize)
  foreach ($asset in $skipped) {
    Write-Output ('  skipped:  {0} ({1:N0} B) - GitHub refuses 0-byte Release assets; the app writes this file itself from the manifest' -f $asset.Relative, $asset.Size)
  }
  $shown = 0
  foreach ($asset in $assets) {
    $shown += 1
    $origin = ''
    if ($asset.Relative -ne $asset.Flat) {
      $origin = '  <- ' + $asset.Relative
    }
    Write-Output ('    {0}/{1}  {2}  {3,15:N0} B{4}' -f $shown, $assets.Count, $asset.Flat.PadRight($flatWidth), $asset.Size, $origin)
  }
  Write-Output ('  download: {0}<asset name>  (the app builds exactly these URLs)' -f $downloadPrefix)

  # --- an existing tag is a refusal, never an overwrite ---------------------------------------
  $viewArgs = @('release', 'view', $tag, '--json', 'tagName')
  if ($DryRun) {
    Write-Output ('  would run: ' + (Format-GhCommand $viewArgs) + '   # an existing tag is a refusal')
  }
  else {
    $gh = Get-Command gh -ErrorAction SilentlyContinue
    if ($null -eq $gh) {
      throw 'gh is not on PATH - install the GitHub CLI (winget install --id GitHub.cli), then run: gh auth login'
    }
    Write-Output ('  ' + (Format-GhCommand $viewArgs))
    $probe = Invoke-GhRaw $viewArgs
    if ($probe.ExitCode -eq 0) {
      throw ("the release $tag already exists - this script never replaces a published payload (an installed app's .complete records the old manifest's sha256, so replaced bytes can never verify); if that payload is meant to be replaced: gh release delete $tag --cleanup-tag - then run this again")
    }
  }

  # --- upload: a staging tree of hard links, already named the flat way ------------------------
  # `gh release upload` names an asset after the file's own base name, so the file handed to it must
  # already be called `nvidia--cublas--bin--cublas64_12.dll`. The staging tree is hard links - no
  # bytes copied, no 2.47 GB duplicate - and it lives under the git-ignored `dist-payload` root but
  # outside `<version>/`, which `pnpm release:stage` counts, so a crashed run cannot make that
  # script refuse an otherwise valid tree.
  $stagingDir = Join-Path (Join-Path $payloadRoot '.publish') $version
  $createArgs = @('release', 'create', $tag, '--title', $title, '--notes', $notes, '--latest=false')
  $staged = [System.Collections.Generic.List[object]]::new()
  foreach ($asset in $assets) {
    $staged.Add([pscustomobject]@{ Asset = $asset; StagedPath = (Join-Path $stagingDir $asset.Flat) })
  }

  if ($DryRun) {
    Write-Output ('  would run: ' + (Format-GhCommand $createArgs))
    Write-Output '             # --latest=false: the app''s own Release stays the repository''s latest'
    foreach ($item in $staged) {
      $uploadArgs = @('release', 'upload', $tag, $item.StagedPath)
      Write-Output ('  would run: ' + (Format-GhCommand $uploadArgs))
    }
    Write-Output ('  would run: ' + (Format-GhCommand @('release', 'view', $tag, '--json', 'url,assets')) + '   # every asset once, exact size')
    if ($VerifyHashes) {
      Write-Output ('  would also run: ' + (Format-GhCommand @('release', 'download', $tag, '--pattern', '<asset name>', '--output', '<temp file>')) + '  x' + $assets.Count + ', re-hashing each')
    }
    Write-Output ('  release: {0}' -f $releaseUrl)
    Write-Output 'publish-payload: dry run clean - nothing was uploaded'
    exit 0
  }

  Remove-Item -LiteralPath $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
  New-Item -ItemType Directory -Path $stagingDir -Force | Out-Null
  try {
    foreach ($item in $staged) {
      try {
        New-Item -ItemType HardLink -Path $item.StagedPath -Target $item.Asset.Path -ErrorAction Stop | Out-Null
      }
      catch {
        # A filesystem without hard links is not a reason to stop: the copy is byte-identical, it
        # only costs the payload's size on disk for the length of the upload.
        Copy-Item -LiteralPath $item.Asset.Path -Destination $item.StagedPath -Force
      }
    }

    Write-Output ('  ' + (Format-GhCommand $createArgs))
    $null = Invoke-Gh $createArgs "creating the release $tag"
    Write-Output ('  created {0}' -f $releaseUrl)

    $uploaded = 0
    $uploadedBytes = [int64]0
    foreach ($item in $staged) {
      $uploaded += 1
      $uploadArgs = @('release', 'upload', $tag, $item.StagedPath)
      Write-Output ('  [{0}/{1}] {2} ({3:N0} B)  as {4}' -f $uploaded, $staged.Count, $item.Asset.Relative, $item.Asset.Size, $item.Asset.Flat)
      Write-Output ('  ' + (Format-GhCommand $uploadArgs))
      $null = Invoke-Gh $uploadArgs "uploading $($item.Asset.Flat)"
      $uploadedBytes += $item.Asset.Size
    }
    Write-Output ('  uploaded {0} assets, {1:N0} bytes' -f $uploaded, $uploadedBytes)
  }
  finally {
    if (Test-Path -LiteralPath $stagingDir) {
      Remove-Item -LiteralPath $stagingDir -Recurse -Force
    }
  }

  # --- re-read the Release: the upload is only done when GitHub agrees ------------------------
  $verifyArgs = @('release', 'view', $tag, '--json', 'url,assets')
  Write-Output ('  ' + (Format-GhCommand $verifyArgs))
  $release = ((Invoke-Gh $verifyArgs "reading back the release $tag") -join "`n") | ConvertFrom-Json
  $published = @($release.assets)
  $publishedByName = [System.Collections.Generic.Dictionary[string, object]]::new([System.StringComparer]::Ordinal)
  foreach ($asset in $published) {
    $name = [string]$asset.name
    if ($publishedByName.ContainsKey($name)) {
      throw "the release $tag carries '$name' more than once - an asset name must resolve to exactly one file, or the app's download is ambiguous"
    }
    $publishedByName[$name] = $asset
  }
  $expectedByName = [System.Collections.Generic.Dictionary[string, object]]::new([System.StringComparer]::Ordinal)
  foreach ($asset in $assets) {
    $expectedByName[$asset.Flat] = $asset
    if (-not $publishedByName.ContainsKey($asset.Flat)) {
      throw "the release $tag is missing the asset '$($asset.Flat)' ($($asset.Relative)) - the upload is incomplete, so the payload cannot be installed from it"
    }
    $publishedSize = [int64]$publishedByName[$asset.Flat].size
    if ($publishedSize -ne $asset.Size) {
      throw "the published asset '$($asset.Flat)' is $publishedSize bytes on GitHub, the payload on disk is $($asset.Size) - the upload was corrupted"
    }
  }
  $unexpected = @($publishedByName.Keys | Where-Object { -not $expectedByName.ContainsKey($_) })
  if ($unexpected.Count -ne 0) {
    throw ("the release $tag carries asset(s) the payload does not have: " + ($unexpected -join ', ') + ' - a Release is the payload and nothing else')
  }
  if ($published.Count -ne $assets.Count) {
    throw "the release $tag carries $($published.Count) assets, the payload has $($assets.Count) - the Release does not match the staged tree"
  }
  Write-Output ('  verified: {0} assets present exactly once, each with its exact byte size' -f $published.Count)

  # --- optional: download every asset again and re-hash it ------------------------------------
  if ($VerifyHashes) {
    $temp = Join-Path ([System.IO.Path]::GetTempPath()) ('allice-payload-verify-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $temp -Force | Out-Null
    try {
      foreach ($asset in $assets) {
        $target = Join-Path $temp $asset.Flat
        $downloadArgs = @('release', 'download', $tag, '--pattern', $asset.Flat, '--output', $target)
        Write-Output ('  ' + (Format-GhCommand $downloadArgs))
        $null = Invoke-Gh $downloadArgs "downloading $($asset.Flat) for verification"
        $sha = Get-Sha256 $target
        if ($sha -ne $asset.Sha256) {
          throw "the published asset '$($asset.Flat)' hashes to $sha, the payload on disk hashes to $($asset.Sha256) - what GitHub serves is not what was verified here"
        }
        Write-Output ('    sha256 ok  {0}' -f $asset.Flat)
      }
      Write-Output '  verified: every asset re-downloaded and re-hashed against the manifest'
    }
    finally {
      if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force
      }
    }
  }

  Write-Output ('publish-payload: {0} is published' -f $tag)
  Write-Output ('  release:  {0}' -f $releaseUrl)
  Write-Output ('  assets:   {0} ({1:N0} bytes)' -f $assets.Count, $assetBytes)
  Write-Output ('  app path: {0}<asset name>  # payload.py builds exactly these URLs' -f $downloadPrefix)
  exit 0
}
catch {
  [Console]::Error.WriteLine('publish-payload: ' + $_.Exception.Message)
  exit 1
}
