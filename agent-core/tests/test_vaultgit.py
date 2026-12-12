"""A vault under git: init, promote/verify commit their own changes, direct wiki edits are caught."""

import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml

from neumann.hooks import pre_commit_problems
from neumann.lint import lint_vault
from neumann.vault import load_config
from neumann.vaultgit import init_vault
from neumann.workflow import WorkflowError, promote, verify

TODAY = date(2026, 12, 12)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


def draft(root: Path, page_id: str, sources: list[dict], body: str) -> None:
    fm = {"type": "concept", "title": page_id.title(), "summary": "S.", "sources": sources,
          "generated": {"by": "test", "at": TODAY}}
    (root / "drafts" / f"{page_id}.md").write_text(f"---\n{yaml.safe_dump(fm)}---\n{body}")


@pytest.fixture
def vault(tmp_path) -> Path:
    return init_vault(tmp_path / "v", "personal", TODAY)


def test_init_creates_a_committed_clean_vault_with_the_hook(vault):
    for folder in ("raw", "wiki", "learner", "tasks", "drafts", "skills", "evals"):
        assert (vault / folder).is_dir()
    assert load_config(vault).deployment == "personal"
    assert git(vault, "log", "--oneline").count("\n") == 1
    assert git(vault, "status", "--porcelain") == ""
    hook = vault / ".git" / "hooks" / "pre-commit"
    assert hook.stat().st_mode & 0o111
    assert lint_vault(vault, TODAY) == []


def test_init_refuses_a_folder_that_already_has_files(tmp_path):
    (tmp_path / "v").mkdir()
    (tmp_path / "v" / "notes.md").write_text("mine")
    with pytest.raises(WorkflowError):
        init_vault(tmp_path / "v", "personal", TODAY)


def test_promote_commits_the_page_index_log_and_its_raw_evidence(vault):
    (vault / "raw" / "talk.md").write_text("evidence\n")
    draft(vault, "idea", [{"id": "talk", "resource": "raw/talk.md"}], "Claim.[^talk]\n")

    promote(vault, "idea", TODAY)

    assert git(vault, "status", "--porcelain", "--", "wiki", "raw") == ""
    files = git(vault, "show", "--name-only", "--format=%s", "HEAD").split()
    assert files[:2] == ["promote:", "idea"]
    assert {"wiki/idea.md", "wiki/index.md", "wiki/log.md", "raw/talk.md"} <= set(files)


def test_verify_commits_its_change(vault):
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    promote(vault, "idea", TODAY)
    verify(vault, "idea", "henry", TODAY)
    assert git(vault, "log", "-1", "--format=%s").strip() == "verify: idea"
    assert git(vault, "status", "--porcelain", "--", "wiki") == ""


def test_lint_catches_a_wiki_page_edited_outside_promote(vault):
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    promote(vault, "idea", TODAY)
    page = vault / "wiki" / "idea.md"
    page.write_text(page.read_text() + "An agent slipped this in.\n")

    found = [(i.code, i.page, i.severity) for i in lint_vault(vault, TODAY)]
    assert ("wiki-uncommitted", "idea", "error") in found


def test_hook_rejects_a_staged_wiki_change_with_no_log_entry(vault):
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    promote(vault, "idea", TODAY)
    page = vault / "wiki" / "idea.md"
    page.write_text(page.read_text() + "Sneaky.\n")
    git(vault, "add", "wiki/idea.md")

    problems = pre_commit_problems(vault, TODAY)
    assert len(problems) == 1 and "wiki/idea.md" in problems[0]


def test_hook_blocks_the_commit_for_real(vault):
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    promote(vault, "idea", TODAY)
    page = vault / "wiki" / "idea.md"
    page.write_text(page.read_text() + "Sneaky.\n")
    git(vault, "add", "wiki/idea.md")
    result = subprocess.run(["git", "-C", str(vault), "commit", "-m", "sneak"], capture_output=True, text=True)
    assert result.returncode != 0
    assert "wiki/idea.md" in result.stdout + result.stderr


def test_hook_accepts_changes_outside_the_wiki(vault):
    (vault / "tasks" / "note.md").write_text("task notes\n")
    git(vault, "add", "tasks/note.md")
    assert pre_commit_problems(vault, TODAY) == []
