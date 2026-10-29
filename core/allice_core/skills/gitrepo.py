"""The skill library's version history: ``git`` over the library root, one commit per change.

The library is a folder of folders, and the only thing that makes it safe to change by accepting a
generated proposal is that the state before that change is one command away. This module is that
command, and it is deliberately *all* the git surface the sidecar has:

* **The repository is the skills root and nothing else.** Every call is ``git -C <root> …`` with
  ``add -A`` and no pathspec, so the paths git stages are relative to the library and there is no
  option anywhere to point it at another folder. ``--force`` is never passed: this module may add
  history, never rewrite it.
* **The identity comes from the command line.** ``-c user.name=Allice -c user.email=allice@local``
  rides on every invocation, so a machine with no ``user.email`` configured (or one configured as
  somebody else) still commits, and a test does not depend on the developer's global config.
  ``-c commit.gpgsign=false`` for the same reason: a global signing setup — or a signing key that
  wants a passphrase nobody is there to type — would otherwise turn every accept into a failure
  with an explanation no reviewer asked for.
* **A failure is data.** git missing from ``PATH``, a locked index, a timeout, a repository that
  refuses the commit: each one comes back as :class:`GitCommit` with ``ok=False`` and a bounded
  reason. Nothing here raises, because the caller has just written a skill the person accepted —
  losing the commit must not lose the skill, and it must not turn an accept into an error page.
  The card says "not committed: …" instead of pretending the history exists.
* **No prompt, ever.** ``stdin`` is the null device and ``GIT_TERMINAL_PROMPT=0``, so a credential
  helper or a hook cannot park the sidecar on a question nobody can see; ``timeout_s`` bounds the
  whole call for the same reason.

The initialisation is lazy — the first commit creates ``.git`` and writes the one ``.gitignore``
this repository needs (``__pycache__/`` and ``*.pyc``) — because a person who never accepted a
skill must not find a git repository in ``%APPDATA%`` for having opened a tab. That is also why
:func:`allice_core.paths.skills_dir` is computed and never created: the first accepted skill brings
the folder and its history into existence together.

Only the CLI is used. A git library would be a new dependency for four commands that ship with the
machine, and shelling out to a documented interface is the smaller promise.
"""

from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

__all__ = [
    "GITIGNORE_NAME",
    "GITIGNORE_TEXT",
    "GIT_TIMEOUT_S",
    "IDENTITY",
    "MAX_GIT_DETAIL_CHARS",
    "GitCommit",
    "SkillRepo",
]

logger = logging.getLogger(__name__)

#: The executable name; resolved through ``PATH`` like any other CLI. Injectable for the tests.
GIT_EXECUTABLE: Final = "git"

#: How long one git command may take. Four local commands over a folder of small text files are
#: milliseconds; anything near this bound is a locked index or a filesystem that stopped answering,
#: and the accept must not wait on it.
GIT_TIMEOUT_S: Final = 20.0

#: The identity every commit is made under. Passed as ``-c`` on each invocation rather than written
#: into the repository's config, so no global state is touched and nothing has to be cleaned up.
IDENTITY: Final[tuple[str, str]] = ("user.name=Allice", "user.email=allice@local")

#: Global signing would make a commit fail on a machine where the key wants a passphrase.
_SIGNING_OFF: Final = "commit.gpgsign=false"

#: The ignore file written when the repository is created. Bytecode is the only thing the library
#: can produce that is not part of a skill, and committing it would put a diff of noise in front of
#: every real change.
GITIGNORE_NAME: Final = ".gitignore"
GITIGNORE_TEXT: Final = "__pycache__/\n*.pyc\n"

#: How much of git's own error text a caller is shown. The card has one line for it; the log keeps
#: the rest through the truncated form.
MAX_GIT_DETAIL_CHARS: Final = 400


@dataclass(frozen=True, slots=True)
class GitCommit:
    """The outcome of one commit: what happened, in words a card can show.

    ``detail`` is the commit's own log line (``<short-hash> <subject>``) on success, ``"nothing to
    commit: …"`` when the tree already matched, and git's bounded error text on failure — never a
    traceback and never an exception for the caller to catch.
    """

    ok: bool
    detail: str

    def as_dict(self) -> dict[str, object]:
        """The JSON-ready form the ``/skills/proposals`` decision answer carries."""
        return {"ok": self.ok, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class _Run:
    """One finished git invocation — stdout on success, the reason on failure."""

    ok: bool
    output: str
    detail: str = ""


class SkillRepo:
    """The library's git repository: ``init`` on first use, ``add -A``, ``commit -m``.

    Args:
        root: The skills root. Resolved once; every command runs with ``-C`` pointing here.
        git: The executable to run (``GIT_EXECUTABLE``). A test injects a name that does not exist
            to prove a missing binary is data rather than an exception.
        timeout_s: The bound for one command (:data:`GIT_TIMEOUT_S`).
    """

    def __init__(
        self,
        root: Path,
        *,
        git: str = GIT_EXECUTABLE,
        timeout_s: float = GIT_TIMEOUT_S,
    ) -> None:
        self._root = Path(root).resolve()
        self._git = git
        self._timeout_s = timeout_s

    @property
    def root(self) -> Path:
        """The folder this repository versions (``<skills root>``)."""
        return self._root

    # ------------------------------------------------------------------ the one entry point

    def commit(self, message: str) -> GitCommit:
        """Record the current tree as one commit; ``ok=False`` with a reason when it cannot.

        The order is fixed and each step is reported where it fails: create the root if it is
        missing, initialise the repository (and write the ignore file) the first time only, stage
        everything, and commit the staged tree. An empty diff is a **success**: "the library already
        matches the change" is a true sentence, and an accept that changed nothing has still
        succeeded. No branch is forced and nothing outside ``root`` is staged.
        """
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return GitCommit(False, f"the skills folder could not be created: {_reason(exc)}")

        if not (self._root / ".git").exists():
            created = self._initialise()
            if not created.ok:
                return GitCommit(False, created.detail)

        staged = self._run(("add", "-A", "--"))
        if not staged.ok:
            return GitCommit(False, staged.detail)
        changed = self._run(("status", "--porcelain"))
        if not changed.ok:
            return GitCommit(False, changed.detail)
        if not changed.output.strip():
            logger.info("the skills library already matches %r; nothing to commit", message)
            return GitCommit(True, "nothing to commit: the library already matches this change")

        subject = _subject(message)
        committed = self._run(("commit", "-q", "-m", message))
        if not committed.ok:
            return GitCommit(False, committed.detail)
        logger.info("the skills library committed %r", subject)
        # The reply names the commit rather than repeating the message: a person reading the card
        # can then find the same line with ``git log``. A failed read is not a failed commit.
        log = self._run(("log", "-1", "--pretty=%h %s"))
        return GitCommit(True, _clip(log.output, MAX_GIT_DETAIL_CHARS) or subject)

    # ------------------------------------------------------------------ internals

    def _initialise(self) -> _Run:
        """Create the repository and its ignore file (only on the first commit).

        ``init -q`` keeps the default-branch hint off stderr; the branch name is git's business and
        a person can rename it. The ignore file is written *before* the first ``add`` so bytecode
        that already exists in a hand-made skill folder is never committed even once.
        """
        created = self._run(("init", "-q"))
        if not created.ok:
            return created
        ignore = self._root / GITIGNORE_NAME
        if not ignore.exists():
            try:
                ignore.write_text(GITIGNORE_TEXT, encoding="utf-8", newline="\n")
            except OSError as exc:
                return _Run(
                    False, "", f"the skills .gitignore could not be written: {_reason(exc)}"
                )
        return _Run(True, "")

    def _run(self, args: Sequence[str]) -> _Run:
        """Run one bounded, non-interactive git command against the root.

        ``-C <root>`` is on every command, so the working directory of the sidecar is irrelevant and
        a caller cannot end up staging the repository the source tree lives in. ``stdin`` is the
        null device and ``GIT_TERMINAL_PROMPT=0``: a prompt here would be a sidecar that hangs on a
        question nobody can answer.
        """
        command = [self._git, "-C", str(self._root), *_identity_args(), *args]
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout_s,
                check=False,
                env=_environment(),
            )
        except subprocess.TimeoutExpired:
            return _Run(False, "", f"git {args[0]} did not finish within {self._timeout_s:g} s")
        except (OSError, subprocess.SubprocessError) as exc:
            # git is not installed, or not executable on this machine: a fact about the machine,
            # not a bug in the accept.
            return _Run(False, "", f"git {args[0]} could not run: {_reason(exc)}")
        if completed.returncode != 0:
            reason = (completed.stderr or completed.stdout or "").strip()
            return _Run(
                False,
                "",
                f"git {args[0]} failed ({completed.returncode}): "
                f"{_clip(reason, MAX_GIT_DETAIL_CHARS)}",
            )
        return _Run(True, completed.stdout or "")


def _identity_args() -> tuple[str, ...]:
    """The ``-c`` flags that make the commit independent of every config file on the machine."""
    flags: list[str] = []
    for setting in (*IDENTITY, _SIGNING_OFF):
        flags.extend(("-c", setting))
    return tuple(flags)


def _environment() -> dict[str, str]:
    """The environment git runs in: the sidecar's own, minus every way to ask a question."""
    environment = dict(os.environ)
    # A credential helper or a hook must fail instead of waiting for a terminal that is not there.
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment.pop("GIT_ASKPASS", None)
    environment.pop("SSH_ASKPASS", None)
    return environment


def _subject(message: str) -> str:
    """The first non-empty line of a commit message (what ``git log --oneline`` shows)."""
    for line in message.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _clip(text: str, limit: int) -> str:
    """Bound a string for a response, collapsing whitespace and never splitting a word blindly."""
    cleaned = " ".join(str(text).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


def _reason(exc: BaseException) -> str:
    """A short description of a failure (never a stack trace, never a credential)."""
    detail = str(exc).strip() or type(exc).__name__
    return _clip(f"{type(exc).__name__}: {detail}", MAX_GIT_DETAIL_CHARS)
