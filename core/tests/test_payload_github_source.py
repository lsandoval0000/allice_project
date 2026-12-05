"""The GitHub Release source: flat asset names, the ``payload-<version>`` tag, the visible fallback.

The CUDA payload is published as a Release asset per file, so an installed app can fetch it from the
official repository instead of needing a ``payload/`` folder beside the installer (S1). The whole
point of the surrounding contract is that nothing else moves: the destination layout, the ``.part``
staging, the size/sha256 verification and the progress line a person reads stay exactly as they are,
and only *which URL an entry comes from* is new (S2).

Every test here runs offline. A ``github://`` source is driven through the same
:data:`~allice_core.voice.payload.UrlOpener` seam the rest of the module uses, so the real Release
is never fetched and the 2.4 GB tree is never needed. The one real file read is the *staged*
manifest under ``core/dist-payload``, because the flat-name mapping must hold for the tree it is
actually published from; that test skips (with the reason) when the payload was never built.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
from pathlib import Path

import pytest

from allice_core.voice.payload import (
    COMPLETE_MARKER,
    DEV_PAYLOAD_DIR,
    MANIFEST_NAME,
    OFFICIAL_PAYLOAD_REPO,
    PAYLOAD_SOURCE_ENV,
    PAYLOAD_VERSION,
    PayloadError,
    UrlOpener,
    cuda_state,
    github_asset_name,
    github_asset_url,
    install_cuda,
    resolve_source,
)

#: Two small fake artifacts in the real layout: ``nvidia/<package>/bin/<file>``, a CUDA subtree.
FAKE_FILES: dict[str, bytes] = {
    "nvidia/cublas/bin/cublas64_12.dll": b"fake cublas",
    "nvidia/cudnn/bin/cudnn_ops64_9.dll": b"fake cudnn",
}


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _manifest_document(files: dict[str, bytes]) -> bytes:
    """The manifest ``scripts/build-payload.ps1`` would write for ``files``, as raw bytes."""
    document = {
        "version": PAYLOAD_VERSION,
        "totalBytes": sum(len(payload) for payload in files.values()),
        "files": [
            {"path": relative, "size": len(payload), "sha256": _digest(payload)}
            for relative, payload in files.items()
        ],
    }
    return json.dumps(document).encode("utf-8")


def _write_local_source(root: Path, files: dict[str, bytes] | None = None) -> Path:
    """``<root>/<version>/{manifest.json,nvidia/...}`` — the existing local payload shape."""
    chosen = FAKE_FILES if files is None else files
    version_dir = root / PAYLOAD_VERSION
    for relative, payload in chosen.items():
        target = version_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / MANIFEST_NAME).write_bytes(_manifest_document(chosen))
    return root


def _release_opener(
    files: dict[str, bytes] | None = None,
    *,
    served: dict[str, bytes] | None = None,
    seen: list[str] | None = None,
) -> UrlOpener:
    """Serve the official Release: ``manifest.json`` plus one flat asset per entry, offline.

    ``served`` overrides what a given URL answers (a corrupted transfer), so the verification path
    can be driven without a network and without a 2.4 GB tree.
    """
    chosen = FAKE_FILES if files is None else files
    assets: dict[str, bytes] = {github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME): (
        _manifest_document(chosen)
    )}
    for relative, payload in chosen.items():
        assets[github_asset_url(OFFICIAL_PAYLOAD_REPO, github_asset_name(relative))] = payload
    if served is not None:
        assets.update(served)

    def opener(url: str) -> io.BytesIO:
        if seen is not None:
            seen.append(url)
        if url not in assets:
            raise OSError(f"no Release asset at {url}")
        return io.BytesIO(assets[url])

    return opener


def _url_source_opener(manifest: bytes, served: bytes) -> UrlOpener:
    """Serve an ``https://`` source: the manifest, and ``served`` for every entry URL.

    What an entry URL answers is the variable here, so a corrupted or truncated transfer is driven
    through the same seam the app uses, with no network.
    """

    def opener(url: str) -> io.BytesIO:
        return io.BytesIO(manifest if url.endswith(MANIFEST_NAME) else served)

    return opener


def _marker(target: Path) -> dict[str, object]:
    document = json.loads((target / COMPLETE_MARKER).read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


# --------------------------------------------------------------------------- flat asset names


def test_every_staged_entry_flattens_one_to_one() -> None:
    """The separator must appear nowhere, or two entries would be the same Release asset.

    The staged manifest is the list the publisher uploads, so this is where a future entry with
    ``--`` in its name is caught: the mapping is only usable while it round-trips.
    """
    staged = DEV_PAYLOAD_DIR / PAYLOAD_VERSION / MANIFEST_NAME
    if not staged.is_file():
        pytest.skip(f"the payload was never staged: {staged} does not exist")
    document = json.loads(staged.read_text(encoding="utf-8"))
    paths = [entry["path"] for entry in document["files"]]
    assert paths, "a staged manifest lists its entries"

    for relative in paths:
        for segment in relative.split("/"):
            assert "--" not in segment, f"{relative}: a segment already contains the separator"

    names = [github_asset_name(relative) for relative in paths]
    assert len(set(names)) == len(names), "two entries must not share one Release asset"
    for relative, name in zip(paths, names):
        assert "/" not in name, "a Release asset name carries no directory layout"
        assert name.replace("--", "/") == relative, f"{relative} -> {name} does not round-trip"


# --------------------------------------------------------------------------- URL construction


def test_the_release_url_is_the_versioned_tag_and_the_flat_name() -> None:
    assert OFFICIAL_PAYLOAD_REPO == "github://lsandoval0000/allice_project"
    assert github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME) == (
        "https://github.com/lsandoval0000/allice_project/releases/download/"
        f"payload-{PAYLOAD_VERSION}/manifest.json"
    )
    entry = "nvidia/cublas/bin/cublas64_12.dll"
    assert github_asset_url(OFFICIAL_PAYLOAD_REPO, github_asset_name(entry)) == (
        "https://github.com/lsandoval0000/allice_project/releases/download/"
        f"payload-{PAYLOAD_VERSION}/nvidia--cublas--bin--cublas64_12.dll"
    )
    # The tag follows the version it is given; ``PAYLOAD_VERSION`` is not baked into the URL.
    assert github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME, version="7").endswith(
        "/releases/download/payload-7/manifest.json"
    )


@pytest.mark.parametrize(
    "source",
    ["github://only-the-owner", "github://owner/repo/extra", "github:///repo"],
)
def test_a_malformed_github_source_is_refused_by_name(source: str) -> None:
    with pytest.raises(PayloadError, match=r"github://<owner>/<repo>"):
        github_asset_url(source, MANIFEST_NAME)


# --------------------------------------------------------------------------- source resolution


def test_a_local_source_with_no_manifest_falls_back_to_the_official_release(
    tmp_path: Path,
) -> None:
    """The installer-only shape: a configured path with no payload must not be a dead end."""
    absent = tmp_path / "absent"

    resolved = resolve_source(str(absent))

    assert resolved.kind == "github"
    assert resolved.location == OFFICIAL_PAYLOAD_REPO
    assert resolved.note is not None
    # Both facts, in the one sentence a person reads: what was absent, and where it comes from.
    assert str(absent / PAYLOAD_VERSION / MANIFEST_NAME) in resolved.note
    assert github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME) in resolved.note


def test_a_local_source_with_a_manifest_stays_local(tmp_path: Path) -> None:
    source = _write_local_source(tmp_path / "payload")

    resolved = resolve_source(str(source))

    assert (resolved.kind, resolved.location, resolved.note) == ("path", str(source), None)


def test_an_explicit_url_or_github_source_is_used_as_configured() -> None:
    """Only a *local* source can fall back: a configured remote source is the configuration."""
    url = resolve_source("https://payload.test/allice")
    assert (url.kind, url.location, url.note) == ("url", "https://payload.test/allice", None)

    github = resolve_source("github://someone/their-fork")
    assert (github.kind, github.location, github.note) == (
        "github",
        "github://someone/their-fork",
        None,
    )


def test_the_environment_can_select_a_release_directly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, "  github://someone/their-fork  ")

    resolved = resolve_source()

    assert (resolved.kind, resolved.location, resolved.note) == (
        "github",
        "github://someone/their-fork",
        None,
    )


def test_the_idle_state_names_the_absent_path_and_the_official_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tab reads this before the button is pressed, so it must not claim a dead end."""
    absent = tmp_path / "absent"
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, str(absent))

    detail = cuda_state().detail

    assert detail is not None
    assert PAYLOAD_SOURCE_ENV in detail
    assert str(absent) in detail
    assert github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME) in detail


# --------------------------------------------------------------------------- install end to end


def test_a_github_source_installs_the_existing_layout_and_names_the_url(tmp_path: Path) -> None:
    """S2: same destination, same ``.part`` staging, same verification — a different URL only."""
    seen: list[str] = []
    details: list[str] = []
    destination = tmp_path / "dest"

    target = install_cuda(
        source=OFFICIAL_PAYLOAD_REPO,
        destination=destination,
        opener=_release_opener(seen=seen),
        detail=details.append,
    )

    assert target == destination
    for relative, payload in FAKE_FILES.items():
        assert (target / relative).read_bytes() == payload, "the relative layout is unchanged"
    assert not list((target / ".tmp").glob("*.part")), "no staging artifact survives"
    marker = _marker(target)
    assert marker["manifestSha256"] == _digest(_manifest_document(FAKE_FILES))
    assert marker["files"] == len(FAKE_FILES)
    assert marker["totalBytes"] == sum(len(payload) for payload in FAKE_FILES.values())
    assert seen == [
        github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME),
        *(
            github_asset_url(OFFICIAL_PAYLOAD_REPO, github_asset_name(relative))
            for relative in FAKE_FILES
        ),
    ], "one manifest fetch, then one flat asset per entry, all on the payload-<version> tag"
    assert any(
        github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME) in text for text in details
    ), "the detail line names what it downloads from"


def test_a_missing_local_payload_installs_from_the_release_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The fallback is visible: the detail line and the log name both the path and the URL."""
    absent = tmp_path / "absent"
    details: list[str] = []
    caplog.set_level(logging.INFO, logger="allice_core.voice.payload")

    target = install_cuda(
        source=str(absent),
        destination=tmp_path / "dest",
        opener=_release_opener(),
        detail=details.append,
    )

    for relative, payload in FAKE_FILES.items():
        assert (target / relative).read_bytes() == payload
    assert _marker(target)["manifestSha256"] == _digest(_manifest_document(FAKE_FILES))
    named = [text for text in details if str(absent) in text]
    assert named, f"the detail must name the absent local path: {details}"
    assert github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME) in named[0]
    warnings = [
        record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING
    ]
    assert warnings, "a silent fallback is exactly what the module refuses to do"
    assert str(absent) in warnings[0]
    assert github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME) in warnings[0]


def test_a_corrupted_release_asset_names_the_url_and_installs_nothing(tmp_path: Path) -> None:
    victim = "nvidia/cublas/bin/cublas64_12.dll"
    # Same length, different bytes: the size check passes and the digest is what catches it.
    corrupted = github_asset_url(OFFICIAL_PAYLOAD_REPO, github_asset_name(victim))
    opener = _release_opener(served={corrupted: b"fake cublaX"})
    destination = tmp_path / "dest"

    with pytest.raises(PayloadError) as caught:
        install_cuda(source=OFFICIAL_PAYLOAD_REPO, destination=destination, opener=opener)

    message = str(caught.value)
    assert "sha256 mismatch" in message
    assert victim in message
    assert github_asset_url(OFFICIAL_PAYLOAD_REPO, github_asset_name(victim)) in message
    assert not (destination / victim).exists()
    assert not (destination / COMPLETE_MARKER).exists()
    assert not list((destination / ".tmp").glob("*.part"))


def test_a_url_source_keeps_the_baseline_verification_message(tmp_path: Path) -> None:
    """S2 froze the ``https://`` kind's failure text; only a GitHub asset names its origin.

    ``https://`` is the *pre-existing* source kind: the feature doc requires its failure and detail
    lines to survive unchanged, and its baseline rendering was ``<path>: sha256 mismatch (expected
    <hex>, got <hex>)`` and ``<path>: expected <n> bytes, received <m>`` - no `` from <url>`` clause.
    That clause belongs to the new ``github://`` kind, whose assets have no directory layout and so
    cannot be identified by path alone (pinned by
    ``test_a_corrupted_release_asset_names_the_url_and_installs_nothing``).
    """
    entry = "nvidia/cudnn/bin/cudnn_ops64_9.dll"
    good = b"ten!bytes!"
    corrupt = b"tXn!bytes!"
    base = "https://payload.test/allice"
    manifest = _manifest_document({entry: good})

    with pytest.raises(PayloadError) as truncated:
        install_cuda(
            source=base,
            destination=tmp_path / "short",
            opener=_url_source_opener(manifest, b"short"),
        )
    assert str(truncated.value) == f"{entry}: expected {len(good)} bytes, received 5"
    assert " from http" not in str(truncated.value)

    with pytest.raises(PayloadError) as mismatched:
        install_cuda(
            source=base,
            destination=tmp_path / "digest",
            opener=_url_source_opener(manifest, corrupt),
        )
    assert str(mismatched.value) == (
        f"{entry}: sha256 mismatch (expected {_digest(good)}, got {_digest(corrupt)})"
    )
    assert " from http" not in str(mismatched.value)


def test_a_zero_byte_entry_is_created_locally_and_never_fetched(tmp_path: Path) -> None:
    """GitHub refuses 0-byte Release assets (``Bad Content-Length``), so the app writes that file.

    The empty entry is still a manifest entry like any other: it lands at its usual relative path,
    it is verified by hashing what was written (the digest of no bytes is the digest the manifest
    records), and the ``.complete`` marker still covers it. What changes is only that no URL is
    opened for it - which is why the opener here serves the manifest and the one non-empty asset
    and raises for anything else: a stray fetch would turn into the failure the app must not have.
    """
    empty_entry = "nvidia/cublas/bin/__init__.py"
    fetched_entry = "nvidia/cudnn/bin/cudnn_ops64_9.dll"
    files = {empty_entry: b"", fetched_entry: b"fake cudnn"}
    served = {
        github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME): _manifest_document(files),
        github_asset_url(OFFICIAL_PAYLOAD_REPO, github_asset_name(fetched_entry)): b"fake cudnn",
    }
    seen: list[str] = []
    details: list[str] = []

    def opener(url: str) -> io.BytesIO:
        seen.append(url)
        if url not in served:
            raise OSError(f"no Release asset at {url} (GitHub cannot store a 0-byte asset)")
        return io.BytesIO(served[url])

    destination = tmp_path / "dest"
    target = install_cuda(
        source=OFFICIAL_PAYLOAD_REPO,
        destination=destination,
        opener=opener,
        detail=details.append,
    )

    empty = target / empty_entry
    assert empty.is_file(), "the bootstrapping package file still exists in the destination"
    assert empty.stat().st_size == 0
    assert _digest(empty.read_bytes()) == _digest(b""), "hashed like every other entry"
    assert (target / fetched_entry).read_bytes() == b"fake cudnn"
    assert not list((target / ".tmp").glob("*.part"))
    assert _marker(target)["manifestSha256"] == _digest(_manifest_document(files))
    # The one URL that is never built for a 0-byte entry, and the exact set that is.
    empty_url = github_asset_url(OFFICIAL_PAYLOAD_REPO, github_asset_name(empty_entry))
    assert empty_url not in seen, "no bytes to download, so no URL is opened for it"
    assert seen == [
        github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME),
        github_asset_url(OFFICIAL_PAYLOAD_REPO, github_asset_name(fetched_entry)),
    ]
    assert any("empty" in text for text in details), (
        f"one line says the empty entry is written locally: {details}"
    )


def test_a_release_that_cannot_be_reached_names_the_url_it_failed_on(tmp_path: Path) -> None:
    absent = tmp_path / "absent"

    def opener(url: str) -> io.BytesIO:
        raise OSError("connection reset")

    with pytest.raises(PayloadError) as caught:
        install_cuda(source=str(absent), destination=tmp_path / "dest", opener=opener)

    message = str(caught.value)
    manifest_url = github_asset_url(OFFICIAL_PAYLOAD_REPO, MANIFEST_NAME)
    assert manifest_url in message, "the failure names the URL, not just 'the payload'"
    assert str(absent / PAYLOAD_VERSION / MANIFEST_NAME) in message, (
        "and the local path that was absent, because that is what was configured"
    )
