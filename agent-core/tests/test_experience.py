"""Exercise an actual handoff with shared files and no harness-specific state."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import pytest

from neumann import experience
from neumann.cli import main
from neumann.errors import WorkflowError
from neumann.page import read_frontmatter
from neumann.tasks import claim_task, finish_task, list_tasks, start_task

TODAY = date(2026, 12, 12)
WORKFLOW = "verify-canary"
SKILL = "check-routing"
PROCEDURE = """---
name: check-routing
description: Use when confirming canary traffic.
---
# Verify routing

Compare the serving revision to the build ID.
"""


@pytest.fixture
def vault(tmp_path, monkeypatch):
    (tmp_path / "neumann.toml").write_text('deployment = "personal"\n')
    monkeypatch.setenv("NEUMANN_VAULT", str(tmp_path))
    return tmp_path


def start(vault, agent="codex", skills=()):
    return start_task(vault, "Verify B42", TODAY, agent=agent, workflow=WORKFLOW, skills=skills)


def report(**changes):
    return dict({
        "agent": "codex", "attempt": 1, "outcome": "success",
        "attempted": "Check the serving revision", "worked": "Build matches target",
        "evidence": "Runbook v3, serving revision check passed",
    }, **changes)


def finish(path, row):
    return finish_task(path.parent.parent, path.stem, "done", report=row)


def test_handoff_preserves_failures_and_does_not_teach_or_publish(vault, capsys, monkeypatch):
    assert main(["task", "start", "Check traffic", "--agent", "hermes", "--workflow", WORKFLOW]) == 0
    task = Path(capsys.readouterr().out.strip())
    with task.open("a") as f:
        f.write("\n## Learning gaps\n- [ ] Why [[routing]]?\n")
    _, original = read_frontmatter(task)
    first = report(agent="hermes", outcome="blocked", failed="Awaiting access",
                   worked="Located runbook", evidence="Access check denied")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(first)))
    assert main(["task", "finish", task.stem, "--experience", "-"]) == 0
    output = capsys.readouterr().out
    line = task.read_text().splitlines().index("- [ ] Why [[routing]]?") + 1
    assert "blocked" in output and f"{task.name}:{line}" in output
    assert main(["task", "claim", task.stem, "--agent", "codex", "--workflow", WORKFLOW]) == 0
    assert main(["task", "list"]) == 0
    assert "codex attempt 2" in capsys.readouterr().out
    file = vault / "report.json"
    second = report(attempt=2, extra_steps="Confirm cluster selection", interventions=0)
    file.write_text(json.dumps(second))
    assert main(["task", "finish", task.stem, "--experience", str(file)]) == 0
    assert "done" in capsys.readouterr().out
    assert read_frontmatter(task)[1] == original
    before = task.read_bytes()
    assert main(["experience", "history", WORKFLOW, "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [(r["agent"], r["outcome"]) for r in rows] == [("codex", "success"), ("hermes", "blocked")]
    assert rows[1]["evidence"] == first["evidence"] and rows[0]["task"] == task.stem
    assert main(["experience", "review", "--agent", "hermes", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [rows[1]]
    assert main(["experience", "stats", WORKFLOW, "--json"]) == 0
    [summary] = json.loads(capsys.readouterr().out)
    assert summary["tasks"] == summary["success"] == summary["blocked"] == 1
    assert summary["attempts"] == 2 and summary["failed"] == 0
    assert summary["interventions"] == {"count": 1, "median": 0}
    assert summary["duration_minutes"] == {"count": 0, "median": None}
    assert task.read_bytes() == before
    assert not any((vault / name).exists() for name in ("learner", "wiki", "drafts", "skills"))


def test_competing_claims_and_retries(vault):
    task = start_task(vault, "Existing ticket", TODAY)

    def claim(owner):
        try:
            claim_task(vault, task.stem, owner, WORKFLOW)
            return owner
        except WorkflowError as exc:
            assert "already claimed" in str(exc)
    with ThreadPoolExecutor(max_workers=6) as pool:
        [winner] = filter(None, pool.map(claim, [f"agent-{i}" for i in range(6)]))
        paths = set(pool.map(lambda _: start(vault), range(8)))
    assert len(paths) == 8
    assert all(read_frontmatter(p)[0]["title"] == "Verify B42" for p in paths)
    first = report(agent=winner, outcome="failed", failed="Missing check")
    finish(task, first)
    with pytest.raises(WorkflowError):
        claim_task(vault, task.stem, winner, "other")
    assert claim_task(vault, task.stem, winner, WORKFLOW) == 2
    before = task.read_bytes()
    with pytest.raises(WorkflowError):
        finish(task, first)
    assert task.read_bytes() == before
    second = report(agent=winner, attempt=2)
    finish(task, second)
    with pytest.raises(WorkflowError):
        finish(task, second)
    with pytest.raises(WorkflowError):
        claim_task(vault, task.stem, winner, WORKFLOW)
    rows = experience.history(list_tasks(vault))
    assert len(rows) == 2 and experience.stats(rows)[0]["failed"] == 1


@pytest.mark.parametrize("changes", [
    {"evidence": " "}, {"attempted": None}, {"worked": ""}, {"outcome": "partial"},
    {"outcome": "failed"}, {"outcome": "blocked"}, {"outcome": []}, {"attempt": True},
    {"agent": "claude"}, {"skills": {}}, {"logs": "copied"}, {"extra_steps": "a\nb"},
    {"interventions": -1}, {"interventions": False}, {"duration_minutes": 0.5},
])
def test_invalid_report_cannot_close_or_partially_edit(vault, changes):
    task = start(vault)
    before = task.read_bytes()
    with pytest.raises(WorkflowError):
        finish(task, report(**changes))
    assert task.read_bytes() == before


def test_invalid_inputs_and_write_failure_are_recoverable(vault, monkeypatch):
    task = start(vault)
    before = task.read_bytes()
    assert main(["task", "finish", task.stem]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("null"))
    assert main(["task", "finish", task.stem, "--experience", "-"]) == 1
    assert main(["task", "finish", task.stem, "--experience", "missing.json"]) == 1
    assert main(["task", "finish", task.stem, "--experience", "-", "--blocked"]) == 1

    def fail(*args):
        raise OSError("injected failure")

    monkeypatch.setattr(Path, "replace", fail)
    assert main(["task", "claim", "no-such-task", "--agent", "h", "--workflow", "w"]) == 1
    with pytest.raises(WorkflowError):
        finish(task, report())
    assert task.read_bytes() == before and list(task.parent.iterdir()) == [task]


def test_work_effort_is_opt_in_and_reports_are_vault_local(vault, tmp_path_factory):
    work = tmp_path_factory.mktemp("work")
    config = work / "neumann.toml"
    config.write_text('deployment = "work"\n')
    first = start(work)
    with pytest.raises(WorkflowError, match="work effort"):
        finish(first, report(interventions=0))
    finish(first, report())
    config.write_text('deployment = "work"\n[experience]\nrecord_effort = true\n')
    finish(start(work), report(duration_minutes=17))
    assert len(experience.history(list_tasks(work))) == 2
    assert not experience.history(list_tasks(vault))


def test_comparisons_pin_support_files_and_distinguish_workflows(vault, capsys):
    folder = vault / "skills" / SKILL
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(PROCEDURE)
    instructions = folder / "checks.md"
    instructions.write_text("check 1")
    task = start(vault, skills=[SKILL])
    instructions.write_text("check 2")
    finish(task, report(duration_minutes=40))
    for n in (10, 14):
        finish(start(vault, skills=[SKILL]), report(duration_minutes=n))
    another = start_task(vault, "Another", TODAY, agent="codex", workflow="other", skills=[SKILL])
    finish(another, report())
    assert main(["experience", "stats", WORKFLOW, "--skill", SKILL, "--json"]) == 0
    metrics = json.loads(capsys.readouterr().out)
    assert len({m["skills"][SKILL] for m in metrics}) == 2
    assert sorted(m["duration_minutes"]["median"] for m in metrics) == [12, 40]
    assert main(["experience", "history", "--limit", "1", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert main(["experience", "stats", "--skill", "missing", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_refuse_linked_paths_and_unknown_skills(vault):
    for skill in ("../../bad", "unknown"):
        with pytest.raises(WorkflowError):
            start(vault, skills=[skill])
    task = start(vault)
    linked = task.parent / "linked.md"
    linked.symlink_to(task)
    with pytest.raises(WorkflowError):
        finish(linked, report())
    assert len(list_tasks(vault)) == 1
    with pytest.raises(WorkflowError):
        finish_task(vault, "../tasks/" + task.stem, "done", report=report())
    assert read_frontmatter(task)[0]["status"] == "open"
    other = vault / "elsewhere"
    other.mkdir()
    (other / "tasks").symlink_to(task.parent, target_is_directory=True)
    with pytest.raises(WorkflowError):
        start(other)


def test_skill_draft_requires_success_and_never_overwrites(vault, monkeypatch, capsys):
    task = start(vault)
    finish(task, report(outcome="failed", failed="Wrong cluster"))
    assert claim_task(vault, task.stem, "codex", WORKFLOW) == 2
    finish(task, report(attempt=2))
    draft = vault / "drafts" / "skills" / SKILL / "SKILL.md"
    live = vault / "skills" / SKILL / "SKILL.md"

    def propose(n, body=PROCEDURE):
        monkeypatch.setattr("sys.stdin", io.StringIO(body))
        return main(["skills", "propose", SKILL, "--task", task.stem, "--attempt", str(n), "--file", "-"])

    assert propose(1) == propose(2, "no header") == 1
    assert propose(2, PROCEDURE.split("# Verify")[0]) == 1
    assert not draft.exists()
    assert propose(2) == 0
    assert f"tasks/{task.name}`, attempt 2" in draft.read_text()
    assert propose(2, PROCEDURE + "replacement") == 1
    assert "replacement" not in draft.read_text()
    assert main(["skills", "promote", SKILL], confirm=lambda _: False) == 1
    assert not live.exists()
    assert main(["skills", "promote", SKILL], confirm=lambda _: True) == 0
    assert live.exists()
    (live.parent / "refs.md").write_text("original")
    assert propose(2) == 1  # this success predates the published procedure
    task = start(vault, skills=[SKILL])
    finish(task, report())
    (live.parent / "refs.md").write_text("changed")
    assert propose(1) == 1
    (live.parent / "refs.md").write_text("original")
    assert propose(1, PROCEDURE + "New check") == 0
    assert "New check" not in live.read_text()
    assert (draft.parent / "refs.md").read_text() == "original"
    capsys.readouterr()
    assert main(["skills", "paths"]) == 0
    core, published = json.loads(capsys.readouterr().out)
    assert (Path(core) / "neumann-task" / "SKILL.md").is_file()
    assert published == str(vault / "skills")


def test_review_matches_previous_success_across_revisions_and_before_limiting(vault, capsys):
    folder = vault / "skills" / SKILL
    folder.mkdir(parents=True)
    procedure = folder / "SKILL.md"
    procedure.write_text(PROCEDURE)
    prior = start(vault, skills=[SKILL])
    finish(prior, report())
    finish(start(vault), report())  # same workflow, different skills
    procedure.write_text(PROCEDURE + "Updated check.")
    last = start(vault, agent="hermes", skills=[SKILL])
    finish(last, report(agent="hermes", outcome="failed", failed="Revision mismatch"))
    assert main(["experience", "review", WORKFLOW, "--limit", "1", "--json"]) == 0
    [row] = json.loads(capsys.readouterr().out)
    assert row["previous_success"] == {"task": prior.stem, "attempt": 1, "revision_changed": True}
    assert row["task"] == last.stem
    assert main(["experience", "review", "--agent", "hermes", "--json"]) == 0
    [row] = json.loads(capsys.readouterr().out)
    assert "previous_success" not in row


def test_bad_history_is_reported_without_falsely_failing_another_finish(vault, monkeypatch, capsys):
    broken = start(vault)
    broken.write_text(broken.read_text().replace("attempt: 1", "attempt: 3"))
    assert main(["experience", "stats"]) == 1
    assert broken.stem in capsys.readouterr().err
    fresh = start(vault)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(report())))
    assert main(["task", "finish", fresh.stem, "--experience", "-"]) == 0
    assert "Task saved" in capsys.readouterr().err
    assert read_frontmatter(fresh)[0]["status"] == "done"
