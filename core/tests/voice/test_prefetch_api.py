"""``POST/GET /voice/prefetch``: one job, never automatic, offline-testable, ``cuda`` included.

The job's downloaders are the module globals of :mod:`allice_core.voice.prefetch_job`, so every
test here monkeypatches them and runs the real routes, the real Pydantic models and the real job
object. The only thing that touches disk is the ``cuda`` family, and only through a ``tmp_path``
source built by the same layout ``scripts/build-payload.ps1`` writes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from allice_core import paths
from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.voice.payload import (
    PAYLOAD_SOURCE_ENV,
    PAYLOAD_VERSION,
    CudaState,
    PayloadError,
    cuda_destination,
)
from allice_core.voice.prefetch import KOKORO_FILES, is_prefetched, kokoro_is_prefetched
from allice_core.voice.prefetch_job import (
    DEFAULT_FAMILIES,
    FAMILIES,
    GPU_RESTART_DETAIL,
    PrefetchJob,
)
from allice_core.voice.stt import REQUIRED_WEIGHT_FILES

FAKE_FILES: dict[str, bytes] = {
    "nvidia/cublas/bin/cublas64_12.dll": b"fake cublas",
    "nvidia/cudnn/bin/cudnn_ops64_9.dll": b"fake cudnn",
}

#: A payload repository that cannot exist. The payload's visible fallback downloads from the
#: *official* repository, which really will host ``payload-<version>``: a test that walks into the
#: fallback must point that constant here, or it would fetch 2.4 GB from the real Release.
FAKE_PAYLOAD_REPO: str = "github://allice-tests/x"


def _fake_manifest_url() -> str:
    """The URL the redirected repository produces for the payload manifest of this version."""
    return (
        "https://github.com/"
        f"{FAKE_PAYLOAD_REPO.removeprefix('github://')}"
        f"/releases/download/payload-{PAYLOAD_VERSION}/manifest.json"
    )


def _no_network(url: str) -> Any:
    """The payload's opener, cut: the URL is built and recorded, then refused, so nothing dials."""
    raise OSError("the network is cut in tests")


def _client(*, voice_enabled: bool = False) -> AsyncClient:
    """An app with no voice runtime: prefetch must not need one (the switch is irrelevant)."""
    app = create_app(settings_provider=Settings, enable_voice=voice_enabled)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


def _recorder(ran: list[str], name: str, target: Path) -> Any:
    """A downloader stand-in that records that it ran and returns ``target``."""

    def record(*args: object, **kwargs: object) -> Path:
        ran.append(name)
        return target

    return record


def _write_source(root: Path) -> Path:
    version_dir = root / PAYLOAD_VERSION
    entries = []
    total_bytes = 0
    for relative, payload in FAKE_FILES.items():
        target = version_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        entries.append(
            {"path": relative, "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        )
    manifest = {
        "version": PAYLOAD_VERSION,
        "totalBytes": total_bytes,
        "files": entries,
    }
    (version_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


async def _settle(client: AsyncClient, *, timeout: float = 5.0) -> dict[str, Any]:
    """Poll ``GET /voice/prefetch`` until the job leaves ``running`` (a real worker is a thread)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        response = await client.get("/voice/prefetch")
        body: dict[str, Any] = response.json()
        if body["state"] != "running" or asyncio.get_running_loop().time() > deadline:
            return body
        await asyncio.sleep(0.01)


# --------------------------------------------------------------------------- the contract


async def test_a_fresh_install_reports_idle_and_never_downloads_by_itself(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Clause (f): nothing downloads at boot, at first launch or on a read."""
    calls: list[str] = []
    # A source with no manifest, so the state does not depend on what this machine has staged.
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, str(tmp_path / "absent"))

    def spy(*args: object, **kwargs: object) -> Path:
        calls.append("called")
        raise AssertionError("prefetch must never start by itself")

    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch", spy)
    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch_kokoro", spy)
    monkeypatch.setattr("allice_core.voice.prefetch_job.install_cuda", spy)

    async with _client() as client:
        await client.get("/health")
        await client.get("/voice/status")
        response = await client.get("/voice/prefetch")
        await client.get("/voice/prefetch")

    body = response.json()
    assert response.status_code == 200
    assert body["state"] == "idle"
    assert set(body) == {
        "state",
        "families",
        "detail",
        "restartRequired",
        "jobId",
        "startedAt",
        "finishedAt",
    }
    assert body["families"] == {"whisper": "idle", "kokoro": "idle", "cuda": "idle"}
    assert body["detail"] is not None, "the tab is told where a payload would come from"
    assert str(tmp_path / "absent") in body["detail"]
    assert body["restartRequired"] is False
    assert body["jobId"] is None
    assert calls == []


async def test_prepare_speech_runs_whisper_and_kokoro_and_never_the_payload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Clause (f): ``families`` defaults to the speech pair, so no 2.4 GB transfer starts."""
    ran: list[str] = []
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.prefetch",
        _recorder(ran, "whisper", tmp_path / "whisper"),
    )
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.prefetch_kokoro",
        _recorder(ran, "kokoro", tmp_path / "kokoro"),
    )
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.install_cuda",
        _recorder(ran, "cuda", tmp_path / "cuda"),
    )

    async with _client() as client:
        started = await client.post("/voice/prefetch", json={})
        body = await _settle(client)

    assert started.status_code == 200
    assert started.json()["state"] == "running"
    assert started.json()["families"] == {"whisper": "running", "kokoro": "queued", "cuda": "idle"}
    assert ran == ["whisper", "kokoro"], "the payload is never implied by the default"
    assert body["state"] == "done"
    assert body["families"] == {"whisper": "done", "kokoro": "done", "cuda": "idle"}
    assert body["restartRequired"] is False
    assert body["startedAt"] is not None
    assert body["finishedAt"] is not None


async def test_a_second_post_while_running_returns_the_same_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The accept line's idempotence: same ``jobId``, one worker, no second download."""
    gate = threading.Event()
    calls: list[str] = []

    def slow(*args: object, **kwargs: object) -> Path:
        calls.append("whisper")
        assert gate.wait(5.0), "the test never released the worker"
        return tmp_path / "whisper"

    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch", slow)
    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch_kokoro", lambda *a, **k: tmp_path)

    async with _client() as client:
        first = (await client.post("/voice/prefetch")).json()
        running = (await client.get("/voice/prefetch")).json()
        second = (await client.post("/voice/prefetch")).json()
        gate.set()
        finished = await _settle(client)

    assert first["state"] == running["state"] == second["state"] == "running"
    assert first["jobId"] is not None
    assert second["jobId"] == first["jobId"]
    assert running["jobId"] == first["jobId"]
    assert calls == ["whisper"], "a second POST must not start a second download"
    assert finished["state"] == "done"


async def test_a_post_after_the_job_finished_starts_a_new_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.prefetch", lambda *a, **k: tmp_path / "whisper"
    )
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.prefetch_kokoro", lambda *a, **k: tmp_path / "kokoro"
    )

    async with _client() as client:
        first = (await client.post("/voice/prefetch")).json()
        await _settle(client)
        second = (await client.post("/voice/prefetch")).json()
        await _settle(client)

    assert first["jobId"] != second["jobId"], "a repair run is a new job"


# --------------------------------------------------------------------------- redownload (repair)


async def test_force_is_forwarded_to_the_speech_downloaders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An installed app has no CLI ``--force``: the POST body is the only repair switch."""
    calls: list[tuple[str, dict[str, object]]] = []

    def whisper(*args: object, **kwargs: object) -> Path:
        calls.append(("whisper", kwargs))
        return tmp_path / "whisper"

    def kokoro(*args: object, **kwargs: object) -> Path:
        calls.append(("kokoro", kwargs))
        return tmp_path / "kokoro"

    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch", whisper)
    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch_kokoro", kokoro)

    async with _client() as client:
        await client.post("/voice/prefetch", json={"force": True})
        await _settle(client)
        await client.post("/voice/prefetch", json={})
        await _settle(client)

    assert calls == [
        ("whisper", {"force": True}),
        ("kokoro", {"force": True}),
        ("whisper", {"force": False}),
        ("kokoro", {"force": False}),
    ], "a plain POST must never re-download what is already there"


async def test_the_second_requested_family_is_queued_while_the_first_downloads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """While whisper runs, kokoro is *waiting*, not "not installed"."""
    gate = threading.Event()

    def slow(*args: object, **kwargs: object) -> Path:
        assert gate.wait(5.0), "the test never released the worker"
        return tmp_path

    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch", slow)
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.prefetch_kokoro", lambda *a, **k: tmp_path
    )

    async with _client() as client:
        started = (await client.post("/voice/prefetch")).json()
        gate.set()
        finished = await _settle(client)

    assert started["families"] == {"whisper": "running", "kokoro": "queued", "cuda": "idle"}
    assert finished["families"] == {"whisper": "done", "kokoro": "done", "cuda": "idle"}


async def test_an_already_installed_payload_does_not_demand_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A payload complete before the sidecar started is already usable: no relaunch needed."""
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.cuda_state", lambda: CudaState("done", "installed")
    )
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.install_cuda",
        _recorder([], "cuda", tmp_path / "cuda"),
    )

    async with _client() as client:
        await client.post("/voice/prefetch", json={"families": ["cuda"]})
        body = await _settle(client)

    assert body["state"] == "done"
    assert body["families"]["cuda"] == "done"
    assert body["restartRequired"] is False, "nothing landed while the sidecar runs"
    assert GPU_RESTART_DETAIL not in (body["detail"] or "")


def test_a_zero_byte_weight_file_reads_as_missing(tmp_path: Path) -> None:
    """``done`` must mean usable: a truncated file is a repair case, not an installed one."""
    for name in REQUIRED_WEIGHT_FILES:
        (tmp_path / name).write_bytes(b"weights")
    assert is_prefetched(tmp_path)

    (tmp_path / "model.bin").write_bytes(b"")

    assert not is_prefetched(tmp_path), "a truncated weights file must not read as installed"


def test_a_zero_byte_kokoro_file_reads_as_missing(tmp_path: Path) -> None:
    for name in KOKORO_FILES:
        (tmp_path / name).write_bytes(b"weights")
    assert kokoro_is_prefetched(tmp_path)

    (tmp_path / KOKORO_FILES[0]).write_bytes(b"")

    assert not kokoro_is_prefetched(tmp_path)


async def test_one_failing_family_does_not_cancel_the_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(*args: object, **kwargs: object) -> Path:
        raise RuntimeError("the hub refused the request")

    ran: list[str] = []
    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch", boom)
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.prefetch_kokoro",
        _recorder(ran, "kokoro", tmp_path / "kokoro"),
    )

    async with _client() as client:
        await client.post("/voice/prefetch", json={"families": ["whisper", "kokoro"]})
        body = await _settle(client)

    assert body["state"] == "error"
    assert body["families"] == {"whisper": "error", "kokoro": "done", "cuda": "idle"}
    assert "whisper" in (body["detail"] or "")
    assert "the hub refused the request" in (body["detail"] or "")
    assert ran == ["kokoro"], "a failure before it does not stop the next family"


async def test_the_detail_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    def noisy(*args: object, **kwargs: object) -> Path:
        raise RuntimeError("x" * 5_000)

    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch", noisy)

    async with _client() as client:
        await client.post("/voice/prefetch", json={"families": ["whisper"]})
        body = await _settle(client)

    assert body["state"] == "error"
    assert body["detail"] is not None
    assert len(body["detail"]) <= 200


# --------------------------------------------------------------------------- the cuda family


async def test_the_gpu_control_installs_the_payload_and_asks_for_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Clauses (c), (d) and (e), end to end through the route with a local source."""
    source = _write_source(tmp_path / "payload")
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, str(source))

    async with _client() as client:
        started = (await client.post("/voice/prefetch", json={"families": ["cuda"]})).json()
        body = await _settle(client)
        again = (await client.get("/voice/prefetch")).json()

    target = cuda_destination()
    assert started["state"] == "running"
    assert started["families"]["cuda"] == "running"
    assert body["state"] == "done"
    assert body["families"] == {"whisper": "idle", "kokoro": "idle", "cuda": "done"}
    assert body["restartRequired"] is True
    assert GPU_RESTART_DETAIL in (body["detail"] or "")
    for relative, payload in FAKE_FILES.items():
        assert (target / relative).read_bytes() == payload
    assert (target / ".complete").is_file()
    # 4.4(d): the next read of the same install still says done, without downloading again.
    assert again["families"]["cuda"] == "done"
    assert again["restartRequired"] is True


async def test_a_corrupted_payload_fails_the_family_and_names_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = _write_source(tmp_path / "payload")
    (source / PAYLOAD_VERSION / "nvidia/cublas/bin/cublas64_12.dll").write_bytes(b"fake cublaX")
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, str(source))

    async with _client() as client:
        await client.post("/voice/prefetch", json={"families": ["cuda"]})
        body = await _settle(client)

    assert body["state"] == "error"
    assert body["families"]["cuda"] == "error"
    assert "cublas64_12.dll" in (body["detail"] or "")
    assert "sha256" in (body["detail"] or "")
    assert not (cuda_destination() / ".complete").exists()
    assert body["restartRequired"] is False


async def test_a_missing_source_answers_error_with_the_value_it_looked_for_and_the_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clause (f) with the official fallback: the failure names the absent manifest **and** the URL.

    A configured local source with no payload is no longer a dead end — it falls back to the
    official payload Release — so what a build reports when that download fails is both facts: the
    ``<path>/<version>/manifest.json`` it looked for and the URL it tried. The repository is
    redirected to one that cannot exist and the opener is cut, so the assertion pins an
    ``allice-tests/x`` URL rather than whatever the real Release happens to answer, and no test
    opens a socket (a published ``payload-<version>`` would otherwise be downloaded here).

    The source is relative on purpose: the payload resolves relative paths against the working
    directory (a documented convenience), which keeps ``detail`` short enough that the whole URL
    survives the 200-character bound the job clips every detail with.
    """
    absent = "no-such-payload-here"
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, absent)
    monkeypatch.setattr("allice_core.voice.payload.OFFICIAL_PAYLOAD_REPO", FAKE_PAYLOAD_REPO)
    monkeypatch.setattr("allice_core.voice.payload._default_opener", _no_network)
    tried = _fake_manifest_url()
    before = (await _prefetch_read()).json()
    assert before["families"]["cuda"] == "idle"
    assert PAYLOAD_SOURCE_ENV in (before["detail"] or "")
    assert absent in (before["detail"] or "")
    assert tried in (before["detail"] or ""), "idle already says where it would download from"

    async with _client() as client:
        await client.post("/voice/prefetch", json={"families": ["cuda"]})
        body = await _settle(client)

    detail = body["detail"] or ""
    assert body["state"] == "error"
    assert "manifest.json" in detail
    assert absent in detail
    assert tried in detail, "the failure names the URL it tried"
    assert "network is cut in tests" in detail, "the opener was this test's, not the network's"


async def test_the_fallback_announcement_is_rendered_by_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The visible fallback reaches the job's ``detail``, not just ``logger.warning``.

    ``detail`` is the one line the Voice tab draws (and clips at 200 characters), so the payload's
    announcement has to be rendered through the job's own reporter. It is transient by design —
    the failing download, or the first progress event, replaces it — which is why this pins the
    wiring at the install seam the worker thread runs: once the route has answered, the
    announcement has already been replaced by the error.

    The job's own record is the discriminating assertion: ``cuda_state()`` renders the same
    fallback sentence from the disk, so ``status()`` alone would read the same text on a job that
    never rendered it. A job that was not wired records nothing (``_detail`` stays ``None``).
    """
    absent = "no-such-payload-here"
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, absent)
    monkeypatch.setattr("allice_core.voice.payload.OFFICIAL_PAYLOAD_REPO", FAKE_PAYLOAD_REPO)
    monkeypatch.setattr("allice_core.voice.payload._default_opener", _no_network)
    job = PrefetchJob()

    with pytest.raises(PayloadError) as caught:
        job._install("cuda")

    rendered = job._detail
    assert rendered is not None, "the job's reporter rendered the payload's line"
    assert absent in rendered
    assert _fake_manifest_url() in rendered, "the job renders the URL it downloads from"
    assert _fake_manifest_url() in (job.status().detail or ""), "and the GET reads it back"
    assert _fake_manifest_url() in str(caught.value), "and the failure names the same URL"
    assert not (cuda_destination() / ".complete").exists()


async def _prefetch_read() -> Any:
    async with _client() as client:
        return await client.get("/voice/prefetch")


async def test_a_later_speech_run_does_not_clear_the_restart_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The restart is a process fact, not a per-job one: only a relaunch clears it."""
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, str(_write_source(tmp_path / "payload")))
    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch", lambda *a, **k: tmp_path)
    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch_kokoro", lambda *a, **k: tmp_path)

    async with _client() as client:
        await client.post("/voice/prefetch", json={"families": ["cuda"]})
        installed = await _settle(client)
        await client.post("/voice/prefetch", json={"families": ["whisper"]})
        after = await _settle(client)

    assert installed["restartRequired"] is True
    assert after["state"] == "done"
    assert after["restartRequired"] is True, "a whisper run must not claim the GPU is live"
    assert GPU_RESTART_DETAIL in (after["detail"] or "")


async def test_the_payload_is_a_sibling_of_the_models_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Clause (c): ``<data home>/payload/cuda/<version>``, next to ``models/``."""
    monkeypatch.setenv(PAYLOAD_SOURCE_ENV, str(_write_source(tmp_path / "payload")))

    async with _client() as client:
        await client.post("/voice/prefetch", json={"families": ["cuda"]})
        await _settle(client)

    data_home = paths.data_dir()
    assert cuda_destination().parent.parent == data_home / "payload"
    assert cuda_destination().parent.parent.parent == data_home
    assert (data_home / "payload").is_dir()
    assert cuda_destination().name == PAYLOAD_VERSION


# --------------------------------------------------------------------------- request validation


@pytest.mark.parametrize(
    "payload", [{"families": ["gpu"]}, {"families": ["whisper", "cuda", "kokoro", "cuda"]}]
)
async def test_an_unknown_or_over_long_family_list_is_refused(payload: dict[str, Any]) -> None:
    async with _client() as client:
        response = await client.post("/voice/prefetch", json=payload)

    assert response.status_code == 422


async def test_an_empty_family_list_means_the_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ran: list[str] = []
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.prefetch", _recorder(ran, "whisper", tmp_path)
    )
    monkeypatch.setattr(
        "allice_core.voice.prefetch_job.prefetch_kokoro", _recorder(ran, "kokoro", tmp_path)
    )

    async with _client() as client:
        await client.post("/voice/prefetch", json={"families": []})
        await _settle(client)

    assert ran == ["whisper", "kokoro"]


async def test_prefetch_works_with_voice_enabled_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``voice/enabled`` is not required: the job writes files, it does not need the engine."""
    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch", lambda *a, **k: tmp_path)
    monkeypatch.setattr("allice_core.voice.prefetch_job.prefetch_kokoro", lambda *a, **k: tmp_path)

    settings = Settings(voice={"enabled": False})
    app = create_app(settings_provider=lambda: settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test") as c:
        status = await c.get("/voice/status")
        started = await c.post("/voice/prefetch", json={"families": ["whisper"]})
        body = await _settle(c)

    assert status.json()["enabled"] is False
    assert started.status_code == 200
    assert body["families"]["whisper"] == "done"


# --------------------------------------------------------------------------- the job object


def test_the_family_order_is_fixed_and_the_default_is_the_speech_pair() -> None:
    assert FAMILIES == ("cuda", "whisper", "kokoro")
    assert DEFAULT_FAMILIES == ("whisper", "kokoro")


def test_the_job_normalises_the_requested_families() -> None:
    from allice_core.voice.prefetch_job import normalise_families

    assert normalise_families(None) == DEFAULT_FAMILIES
    assert normalise_families([]) == DEFAULT_FAMILIES
    assert normalise_families(["kokoro", "cuda"]) == ("cuda", "kokoro")
    assert normalise_families(["cuda", "cuda"]) == ("cuda",)
    assert normalise_families(["nonsense"]) == DEFAULT_FAMILIES


def test_an_idle_job_reports_the_disk_and_not_a_stale_attempt() -> None:
    job = PrefetchJob()

    status = job.status()

    assert status.state == "idle"
    assert set(status.families) == set(FAMILIES)
    assert all(family.state == "idle" for family in status.families.values())
    assert status.restart_required is False
    assert job.running is False
