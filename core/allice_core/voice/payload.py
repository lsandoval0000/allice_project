"""The CUDA runtime payload: the 2.4 GB the installer leaves out, installed on demand.

R-020 splits the sidecar in two. The installer ships the **CPU shape** — no ``nvidia/`` tree and no
``onnxruntime_providers_cuda.dll`` — because NSIS cannot carry the 3.13 GB bundle; the CUDA runtime
the GPU speech path links against is fetched later, file by file, from one configurable source and
installed under ``%APPDATA%\\Allice\\payload\\cuda\\<version>``, a sibling of ``models/`` inside the
data home the uninstaller leaves alone.

One source, one layout, one manifest::

    <source>/<version>/manifest.json
    <source>/<version>/nvidia/cublas/bin/cublas64_12.dll
    ...

``ALLICE_PAYLOAD_SOURCE`` is one of three kinds, and :func:`resolve_source` is the one place that
picks which: an ``https://``/``http://`` base URL (each entry is fetched from
``<base>/<version>/<path>``), a ``github://<owner>/<repo>`` GitHub Release (tag
``payload-<version>``; each entry is fetched from ``<release>/<flat name>``, its path with ``/``
written as ``--`` because Release assets have no directory layout), **or** a filesystem path (each
entry is copied from ``<path>/<version>/<path>``; relative values resolve against the process's
working directory, which is a development/test convenience). The release spawn always sets it
(SP-8 node 4.3) and a development run falls back to ``core/dist-payload``.

A local source whose ``<path>/<version>/manifest.json`` does not exist — the shape an installer-only
Release leaves behind, since the installer ships no ``payload/`` folder — resolves to the
**official** payload Release (:data:`OFFICIAL_PAYLOAD_REPO`) instead of being a dead end, and never
silently: the detail line a person reads names both the absent local manifest and the URL that will
be downloaded, a fallback that then fails names that URL, and the fallback is logged at warning
level. That one repository is the only URL compiled into the app; a configured ``https://`` or
``github://`` source is used exactly as configured.

One exception, forced by GitHub itself: a Release **cannot store a 0-byte asset** (the upload API
answers ``Bad Content-Length``), so an entry whose manifest ``size`` is ``0`` — the payload carries
one, ``nvidia/curand/bin/__init__.py`` — is **written locally** for a GitHub source instead of being
fetched. It is still verified like every other entry: the file is the empty file, hashing it must
produce the digest the manifest recorded, and the ``.complete`` marker covers it. Nothing else about
the destination changes, and a ``url`` or ``path`` source is untouched (it fetches or copies what
it has always fetched or copied).

The manifest is the trust root. It lists every file with ``path``, ``size`` and ``sha256``; each
file is written to ``<destination>/.tmp/<name>.part``, compared with the manifest, and only then
moved into place, and the ``.complete`` marker — carrying the manifest's own sha256 — is written
last. A file that does not match is deleted rather than installed, so a half-downloaded payload can
never read as installed. For a URL or GitHub source TLS is what authenticates the manifest, for a
path source it is the file on disk: this is **integrity against a truncated or corrupted transfer,
not authenticity against a hostile host**, and no signature scheme is claimed.

Nothing here downloads on its own. The only caller is the ``/voice/prefetch`` job
(:mod:`allice_core.voice.prefetch_job`), and only after an explicit POST.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import logging
import os
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Final, Literal, TypeAlias, cast

from allice_core.paths import data_dir

__all__ = [
    "COMPLETE_MARKER",
    "CUDA_PAYLOAD_MB",
    "DEV_PAYLOAD_DIR",
    "MANIFEST_NAME",
    "OFFICIAL_PAYLOAD_REPO",
    "PAYLOAD_SOURCE_ENV",
    "PAYLOAD_VERSION",
    "CudaState",
    "DetailReporter",
    "ManifestFile",
    "PayloadError",
    "PayloadManifest",
    "PayloadProgress",
    "ResolvedSource",
    "UrlOpener",
    "cuda_destination",
    "cuda_packages",
    "cuda_roots",
    "cuda_state",
    "github_asset_name",
    "github_asset_url",
    "install_cuda",
    "is_github_source",
    "is_url",
    "load_manifest",
    "payload_source",
    "resolve_source",
]

logger = logging.getLogger(__name__)

#: The one configuration: an https base URL or a filesystem path (see the module docstring).
PAYLOAD_SOURCE_ENV: Final = "ALLICE_PAYLOAD_SOURCE"

#: The payload release. ``<source>/<version>/manifest.json`` and ``payload/cuda/<version>`` both
#: carry it, so a future payload is a new directory and never an in-place upgrade. It is also the
#: Release tag (``payload-<version>``) the GitHub kind downloads from, never a hard-coded "1".
PAYLOAD_VERSION: Final = "1"

#: The GitHub Release source kind: ``github://<owner>/<repo>``.
GITHUB_SCHEME: Final = "github://"

#: The official repository the payload is hosted on — the one URL compiled into the app, used only
#: when a configured local source has no payload (see :func:`resolve_source`).
OFFICIAL_PAYLOAD_REPO: Final = f"{GITHUB_SCHEME}lsandoval0000/allice_project"

#: A Release is tagged per payload version, so publishing a new payload never overwrites an old one.
RELEASE_TAG_PREFIX: Final = "payload-"

#: Release assets are flat, so an entry's ``/`` is written as this. No segment of the current tree
#: contains ``--`` (``tests/test_payload_github_source.py`` asserts it against the staged manifest),
#: which is what makes the mapping one-to-one: a fewer-character separator would not be, because
#: ``_part_name`` already spends ``__`` on the staging file it writes.
ASSET_PATH_SEPARATOR: Final = "--"

#: Where a Release asset lives, for every repository: the tag and asset name are appended.
GITHUB_DOWNLOAD_ROOT: Final = "https://github.com"

PAYLOAD_DIR_NAME: Final = "payload"
PAYLOAD_FAMILY: Final = "cuda"
NVIDIA_DIRNAME: Final = "nvidia"
BIN_DIRNAME: Final = "bin"
MANIFEST_NAME: Final = "manifest.json"
COMPLETE_MARKER: Final = ".complete"
TMP_DIRNAME: Final = ".tmp"

#: The size the Voice tab's control names **before** it starts: the ``totalBytes`` of the payload
#: manifest ``scripts/build-payload.ps1`` writes (2 474 120 478 B = 2 474 MB decimal, the tree
#: SP-8 4.2 installs). The manifest stays authoritative at run time — this constant exists so the
#: label can promise the same figure the job's own progress line reports without fetching anything.
CUDA_PAYLOAD_MB: Final = 2474

#: The development fallback, resolved from this file: ``core/allice_core/voice/payload.py`` ->
#: ``core/dist-payload``. A release spawn always sets :data:`PAYLOAD_SOURCE_ENV`, so a packaged
#: build never reaches it (and a frozen ``parents[2]`` points inside the bundle, harmlessly).
DEV_PAYLOAD_DIR: Final = Path(__file__).resolve().parents[2] / "dist-payload"

#: Chunk size for the streamed copy (1 MiB keeps memory flat and progress honest).
_COPY_CHUNK: Final = 1024 * 1024

#: Some CDNs reject the default urllib agent.
_USER_AGENT: Final = "allice-core-payload/1.0"

#: Decimal megabytes: the unit the Voice tab's "2 474 MB" label uses, so the progress line and
#: the button cannot disagree about what "MB" means.
_BYTES_PER_MB: Final = 1_000_000


class PayloadError(RuntimeError):
    """The payload could not be read, verified or installed (the message names the file)."""


@dataclass(frozen=True, slots=True)
class ManifestFile:
    """One entry: a POSIX-relative path under the payload root, its size and its sha256."""

    path: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class PayloadManifest:
    """A validated manifest, plus its own digest — the value ``.complete`` records."""

    version: str
    total_bytes: int
    files: tuple[ManifestFile, ...]
    sha256: str


@dataclass(frozen=True, slots=True)
class PayloadProgress:
    """How far the install has got, for the job's bounded ``detail`` line."""

    done_files: int
    total_files: int
    done_bytes: int
    total_bytes: int


#: ``path`` = a directory tree, ``url`` = an http(s) base URL, ``github`` = a ``github://`` Release.
SourceKind: TypeAlias = Literal["path", "url", "github"]


@dataclass(frozen=True, slots=True)
class ResolvedSource:
    """Which source an install actually reads, and — when that is not what was configured — why.

    ``note`` is the one sentence a person reads on a visible fallback: a local payload that is not
    there says so *and* says where the bytes come from instead. It is ``None`` whenever the
    configured source is the one being used, so callers can tell "as configured" from "fell back"
    without comparing strings.
    """

    kind: SourceKind
    location: str
    note: str | None = None


@dataclass(frozen=True, slots=True)
class CudaState:
    """Whether the payload is installed — the ``cuda`` family's idle/done answer."""

    state: Literal["idle", "done"]
    detail: str | None = None
    version: str = PAYLOAD_VERSION


#: ``urlopen``-shaped seam, mirrored from :mod:`allice_core.voice.prefetch` (``:89-96``) so a URL
#: source, a GitHub Release source and a directory source are all testable with no network.
UrlOpener: TypeAlias = Callable[[str], BinaryIO]

#: Called after every verified file (and once before the first), never on the event loop.
ProgressReporter: TypeAlias = Callable[[PayloadProgress], None]

#: Called with the one line that says where the payload is coming from — the URL of a remote
#: source, or the visible fallback's "no payload at <path>; downloading from <url>". Same shape as a
#: detail line the job already reports, so the Voice tab can draw it verbatim.
DetailReporter: TypeAlias = Callable[[str], None]


def is_url(source: str) -> bool:
    """True when the configured source is an http(s) base URL (a path is everything else).

    A ``github://`` source is *not* an http(s) base URL and has its own shape;
    :func:`resolve_source` is what callers use to tell all three apart, and :func:`install_cuda`
    reads entries through it.
    """
    lowered = source.strip().lower()
    return lowered.startswith("https://") or lowered.startswith("http://")


def is_github_source(source: str) -> bool:
    """True when the configured source is a ``github://<owner>/<repo>`` payload Release."""
    return source.strip().lower().startswith(GITHUB_SCHEME)


def github_asset_name(relative: str) -> str:
    """The flat Release asset name for one manifest entry: ``a/b/c.dll`` -> ``a--b--c.dll``.

    Release assets have no directory layout, so the entry's ``/`` becomes
    :data:`ASSET_PATH_SEPARATOR`. The mapping is one-to-one over the current tree — no segment
    contains ``--`` — which is what keeps two entries from being published as the same asset, and it
    round-trips (``name.replace("--", "/")`` is the path again) so the publisher and the reader
    cannot drift.
    """
    return relative.strip().replace("\\", "/").replace("/", ASSET_PATH_SEPARATOR)


def github_asset_url(source: str, name: str, *, version: str = PAYLOAD_VERSION) -> str:
    """``https://github.com/<owner>/<repo>/releases/download/payload-<version>/<name>``.

    Raises :class:`PayloadError` naming a source that is not ``github://<owner>/<repo>``: a
    refusable configuration is refused before anything is fetched, like every other message in this
    module.
    """
    repo = _github_repo(source)
    return f"{GITHUB_DOWNLOAD_ROOT}/{repo}/releases/download/{RELEASE_TAG_PREFIX}{version}/{name}"


def _github_repo(source: str) -> str:
    """``owner/repo`` from a ``github://`` source, or a refusal naming what was configured."""
    trimmed = source.strip()
    parts = []
    if is_github_source(trimmed):
        parts = [part for part in trimmed[len(GITHUB_SCHEME) :].split("/") if part]
    if len(parts) != 2:
        raise PayloadError(f"{source} is not a {GITHUB_SCHEME}<owner>/<repo> payload source")
    return "/".join(parts)


def payload_source() -> str:
    """The configured source: ``ALLICE_PAYLOAD_SOURCE``, else the development ``dist-payload``.

    Never empty, so every caller has a value it can name in a detail line: a build with nothing to
    download from says which path it looked for rather than "not configured".
    """
    return _configured_source() or str(DEV_PAYLOAD_DIR)


def _configured_source() -> str:
    """The variable's value, stripped; empty means "not configured" (whitespace counts as unset)."""
    return os.environ.get(PAYLOAD_SOURCE_ENV, "").strip()


def _classify_source(base: str) -> ResolvedSource:
    """``base`` as it is written, with no fallback: a Release, an http(s) base URL, or a path.

    The fallback is an *install* decision (:func:`resolve_source`), never a reader's: a function
    asked to read one source's manifest must not silently fetch another host's, and the baseline
    behaviour of a missing local manifest — a refusal naming the path it looked for — stays.
    """
    if is_github_source(base):
        return ResolvedSource("github", base)
    if is_url(base):
        return ResolvedSource("url", base)
    return ResolvedSource("path", base)


def resolve_source(
    source: str | None = None, *, version: str = PAYLOAD_VERSION
) -> ResolvedSource:
    """Which source an install reads: the configured one, or the official Release when a local one
    has no payload.

    A configured ``https://`` or ``github://`` source is used exactly as configured. A local path is
    used as long as ``<path>/<version>/manifest.json`` is there; when it is not — an installer-only
    Release ships no ``payload/`` folder, though its spawn still sets the variable — this is where
    the official payload Release takes over, with a ``note`` naming **both** the manifest that was
    absent and the URL the bytes will come from. That note is the visibility the fallback must
    have: nothing here ever guesses silently (SP-8 4.4's "say what you looked for" rule, one level
    up).

    This is the *install* path's resolution (:func:`install_cuda`) and the state line's
    (:func:`cuda_state`), both of which tell the person what will happen. A reader uses
    :func:`_classify_source` instead: :func:`load_manifest` reads exactly the source it is given.
    """
    base = payload_source() if source is None else source
    resolved = _classify_source(base)
    if resolved.kind != "path":
        return resolved
    manifest = Path(resolved.location) / version / MANIFEST_NAME
    if manifest.is_file():
        return resolved
    # Two different facts, two different sentences: a source that was never configured, and a
    # source that *was* configured (a release spawn always sets it) whose manifest is missing.
    # Order matters: the detail line is clipped at a fixed length further up, so the absent manifest
    # and the URL it is replaced by come first and the provenance of the source comes last.
    configured = _configured_source()
    named = (
        f"{PAYLOAD_SOURCE_ENV} is set to {base}" if configured else f"{PAYLOAD_SOURCE_ENV} is unset"
    )
    release = github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME, version=version)
    note = f"no payload at {manifest}; downloading from {release} ({named})"
    return ResolvedSource("github", OFFICIAL_PAYLOAD_REPO, note)


def cuda_packages() -> tuple[str, ...]:
    """The six ``nvidia/<package>`` subtrees the payload carries.

    Read from :data:`allice_core.voice.stt._CUDA_DLL_SUBDIRS` — the walk
    :func:`~allice_core.voice.stt.register_cuda_libraries` performs — instead of repeating the list
    here, so the payload and the loader cannot drift apart. Imported lazily: ``stt`` pulls numpy and
    this module is imported from inside the loader.
    """
    from allice_core.voice.stt import _CUDA_DLL_SUBDIRS

    return tuple(package for package, _leaf in _CUDA_DLL_SUBDIRS)


def cuda_destination(version: str = PAYLOAD_VERSION) -> Path:
    """``<data home>/payload/cuda/<version>`` — the root the ``nvidia/`` tree lives under."""
    return data_dir() / PAYLOAD_DIR_NAME / PAYLOAD_FAMILY / version


def cuda_roots() -> tuple[Path, ...]:
    """The installed payload's ``nvidia/`` directory, or ``()`` when nothing is installed.

    Returns the ``nvidia/`` level — the same level ``importlib.util.find_spec("nvidia")`` reports —
    because :func:`~allice_core.voice.stt.register_cuda_libraries` joins each location with
    ``<package>/bin``. Cheap and offline: one ``is_file`` and one ``is_dir``, never a manifest read
    and never a network call, because this runs on the model-load path.
    """
    destination = cuda_destination()
    root = destination / NVIDIA_DIRNAME
    if (destination / COMPLETE_MARKER).is_file() and root.is_dir():
        return (root,)
    return ()


def cuda_state() -> CudaState:
    """Whether the payload is installed, and — when it is not — why that might be.

    ``done`` means the ``.complete`` marker and the ``nvidia/`` tree are both there, which is what
    lets a reinstall report ``cuda:"done"`` on its first ``GET /voice/prefetch`` (SP-8 4.4(d))
    instead of offering a second 2 474 MB download. Otherwise ``idle``, carrying the fallback's own
    sentence when the configured local source has no manifest — the tab then reads both the path
    that was absent and the URL the payload will be downloaded from, before the button is pressed.
    """
    destination = cuda_destination()
    root = destination / NVIDIA_DIRNAME
    if (destination / COMPLETE_MARKER).is_file() and root.is_dir():
        return CudaState("done", f"installed in {root}")
    # ``note`` is not ``None`` only for the visible fallback; a remote source is used as configured
    # and has nothing to report offline, which is why it stays a bare ``idle``.
    return CudaState("idle", resolve_source().note)


def load_manifest(
    source: str | None = None,
    *,
    version: str = PAYLOAD_VERSION,
    opener: UrlOpener | None = None,
) -> PayloadManifest:
    """Read and validate the manifest (the trust root) of exactly ``source``.

    ``source`` defaults to :func:`payload_source`, and :func:`_classify_source` decides what it
    means: ``<path>/<version>/manifest.json`` on disk, ``<base>/<version>/manifest.json`` for an
    http(s) base URL, or the ``manifest.json`` **asset** of the ``payload-<version>`` Release for a
    ``github://`` source. A remote manifest is fetched through the injected ``opener`` (``urlopen``
    by default). Every failure is a :class:`PayloadError` naming what was looked for — the path, or
    the URL, never "the payload".

    No fallback happens here: the official Release takes over only in :func:`install_cuda`, which
    resolves first and passes the resolved source. A missing local manifest therefore still fails
    with the path it looked for, exactly as before the GitHub kind existed.
    """
    resolved = _classify_source(payload_source() if source is None else source)
    if resolved.kind == "path":
        path = Path(resolved.location) / version / MANIFEST_NAME
        location = str(path)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise PayloadError(f"could not read {path}: {exc}") from exc
    else:
        location = _manifest_url(resolved, version=version)
        open_url = opener if opener is not None else _default_opener
        try:
            with contextlib.closing(open_url(location)) as stream:
                raw = stream.read()
        except Exception as exc:
            raise PayloadError(f"could not fetch {location}: {exc}") from exc
    return _parse_manifest(raw, version=version, location=location)


def install_cuda(
    *,
    source: str | None = None,
    version: str = PAYLOAD_VERSION,
    destination: Path | None = None,
    opener: UrlOpener | None = None,
    progress: ProgressReporter | None = None,
    detail: DetailReporter | None = None,
) -> Path:
    """Install every manifest entry under ``destination`` and return that directory.

    Each file is streamed to ``<destination>/.tmp/<name>.part``, compared against the manifest's
    ``size`` and ``sha256``, then moved into place with :func:`os.replace`; only when every entry
    verified is the ``.complete`` marker written, carrying the manifest's own sha256. A mismatch
    deletes the part file and raises :class:`PayloadError` naming the entry, so no partial artifact
    survives and a half-downloaded payload can never read as installed.

    **Where the bytes come from** is :func:`resolve_source`'s answer and nothing else: a local tree,
    an http(s) base URL, or a ``github://`` Release. The destination layout, the ``.part`` staging
    and the verification above are identical for all three — the source kind only changes the URL
    an entry is read from. When the source had to fall back to the official Release, or is remote at
    all, ``detail`` receives one line naming what will be downloaded before the transfer starts (and
    the fallback is logged as a warning); a fallback that then fails raises with that note in front
    of the URL that failed. A GitHub source adds one short line when the manifest lists an entry of
    ``0`` bytes, because that file is created here rather than downloaded (GitHub refuses 0-byte
    Release assets) — see :func:`_copy_entry`.

    Idempotent: a destination whose ``.complete`` marker already carries this manifest's digest is
    returned untouched (a reinstall reads ``done`` instead of downloading 2 474 MB again).
    """
    base = payload_source() if source is None else source
    resolved = resolve_source(base, version=version)
    announcement = _announcement(resolved, version=version)
    if announcement is not None:
        # A fallback is a warning (it is a deviation from what was configured); a remote source the
        # caller asked for is merely informative. Either way it is never silent.
        if resolved.note is not None:
            logger.warning("cuda payload: %s", announcement)
        else:
            logger.info("cuda payload: %s", announcement)
        _report_detail(detail, announcement)
    try:
        manifest = load_manifest(resolved.location, version=version, opener=opener)
    except PayloadError as exc:
        if resolved.note is None:
            raise
        # The configured local payload was absent *and* the fallback could not be fetched: one
        # message naming the manifest that is missing in front of the URL that failed, in that
        # order, because the detail line is clipped from the right.
        raise PayloadError(f"no payload at {Path(base) / version / MANIFEST_NAME}; {exc}") from exc
    target = destination if destination is not None else cuda_destination(version)
    if _complete_matches(target, manifest):
        logger.info("the cuda payload in %s is already installed", target)
        return target

    if resolved.kind == "github":
        # A Release cannot store a 0-byte asset, so those entries are written here. One line, in the
        # same detail style as the source announcement, and only when there is something to say.
        empty = [entry.path for entry in manifest.files if entry.size == 0]
        if empty:
            note = (
                f"{len(empty)} empty entr{'y is' if len(empty) == 1 else 'ies are'} created locally "
                f"(GitHub refuses 0-byte Release assets): {', '.join(empty)}"
            )
            logger.info("cuda payload: %s", note)
            _report_detail(detail, note)

    tmp = target / TMP_DIRNAME
    tmp.mkdir(parents=True, exist_ok=True)
    open_url = opener if opener is not None else _default_opener
    total_files = len(manifest.files)
    done_bytes = 0
    _report(progress, PayloadProgress(0, total_files, 0, manifest.total_bytes))
    for index, entry in enumerate(manifest.files, start=1):
        part = tmp / _part_name(entry.path)
        try:
            _copy_entry(entry, source=resolved, version=version, part=part, opener=open_url)
        except Exception:
            part.unlink(missing_ok=True)
            raise
        final = target / entry.path
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(part, final)
        done_bytes += entry.size
        _report(progress, PayloadProgress(index, total_files, done_bytes, manifest.total_bytes))
    with contextlib.suppress(OSError):
        tmp.rmdir()  # empty once every part was moved into place
    _write_marker(target, manifest)
    logger.info(
        "cuda payload installed in %s (%d files, %.0f MB)",
        target,
        total_files,
        manifest.total_bytes / _BYTES_PER_MB,
    )
    return target


def _parse_manifest(raw: bytes, *, version: str, location: str) -> PayloadManifest:
    """Validate one manifest document; every message names ``location`` and the offending entry."""
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PayloadError(f"{location} is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise PayloadError(f"{location} is not a JSON object")
    declared = document.get("version")
    if isinstance(declared, str) and declared and declared != version:
        raise PayloadError(f"{location} declares version {declared}, expected {version}")
    entries = document.get("files")
    if not isinstance(entries, list) or not entries:
        raise PayloadError(f"{location} lists no files")
    files = tuple(_manifest_file(entry, location) for entry in entries)
    declared_total = document.get("totalBytes")
    total_bytes = (
        declared_total
        if isinstance(declared_total, int) and not isinstance(declared_total, bool)
        else sum(entry.size for entry in files)
    )
    return PayloadManifest(
        version=version,
        total_bytes=total_bytes,
        files=files,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def _manifest_file(entry: object, location: str) -> ManifestFile:
    """One validated ``{"path", "size", "sha256"}`` entry."""
    if not isinstance(entry, dict):
        raise PayloadError(f"{location} has a file entry that is not an object")
    path = _relative_path(entry.get("path"), location)
    size = entry.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise PayloadError(f"{location}: {path} has no valid size")
    digest = entry.get("sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        raise PayloadError(f"{location}: {path} has no valid sha256")
    return ManifestFile(path=str(path), size=size, sha256=digest.lower())


def _relative_path(raw: object, location: str) -> PurePosixPath:
    """The entry's path, or a refusal: it must stay inside the destination's ``nvidia/`` tree.

    The manifest is the trust root, but "trusted" still must not mean "may write anywhere": a
    traversal or an absolute path in a manifest would let a corrupted file escape the payload
    directory, so those are rejected before anything is opened.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise PayloadError(f"{location} has an entry without a path")
    text = raw.strip().replace("\\", "/")
    path = PurePosixPath(text)
    parts = path.parts
    if path.is_absolute() or ".." in parts or (parts and ":" in parts[0]):
        raise PayloadError(f"{location} lists an unsafe path: {raw}")
    if len(parts) < 4 or parts[0] != NVIDIA_DIRNAME or parts[2] != BIN_DIRNAME:
        raise PayloadError(f"{location}: {raw} is not nvidia/<package>/bin/<file>")
    packages = cuda_packages()
    if parts[1] not in packages:
        raise PayloadError(
            f"{location}: {raw} is not one of the payload's CUDA subtrees "
            f"({', '.join(packages)})"
        )
    return path


def _part_name(relative: str) -> str:
    """The ``.part`` name for one entry: its path flattened, so the staging dir stays one level."""
    return f"{relative.replace('/', '__')}.part"


def _copy_entry(
    entry: ManifestFile,
    *,
    source: ResolvedSource,
    version: str,
    part: Path,
    opener: UrlOpener,
) -> None:
    """Fetch (URL, GitHub Release) or read (path) one entry into ``part`` and verify it.

    A GitHub Release is a remote source with one difference, and it is GitHub's: a 0-byte asset
    cannot be uploaded (``Bad Content-Length``), so an entry whose manifest ``size`` is ``0`` is
    written here as the empty file rather than fetched. Verification is not skipped — the empty
    bytes go through the same :func:`_write_verified` pass, whose size and sha256 checks must agree
    with the manifest entry, exactly as they do for a downloaded DLL.
    """
    if source.kind == "github" and entry.size == 0:
        _write_verified(io.BytesIO(b""), part, entry)
        return
    if source.kind != "path":
        url = _entry_url(source, entry.path, version=version)
        # Only a Release asset names its URL in a verification failure. An `https://` base URL is the
        # pre-existing source kind, whose failure text S2 freezes ("the failure/detail lines must
        # survive unchanged"); a Release asset has no directory layout, so its path alone would not
        # say which flat name failed. Same reason the fetch failure below has always named the URL.
        origin = url if source.kind == "github" else None
        try:
            with contextlib.closing(opener(url)) as stream:
                _write_verified(stream, part, entry, origin=origin)
        except PayloadError:
            raise
        except Exception as exc:
            raise PayloadError(f"could not fetch {entry.path} from {url}: {exc}") from exc
        return
    origin = Path(source.location) / version / entry.path
    try:
        stream = origin.open("rb")
    except OSError as exc:
        raise PayloadError(f"could not read {entry.path} from {origin}: {exc}") from exc
    with stream:
        _write_verified(stream, part, entry)


def _manifest_url(source: ResolvedSource, *, version: str) -> str:
    """The URL the manifest is read from for a remote source (a Release asset, or base + path)."""
    if source.kind == "github":
        return github_asset_url(source.location, MANIFEST_NAME, version=version)
    return f"{source.location.rstrip('/')}/{version}/{MANIFEST_NAME}"


def _entry_url(source: ResolvedSource, relative: str, *, version: str) -> str:
    """One entry's URL: a flat Release asset for ``github``, ``<base>/<version>/<path>`` else."""
    if source.kind == "github":
        return github_asset_url(source.location, github_asset_name(relative), version=version)
    return f"{source.location.rstrip('/')}/{version}/{relative}"


def _announcement(source: ResolvedSource, *, version: str) -> str | None:
    """The one line naming where the payload comes from, or ``None`` for a local tree.

    The fallback's own note is used as-is (it already names the absent path *and* the URL), so the
    text a person reads is identical whether it arrives from :func:`cuda_state` or from the job.
    """
    if source.note is not None:
        return source.note
    if source.kind == "path":
        return None
    return f"downloading the payload from {_manifest_url(source, version=version)}"


def _write_verified(
    reader: BinaryIO, part: Path, entry: ManifestFile, *, origin: str | None = None
) -> None:
    """Stream ``reader`` into ``part``, hashing as it goes, and refuse a size/sha256 mismatch.

    ``origin`` is the Release asset URL a ``github://`` entry came from, named in a refusal so a
    corrupted *download* says which flat name it was. A ``url`` or ``path`` source passes nothing,
    so its message names the entry only — the shape every existing pin and every baseline log line
    already has.
    """
    where = f" from {origin}" if origin is not None else ""
    digest = hashlib.sha256()
    written = 0
    with part.open("wb") as handle:
        while True:
            block = reader.read(_COPY_CHUNK)
            if not block:
                break
            handle.write(block)
            digest.update(block)
            written += len(block)
    if written != entry.size:
        raise PayloadError(f"{entry.path}{where}: expected {entry.size} bytes, received {written}")
    actual = digest.hexdigest()
    if actual != entry.sha256:
        raise PayloadError(
            f"{entry.path}{where}: sha256 mismatch (expected {entry.sha256}, got {actual})"
        )


def _complete_matches(target: Path, manifest: PayloadManifest) -> bool:
    """True when the marker records *this* manifest's digest (a different payload reinstalls)."""
    marker = target / COMPLETE_MARKER
    if not marker.is_file():
        return False
    try:
        document = json.loads(marker.read_text("utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(document, dict) and document.get("manifestSha256") == manifest.sha256


def _write_marker(target: Path, manifest: PayloadManifest) -> None:
    """Write ``.complete`` last, atomically: a truncated marker must not read as installed."""
    document = {
        "version": manifest.version,
        "manifestSha256": manifest.sha256,
        "totalBytes": manifest.total_bytes,
        "files": len(manifest.files),
        "installedAt": time.time(),
    }
    marker = target / COMPLETE_MARKER
    staging = marker.with_name(f"{marker.name}.part")
    staging.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    os.replace(staging, marker)


def _report(progress: ProgressReporter | None, event: PayloadProgress) -> None:
    """Hand one progress event to the caller's reporter, if any."""
    if progress is not None:
        progress(event)


def _report_detail(detail: DetailReporter | None, text: str) -> None:
    """Hand one detail line to the caller's reporter, if any."""
    if detail is not None:
        detail(text)


def _default_opener(url: str) -> BinaryIO:
    """Open ``url`` for reading with the payload user agent (``URLError`` on any failure)."""
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    return cast(BinaryIO, urllib.request.urlopen(request))  # the configured base URL only
