"""The learner model: FSRS cards, a review log, misconceptions, and per-concept mastery."""

import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from neumann.cli import main
from neumann.errors import WorkflowError
from neumann.learner import (
    add_card,
    add_misconception,
    concept_status,
    due_cards,
    load_card,
    resolve_misconception,
    review,
    suspend,
)

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)  # in the past, so CLI runs (real clock) see cards as due
PAGE = (
    "---\ntype: concept\ntitle: FSRS\nsummary: S.\nsources:\n  - id: web\n    resource: https://example.com\n"
    "generated: {by: test, at: 2026-12-01}\n---\nA claim.[^web]\n"
)


@pytest.fixture
def vault(tmp_path) -> Path:
    for folder in ("wiki", "learner"):
        (tmp_path / folder).mkdir()
    (tmp_path / "neumann.toml").write_text('deployment = "personal"\n')
    (tmp_path / "wiki" / "fsrs.md").write_text(PAGE)
    (tmp_path / "wiki" / "okf.md").write_text(PAGE)
    return tmp_path


def test_cards_belong_to_a_wiki_concept_and_get_numbered_ids(vault):
    assert add_card(vault, "fsrs", "Plain FSRS-7 log loss?", "0.3401", NOW) == "fsrs-1"
    assert add_card(vault, "fsrs", "FSRS-6 parameters?", "21", NOW) == "fsrs-2"
    card = load_card(vault, "fsrs-1")
    assert (card.concept, card.question, card.answer) == ("fsrs", "Plain FSRS-7 log loss?", "0.3401")


def test_a_card_needs_an_existing_wiki_page(vault):
    with pytest.raises(WorkflowError):
        add_card(vault, "raft", "Who votes?", "Followers", NOW)


def test_new_cards_are_due_now_and_suspended_ones_never(vault):
    add_card(vault, "fsrs", "Q1", "A1", NOW)
    add_card(vault, "fsrs", "Q2", "A2", NOW)
    suspend(vault, "fsrs-2")
    assert [c.id for c in due_cards(vault, NOW)] == ["fsrs-1"]


def test_review_reschedules_the_card_and_logs_the_attempt(vault):
    add_card(vault, "fsrs", "Q", "A", NOW)
    review(vault, "fsrs-1", "good", NOW, proposed="good", response="my answer")

    assert due_cards(vault, NOW) == []  # Good on a new card schedules it later
    assert load_card(vault, "fsrs-1").due > NOW
    [entry] = [json.loads(l) for l in (vault / "learner" / "reviews.jsonl").read_text().splitlines()]
    assert entry == {
        "card": "fsrs-1", "concept": "fsrs", "at": NOW.isoformat(), "rating": "good",
        "proposed": "good", "response": "my answer",
    }


def test_review_rejects_an_unknown_rating(vault):
    add_card(vault, "fsrs", "Q", "A", NOW)
    with pytest.raises(WorkflowError):
        review(vault, "fsrs-1", "perfect", NOW)


def test_a_misconception_resolves_only_after_its_probe_is_answered_correctly(vault):
    mid = add_misconception(vault, "fsrs", belief="0.3363 is plain FSRS-7",
                            evidence="Answered 0.3363 to fsrs-1", cause="missed the variant column", now=NOW)
    assert mid == "fsrs-1"
    with pytest.raises(WorkflowError):  # no probe card yet
        resolve_misconception(vault, mid)

    probe = add_card(vault, "fsrs", "Which variant scores 0.3363?", "FSRS-7 recency, 100 epochs", NOW, probe_for=mid)
    review(vault, probe, "again", NOW + timedelta(minutes=1))
    with pytest.raises(WorkflowError):  # last answer was wrong
        resolve_misconception(vault, mid)

    review(vault, probe, "good", NOW + timedelta(minutes=20))
    resolve_misconception(vault, mid)
    assert "status: resolved" in (vault / "learner" / "misconceptions" / f"{mid}.md").read_text()


def test_concept_status_comes_from_graded_reviews(vault):
    add_card(vault, "fsrs", "Q1", "A1", NOW)
    add_card(vault, "fsrs", "Q2", "A2", NOW)
    add_card(vault, "okf", "Q3", "A3", NOW)
    review(vault, "fsrs-1", "again", NOW)
    review(vault, "fsrs-1", "good", NOW + timedelta(minutes=10))
    add_misconception(vault, "fsrs", belief="b", evidence="e", cause="c", now=NOW)

    status = {s.concept: s for s in concept_status(vault, NOW + timedelta(minutes=11))}
    fsrs = status["fsrs"]
    assert (fsrs.cards, fsrs.reviewed, fsrs.lapses, fsrs.open_misconceptions) == (2, 1, 1, 1)
    assert 0.0 < fsrs.recall <= 1.0
    assert (status["okf"].reviewed, status["okf"].recall) == (0, None)  # never reviewed: unknown, not 0%


def test_cli_due_shows_questions_but_never_answers(vault, capsys):
    add_card(vault, "fsrs", "Plain FSRS-7 log loss?", "0.3401", NOW)
    assert main(["learn", "due", "--vault", str(vault)]) == 0
    out = capsys.readouterr().out
    assert "fsrs-1" in out and "Plain FSRS-7 log loss?" in out and "0.3401" not in out


def test_cli_review_records_a_rating(vault, capsys):
    add_card(vault, "fsrs", "Q", "A", NOW)
    assert main(["learn", "review", "fsrs-1", "good", "--proposed", "hard", "--vault", str(vault)]) == 0
    assert '"proposed": "hard"' in (vault / "learner" / "reviews.jsonl").read_text()
