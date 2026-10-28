"""Node 1.1 — the SKILL.md loader: one folder per skill, validated at scan, never fatal.

Four fixture folders carry the interesting failures, and every one of them has to come back as an
*error value* beside the working skill rather than as an exception: a person's half-edited skill
must not empty the list, and a skills tab that raises is a sidecar that will not start.

The rest of the file pins the field contract of the front matter — the closed capability
vocabulary (a tool name is the mistake that matters), the ``fs.*`` root rule, name/folder identity,
path expansion — because each of those rules is invisible until a run does the wrong thing.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from allice_core import paths
from allice_core.skills.loader import SKILL_FILE_NAME, Skill, scan

#: ``core/tests/skills/test_loader.py`` → ``core/tests/skills/fixtures``.
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _write(folder: Path, front_matter: str, body: str = "Do the thing.") -> Path:
    """Write a ``SKILL.md`` into ``folder`` with the given front matter."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / SKILL_FILE_NAME).write_text(
        f"---\n{front_matter}\n---\n{body}\n", encoding="utf-8"
    )
    return folder


# ---------------------------------------------------------------- the four fixtures


def test_the_four_fixtures_are_one_working_skill_and_three_errors() -> None:
    skills, errors = scan(FIXTURES)

    assert [skill.name for skill in skills] == ["good"]
    assert [error.name for error in errors] == [
        "bad-capability",
        "bad-frontmatter",
        "missing-entry",
    ]
    # One bad folder never costs the others their place in the list, and every error points at
    # the file a person has to fix.
    assert [error.path.name for error in errors] == [SKILL_FILE_NAME] * 3


def test_the_good_fixture_declares_every_field_the_loader_accepts() -> None:
    skills, _ = scan(FIXTURES)
    skill = skills[0]
    folder = FIXTURES / "good"

    assert skill.name == "good"
    assert skill.description.startswith("A well-formed fixture skill")
    assert skill.version == "1.0.0"
    assert skill.trust == "reviewed"
    assert skill.capabilities == frozenset({"uia.read", "fs.write"})
    # A relative ``allowed_paths`` entry resolves against the skill's own folder.
    assert skill.allowed_paths == ((folder / "notes").resolve(),)
    assert skill.entry == (folder / "scripts" / "main.py").resolve()
    assert skill.path == folder
    assert skill.skill_file == folder / SKILL_FILE_NAME
    assert skill.instructions_only is False


def test_the_body_is_read_on_demand_and_excludes_the_front_matter() -> None:
    skills, _ = scan(FIXTURES)

    body = skills[0].read_body()

    assert "# Good skill" in body
    assert "name: good" not in body
    assert "---" not in body


@pytest.mark.parametrize(
    ("folder", "fragment"),
    [
        ("bad-frontmatter", "not valid YAML"),
        ("bad-capability", "uia.click"),
        ("missing-entry", "does not exist"),
    ],
)
def test_each_bad_fixture_is_reported_alone_and_names_its_cause(
    folder: str, fragment: str, tmp_path: Path
) -> None:
    # One fixture per library root: the point is that this folder alone, with no sibling to
    # blame, produces exactly one error naming its own cause.
    shutil.copytree(FIXTURES / folder, tmp_path / folder)

    skills, errors = scan(tmp_path)

    assert skills == ()
    assert len(errors) == 1
    assert fragment in errors[0].detail
    assert str(errors[0]).startswith(folder)


# ---------------------------------------------------------------- scanning rules


def test_a_folder_without_a_skill_file_is_ignored_not_an_error(tmp_path: Path) -> None:
    (tmp_path / "assets-only").mkdir()
    (tmp_path / "assets-only" / "README.md").write_text("not a skill", encoding="utf-8")
    _write(tmp_path / "real", "name: real\ndescription: A real one.")

    skills, errors = scan(tmp_path)

    assert [skill.name for skill in skills] == ["real"]
    assert errors == ()


def test_a_missing_root_is_an_empty_library(tmp_path: Path) -> None:
    # The root is computed, never created (paths.skills_dir), so a fresh install looks like this.
    assert scan(tmp_path / "never-created") == ((), ())


def test_the_default_root_is_the_data_home_and_is_not_created() -> None:
    root = paths.skills_dir()

    assert root == paths.data_dir() / "skills"
    assert not root.exists()


def test_skills_are_ordered_by_name_whatever_the_folder_order(tmp_path: Path) -> None:
    for name in ("zulu", "alpha", "mike"):
        _write(tmp_path / name, f"name: {name}\ndescription: {name} skill")

    skills, _ = scan(tmp_path)

    assert [skill.name for skill in skills] == ["alpha", "mike", "zulu"]


# ---------------------------------------------------------------- front-matter rules


def test_a_name_that_differs_from_its_folder_is_refused(tmp_path: Path) -> None:
    _write(tmp_path / "folder-name", "name: another-name\ndescription: Mismatched.")

    _, errors = scan(tmp_path)

    assert len(errors) == 1
    assert "does not match its folder" in errors[0].detail


def test_a_capability_outside_the_closed_nine_is_refused(tmp_path: Path) -> None:
    _write(tmp_path / "clicky", "name: clicky\ndescription: d.\ncapabilities: [uia.read_tree]")

    _, errors = scan(tmp_path)

    assert len(errors) == 1
    assert "is not a capability" in errors[0].detail
    assert "uia.act" in errors[0].detail


def test_fs_without_allowed_paths_is_refused(tmp_path: Path) -> None:
    _write(tmp_path / "unbounded", "name: unbounded\ndescription: d.\ncapabilities: [fs.write]")

    _, errors = scan(tmp_path)

    assert len(errors) == 1
    assert "no 'allowed_paths'" in errors[0].detail


def test_fs_with_allowed_paths_is_accepted(tmp_path: Path) -> None:
    _write(
        tmp_path / "bounded",
        "name: bounded\ndescription: d.\ncapabilities: [fs.delete]\nallowed_paths: [out]",
    )

    skills, errors = scan(tmp_path)

    assert errors == ()
    assert skills[0].capabilities == frozenset({"fs.delete"})


def test_a_body_less_skill_is_refused(tmp_path: Path) -> None:
    _write(tmp_path / "silent", "name: silent\ndescription: d.", body="")

    _, errors = scan(tmp_path)

    assert len(errors) == 1
    assert "no body" in errors[0].detail


def test_a_file_without_front_matter_fences_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "unfenced"
    folder.mkdir()
    (folder / SKILL_FILE_NAME).write_text("# Just a heading\n", encoding="utf-8")

    _, errors = scan(tmp_path)

    assert len(errors) == 1
    assert "must open with" in errors[0].detail


@pytest.mark.parametrize(
    ("front_matter", "fragment"),
    [
        ("description: d.", "non-empty 'name'"),
        ("name: unnamed", "non-empty 'description'"),
        ("name: unnamed\ndescription: d.\ntrust: sometimes", "'trust' must be one of"),
        ("name: unnamed\ndescription: d.\ncapabilities: uia.read", "must be a list"),
        ("name: unnamed\ndescription: d.\nentry: ''", "non-empty path string"),
        ("name: unnamed\ndescription: d.\nversion: 2", None),
    ],
)
def test_the_front_matter_contract_is_enforced(
    tmp_path: Path, front_matter: str, fragment: str | None
) -> None:
    folder = tmp_path / "unnamed" if "name: unnamed" in front_matter else tmp_path / "nameless"
    _write(folder, front_matter)

    skills, errors = scan(tmp_path)

    if fragment is None:
        # ``version`` accepts a scalar of any type (YAML's ``2`` is an int) and is informational.
        assert [skill.name for skill in skills] == [folder.name]
        assert skills[0].version == "2"
        assert errors == ()
        return
    assert skills == ()
    assert len(errors) == 1
    assert fragment in errors[0].detail


def test_a_misspelt_name_slug_is_refused(tmp_path: Path) -> None:
    _write(tmp_path / "Not_A_Slug", "name: Not_A_Slug\ndescription: d.")

    _, errors = scan(tmp_path)

    assert len(errors) == 1
    assert "lowercase word" in errors[0].detail


def test_a_crlf_file_parses_like_an_lf_one(tmp_path: Path) -> None:
    folder = tmp_path / "windows"
    folder.mkdir()
    (folder / SKILL_FILE_NAME).write_bytes(
        b"---\r\nname: windows\r\ndescription: Written by Notepad.\r\n---\r\nBody line.\r\n"
    )

    skills, errors = scan(tmp_path)

    assert errors == ()
    assert skills[0].description == "Written by Notepad."
    assert skills[0].read_body().strip() == "Body line."


def test_a_variable_in_allowed_paths_is_expanded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALLICE_TEST_NOTES", str(tmp_path / "expanded"))
    _write(
        tmp_path / "varred",
        "name: varred\ndescription: d.\ncapabilities: [fs.read]"
        "\nallowed_paths: ['%ALLICE_TEST_NOTES%/notes']",
    )

    skills, errors = scan(tmp_path)

    assert errors == ()
    assert skills[0].allowed_paths == ((tmp_path / "expanded" / "notes").resolve(),)


def test_an_absolute_allowed_path_is_kept_as_declared(tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    _write(
        tmp_path / "absolute",
        f"name: absolute\ndescription: d.\ncapabilities: [fs.read]\nallowed_paths: ['{outside}']",
    )

    skills, _ = scan(tmp_path)

    assert skills[0].allowed_paths == (outside.resolve(),)


def test_an_instruction_only_skill_has_no_entry(tmp_path: Path) -> None:
    _write(tmp_path / "reading", "name: reading\ndescription: d.")

    skills, _ = scan(tmp_path)

    assert skills[0].entry is None
    assert skills[0].instructions_only is True
    assert isinstance(skills[0], Skill)
