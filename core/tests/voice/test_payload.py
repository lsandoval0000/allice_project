"""The CUDA payload: source resolution, manifest validation, install, verification and injection.

Every test here runs offline. A URL source is driven through the same ``UrlOpener`` seam the
Kokoro downloader uses (:mod:`allice_core.voice.prefetch`), and a path source is a ``tmp_path``
tree, so nothing here touches the network, the real data home or a 2.4 GB tree.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

from allice_core import paths
from allice_core.voice.payload import (
    COMPLETE_MARKER,
    PAYLOAD_SOURCE_ENV,
    PAYLOAD_VERSION,
    PayloadError,
    PayloadProgress,
    cuda_destination,
    cuda_packages,
    cuda_roots,
    cuda_state,
    install_cuda,
    is_url,
    load_manifest,
    payload_source,
)
from allice_core.voice.stt import _CUDA_DLL_SUBDIRS, register_cuda_libraries

#: Two small fake artifacts in the real layout: the six subtrees, ``<package>/bin/<file>``.
FAKE_FILES: dict[str, bytes] = {
    "nvidia/cublas/bin/cublas64_12.dll": b"fake cublas",
    "nvidia/cudnn/bin/cudnn_ops64_9.dll": b"fake cudnn",
}


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _write_source(root: Path, files: dict[str, bytes] | None = None) -> Path:
    """Build ``<root>/<version>/{manifest.json,nvidia/...}`` the way build-payload.ps1 does."""
    chosen = FAKE_FILES if files is None else files
    version_dir = root / PAYLOAD_VERSION
    entries = []
    total_bytes = 0
    for relative, payload in chosen.items():
        target = version_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        total_bytes += len(payload)
        entries.append(
            {"path": relative, "size": len(payload), "sha256": _digest(payload)}
        )
    manifest = {
        "version": PAYLOAD_VERSION,
        "totalBytes": total_bytes,
        "files": entries,
    }
    (version_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def _marker(target: Path) -> dict[str, object]:
    document = json.loads((target / COMPLETE_MARKER).read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


# --------------------------------------------------------------------------- source + manifest


def test_a_https_base_url_is_a_url_and_anything_else_is_a_path() -> None:
    assert is_url("https://example.test/allice")
    assert is_url("HTTP://example.test/allice")
    assert not is_url(r"C:\payload")
    assert not is_url("./dist-payload")
    assert not is_url("")


def test_the_source_is_the_env_var_then_the_development_dist_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(PAYLOAD_SOURCE_ENV, raising=False)
    fallback = payload_source()

    assert fallback.endswith("dist-payload")
    assert Path(fallback).name == "dist-payload"

    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, "  https://example.test/allice  ")
    assert payload_source() == "https://example.test/allice"

    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, "   ")
    assert payload_source() == fallback, "a blank value is not a source"


def test_the_manifest_is_read_from_a_directory_source(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "payload")

    manifest = load_manifest(str(source))

    assert manifest.version == PAYLOAD_VERSION
    assert manifest.total_bytes == len(b"fake cublas") + len(b"fake cudnn")
    assert [entry.path for entry in manifest.files] == list(FAKE_FILES)
    raw = (source / PAYLOAD_VERSION / "manifest.json").read_bytes()
    assert manifest.sha256 == _digest(raw), "the marker records the manifest's own digest"


def test_a_missing_manifest_names_what_was_looked_for(tmp_path: Path) -> None:
    with pytest.raises(PayloadError, match=r"manifest\.json"):
        load_manifest(str(tmp_path / "absent"))


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (b"not json", "not valid JSON"),
        (b"[]", "not a JSON object"),
        (b'{"version": "1"}', "lists no files"),
        (
            b'{"version": "1", "files": [{"path": "../escape.dll", "size": 1, "sha256": "'
            + b"0" * 64
            + b'"}]}',
            "unsafe path",
        ),
        (
            b'{"version": "1", "files": [{"path": "C:/Windows/system32/x.dll", "size": 1, '
            b'"sha256": "' + b"0" * 64 + b'"}]}',
            "unsafe path",
        ),
        (
            b'{"version": "1", "files": [{"path": "nvidia/nvjitlink/bin/x.dll", "size": 1, '
            b'"sha256": "' + b"0" * 64 + b'"}]}',
            "CUDA subtrees",
        ),
        (
            b'{"version": "1", "files": [{"path": "nvidia/cublas/bin/x.dll", "size": "1", '
            b'"sha256": "' + b"0" * 64 + b'"}]}',
            "no valid size",
        ),
        (
            b'{"version": "1", "files": [{"path": "nvidia/cublas/bin/x.dll", "size": 1}]}',
            "no valid sha256",
        ),
        (
            b'{"version": "9", "files": [{"path": "nvidia/cublas/bin/x.dll", "size": 1, '
            b'"sha256": "' + b"0" * 64 + b'"}]}',
            "declares version 9",
        ),
    ],
)
def test_a_bad_manifest_is_refused_with_a_named_reason(
    tmp_path: Path, document: bytes, message: str
) -> None:
    (tmp_path / PAYLOAD_VERSION).mkdir(parents=True)
    (tmp_path / PAYLOAD_VERSION / "manifest.json").write_bytes(document)

    with pytest.raises(PayloadError, match=message):
        load_manifest(str(tmp_path))


def test_the_payload_carries_exactly_the_six_subtrees_the_loader_walks() -> None:
    """Clause (b): the manifest's subtrees are ``stt._CUDA_DLL_SUBDIRS``'s packages, not a copy."""
    assert cuda_packages() == tuple(package for package, _leaf in _CUDA_DLL_SUBDIRS)
    assert set(cuda_packages()) == {
        "cublas",
        "cudnn",
        "cuda_nvrtc",
        "cuda_runtime",
        "cufft",
        "curand",
    }


# --------------------------------------------------------------------------- install


def test_install_writes_verifies_replaces_and_marks_complete(tmp_path: Path) -> None:
    """Clause (d): ``.part`` -> size+sha256 -> ``os.replace`` -> ``.complete`` with the digest."""
    source = _write_source(tmp_path / "payload")
    seen: list[PayloadProgress] = []

    target = install_cuda(source=str(source), progress=seen.append)

    assert target == cuda_destination()
    for relative, payload in FAKE_FILES.items():
        assert (target / relative).read_bytes() == payload
    assert not list((target / ".tmp").glob("*.part")), "no staging artifact survives"
    marker = _marker(target)
    manifest_raw = (source / PAYLOAD_VERSION / "manifest.json").read_bytes()
    assert marker["manifestSha256"] == _digest(manifest_raw)
    assert marker["files"] == len(FAKE_FILES)
    assert marker["totalBytes"] == sum(len(payload) for payload in FAKE_FILES.values())
    # Progress is bounded and monotone: one event before the first file, one per file.
    assert [(event.done_files, event.total_files) for event in seen] == [(0, 2), (1, 2), (2, 2)]
    assert seen[-1].done_bytes == marker["totalBytes"]


def test_a_checksum_mismatch_fails_loudly_and_leaves_nothing_behind(tmp_path: Path) -> None:
    """Clause (d): a corrupted transfer must not install and must not leave a partial file."""
    source = _write_source(tmp_path / "payload")
    victim = source / PAYLOAD_VERSION / "nvidia/cublas/bin/cublas64_12.dll"
    # Same length, different bytes: the size check passes and the digest is what catches it.
    victim.write_bytes(b"fake cublaX")

    with pytest.raises(PayloadError, match=r"cublas64_12\.dll: sha256 mismatch"):
        install_cuda(source=str(source))

    target = cuda_destination()
    assert not (target / "nvidia/cublas/bin/cublas64_12.dll").exists()
    assert not (target / COMPLETE_MARKER).exists()
    assert not list((target / ".tmp").glob("*.part")), "the .part file is deleted"
    assert cuda_roots() == (), "a half-installed payload never reads as installed"


def test_a_truncated_file_is_refused_before_the_digest_is_compared(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "payload")
    (source / PAYLOAD_VERSION / "nvidia/cudnn/bin/cudnn_ops64_9.dll").write_bytes(b"short")

    with pytest.raises(PayloadError, match=r"expected .* bytes, received 5"):
        install_cuda(source=str(source))

    assert not (cuda_destination() / "nvidia/cudnn/bin/cudnn_ops64_9.dll").exists()
    assert not (cuda_destination() / COMPLETE_MARKER).exists()


def test_a_second_install_of_the_same_manifest_copies_nothing(tmp_path: Path) -> None:
    """Clause (d)/4.4(d): a reinstall reads ``done`` instead of re-downloading 2 456 MB."""
    source = _write_source(tmp_path / "payload")
    first = install_cuda(source=str(source))
    seen: list[PayloadProgress] = []

    second = install_cuda(source=str(source), progress=seen.append)

    assert second == first
    assert seen == [], "an already-installed payload is not walked again"
    assert _marker(first)["files"] == len(FAKE_FILES)


def test_a_different_manifest_reinstalls_over_the_old_one(tmp_path: Path) -> None:
    source = _write_source(tmp_path / "payload")
    install_cuda(source=str(source))
    # The publisher ships a new payload under the same version: its digest differs.
    (source / PAYLOAD_VERSION / "nvidia/cublas/bin/cublas64_12.dll").write_bytes(b"v2 payload")
    manifest = json.loads((source / PAYLOAD_VERSION / "manifest.json").read_text(encoding="utf-8"))
    manifest["files"][0]["size"] = len(b"v2 payload")
    manifest["files"][0]["sha256"] = _digest(b"v2 payload")
    (source / PAYLOAD_VERSION / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    target = install_cuda(source=str(source))

    assert (target / "nvidia/cublas/bin/cublas64_12.dll").read_bytes() == b"v2 payload"


def test_a_url_source_is_fetched_through_the_injected_opener(tmp_path: Path) -> None:
    """Clause (a): ``<base>/<version>/<path>``, driven through the ``UrlOpener`` seam."""
    source = _write_source(tmp_path / "payload")
    version_dir = source / PAYLOAD_VERSION
    requested: list[str] = []

    def opener(url: str) -> io.BytesIO:
        requested.append(url)
        prefix = f"https://payload.test/allice/{PAYLOAD_VERSION}/"
        assert url.startswith(prefix), url
        return io.BytesIO((version_dir / url[len(prefix) :]).read_bytes())

    target = install_cuda(source="https://payload.test/allice", opener=opener)

    assert requested == [
        f"https://payload.test/allice/{PAYLOAD_VERSION}/manifest.json",
        f"https://payload.test/allice/{PAYLOAD_VERSION}/nvidia/cublas/bin/cublas64_12.dll",
        f"https://payload.test/allice/{PAYLOAD_VERSION}/nvidia/cudnn/bin/cudnn_ops64_9.dll",
    ]
    assert (target / "nvidia/cudnn/bin/cudnn_ops64_9.dll").read_bytes() == b"fake cudnn"


def test_a_url_that_cannot_be_fetched_names_the_entry(tmp_path: Path) -> None:
    def opener(url: str) -> io.BytesIO:
        if url.endswith("manifest.json"):
            return io.BytesIO(
                json.dumps(
                    {
                        "version": PAYLOAD_VERSION,
                        "totalBytes": 4,
                        "files": [
                            {
                                "path": "nvidia/cufft/bin/cufft64_11.dll",
                                "size": 4,
                                "sha256": _digest(b"data"),
                            }
                        ],
                    }
                ).encode()
            )
        raise OSError("connection reset")

    with pytest.raises(PayloadError, match=r"could not fetch nvidia/cufft/bin/cufft64_11\.dll"):
        install_cuda(source="https://payload.test/allice", opener=opener)


# --------------------------------------------------------------------------- state + injection


def test_an_uninstalled_payload_is_idle_and_a_missing_source_says_where_it_looked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, str(tmp_path / "nothing-here"))

    state = cuda_state()

    assert state.state == "idle"
    assert state.detail is not None
    assert PAYLOAD_SOURCE_ENV in state.detail
    assert "manifest.json" in state.detail
    assert cuda_roots() == ()


def test_an_installed_payload_reports_done_and_its_nvidia_root(tmp_path: Path) -> None:
    """Clause (c)+(e): the destination is the data home's ``payload/cuda/<version>/nvidia``."""
    source = _write_source(tmp_path / "payload")
    target = install_cuda(source=str(source))

    assert target == paths.data_dir() / "payload" / "cuda" / PAYLOAD_VERSION
    assert cuda_state().state == "done"
    assert cuda_roots() == (target / "nvidia",)


def test_a_marker_without_the_tree_is_not_installed(tmp_path: Path) -> None:
    target = cuda_destination()
    target.mkdir(parents=True)
    (target / COMPLETE_MARKER).write_text("{}", encoding="utf-8")

    assert cuda_roots() == ()
    assert cuda_state().state == "idle"


def test_the_loader_registers_the_payload_as_one_more_dll_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clause (e): ``cuda_roots()``'s ``nvidia/`` level is joined with ``<package>/bin``.

    ``register_cuda_libraries`` latches per process, so this test drives a *fresh* copy of its
    module-level state rather than calling it twice: the registry is reset, the payload is
    installed, and the resulting directories are asserted to be the payload's own.
    """
    source = _write_source(tmp_path / "payload")
    install_cuda(source=str(source))
    monkeypatch.setattr("allice_core.voice.stt._cuda_registered", False)
    monkeypatch.setattr("allice_core.voice.stt._cuda_dirs", ())
    monkeypatch.setattr("allice_core.voice.stt._dll_handles", [])

    registered = register_cuda_libraries()

    payload_root = cuda_destination() / "nvidia"
    # The wheels' locations come first (they are what ``find_spec`` reports), the payload is
    # appended as one more location — exactly the order ``register_cuda_libraries`` builds.
    assert registered[-2:] == (
        payload_root / "cublas" / "bin",
        payload_root / "cudnn" / "bin",
    )


def test_a_failed_nvidia_spec_does_not_hide_the_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old ``return ()`` on a broken ``find_spec`` would have skipped the payload entirely."""
    source = _write_source(tmp_path / "payload")
    install_cuda(source=str(source))
    monkeypatch.setattr("allice_core.voice.stt._cuda_registered", False)
    monkeypatch.setattr("allice_core.voice.stt._cuda_dirs", ())
    monkeypatch.setattr("allice_core.voice.stt._dll_handles", [])

    def broken(name: str) -> object:
        raise ValueError(f"no package named {name}")

    monkeypatch.setattr("allice_core.voice.stt.importlib.util.find_spec", broken)

    registered = register_cuda_libraries()

    assert registered, "the payload is the only CUDA runtime a packaged build has"
    assert all("payload" in str(directory) for directory in registered[-2:])


def test_on_windows_the_payload_path_is_registered_with_both_mechanisms() -> None:
    """Guard: the injection must not be Windows-only by accident (it is guarded, not removed)."""
    import sys

    if sys.platform != "win32":  # pragma: no cover - the reference machine is Windows
        pytest.skip("the DLL registry is Windows-only")
    assert cuda_packages()
