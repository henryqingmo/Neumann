"""A vault under git: init, promote/verify commit their own changes, direct wiki edits are caught."""

import subprocess
from datetime import UTC, date, datetime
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


def snapshot(root):
    return (
        git(root, "rev-parse", "HEAD"),
        git(root, "diff", "--cached", "--binary"),
        {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts},
    )


def stage_unrelated(vault):
    note = vault / "tasks/unrelated.md"
    note.write_text("staged\n")
    git(vault, "add", "tasks/unrelated.md")
    note.write_text("unstaged\n")
    return git(vault, "diff", "--cached")


def test_promote_and_verify_leave_partial_staging_alone(vault):
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    staged = stage_unrelated(vault)
    promote(vault, "idea", TODAY)
    verify(vault, "idea", "henry", TODAY)
    assert git(vault, "diff", "--cached") == staged
    assert (vault / "tasks/unrelated.md").read_text() == "unstaged\n"
    assert "tasks/unrelated.md" not in git(vault, "ls-tree", "-r", "HEAD")


@pytest.mark.parametrize("operation", ["new", "update", "verify", "skill"])
def test_failed_commit_preserves_worktree_index_and_head(vault, operation):
    from neumann.skills import promote_skill

    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    if operation != "new":
        promote(vault, "idea", TODAY)
    if operation == "update":
        draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Updated.[^web]\n")
        git(vault, "add", "drafts/idea.md")
        git(vault, "commit", "-qm", "Track the draft")
    if operation == "skill":
        for folder in ("skills", "drafts/skills"):
            path = vault / folder / "example"
            path.mkdir(parents=True)
            (path / "SKILL.md").write_text(f"---\nname: example\ndescription: {folder}\n---\n")
    stage_unrelated(vault)
    (vault / ".git/hooks/pre-commit").write_text("#!/bin/sh\necho rejected >&2\nexit 1\n")
    before = snapshot(vault)
    with pytest.raises(WorkflowError, match="rejected"):
        if operation == "skill":
            promote_skill(vault, "example", TODAY)
        elif operation == "verify":
            verify(vault, "idea", "henry", TODAY)
        else:
            promote(vault, "idea", TODAY)
    assert snapshot(vault) == before


def test_preexisting_wiki_changes_are_never_swept_in(vault):
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    (vault / "wiki/log.md").write_text("pending work\n")
    before = snapshot(vault)
    with pytest.raises(WorkflowError, match="uncommitted"):
        promote(vault, "idea", TODAY)
    assert snapshot(vault) == before


def test_promote_includes_deletion_of_an_already_tracked_draft(vault):
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    git(vault, "add", "drafts/idea.md")
    git(vault, "commit", "-qm", "Back up draft")
    promote(vault, "idea", TODAY)
    assert not git(vault, "ls-tree", "HEAD", "--", "drafts/idea.md")
    assert not git(vault, "status", "--porcelain")


def test_partially_staged_draft_is_preserved(vault):
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Claim.[^web]\n")
    git(vault, "add", "drafts/idea.md")
    draft(vault, "idea", [{"id": "web", "resource": "https://example.com"}], "Changed.[^web]\n")
    before = snapshot(vault)
    with pytest.raises(WorkflowError, match="staged"):
        promote(vault, "idea", TODAY)
    assert snapshot(vault) == before


def test_changed_timeout_invalidates_confirmation_and_quiz_together(vault):
    from neumann.learner import add_card, due_cards, review, stale_cards
    from neumann.page import load_page
    from neumann.trust import Trust, derive_trust

    now = datetime(2026, 12, 12, 12, tzinfo=UTC)
    source = {"id": "doc", "resource": "https://example.org/api", "revision": "v1"}
    draft(vault, "timeout", [source], "Timeout is 30 seconds.[^doc]\n")
    promote(vault, "timeout", TODAY)
    page = verify(vault, "timeout", "reviewer", TODAY)
    card = add_card(vault, "timeout", "Timeout?", "30 seconds", now)
    assert [c.id for c in due_cards(vault, now)] == [card]
    assert derive_trust(load_page(page, vault)[0], []) is Trust.CONFIRMED

    update = page.read_text().replace("30 seconds", "60 seconds").replace("v1", "v2")
    (vault / "drafts/timeout.md").write_text(update)
    promote(vault, "timeout", TODAY)
    assert derive_trust(load_page(page, vault)[0], []) is Trust.SOURCED
    assert not due_cards(vault, now)
    assert [c.id for c in stale_cards(vault, now)] == [card]
    with pytest.raises(WorkflowError, match="needs review"):
        review(vault, card, "again", now, response="60 seconds")

    verify(vault, "timeout", "reviewer", TODAY)
    assert derive_trust(load_page(page, vault)[0], []) is Trust.CONFIRMED
    assert not due_cards(vault, now)
    assert not (vault / "learner/reviews.jsonl").exists()
    assert not git(vault, "status", "--porcelain", "--", "wiki")
