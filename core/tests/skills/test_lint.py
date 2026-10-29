"""SP-7 node 4.1 (a) — the proposal linter: three rules, as data, never as a refusal.

The fixtures are real ``.py`` sources stored with a ``.txt`` extension: they are *deliberately*
insecure scripts, and giving them the ``.py`` name would put them in front of ruff and mypy as
project code (an unused import, a missing stub) while proving nothing about the linter. The linter
reads text; the fixture is text.

What each test pins:

* the three named cases produce exactly one finding of the right rule on the right **line**, so a
  regex that starts matching the import or the docstring is a failure rather than a nuance;
* the clean fixture produces **nothing** — the linter is only useful if a good script is quiet;
* every rule's escape variants fire, and the deliberate exemptions (a delete of the run's own
  scratch file, ``eval`` on a literal) do not — an exemption nobody tested is an exemption that
  silently grows;
* the temp exemption is a *path* test: a file that merely lives in ``%TEMP%``, or in a folder named
  ``Temp``, is still a real delete and is still reported (the fix-pass defect: a delete of a real
  ``%TEMP%`` file came back clean);
* the scan is **bounded in time**: the 60 000-character fixture is the line the quadratic credential
  pattern took 89 s on, and it now lints in tens of milliseconds — with a line longer than
  ``MAX_SCAN_CHARS`` reported as unlinted rather than silently shortened;
* the module never raises: a missing folder, a missing file and a binary blob are empty answers.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import pytest

from allice_core.skills import lint as lint_module
from allice_core.skills.lint import (
    MAX_SCAN_CHARS,
    RULES,
    LintFinding,
    lint_files,
    lint_source,
    lint_tree,
)

FIXTURES = Path(__file__).parent / "fixtures" / "lint"

#: The system temp folder of the machine running the suite: the exemption is *relative to it*, so a
#: test that hard-coded ``C:\\Temp`` would prove something only on one computer.
TEMP_ROOT = Path(tempfile.gettempdir())


def _fixture(name: str) -> str:
    return (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")


def _line_of(text: str, needle: str) -> int:
    """The 1-based line holding ``needle`` — computed, so the fixture can be edited safely."""
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return number
    raise AssertionError(f"{needle!r} is not in the fixture")


# --------------------------------------------------------------------------- the three fixtures


@pytest.mark.parametrize(
    ("fixture", "rule", "needle"),
    [
        ("secret", "secret", 'API_KEY = "'),
        ("destructive", "destructive", "shutil.rmtree("),
        ("escape", "shell-escape", "os.popen("),
    ],
)
def test_each_fixture_reports_exactly_one_finding_of_its_rule(
    fixture: str, rule: str, needle: str
) -> None:
    text = _fixture(fixture)

    findings = lint_source(text, path=f"{fixture}.py")

    assert [finding.rule for finding in findings] == [rule]
    assert findings[0].line == _line_of(text, needle)
    assert findings[0].path == f"{fixture}.py"
    assert findings[0].message  # a finding without a sentence is not reviewable


def test_the_clean_fixture_is_quiet() -> None:
    """A capability-only script must produce no findings at all — else every card is noise."""
    assert lint_source(_fixture("clean"), path="clean.py") == ()


def test_a_finding_is_json_ready_and_carries_its_line() -> None:
    findings = lint_source(_fixture("secret"), path="secret.py")

    assert findings[0].as_dict() == {
        "rule": "secret",
        "message": findings[0].message,
        "line": findings[0].line,
        "path": "secret.py",
    }
    assert isinstance(findings[0], LintFinding)


# --------------------------------------------------------------------------- rule 1: secrets


def test_a_long_generated_token_is_a_secret_even_without_a_credential_name() -> None:
    findings = lint_source('BLOB = "Zx9Qw8Er7Ty6Ui5Op4As3Df2Gh1Jk0Lm"')

    assert [finding.rule for finding in findings] == ["secret"]
    assert "token" in findings[0].message


def test_a_known_api_key_prefix_is_a_secret() -> None:
    findings = lint_source('value = "sk-9f3ad81c4b7e4a2f9c1d7b6e5a4f3c2d"')

    assert any("prefix" in finding.message for finding in findings)
    assert {finding.rule for finding in findings} == {"secret"}


@pytest.mark.parametrize(
    "line",
    [
        'api_key = "your-api-key-here-please"',
        'token = "changeme-changeme-changeme"',
        'password = "sample-password-value"',
        "note = 'abcdefabcdefabcdef'",
        'short = "abc"',
    ],
)
def test_placeholders_prose_and_short_values_are_not_secrets(line: str) -> None:
    """A false positive here teaches a reviewer to skim, which is how a real key gets accepted."""
    assert lint_source(line) == ()


def test_a_dict_style_credential_is_caught() -> None:
    assert [finding.rule for finding in lint_source('{"token": "abcdefabcdefabcdef"}')] == [
        "secret"
    ]


# --------------------------------------------------------------------------- rule 2: destructive


@pytest.mark.parametrize(
    "line",
    [
        'subprocess_placeholder = "Remove-Item C:\\\\notes -Recurse"',
        'os.remove("C:/Users/someone/Desktop/notes.txt")',
        'Path("C:/notes").unlink()',
        'os.rmdir("C:/notes")',
        "run('rm -rf /home/someone')",
        "cmd = 'del /s /q C:\\\\notes'",
        "format C: /q",
        "taskkill /PID 1234 /F",
        "reg add HKCU\\\\Software\\\\Allice /v x /d 1",
        'winreg.SetValue(key, "name", winreg.REG_SZ, "value")',
    ],
)
def test_every_destructive_shape_is_reported(line: str) -> None:
    findings = lint_source(line)

    assert [finding.rule for finding in findings] == ["destructive"], line


def test_a_delete_of_the_runs_own_temp_file_is_not_destructive() -> None:
    """Cleaning up a scratch file is how a well-behaved script ends; flagging it is a false alarm.

    The exemption is asked of the delete's **target**, not of the line: a target built from a temp
    API (``tempfile.gettempdir()``, ``mkdtemp()``) is inside the workspace the sandbox hands the
    child, so it is cleanup; a target that spells out somebody's real file is a finding however much
    ``tempfile`` the same line mentions (see the exemption tests below).
    """
    cleanup = "os.remove(os.path.join(tempfile.gettempdir(), 'out.txt'))"

    assert lint_source(cleanup) == ()
    assert lint_source("os.remove('C:/Users/someone/notes.txt')")[0].rule == "destructive"


def test_a_delete_inside_a_run_workspace_is_still_exempt() -> None:
    """The other exempt shape: a concrete path into a run's own workspace under the temp root.

    ``sandbox.py`` builds that workspace with ``mkdtemp(prefix="allice-skill-")`` inside the temp
    folder, so a delete inside one is the run deleting its own scratch — the exemption this fix
    kept, and the one the widened hint used to grant to everything under ``%TEMP%``.
    """
    workspace = TEMP_ROOT / "allice-skill-ab12cd" / "out.txt"

    assert lint_source(rf'os.remove(r"{workspace}")') == ()
    assert lint_source(rf'os.remove(r"{workspace.as_posix()}")') == ()


@pytest.mark.parametrize(
    "template",
    [
        'os.remove(r"{victim}")',
        'os.remove(r"{victim_posix}")',
        'Path(r"{victim}").unlink()',
        'os.rmdir(r"{victim}")',
        'Remove-Item -Path "{victim}"',
    ],
)
def test_a_delete_of_a_real_file_under_the_temp_root_is_destructive(template: str) -> None:
    """The measured defect: ``os.remove`` of a real file in ``%TEMP%`` came back with 0 findings.

    A file merely *living* in the temp folder is not the run's scratch space — the run's scratch
    space is its workspace *inside* that folder — so a delete of one is exactly what a reviewer has
    to see before accepting the skill.
    """
    victim = TEMP_ROOT / "keep.txt"
    line = template.format(victim=victim, victim_posix=victim.as_posix())

    findings = lint_source(line)

    assert [finding.rule for finding in findings] == ["destructive"], line


@pytest.mark.parametrize(
    "line",
    [
        'os.remove(r"C:/Projects/Temp/keep.txt")',  # "Temp" in a folder name, not the temp root
        'os.remove(r"C:/Projects/TempBackup/keep.txt")',
    ],
)
def test_a_path_that_only_mentions_temp_is_not_exempt(line: str) -> None:
    """The hint this fix removed matched the *word* Temp; a Temp folder is not a temp root."""
    assert [finding.rule for finding in lint_source(line)] == ["destructive"]


def test_a_temp_api_in_another_statement_does_not_excuse_a_delete() -> None:
    """A line that mentions ``tempfile`` elsewhere is not a cleanup, however close it is."""
    victim = TEMP_ROOT / "keep.txt"
    line = f"scratch = tempfile.gettempdir(); os.remove(r'{victim}')"

    assert [finding.rule for finding in lint_source(line)] == ["destructive"]


def test_a_temp_path_that_climbs_out_is_not_exempt() -> None:
    """``..`` can leave the root it started in, so the exemption is refused rather than trusted."""
    line = "os.remove(os.path.join(tempfile.gettempdir(), '..', 'keep.txt'))"

    assert [finding.rule for finding in lint_source(line)] == ["destructive"]


def test_a_cleanup_and_a_real_delete_on_one_line_report_the_real_one() -> None:
    """The exemption is decided per *call*: one line can hold a cleanup and a real delete."""
    victim = TEMP_ROOT / "keep.txt"
    line = f"os.remove(os.path.join(tempfile.gettempdir(), 'out.txt')); os.remove(r'{victim}')"

    assert [finding.rule for finding in lint_source(line)] == ["destructive"]


# --------------------------------------------------------------------------- rule 3: escapes


@pytest.mark.parametrize(
    "line",
    [
        "import subprocess",
        "os.system('notepad')",
        "os.popen('dir').read()",
        'subprocess.run(["cmd"], shell=True)',
        "import ctypes",
        "sock = socket.socket()",
        "exec(build_source(user))",
        "eval(user_text)",
    ],
)
def test_every_escape_shape_is_reported(line: str) -> None:
    assert {finding.rule for finding in lint_source(line)} == {"shell-escape"}, line


def test_eval_on_a_literal_is_not_a_finding() -> None:
    """A literal argument is a smell, not an escalation; the rule is about a *built* string."""
    assert lint_source('total = eval("1 + 1")') == ()
    assert lint_source('total = eval("1 + " + value)')[0].rule == "shell-escape"


def test_one_line_can_carry_two_rules() -> None:
    """The rules are independent: a line that both deletes and escapes must say both."""
    findings = lint_source("os.system('rm -rf /home/someone')")

    assert [finding.rule for finding in findings] == ["destructive", "shell-escape"]


# --------------------------------------------------------------------------- cost of the scan
#
# The text is model output, i.e. untrusted, and the lint runs after the task it belongs to has
# finished: a rule that takes seconds on one line stalls the sidecar for no answer. These three
# tests pin the property, not the number — the numbers are in the worklog.


def test_a_sixty_kilobyte_line_lints_in_well_under_a_second() -> None:
    """The line the quadratic credential pattern took 89 s on, linted whole.

    The fixture is one 60 000-character line holding a single unbroken identifier run — the shape
    that made the credential pattern rescan the run from every offset (10 KB 2.2 s, 20 KB 8.7 s,
    30 KB 19.6 s, 60 KB 78 s). It must now be scanned once: the assertion is generous for a slow CI
    box and still two orders of magnitude below the defect.
    """
    text = _fixture("long-line")
    line = text.split("\n")[0]
    assert len(line) == 60_000

    start = time.perf_counter()
    findings = lint_source(text, path="long-line.py")
    elapsed = time.perf_counter() - start

    # 27 ms measured on the machine this was fixed on; 500 ms is the CI allowance.
    assert elapsed < 0.5, f"a {len(line)}-character line took {elapsed * 1000:.0f} ms to lint"
    assert findings == ()


def test_a_line_longer_than_the_scan_is_reported_as_unlinted() -> None:
    """Past ``MAX_SCAN_CHARS`` the scan stops — and says so: a silent cut is a false clean."""
    credential = 'api_key = "abcdefabcdefabcdef"'
    text = "x" * MAX_SCAN_CHARS + credential

    findings = lint_source(text)

    assert [finding.rule for finding in findings] == ["secret"]
    assert "only its first" in findings[0].message
    assert str(MAX_SCAN_CHARS) in findings[0].message


def test_a_line_with_hundreds_of_cleanups_is_bounded_and_says_so() -> None:
    """The exemption costs path arithmetic per delete, so the number of deletes is budgeted too."""
    line = "; ".join("os.remove(os.path.join(tempfile.gettempdir(), 'f'))" for _ in range(400))

    start = time.perf_counter()
    findings = lint_source(line)
    elapsed = time.perf_counter() - start

    assert elapsed < 1.0, f"{len(line)} characters of deletes took {elapsed * 1000:.0f} ms"
    assert [finding.rule for finding in findings] == ["destructive"]
    assert "more than" in findings[0].message


# --------------------------------------------------------------------------- files and folders


def test_the_findings_are_ordered_by_line_then_rule() -> None:
    text = 'import subprocess\nos.remove("C:/notes")\nshutil.rmtree("C:/notes")\n'

    findings = lint_source(text)

    assert [finding.line for finding in findings] == [1, 2, 3]
    assert RULES == ("secret", "destructive", "shell-escape")


def test_lint_files_names_each_finding_relative_to_the_root() -> None:
    findings = lint_files((FIXTURES / "secret.txt",), root=FIXTURES)

    assert [finding.path for finding in findings] == ["secret.txt"]


def test_lint_tree_walks_the_folder_and_ignores_byte_code(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "main.py").write_text("import subprocess\n", encoding="utf-8")
    (tmp_path / "SKILL.md").write_text("---\nname: x\n---\n\nbody\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "main.py").write_text("import socket\n", encoding="utf-8")

    findings = lint_tree(tmp_path)

    assert [(finding.path, finding.rule) for finding in findings] == [
        ("scripts/main.py", "shell-escape")
    ]


def test_the_linter_never_raises(tmp_path: Path) -> None:
    """A missing folder, a missing file and a binary blob are empty answers, with a log line."""
    missing = tmp_path / "nope"

    assert lint_tree(missing) == ()
    assert lint_files((missing / "gone.py",)) == ()
    assert lint_source("") == ()
    assert lint_source("a\x00b\x01c") == ()
    assert lint_source("\ufeffimport socket")[0].rule == "shell-escape"


def test_the_module_exports_only_the_three_rules() -> None:
    assert lint_module.RULES == ("secret", "destructive", "shell-escape")
