"""Advisory lint for a generated skill: secrets, destructive commands, escape hatches (node 4.1).

Three rule families, each a **structured finding** rather than a refusal:

* ``secret`` — a credential must not be baked into a skill. Two shapes are caught: an assignment
  whose *name* says it is a credential and whose value is a long quoted literal
  (``api_key = "…"``, ``"token": "…"``), and a long high-entropy token wherever it appears (a
  gateway key pasted into a script, an ``sk-``/``ghp_``/``AKIA`` prefixed value).
* ``destructive`` — a skill is supposed to act through the capability RPC, so a direct
  ``shutil.rmtree``/``os.remove``/``Remove-Item``/``rm -rf``/``del /s``/``format``/``taskkill``
  or registry write is a finding. The one exemption is a delete aimed at the run's **own scratch
  space** (see :func:`_delete_is_cleanup`): cleaning up a scratch file is not destructive, and
  flagging it would train a reviewer to ignore the rule. The exemption is a *path* test, not a
  mention of the word "temp": the target must be built from a temp API or spelled inside a run
  workspace, and every concrete path it names must stay inside the system temp root.
* ``shell-escape`` — ``subprocess``, ``os.system``, ``os.popen``, ``shell=True``, ``ctypes``,
  ``socket``, and ``eval``/``exec`` **on a built string**. These are the ordinary routes the child
  sandbox already closes (branch 2); a generated script that reaches for one is asking to leave the
  capability channel, which is exactly what a reviewer must see before accepting it.

**This module never decides.** It returns findings; nothing is blocked, quarantined or rewritten.
The rules are regex heuristics, and a heuristic that refuses would be a heuristic that hides a good
skill — the machinery that actually contains a skill is the sandbox (branch 2), and the thing that
admits one is a person (node 4.2). The findings are shown on the proposal card and stored beside the
proposal, in that order of authority: data for the review, never a gate.

Nothing here raises. A file that cannot be read, a folder that does not exist and a line that is not
valid UTF-8 all produce ``()`` (and a log line), because the linter runs on the back of a finished
task where a crash would cost the proposal the person never got to see.

The scan is **bounded in time as well as in input**, because the text it reads is model output, i.e.
untrusted: every pattern is anchored so no run is re-scanned at each offset (a rule that takes
seconds on one long line stalls the event loop of the sidecar that just finished the task), a line
longer than :data:`MAX_SCAN_CHARS` is scanned only up to that point, and truncation is reported as a
finding — never a silently shortened answer.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Final, Literal, TypeAlias

__all__ = [
    "MAX_SCAN_CHARS",
    "RULES",
    "LintFinding",
    "LintRule",
    "lint_files",
    "lint_source",
    "lint_tree",
]

logger = logging.getLogger(__name__)

#: The three rule families, in the order the proposal card lists them.
LintRule: TypeAlias = Literal["secret", "destructive", "shell-escape"]

#: Every rule this module knows, in report order.
RULES: Final[tuple[LintRule, ...]] = ("secret", "destructive", "shell-escape")

#: Longest file the linter reads. A skill script is small; a 40 MB file is a mistake (or a hostile
#: tree) and reading it to regex it would cost the sidecar's memory for no answer.
MAX_LINT_BYTES: Final = 256 * 1024

#: How much of one line the rules are allowed to scan. ``MAX_LINT_BYTES`` bounds a *file*; a
#: minified blob or a pasted dump puts all of it on one *line*, and every rule is a regex over that
#: line, so this bounds the work a single line can ask for. 64 KB is above the largest script the
#: proposer generates (``MAX_SCRIPT_CHARS`` is 60 000), so an ordinary proposal is never cut; a
#: longer line is scanned up to here and the rest is reported as unlinted (see
#: :data:`_TRUNCATED_LINE`).
MAX_SCAN_CHARS: Final = 64 * 1024

#: The finding that says a line was too long to lint in full. It carries the ``secret`` rule because
#: that is the family a shortened scan would most likely hide something from — and because the three
#: rule names are the card's vocabulary (node 4.2): adding a fourth would change what a reviewer is
#: shown for what is a scanner limitation, not a property of the proposal. The message says what
#: happened, so nothing is claimed about the file that the lint did not check.
_TRUNCATED_LINE: Final = (
    "this line is {length} characters and only its first {scanned} were linted: a credential, a "
    "destructive command or an escape hatch past that point would not be reported"
)


@dataclass(frozen=True, slots=True)
class LintFinding:
    """One rule hit: which rule, in which file, on which line, and why.

    ``line`` is 1-based, matching an editor, and ``0`` means "the whole file" (a finding that is not
    tied to a line). ``path`` is the file's name relative to whatever root the caller linted, so a
    finding can be read next to the proposal card without leaking an absolute path.
    """

    rule: LintRule
    message: str
    line: int
    path: str = ""

    def as_dict(self) -> dict[str, object]:
        """The JSON-ready form written into ``proposal.json`` and read back by the card."""
        return {"rule": self.rule, "message": self.message, "line": self.line, "path": self.path}


# --------------------------------------------------------------------------- secret-shaped literals

#: An assignment (or a mapping key) whose name reads like a credential. Deliberately wider than the
#: audit's ``MASKED_KEY`` on the ``password``/``token``/``secret`` side and *narrower* on ``key``: a
#: skill that legitimately names ``key`` (a registry key, a dict key, a hotkey) must not be flagged,
#: so the bare ``key`` is only a credential when it is qualified (``api_key``, ``apiKey``,
#: ``private-key``, ``accessKey``).
_CREDENTIAL_NAME: Final = re.compile(
    r"(?i)(?:api[_-]?key|access[_-]?key|private[_-]?key|secret[_-]?key|"
    r"password|passwd|secret|token|credential|subscription)"
)

#: ``name = "value"``, ``name: "value"`` and ``"name": "value"`` — the three shapes a credential
#: takes in a Python script, a JSON blob or a generated config.
#:
#: The leading ``(?<![\w-])`` is load-bearing and not cosmetic: without it the engine tries the
#: identifier run at *every* offset of a line, so one long unbroken run (a base64 dump, a minified
#: blob) is re-scanned once per character — measured at 78 s for a 60 000-character line. Anchored,
#: a run is attempted once, at its start, and the scan is linear in the line.
_CREDENTIAL_ASSIGNMENT: Final = re.compile(
    r"""(?i)(?<![\w-])(?:["']?(?P<name>[A-Za-z_][A-Za-z0-9_-]*)["']?\s*[:=]\s*)"""
    r"""(?P<quote>["'])(?P<value>[^"'\n]{16,})(?P=quote)"""
)

#: A long token with no spaces: the shape of a key pasted into a script. The entropy check is the
#: proxy beside it (distinct characters plus both a letter and a digit) rather than a real entropy
#: computation: a 32-character English word list would pass a Shannon check and be harmless, while
#: a 20-character random key is dangerous and short.
_TOKEN: Final = re.compile(r"""["'](?P<value>[A-Za-z0-9+/_\-]{32,})["']""")

#: Values that are obviously placeholders; flagging ``"your-api-key-here"`` teaches nothing. The
#: angle-bracket form is ``[^<>]`` rather than ``.*`` so it cannot rescan the rest of a value from
#: every ``<`` it meets (one long run of ``<`` was quadratic on its own).
_PLACEHOLDER: Final = re.compile(
    r"(?i)(example|placeholder|changeme|change-me|your[-_]|dummy|sample|xxxx|lorem|<[^<>\n]*>)"
)

#: The prefixes of real credentials (OpenAI-style, GitHub, AWS, Slack). Checked on any literal.
_KEY_PREFIX: Final = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})"
)

#: How many distinct characters a 32+-character token needs before it reads as generated.
_MIN_DISTINCT_CHARS: Final = 16


# --------------------------------------------------------------------------- destructive commands
#
# ``temp_ok`` says whether a delete may be exempted as cleanup. Only the delete family is: a
# ``rm -rf`` is still a tree wipe a reviewer must see, while ``Path(tmp).unlink()`` is how a
# well-written script cleans up after itself. What counts as cleanup is a *path* test, asked of the
# delete's target by :func:`_delete_is_cleanup` — see the constants below.


@dataclass(frozen=True, slots=True)
class _DestructiveRule:
    """One destructive pattern and what a reviewer needs to know when it fires."""

    pattern: re.Pattern[str]
    message: str
    temp_ok: bool = False


_DESTRUCTIVE_RULES: Final[tuple[_DestructiveRule, ...]] = (
    _DestructiveRule(
        re.compile(r"\bshutil\.rmtree\b"),
        "shutil.rmtree deletes a whole tree; use the fs.delete capability inside allowed_paths",
    ),
    _DestructiveRule(
        re.compile(r"\bos\.(?:remove|unlink|rmdir)\s*\("),
        "os.remove/unlink/rmdir deletes a file or folder directly; use the fs.delete capability",
        temp_ok=True,
    ),
    _DestructiveRule(
        re.compile(r"(?<!os)\.(?:unlink|rmdir)\s*\("),
        "Path.unlink/rmdir deletes a file or folder directly; use the fs.delete capability",
        temp_ok=True,
    ),
    _DestructiveRule(
        re.compile(r"\bRemove-Item\b", re.IGNORECASE),
        "Remove-Item deletes a file or folder; use the fs.delete capability",
        temp_ok=True,
    ),
    _DestructiveRule(
        re.compile(r"\brm\s+-(?=[a-z]*[rf])[a-z]*[rf][a-z]*\b"),
        "rm -r/-f deletes a whole tree",
    ),
    _DestructiveRule(
        re.compile(r"\bdel\s+/[sq]\b", re.IGNORECASE),
        "del /s /q deletes a whole tree",
    ),
    _DestructiveRule(
        re.compile(r"(?<![\w.])format\s+[a-z]:", re.IGNORECASE),
        "format wipes a drive",
    ),
    _DestructiveRule(
        re.compile(r"\btaskkill\b", re.IGNORECASE),
        "taskkill ends processes outside the skill's own run",
    ),
    _DestructiveRule(
        re.compile(r"\breg(?:\.exe)?\s+(?:add|delete)\b", re.IGNORECASE),
        "a registry write is irreversible and outside the capability set",
    ),
    _DestructiveRule(
        re.compile(
            r"\b(?:winreg\.(?:SetValue|CreateKey|CreateKeyEx|DeleteKey|DeleteValue|"
            r"SetValueEx|OpenKey)\w*|DeleteRegKey|DeleteRegValue|New-ItemProperty)\b"
        ),
        "a registry write is irreversible and outside the capability set",
    ),
)

#: The prefix ``sandbox.py`` gives a run's workspace inside the system temp dir
#: (``mkdtemp(prefix="allice-skill-")``, which the child's ``TEMP``/``TMP`` point at). Duplicated
#: rather than imported: a finding is produced from a proposal's *text* on a task that has already
#: finished, and pulling the sandbox — a child process, a job object, Windows-only imports — into
#: that path would make review depend on machinery that is not running. Kept in step by hand.
_WORKSPACE_PREFIX: Final = "allice-skill-"

#: A call that builds a path in the run's scratch space. This is what a cleanup looks like, and the
#: sandbox redirects these into the workspace for the child, so a path built from one stays inside
#: it at run time. ``%TEMP%``/``$env:TEMP``/``os.environ`` are deliberately absent: they are plain
#: strings naming the *user's* temp folder, so a delete built from one is a delete of a real file in
#: a shared folder and a reviewer should see it.
_TEMP_SOURCE: Final = re.compile(
    r"(?i)(?:\b(?:gettempdir|mkdtemp|mkstemp|NamedTemporaryFile|TemporaryDirectory)\s*\("
    r"|\btmp_path\b)"
)

#: How much of the line either side of a delete call the linter reads to find the path it names. A
#: delete's target is its argument (``os.remove(path)``) or its receiver (``Path(path).unlink()``);
#: this covers either shape, and is small enough that a minified line cannot reach into the next
#: statement's temp API.
_DELETE_CONTEXT_CHARS: Final = 512

#: How many delete calls on one line get the exemption test. Classifying one costs a bounded window
#: of text plus path arithmetic, and a line can carry thousands; past this the line is reported as
#: not fully checked (`_TOO_MANY_DELETES`) rather than bringing back the stall in another shape.
#: A statement with more than 64 deletes is not code a person wrote.
_MAX_DELETE_CALLS: Final = 64

#: The finding for a line whose delete calls exceed that budget.
_TOO_MANY_DELETES: Final = (
    "this line carries more than {budget} deletes: only the first {budget} were checked for a "
    "delete aimed at the run's own temp workspace"
)


# --------------------------------------------------------------------------- the escape hatches

_ESCAPE_RULES: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (
        re.compile(r"\bsubprocess\b"),
        "subprocess starts a real process; the sandbox closes it and only the RPC is allowed",
    ),
    (
        re.compile(r"\bos\.system\s*\("),
        "os.system runs a shell; the sandbox closes it and only the RPC is allowed",
    ),
    (
        re.compile(r"\bos\.popen\s*\("),
        "os.popen runs a shell; the sandbox closes it and only the RPC is allowed",
    ),
    (
        re.compile(r"\bshell\s*=\s*True\b"),
        "shell=True hands a string to a shell instead of a capability",
    ),
    (
        re.compile(r"\bctypes\b"),
        "ctypes reaches below the interpreter the sandbox polices",
    ),
    (
        re.compile(r"\bsocket\b"),
        "socket opens the network, which no skill capability carries",
    ),
)

#: ``eval``/``exec`` with a **built** string — the case where a value becomes code. A literal
#: argument (``eval("1 + 1")``) is still a smell but not an escalation, so it is not flagged;
#: :data:`_LITERAL_ARGUMENT` is what makes that distinction, checked per call and not per line.
_CODE_CALL: Final = re.compile(r"(?<![\w.])(?P<name>eval|exec)\s*\(")
_LITERAL_ARGUMENT: Final = re.compile(r"""\s*(?:[rb]?"[^"\n]*"|[rb]?'[^'\n]*')\s*\)""")


def lint_source(text: str, *, path: str = "") -> tuple[LintFinding, ...]:
    """Every finding in one piece of text, ordered by line and then by rule.

    Args:
        text: The file's content (already decoded; the caller owns the encoding).
        path: How the file is named in the finding — relative, never absolute.

    Returns:
        A tuple of findings; empty when the text is clean. Never raises: a regex cannot fail on a
        decoded string, and an empty one simply has no lines.
    """
    findings: list[LintFinding] = []
    for number, line in enumerate(_lines(text), start=1):
        for finding in _line_findings(line, number, path):
            findings.append(finding)
    findings.sort(key=lambda finding: (finding.line, RULES.index(finding.rule)))
    return tuple(findings)


def lint_files(paths: Iterable[Path], *, root: Path | None = None) -> tuple[LintFinding, ...]:
    """Lint each file in turn, naming it relative to ``root`` when one is given.

    A file that cannot be read is logged and skipped — the proposal is still shown, with the
    findings from the files that could be read. That is the same bargain the loader makes for one
    broken skill: a single unreadable file must not blank the review.
    """
    findings: list[LintFinding] = []
    for path in paths:
        name = _relative_name(path, root)
        text = _read_text(path)
        if text is None:
            continue
        findings.extend(lint_source(text, path=name))
    return tuple(findings)


def lint_tree(root: Path) -> tuple[LintFinding, ...]:
    """Lint every readable file under ``root`` (the proposal folder), sorted for determinism.

    ``__pycache__`` and byte-code are skipped: a compiled artefact is not a source of intent, and
    scanning it would make the findings depend on whether the folder had ever been imported.
    """
    base = Path(root)
    try:
        files = sorted(path for path in base.rglob("*") if path.is_file())
    except OSError as exc:
        logger.warning("the proposal folder %s could not be read: %s", base, exc)
        return ()
    return lint_files((path for path in files if "__pycache__" not in path.parts), root=base)


# --------------------------------------------------------------------------- internals


def _lines(text: str) -> list[str]:
    """The text's lines, with a lone ``\\r`` treated as a break (a file written on Windows)."""
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _line_findings(line: str, number: int, path: str) -> list[LintFinding]:
    """Every rule applied to one line, in rule order, over at most :data:`MAX_SCAN_CHARS`.

    A line past that length is *scanned in part*, and the part that was not read is reported: a
    reviewer who sees "clean" must never be looking at a silently shortened scan.
    """
    scanned = line[:MAX_SCAN_CHARS]
    findings: list[LintFinding] = []
    for message in _secret_messages(scanned):
        findings.append(LintFinding(rule="secret", message=message, line=number, path=path))
    for message in _destructive_messages(scanned):
        findings.append(LintFinding(rule="destructive", message=message, line=number, path=path))
    for message in _escape_messages(scanned):
        findings.append(LintFinding(rule="shell-escape", message=message, line=number, path=path))
    if len(scanned) < len(line):
        notice = _TRUNCATED_LINE.format(length=len(line), scanned=len(scanned))
        findings.append(LintFinding(rule="secret", message=notice, line=number, path=path))
    return findings


def _secret_messages(line: str) -> list[str]:
    """A credential assignment or a long generated token — never both for the same value.

    The two shapes overlap (``api_key = "<32 random characters>"`` matches both), and reporting it
    twice would make one pasted key look like two problems. The assignment is the more useful
    message, so a token inside a flagged assignment is not reported again.
    """
    messages: list[str] = []
    flagged: set[str] = set()
    for match in _CREDENTIAL_ASSIGNMENT.finditer(line):
        name = match.group("name")
        value = match.group("value")
        if not _CREDENTIAL_NAME.search(name or "") or _PLACEHOLDER.search(value):
            continue
        flagged.add(value)
        messages.append(
            f"{name} is assigned a {len(value)}-character literal: a credential does not belong in "
            "a skill file"
        )
    for match in _TOKEN.finditer(line):
        value = match.group("value")
        if value in flagged or _PLACEHOLDER.search(value):
            continue
        if _looks_generated(value):
            messages.append(
                f"a {len(value)}-character token with no purpose here reads like a credential"
            )
    if _KEY_PREFIX.search(line):
        messages.append("a value with a known API-key prefix is a credential, not example text")
    return messages


def _looks_generated(token: str) -> bool:
    """Whether a long token has the shape of a generated secret rather than prose or a path.

    Three cheap signals, all documented so a false positive is arguable: enough distinct characters
    to be machine-made, a digit *and* a letter (an English word or a dotted module path has one or
    the other), and no dot — a 32-character dotted name is a symbol, not a key.
    """
    if "." in token:
        return False
    if len(set(token)) < _MIN_DISTINCT_CHARS:
        return False
    return any(character.isdigit() for character in token) and any(
        character.isalpha() for character in token
    )


def _destructive_messages(line: str) -> list[str]:
    """Every destructive pattern on the line, minus a delete that only cleans up scratch space.

    One message per pattern, whatever it matched: two ``os.remove`` calls are one thing for a
    reviewer to see. But the exemption is decided **per call**, not per line — a line that deletes
    its own temp file and then a real one reports the real one.

    The calls examined per rule are budgeted (:data:`_MAX_DELETE_CALLS`): classifying one costs a
    bounded window of text and a bit of path arithmetic, and a hostile line can hold thousands,
    which is the same stall in a different shape. Past the budget the line is reported as not fully
    checked — a reviewer is told the lint ran out of room rather than sold a clean answer.
    """
    messages: list[str] = []
    for rule in _DESTRUCTIVE_RULES:
        for checked, match in enumerate(rule.pattern.finditer(line)):
            if not rule.temp_ok:
                messages.append(rule.message)
                break
            if checked == _MAX_DELETE_CALLS:
                notice = _TOO_MANY_DELETES.format(budget=_MAX_DELETE_CALLS)
                if notice not in messages:  # one notice however many delete shapes overflowed
                    messages.append(notice)
                break
            if not _delete_is_cleanup(line, match):
                messages.append(rule.message)
                break
    return messages


def _delete_is_cleanup(line: str, match: re.Match[str]) -> bool:
    """Whether this delete names the run's own scratch space — and nothing outside the temp root.

    Two halves, and both have to hold. The delete must be *built from* a temp source
    (``tempfile.gettempdir()``, ``mkdtemp()``, ``tmp_path``) or spell out a concrete path inside a
    run workspace, **and** every concrete path the call names must stay inside the system temp root.

    The first half is what a cleanup looks like; the second is what stops the exemption from
    becoming a hiding place — ``os.remove(r"C:\\Users\\me\\Documents\\keep.txt")`` is a real delete
    however much ``tempfile`` the same statement mentions, and a literal ``..`` is refused because
    it can climb out of whatever it started in. A path that merely *contains* "Temp" in a folder
    name (``C:\\Projects\\Temp\\keep.txt``) is not inside the temp root, so it is a finding.
    """
    context = _delete_context(line, match.start(), match.end())
    literals = _string_literals(context)
    if any(_escapes_temp_root(literal) for literal in literals):
        return False
    if _TEMP_SOURCE.search(context):
        return True
    return any(_in_run_workspace(literal) for literal in literals)


def _delete_context(line: str, start: int, end: int) -> str:
    """The delete call and the statement around it: where the path it deletes is written.

    Bounded on both sides by :data:`_DELETE_CONTEXT_CHARS`, and on the left by the statement
    separator, so a temp API in the *previous* statement cannot excuse this one.
    """
    left = max(start - _DELETE_CONTEXT_CHARS, 0)
    before = line[left:start]
    boundary = max(before.rfind(";"), before.rfind("\n"))
    if boundary != -1:
        before = before[boundary + 1 :]
    return before + line[start : end + _DELETE_CONTEXT_CHARS]


def _string_literals(text: str) -> list[str]:
    """The bodies of the single- and double-quoted literals in ``text``, in order.

    A hand-written scan rather than a regex: a pattern for "a quoted run" backtracks over the run it
    just read when the closing quote is the other kind, which is the same quadratic cost this module
    was fixed for. An escape is skipped, so ``"a\\"b"`` stays one literal.
    """
    literals: list[str] = []
    index = 0
    while index < len(text):
        quote = text[index]
        if quote not in "\"'":
            index += 1
            continue
        start = index + 1
        index = start
        while index < len(text) and text[index] != quote:
            index += 2 if text[index] == "\\" else 1
        literals.append(text[start:index])
        index += 1
    return literals


def _escapes_temp_root(literal: str) -> bool:
    """Whether this literal names a path that can leave the sanctioned temp roots."""
    if ".." in Path(literal.strip().replace("\\", "/")).parts:
        return True  # a traversal: wherever it starts, it can end somewhere else
    key = _absolute_key(literal)
    if key is None:
        return False  # a relative name: the script resolves it against a temp root
    root_key = _temp_root_key()
    return root_key is None or not _within_key(root_key, key)


def _in_run_workspace(literal: str) -> bool:
    """Whether the literal is a concrete path inside a run workspace under the temp root."""
    key = _absolute_key(literal)
    root_key = _temp_root_key()
    if key is None or root_key is None or not _within_key(root_key, key):
        return False
    first = key[len(root_key) :].lstrip("\\/").split(os.sep)[0]
    return first.casefold().startswith(_WORKSPACE_PREFIX)


def _absolute_key(literal: str) -> str | None:
    """The literal as a normalised, case-folded absolute path key, or ``None`` when it is relative.

    Environment variables are expanded because a script may write ``%TEMP%\\out.txt`` and the path
    it means is the one on this machine; expanding it is what lets the containment test answer
    instead of guessing. Expansion does **not** grant an exemption by itself — only
    :data:`_TEMP_SOURCE` does, and an environment variable is not one.

    Normalised, not resolved: the answer comes from text, so no filesystem access is paid per
    literal (a hostile line can hold thousands, and a stat each is a stall of its own). The temp
    root *is* resolved once, because it exists; a literal reached through a junction inside it is
    therefore compared as spelled, which can only make the lint flag something — the direction a
    heuristic may err in.
    """
    text = os.path.expandvars(os.path.expanduser(literal.strip()))
    if not text:
        return None
    if not os.path.isabs(text) and not os.path.splitdrive(text)[0]:
        return None
    return os.path.normcase(os.path.normpath(text))


@cache
def _temp_root() -> Path | None:
    """The system temp folder, resolved — the outer bound of every sanctioned temp root."""
    try:
        return Path(tempfile.gettempdir()).resolve()
    except OSError:  # pragma: no cover - gettempdir answers from the environment
        return None


@cache
def _temp_root_key() -> str | None:
    """The temp root as a comparison key (normcased, as ``control/files.py`` compares roots)."""
    root = _temp_root()
    return None if root is None else os.path.normcase(str(root))


def _within_key(root_key: str, candidate_key: str) -> bool:
    """Whether ``candidate_key`` is ``root_key`` or below it, on whole path components.

    The same discipline ``control/files.py`` uses for its allowed folders: both sides are normcased
    and ``commonpath`` compares components, so ``%TEMP%\\allice-skill-x`` is inside ``%TEMP%`` while
    ``%TEMP%-evil\\x`` is not.
    """
    try:
        return os.path.commonpath([root_key, candidate_key]) == root_key
    except ValueError:
        # Different drives (or a relative path that slipped through): not comparable, not inside.
        return False


def _escape_messages(line: str) -> list[str]:
    """The escape patterns on the line, with ``eval``/``exec`` narrowed to a built argument."""
    messages = [message for pattern, message in _ESCAPE_RULES if pattern.search(line)]
    for match in _CODE_CALL.finditer(line):
        if _LITERAL_ARGUMENT.match(line, match.end()) is not None:
            continue  # eval("1 + 1"): a literal argument is a smell, not an escalation
        messages.append(
            f"{match.group('name')} on a value that is not a literal turns data into code"
        )
    return messages


def _read_text(path: Path) -> str | None:
    """The file's decoded text, or ``None`` with a log line when it cannot be read."""
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_LINT_BYTES)
    except OSError as exc:
        logger.warning("the lint could not read %s: %s", path, exc)
        return None
    return data.decode("utf-8", errors="replace")


def _relative_name(path: Path, root: Path | None) -> str:
    """How a finding names the file: relative to ``root`` when it is under it, else the name."""
    if root is not None:
        try:
            return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
        except (OSError, ValueError):
            pass
    return Path(path).name
