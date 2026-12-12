"""Inbox cap, task notes, and the known-answer eval set."""

from datetime import date
from pathlib import Path

import pytest
import yaml

from neumann.cli import main
from neumann.evals import grade, load_questions, record, render_prompt
from neumann.tasks import list_tasks, start_task
from neumann.workflow import WorkflowError

TODAY = date(2026, 12, 12)
CONCEPT = (
    "---\ntype: concept\ntitle: C\nsummary: S.\nsources:\n  - id: web\n    resource: https://example.com\n"
    "generated: {by: test, at: 2026-12-01}\n---\nA claim.[^web]\n"
)


def vault_with(tmp_path: Path, toml: str = "", drafts: int = 0) -> Path:
    for folder in ("wiki", "drafts", "tasks", "evals"):
        (tmp_path / folder).mkdir()
    (tmp_path / "neumann.toml").write_text(f'deployment = "personal"\n{toml}')
    for n in range(drafts):
        (tmp_path / "drafts" / f"d{n}.md").write_text(CONCEPT)
    return tmp_path


# --- inbox cap -----------------------------------------------------------


def test_check_fails_when_the_inbox_is_over_its_cap(tmp_path, capsys):
    vault = vault_with(tmp_path, "[inbox]\nmax_drafts = 2\n", drafts=3)
    assert main(["check", "--vault", str(vault)]) == 1
    assert "inbox: 3 drafts (limit 2)" in capsys.readouterr().out


def test_check_passes_at_the_cap(tmp_path, capsys):
    vault = vault_with(tmp_path, "[inbox]\nmax_drafts = 2\n", drafts=2)
    assert main(["check", "--vault", str(vault)]) == 0
    assert "inbox: 2 drafts (limit 2)" in capsys.readouterr().out


# --- task notes ----------------------------------------------------------


def test_start_task_writes_a_note_with_frontmatter_and_sections(tmp_path):
    vault = vault_with(tmp_path)
    path = start_task(vault, "Fix the flaky login test", TODAY)
    assert path == vault / "tasks" / "2026-12-12-fix-the-flaky-login-test.md"
    text = path.read_text()
    fm = yaml.safe_load(text.split("---")[1])
    assert fm == {"type": "task", "title": "Fix the flaky login test", "status": "open", "started": TODAY}
    for section in ("## Goal", "## Findings", "## Decisions", "## Open questions", "## Worth keeping"):
        assert section in text


def test_start_task_never_overwrites_an_existing_note(tmp_path):
    vault = vault_with(tmp_path)
    first = start_task(vault, "Same title", TODAY)
    first.write_text(first.read_text() + "work so far\n")
    second = start_task(vault, "Same title", TODAY)
    assert second.name == "2026-12-12-same-title-2.md"
    assert "work so far" in first.read_text()


def test_list_tasks_shows_status(tmp_path):
    vault = vault_with(tmp_path)
    start_task(vault, "One", TODAY)
    done = start_task(vault, "Two", TODAY)
    done.write_text(done.read_text().replace("status: open", "status: done"))
    assert [(t.id, t.status) for t in list_tasks(vault)] == [("2026-12-12-one", "open"), ("2026-12-12-two", "done")]


# --- evals ---------------------------------------------------------------

QUESTIONS = [
    {"id": "plain-fsrs7", "question": "What log loss does plain FSRS-7 score?", "expect": ["0.3401"]},
    {"id": "tuned", "question": "Which variant scores 0.3363?", "expect": ["recency", "100 epochs|100-epoch"]},
]


def eval_vault(tmp_path: Path) -> Path:
    vault = vault_with(tmp_path)
    (vault / "evals" / "questions.yaml").write_text(yaml.safe_dump(QUESTIONS, sort_keys=False))
    return vault


def test_grade_needs_every_expectation_and_accepts_alternatives(tmp_path):
    questions = load_questions(eval_vault(tmp_path))
    results = grade(questions, {
        "plain-fsrs7": "Plain FSRS-7 scores 0.3401.",
        "tuned": "FSRS-7 with RECENCY weighting, trained for a 100-epoch run.",
    })
    assert [(r.id, r.passed) for r in results] == [("plain-fsrs7", True), ("tuned", True)]


def test_grade_reports_what_is_missing_and_unanswered_questions(tmp_path):
    questions = load_questions(eval_vault(tmp_path))
    results = grade(questions, {"tuned": "the recency one"})
    assert [(r.id, r.passed, r.missing) for r in results] == [
        ("plain-fsrs7", False, ["0.3401"]),
        ("tuned", False, ["100 epochs|100-epoch"]),
    ]


def test_questions_need_unique_ids_and_expectations(tmp_path):
    vault = vault_with(tmp_path)
    (vault / "evals" / "questions.yaml").write_text(yaml.safe_dump([QUESTIONS[0], QUESTIONS[0]]))
    with pytest.raises(WorkflowError):
        load_questions(vault)
    (vault / "evals" / "questions.yaml").write_text(yaml.safe_dump([{"id": "x", "question": "q", "expect": []}]))
    with pytest.raises(WorkflowError):
        load_questions(vault)


def test_prompt_lists_questions_but_never_the_expected_answers(tmp_path):
    prompt = render_prompt(load_questions(eval_vault(tmp_path)), Path("/tmp/answers.yaml"))
    assert "What log loss does plain FSRS-7 score?" in prompt and "plain-fsrs7" in prompt
    assert "0.3401" not in prompt
    assert "/tmp/answers.yaml" in prompt


def test_record_appends_a_results_row(tmp_path):
    vault = eval_vault(tmp_path)
    questions = load_questions(vault)
    record(vault, "codex", grade(questions, {"plain-fsrs7": "0.3401"}), TODAY)
    record(vault, "claude", grade(questions, {}), TODAY)
    rows = [l for l in (vault / "evals" / "results.md").read_text().splitlines() if l.startswith("| 2026")]
    assert rows == ["| 2026-12-12 | codex | 1/2 | tuned |", "| 2026-12-12 | claude | 0/2 | plain-fsrs7, tuned |"]


@pytest.mark.parametrize("answer", ["It is definitely not 60 seconds.", "160 seconds", "0.60 seconds", "60 secondsx"])
def test_grade_rejects_negation_and_substring_collisions(tmp_path, answer):
    q = load_questions(eval_vault(tmp_path))[0]
    q.expect = ["60 seconds"]
    assert not grade([q], {q.id: answer})[0].passed


def test_exact_grade_accepts_only_the_whole_answer(tmp_path):
    vault = eval_vault(tmp_path)
    path = vault / "evals/questions.yaml"
    path.write_text(yaml.safe_dump([dict(id="timeout", question="Timeout?", expect=["60 seconds|1 minute"], match="exact")]))
    questions = load_questions(vault)
    assert grade(questions, {"timeout": "  1 MINUTE "})[0].passed
    assert not grade(questions, {"timeout": "60 seconds is incorrect."})[0].passed
    assert "60 seconds" not in render_prompt(questions, path)
    path.write_text(yaml.safe_dump([dict(id="invalid", question="Q?", expect=["x|"])]))
    with pytest.raises(WorkflowError):
        load_questions(vault)
