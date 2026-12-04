"""Fetch the speech models **once, at build time** — the runtime never downloads anything.

The sidecar loads every model from a local directory (:mod:`allice_core.voice.assets` resolves
them) and must boot to ``/health`` with no network at all. This module is the explicit prefetch
step that puts the files there, and it is the only place in the package that talks to the
network::

    uv run python -m allice_core.voice.prefetch                 # whisper medium + Kokoro
    uv run python -m allice_core.voice.prefetch --check       # are they already there?
    uv run python -m allice_core.voice.prefetch --force       # re-download / repair
    uv run python -m allice_core.voice.prefetch --kind tts    # only the Kokoro graph

Two sources, one destination root:

* **whisper** — ``Systran/faster-whisper-medium`` on the Hub, into
  ``%APPDATA%\\Allice\\models\\faster-whisper\\medium`` (or
  ``$XDG_CONFIG_HOME/Allice/models/...``). Files land **flat** (``snapshot_download`` with
  ``local_dir``), which is the layout ``WhisperModel(path)`` expects — no Hub cache symlinks,
  which Windows refuses to create without developer mode.
* **Kokoro-82M** — ``kokoro-v1.0.onnx`` and ``voices-v1.0.bin`` from the kokoro-onnx model-files
  release (the Kokoro-82M Hub repo carries only the PyTorch weights), into
  ``models/kokoro``. Plain HTTPS, streamed to a temporary file and renamed, so an interrupted
  download can never look complete.

``ALLICE_MODELS_DIR`` relocates the cache and ``--dir`` points at one explicit whisper directory
(``--tts-dir`` for Kokoro).

Weight licensing: whisper is MIT (OpenAI weights, converted by Systran); Kokoro-82M is
Apache-2.0. Check the release terms before a commercial build.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import BinaryIO, Final, cast

from allice_core.voice.assets import (
    DEFAULT_STT_MODEL_SIZE,
    KOKORO_DIRNAME,
    KOKORO_MODEL_FILE,
    KOKORO_VOICES_FILE,
    STT_WEIGHTS_FILE,
    kokoro_model_dir,
    stt_model_dir,
)
from allice_core.voice.stt import PREFETCH_COMMAND, REQUIRED_WEIGHT_FILES, SttModelError

__all__ = [
    "ALLOW_PATTERNS",
    "KOKORO_FILES",
    "KOKORO_RELEASE_TAG",
    "KOKORO_URL_TEMPLATE",
    "REPO_TEMPLATE",
    "is_prefetched",
    "kokoro_is_prefetched",
    "main",
    "prefetch",
    "prefetch_kokoro",
]

#: Systran's CTranslate2 conversions are the ones faster-whisper documents.
REPO_TEMPLATE: Final = "Systran/faster-whisper-{model}"

#: Everything ctranslate2 + the tokenizer need, and nothing else (no README, no test WAVs).
ALLOW_PATTERNS: Final[tuple[str, ...]] = (
    "config.json",
    "model.bin",
    "preprocessor_config.json",
    "tokenizer.json",
    "vocabulary.*",
)

#: Release that carries the ONNX export kokoro-onnx loads (v1.1 ships the same v1.0 files plus zh).
KOKORO_RELEASE_TAG: Final = "model-files-v1.1"

KOKORO_URL_TEMPLATE: Final = (
    "https://github.com/thewh1teagle/kokoro-onnx/releases/download/{tag}/{name}"
)

#: The two files ``Kokoro(model, voices)`` opens.
KOKORO_FILES: Final[tuple[str, ...]] = (KOKORO_MODEL_FILE, KOKORO_VOICES_FILE)

#: ``urlopen``-shaped seam: ``opener(url) -> readable binary stream``. Injected by the tests.
UrlOpener = Callable[[str], BinaryIO]

#: Chunk size for the streamed copy (1 MiB keeps the progress log honest and memory flat).
_COPY_CHUNK: Final = 1024 * 1024

#: Some CDNs reject the default urllib agent.
_USER_AGENT: Final = "allice-core-prefetch/1.0"


def _is_usable(file: Path) -> bool:
    """A file that is there and could hold a weights graph — never a zero-byte stub.

    Presence alone is not "installed": a truncated ``model.bin`` or an empty graph would
    otherwise read as ``done`` and block every repair path, because the job's idempotence
    check and the disk-truth status both go through these predicates.
    """
    try:
        return file.is_file() and file.stat().st_size > 0
    except OSError:  # deleted between the check and the stat: a missing file
        return False


def is_prefetched(directory: Path) -> bool:
    """True when every file a whisper load needs is on disk **and usable**."""
    return all(_is_usable(directory / name) for name in REQUIRED_WEIGHT_FILES)


def kokoro_is_prefetched(directory: Path) -> bool:
    """True when the Kokoro graph and its voice styles are on disk **and usable**."""
    return all(_is_usable(directory / name) for name in KOKORO_FILES)


def prefetch(
    model: str = DEFAULT_STT_MODEL_SIZE,
    destination: Path | None = None,
    *,
    force: bool = False,
) -> Path:
    """Download ``model`` into ``destination`` and return the directory.

    Idempotent: an already-complete directory is returned untouched unless ``force`` is set. The
    Hub client is imported lazily so the rest of the package never pays for it.
    """
    target = destination if destination is not None else stt_model_dir(model)
    if is_prefetched(target) and not force:
        return target

    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:  # pragma: no cover - huggingface_hub ships with faster-whisper
        raise SttModelError(
            f"huggingface_hub is not installed ({exc}); run `uv sync` first"
        ) from exc

    target.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=REPO_TEMPLATE.format(model=model),
        local_dir=str(target),
        allow_patterns=list(ALLOW_PATTERNS),
        force_download=force,
    )

    if not is_prefetched(target):
        missing = [name for name in REQUIRED_WEIGHT_FILES if not (target / name).is_file()]
        raise SttModelError(
            f"{REPO_TEMPLATE.format(model=model)} did not provide {', '.join(missing)}"
        )
    return target


def prefetch_kokoro(
    destination: Path | None = None,
    *,
    force: bool = False,
    opener: UrlOpener | None = None,
) -> Path:
    """Download the Kokoro ONNX graph and voice styles into ``destination``.

    Idempotent per file: a file that is already there is left alone unless ``force`` is set, so a
    half-finished cache is repaired by re-running the command instead of re-downloading 350 MB.
    Each file is streamed next to its final name and moved into place only when the copy finished,
    which is what makes ``is_prefetched`` mean "usable" rather than "started".
    """
    target = destination if destination is not None else kokoro_model_dir()
    missing = [name for name in KOKORO_FILES if force or not (target / name).is_file()]
    if not missing:
        return target

    target.mkdir(parents=True, exist_ok=True)
    open_url = opener if opener is not None else _default_opener
    for name in missing:
        url = KOKORO_URL_TEMPLATE.format(tag=KOKORO_RELEASE_TAG, name=name)
        partial = target / f"{name}.part"
        try:
            with contextlib.closing(open_url(url)) as response, partial.open("wb") as handle:
                while True:
                    block = response.read(_COPY_CHUNK)
                    if not block:
                        break
                    handle.write(block)
        except Exception as exc:
            partial.unlink(missing_ok=True)
            detail = str(exc).strip() or type(exc).__name__
            raise SttModelError(f"could not download {name} from {url}: {detail}") from exc
        partial.replace(target / name)

    missing_after = [name for name in KOKORO_FILES if not (target / name).is_file()]
    if missing_after:
        raise SttModelError(f"{KOKORO_RELEASE_TAG} did not provide {', '.join(missing_after)}")
    return target


def _default_opener(url: str) -> BinaryIO:
    """Open ``url`` for reading with the prefetch user agent (URLError on any failure)."""
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    return cast(BinaryIO, urllib.request.urlopen(request))  # fixed HTTPS release URLs only


def _directory_size(directory: Path) -> int:
    return sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())


def _report(prefix: str, directory: Path, present: bool) -> int:
    """One line per model family; returns 0 when it is ready, 1 when something is missing."""
    if present:
        megabytes = _directory_size(directory) / (1024 * 1024)
        print(f"{prefix}: ready at {directory} ({megabytes:.0f} MiB)")
        return 0
    print(f"{prefix}: missing at {directory} (run `{PREFETCH_COMMAND}`)")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point (``python -m allice_core.voice.prefetch``)."""
    parser = argparse.ArgumentParser(
        prog=PREFETCH_COMMAND,
        description="Download the local speech models (build time only).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_STT_MODEL_SIZE,
        help=f"whisper size to fetch (default: {DEFAULT_STT_MODEL_SIZE})",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=None,
        help="explicit whisper destination (default: the Allice models cache)",
    )
    parser.add_argument(
        "--tts-dir",
        type=Path,
        default=None,
        help="explicit Kokoro destination (default: the Allice models cache)",
    )
    parser.add_argument(
        "--kind",
        choices=("all", "stt", "tts"),
        default="all",
        help="which model family to fetch or check (default: all)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-download even when the files already look complete",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="only report whether the models are present",
    )
    args = parser.parse_args(argv)

    stt_target = args.dir if args.dir is not None else stt_model_dir(str(args.model))
    tts_target = args.tts_dir if args.tts_dir is not None else kokoro_model_dir()
    want_stt = args.kind in ("all", "stt")
    want_tts = args.kind in ("all", "tts")
    status = 0

    if want_stt:
        if args.check:
            status |= _report(f"whisper {args.model}", stt_target, is_prefetched(stt_target))
        else:
            try:
                resolved = prefetch(str(args.model), stt_target, force=bool(args.force))
            except Exception as exc:
                print(f"prefetch failed: {exc}", file=sys.stderr)
                return 1
            in_mib = _directory_size(resolved) / (1024 * 1024)
            print(
                f"whisper {args.model}: {resolved} ({in_mib:.0f} MiB, {STT_WEIGHTS_FILE} present)"
            )

    if want_tts:
        if args.check:
            status |= _report("kokoro", tts_target, kokoro_is_prefetched(tts_target))
        else:
            try:
                resolved = prefetch_kokoro(tts_target, force=bool(args.force))
            except Exception as exc:
                print(f"prefetch failed: {exc}", file=sys.stderr)
                return 1
            in_mib = _directory_size(resolved) / (1024 * 1024)
            print(f"kokoro: {resolved} ({in_mib:.0f} MiB, {KOKORO_DIRNAME} voices present)")

    return status


if __name__ == "__main__":  # pragma: no cover - exercised through `main()` in the tests
    raise SystemExit(main())
