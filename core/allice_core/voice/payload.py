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

``ALLICE_PAYLOAD_SOURCE`` is an ``https://``/``http://`` base URL (each entry is fetched from
``<base>/<version>/<path>``) **or** a filesystem path (each entry is copied from
``<path>/<version>/<path>``; relative values resolve against the process's working directory, which
is a development/test convenience). The release spawn always sets it (SP-8 node 4.3) and a
development run falls back to ``core/dist-payload``. **No URL is compiled in** and there is no other
configuration.

The manifest is the trust root. It lists every file with ``path``, ``size`` and ``sha256``; each
file is written to ``<destination>/.tmp/<name>.part``, compared with the manifest, and only then
moved into place, and the ``.complete`` marker — carrying the manifest's own sha256 — is written
last. A file that does not match is deleted rather than installed, so a half-downloaded payload can
never read as installed. For a URL source TLS is what authenticates the manifest, for a path source
it is the file on disk: this is **integrity against a truncated or corrupted transfer, not
authenticity against a hostile host**, and no signature scheme is claimed.

Nothing here downloads on its own. The only caller is the ``/voice/prefetch`` job
(:mod:`allice_core.voice.prefetch_job`), and only after an explicit POST.
"""

from __future__ import annotations

import contextlib
import hashlib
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
    "PAYLOAD_SOURCE_ENV",
    "PAYLOAD_VERSION",
    "CudaState",
    "ManifestFile",
    "PayloadError",
    "PayloadManifest",
    "PayloadProgress",
    "UrlOpener",
    "cuda_destination",
    "cuda_packages",
    "cuda_roots",
    "cuda_state",
    "install_cuda",
    "is_url",
    "load_manifest",
    "payload_source",
]

logger = logging.getLogger(__name__)

#: The one configuration: an https base URL or a filesystem path (see the module docstring).
PAYLOAD_SOURCE_ENV: Final = "ALLICE_PAYLOAD_SOURCE"

#: The payload release. ``<source>/<version>/manifest.json`` and ``payload/cuda/<version>`` both
#: carry it, so a future payload is a new directory and never an in-place upgrade.
PAYLOAD_VERSION: Final = "1"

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


@dataclass(frozen=True, slots=True)
class CudaState:
    """Whether the payload is installed — the ``cuda`` family's idle/done answer."""

    state: Literal["idle", "done"]
    detail: str | None = None
    version: str = PAYLOAD_VERSION


#: ``urlopen``-shaped seam, mirrored from :mod:`allice_core.voice.prefetch` (``:89-96``) so a URL
#: source and a directory source are both testable with no network.
UrlOpener: TypeAlias = Callable[[str], BinaryIO]

#: Called after every verified file (and once before the first), never on the event loop.
ProgressReporter: TypeAlias = Callable[[PayloadProgress], None]


def is_url(source: str) -> bool:
    """True when the configured source is an http(s) base URL rather than a path."""
    lowered = source.strip().lower()
    return lowered.startswith("https://") or lowered.startswith("http://")


def payload_source() -> str:
    """The configured source: ``ALLICE_PAYLOAD_SOURCE``, else the development ``dist-payload``.

    Never empty, so every caller has a value it can name in a detail line: a build with nothing to
    download from says which path it looked for rather than "not configured".
    """
    configured = os.environ.get(PAYLOAD_SOURCE_ENV, "").strip()
    if configured:
        return configured
    return str(DEV_PAYLOAD_DIR)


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
    instead of offering a second 2 474 MB download. Otherwise ``idle``, with a ``detail`` naming the
    source that was looked for when a path source has no manifest, so a build with nothing to
    download from says so before the button is pressed.
    """
    destination = cuda_destination()
    root = destination / NVIDIA_DIRNAME
    if (destination / COMPLETE_MARKER).is_file() and root.is_dir():
        return CudaState("done", f"installed in {root}")
    source = payload_source()
    if is_url(source):
        return CudaState("idle")
    manifest = Path(source) / PAYLOAD_VERSION / MANIFEST_NAME
    if not manifest.is_file():
        # Two different facts, two different sentences: a source that was never configured, and a
        # source that *was* configured (a release spawn always sets it) whose manifest is missing.
        # The old line claimed the variable was unset in both cases, which was false in the second
        # and the one thing the packaged build reported (SP-8 4.4/4.2 copy defect, fixed in 6.1).
        configured = os.environ.get(PAYLOAD_SOURCE_ENV, "").strip()
        named = (
            f"{PAYLOAD_SOURCE_ENV} is set to {source}"
            if configured
            else f"{PAYLOAD_SOURCE_ENV} is unset"
        )
        return CudaState("idle", f"no payload source: {named} and {manifest} does not exist")
    return CudaState("idle")


def load_manifest(
    source: str | None = None,
    *,
    version: str = PAYLOAD_VERSION,
    opener: UrlOpener | None = None,
) -> PayloadManifest:
    """Read and validate ``<source>/<version>/manifest.json`` (the trust root).

    ``source`` defaults to :func:`payload_source`. A URL is fetched through the injected ``opener``
    (``urlopen`` by default), a path is read from disk. Every failure is a :class:`PayloadError`
    naming what was looked for, because the Voice tab shows that text verbatim.
    """
    base = payload_source() if source is None else source
    location = f"{base.rstrip('/')}/{version}/{MANIFEST_NAME}"
    if is_url(base):
        open_url = opener if opener is not None else _default_opener
        try:
            with contextlib.closing(open_url(location)) as stream:
                raw = stream.read()
        except Exception as exc:
            raise PayloadError(f"could not fetch {location}: {exc}") from exc
    else:
        path = Path(base) / version / MANIFEST_NAME
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise PayloadError(f"could not read {path}: {exc}") from exc
    return _parse_manifest(raw, version=version, location=location)


def install_cuda(
    *,
    source: str | None = None,
    version: str = PAYLOAD_VERSION,
    destination: Path | None = None,
    opener: UrlOpener | None = None,
    progress: ProgressReporter | None = None,
) -> Path:
    """Install every manifest entry under ``destination`` and return that directory.

    Each file is streamed to ``<destination>/.tmp/<name>.part``, compared against the manifest's
    ``size`` and ``sha256``, then moved into place with :func:`os.replace`; only when every entry
    verified is the ``.complete`` marker written, carrying the manifest's own sha256. A mismatch
    deletes the part file and raises :class:`PayloadError` naming the entry, so no partial artifact
    survives and a half-downloaded payload can never read as installed.

    Idempotent: a destination whose ``.complete`` marker already carries this manifest's digest is
    returned untouched (a reinstall reads ``done`` instead of downloading 2 474 MB again).
    """
    base = payload_source() if source is None else source
    manifest = load_manifest(base, version=version, opener=opener)
    target = destination if destination is not None else cuda_destination(version)
    if _complete_matches(target, manifest):
        logger.info("the cuda payload in %s is already installed", target)
        return target

    tmp = target / TMP_DIRNAME
    tmp.mkdir(parents=True, exist_ok=True)
    open_url = opener if opener is not None else _default_opener
    total_files = len(manifest.files)
    done_bytes = 0
    _report(progress, PayloadProgress(0, total_files, 0, manifest.total_bytes))
    for index, entry in enumerate(manifest.files, start=1):
        part = tmp / _part_name(entry.path)
        try:
            _copy_entry(entry, source=base, version=version, part=part, opener=open_url)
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
    source: str,
    version: str,
    part: Path,
    opener: UrlOpener,
) -> None:
    """Fetch (URL) or read (path) one entry into ``part`` and verify it against the manifest."""
    if is_url(source):
        url = f"{source.rstrip('/')}/{version}/{entry.path}"
        try:
            with contextlib.closing(opener(url)) as stream:
                _write_verified(stream, part, entry)
        except PayloadError:
            raise
        except Exception as exc:
            raise PayloadError(f"could not fetch {entry.path} from {url}: {exc}") from exc
        return
    origin = Path(source) / version / entry.path
    try:
        stream = origin.open("rb")
    except OSError as exc:
        raise PayloadError(f"could not read {entry.path} from {origin}: {exc}") from exc
    with stream:
        _write_verified(stream, part, entry)


def _write_verified(reader: BinaryIO, part: Path, entry: ManifestFile) -> None:
    """Stream ``reader`` into ``part``, hashing as it goes, and refuse a size/sha256 mismatch."""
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
        raise PayloadError(f"{entry.path}: expected {entry.size} bytes, received {written}")
    actual = digest.hexdigest()
    if actual != entry.sha256:
        raise PayloadError(f"{entry.path}: sha256 mismatch (expected {entry.sha256}, got {actual})")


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


def _default_opener(url: str) -> BinaryIO:
    """Open ``url`` for reading with the payload user agent (``URLError`` on any failure)."""
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    return cast(BinaryIO, urllib.request.urlopen(request))  # the configured base URL only
