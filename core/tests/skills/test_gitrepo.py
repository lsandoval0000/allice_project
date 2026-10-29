"""SP-7 node 4.2 (a) — the library's version history: ``git`` called as data, never as a promise.

Every repository here is created under the test's own temporary directory (``tmp_path`` lives in the
system temp root, and the autouse conftest fixture keeps the data home there too), so a test run
cannot add a commit to anything the person owns — and cannot read the developer's global git
configuration for its identity either, because the identity rides on the command line.

The four properties worth naming, each measured rather than asserted by inspection:

* **init, then add, then one commit** — the first accept creates the repository *and* the ignore
  file that keeps bytecode out of it, and a second call with nothing new is a success that says so
  instead of an error;
* **the identity is the command's**, not the machine's: the commit is authored by
  ``Allice <allice@local>`` even though nothing was configured;
* **`--force` never appears**, and every command is anchored with ``-C <root>``, which is what makes
  "only the library is ever committed" a property of the argv rather than a promise in a docstring;
* **a failure is data** — a missing binary and a timeout both come back as ``GitCommit(False, …)``
  with a readable reason, so an accept can keep the skill it just wrote.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from allice_core.skills import gitrepo
from allice_core.skills.gitrepo import (
    GITIGNORE_NAME,
    GITIGNORE_TEXT,
    GitCommit,
    SkillRepo,
)

requires_git = pytest.mark.skipif(
    shutil.which("git") is None, reason="git is not on PATH in this environment"
)

SKILL = Path("note-writer") / "SKILL.md"


def _git(root: Path, *args: str) -> list[str]:
    """Run one read-only git command in the temp repository and return its non-empty lines."""
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


def _write_skill(root: Path, name: str = "note-writer", body: str = "Do the thing.") -> Path:
    """Write one skill folder into the temp library."""
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} does one thing.\ntrust: draft\n---\n{body}\n",
        encoding="utf-8",
    )
    return folder


# ------------------------------------------------------------------ the happy path


@requires_git
def test_the_first_commit_creates_the_repository_and_its_ignore_file(tmp_path: Path) -> None:
    root = tmp_path / "library"
    _write_skill(root)

    result = SkillRepo(root).commit("skills: add note-writer")

    assert isinstance(result, GitCommit)
    assert result.ok is True, result.detail
    assert (root / ".git").is_dir()
    assert (root / GITIGNORE_NAME).read_text(encoding="utf-8") == GITIGNORE_TEXT
    # One commit, and its subject is the message's first line.
    assert _git(root, "log", "--pretty=%s") == ["skills: add note-writer"]
    assert _git(root, "rev-list", "--count", "HEAD") == ["1"]
    # The identity comes from `-c`, so a machine with no global configuration still commits.
    assert _git(root, "log", "-1", "--pretty=%an <%ae>") == ["Allice <allice@local>"]
    # The reply names the commit a person can find with `git log`.
    assert result.detail == _git(root, "log", "-1", "--pretty=%h %s")[0]
    # Nothing is left staged or modified: the accept's tree is exactly the commit.
    assert _git(root, "status", "--porcelain") == []


@requires_git
def test_bytecode_is_never_committed_not_even_on_the_first_commit(tmp_path: Path) -> None:
    root = tmp_path / "library"
    folder = _write_skill(root, body="print('hi')")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "main.cpython-313.pyc").write_bytes(b"\x00")
    (folder / "stray.pyc").write_bytes(b"\x00")

    result = SkillRepo(root).commit("skills: add note-writer")

    assert result.ok is True, result.detail
    assert _git(root, "ls-files") == [".gitignore", "note-writer/SKILL.md"]


@requires_git
def test_a_second_change_is_a_second_commit(tmp_path: Path) -> None:
    root = tmp_path / "library"
    _write_skill(root)
    repo = SkillRepo(root)
    assert repo.commit("skills: add note-writer").ok is True

    (root / "note-writer" / "SKILL.md").write_text(
        "---\nname: note-writer\ndescription: edited.\ntrust: draft\n---\nEdited.\n",
        encoding="utf-8",
    )
    second = repo.commit("skills: edit note-writer")

    assert second.ok is True, second.detail
    assert _git(root, "log", "--pretty=%s") == [
        "skills: edit note-writer",
        "skills: add note-writer",
    ]
    assert _git(root, "rev-list", "--count", "HEAD") == ["2"]


@requires_git
def test_an_unchanged_library_is_a_success_that_says_there_is_nothing_to_commit(
    tmp_path: Path,
) -> None:
    root = tmp_path / "library"
    _write_skill(root)
    repo = SkillRepo(root)
    assert repo.commit("skills: add note-writer").ok is True

    again = repo.commit("skills: add note-writer")

    assert again.ok is True
    assert "nothing to commit" in again.detail
    # The refusal to invent a commit is real: the history did not grow.
    assert _git(root, "rev-list", "--count", "HEAD") == ["1"]


@requires_git
def test_a_skill_named_folder_is_the_only_thing_that_can_be_committed(tmp_path: Path) -> None:
    """A file *outside* the library is not in it, so it cannot be staged by ``add -A``."""
    root = tmp_path / "library"
    outside = tmp_path / "outside.txt"
    outside.write_text("not a skill\n", encoding="utf-8")
    _write_skill(root)

    assert SkillRepo(root).commit("skills: add note-writer").ok is True

    assert _git(root, "ls-files") == [".gitignore", "note-writer/SKILL.md"]


# ------------------------------------------------------------------ the argv itself


def test_the_command_never_forces_and_is_anchored_on_the_library_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inspect the argv rather than trusting the docstring: no ``--force``, always ``-C <root>``."""
    root = (tmp_path / "library").resolve()
    calls: list[list[str]] = []

    def record(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(list(argv))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", record)
    result = SkillRepo(root).commit("skills: add note-writer")

    assert result.ok is True
    assert len(calls) >= 3  # init, add, status
    for argv in calls:
        assert argv[0] == "git"
        assert argv[1:3] == ["-C", str(root)]
        assert "-c" in argv and "user.name=Allice" in argv and "user.email=allice@local" in argv
        assert "commit.gpgsign=false" in argv
        forbidden = {"--force", "-f", "--hard", "reset", "clean", "push", "clone"}
        assert forbidden.isdisjoint(argv), argv

    # Nothing can park the sidecar on a question: stdin is closed and the prompt is disabled.
    assert calls[0][3:5] == ["-c", "user.name=Allice"]


def test_the_environment_disables_every_git_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def record(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        seen.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", record)
    monkeypatch.setenv("GIT_ASKPASS", "some-askpass")

    SkillRepo(tmp_path / "library").commit("skills: add note-writer")

    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_ASKPASS" not in seen["env"]
    assert seen["timeout"] == gitrepo.GIT_TIMEOUT_S
    assert seen["check"] is False


# ------------------------------------------------------------------ failures are data


def test_a_missing_git_is_data_rather_than_an_exception(tmp_path: Path) -> None:
    """A machine without git still accepts skills — the card says the history is missing."""
    result = SkillRepo(tmp_path / "library", git="allice-no-such-git-binary").commit(
        "skills: add x"
    )

    assert result.ok is False
    assert "could not run" in result.detail
    assert result.as_dict() == {"ok": False, "detail": result.detail}


def test_a_timeout_is_data_rather_than_a_hang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def time_out(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        raise subprocess.TimeoutExpired(cmd=argv, timeout=1.0)

    monkeypatch.setattr(subprocess, "run", time_out)

    result = SkillRepo(tmp_path / "library", timeout_s=1.0).commit("skills: add x")

    assert result.ok is False
    assert "did not finish within 1 s" in result.detail


@requires_git
def test_a_repository_that_refuses_the_commit_reports_gits_own_reason(tmp_path: Path) -> None:
    """A real failure, not a stub: a ``.git`` *file* cannot be a repository."""
    root = tmp_path / "library"
    _write_skill(root)
    (root / ".git").write_text("this is a file, not a repository\n", encoding="utf-8")

    result = SkillRepo(root).commit("skills: add note-writer")

    assert result.ok is False
    assert result.detail
    # The sentence is bounded and single-line: it is drawn on a card next to everything else.
    assert len(result.detail) <= gitrepo.MAX_GIT_DETAIL_CHARS
    assert "\n" not in result.detail


def test_the_module_uses_no_windows_only_shell(tmp_path: Path) -> None:
    """No ``shell=True`` anywhere: a command list, so no quoting bug can become an injection."""
    source = Path(gitrepo.__file__).read_text(encoding="utf-8")
    assert "shell=True" not in source
    if sys.platform != "win32":  # pragma: no cover - the suite runs on Windows
        assert "cmd /c" not in source
