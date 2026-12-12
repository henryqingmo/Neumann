"""Skills the agent proposes: drafts/skills/<name>/SKILL.md, checked, promoted by the user, linked."""

import io
from datetime import date
from pathlib import Path

import pytest

from neumann.cli import main
from neumann.errors import WorkflowError
from neumann.skills import check_skill, link_skills, promote_skill

TODAY = date(2026, 12, 12)
GOOD = "---\nname: {name}\ndescription: Use when testing skill proposals.\n---\n\n# Body\n"


def propose(vault: Path, name: str, text: str | None = None) -> Path:
    folder = vault / "drafts" / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(text if text is not None else GOOD.format(name=name))
    return folder


@pytest.fixture
def vault(tmp_path):
    for folder in ("wiki", "drafts", "skills"):
        (tmp_path / folder).mkdir()
    (tmp_path / "neumann.toml").write_text('deployment = "personal"\n')
    return tmp_path


def test_a_portable_skill_has_no_problems(vault):
    assert check_skill(propose(vault, "fix-flaky-tests")) == []


@pytest.mark.parametrize(
    "text, problem",
    [
        ("---\nname: other\ndescription: Use when x.\n---\n", "name"),
        ("---\nname: bad-skill\n---\n", "description"),
        ("---\nname: bad-skill\ndescription: Use when x.\ncontext: fork\n---\n", "context"),
        ("no frontmatter\n", "frontmatter"),
        ("---\nname: bad-skill\ndescription: " + "x" * 1100 + "\n---\n", "1024"),
    ],
)
def test_problems_are_named(vault, text, problem):
    problems = check_skill(propose(vault, "bad-skill", text))
    assert any(problem in p for p in problems), problems


def test_promote_moves_the_draft_into_the_vaults_skills(vault):
    propose(vault, "fix-flaky-tests")
    promote_skill(vault, "fix-flaky-tests", TODAY)
    assert (vault / "skills" / "fix-flaky-tests" / "SKILL.md").exists()
    assert not (vault / "drafts" / "skills" / "fix-flaky-tests").exists()


def test_promote_refuses_a_skill_with_problems(vault):
    propose(vault, "bad-skill", "---\nname: bad-skill\n---\n")
    with pytest.raises(WorkflowError):
        promote_skill(vault, "bad-skill", TODAY)
    assert not (vault / "skills" / "bad-skill").exists()


def test_promote_without_a_terminal_is_refused(vault, monkeypatch, capsys):
    propose(vault, "fix-flaky-tests")
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert main(["skills", "promote", "fix-flaky-tests", "--vault", str(vault)]) == 2
    assert not (vault / "skills" / "fix-flaky-tests").exists()


def test_link_also_installs_the_vaults_own_skills(vault, tmp_path):
    propose(vault, "fix-flaky-tests")
    promote_skill(vault, "fix-flaky-tests", TODAY)
    shared = tmp_path / "shared"
    (shared / "neumann-query").mkdir(parents=True)
    (shared / "neumann-query" / "SKILL.md").write_text(GOOD.format(name="neumann-query"))
    target = tmp_path / "target"
    target.mkdir()
    names = sorted(name for name, _t, _s in link_skills([shared, vault / "skills"], [target]))
    assert names == ["fix-flaky-tests", "neumann-query"]
