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
    review(vault, probe, "again", NOW + timedelta(minutes=1), response="plain")
    with pytest.raises(WorkflowError):  # last answer was wrong
        resolve_misconception(vault, mid)

    review(vault, probe, "good", NOW + timedelta(minutes=20), response="recency, 100 epochs")
    resolve_misconception(vault, mid)
    assert "status: resolved" in (vault / "learner" / "misconceptions" / f"{mid}.md").read_text()


def test_concept_status_comes_from_graded_reviews(vault):
    add_card(vault, "fsrs", "Q1", "A1", NOW)
    add_card(vault, "fsrs", "Q2", "A2", NOW)
    add_card(vault, "okf", "Q3", "A3", NOW)
    review(vault, "fsrs-1", "again", NOW, response="unsure")
    review(vault, "fsrs-1", "good", NOW + timedelta(minutes=10), response="A1")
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
    assert main(["learn", "review", "fsrs-1", "good", "--proposed", "hard", "--response", "A", "--vault", str(vault)]) == 0
    assert '"proposed": "hard"' in (vault / "learner" / "reviews.jsonl").read_text()


@pytest.mark.parametrize("change", ["body", "source", "expired", "retired", "missing", "invalid", "legacy"])
def test_quiz_rejects_obsolete_cards(vault, capsys, change):
    card = add_card(vault, "fsrs", "Old question?", "old answer", NOW)
    page = vault / "wiki/fsrs.md"
    if change == "missing":
        page.unlink()
    elif change == "legacy":
        path = load_card(vault, card).path
        path.write_text("".join(s for s in path.read_text().splitlines(True) if not s.startswith("page_revision:")))
    else:
        page.write_text({
            "body": PAGE.replace("A claim.", "Corrected claim."),
            "source": PAGE.replace("https://example.com", "https://example.org"),
            "expired": PAGE.replace("type:", "stale_after: 2026-11-30\ntype:"),
            "retired": PAGE.replace("type:", "status: deprecated\ntype:"),
            "invalid": PAGE.replace("[^web]", "[^unknown]"),
        }[change])
    assert not due_cards(vault, NOW)
    [status] = concept_status(vault, NOW)
    assert (status.due, status.stale, status.recall) == (0, 1, None)
    assert main(["learn", "stale", "--vault", str(vault)]) == 0
    assert card in capsys.readouterr().out
    assert main(["learn", "show", card, "--vault", str(vault)]) == 1
    assert "old answer" not in capsys.readouterr().out
    with pytest.raises(WorkflowError, match="needs review"):
        review(vault, card, "good", NOW, response="attempt")
    assert not (vault / "learner/reviews.jsonl").exists()


def test_revalidation_requires_approval_and_preserves_history(vault):
    card = add_card(vault, "fsrs", "Question?", "answer", NOW)
    reviewed = review(vault, card, "good", NOW, response="answer")
    history = (vault / "learner/reviews.jsonl").read_bytes()
    (vault / "wiki/fsrs.md").write_text(PAGE + "Extra claim.[^web]\n")
    assert concept_status(vault, NOW)[0].recall is None
    args = ["learn", "revalidate", card, "--vault", str(vault)]
    assert main(args, confirm=lambda _: None) == 2
    assert main(args, confirm=lambda _: False) == 1
    assert load_card(vault, card).page_revision == reviewed.page_revision
    assert main(args, confirm=lambda _: True) == 0
    updated = load_card(vault, card)
    assert updated.page_revision != reviewed.page_revision
    assert updated.state.to_dict() == reviewed.state.to_dict()
    assert (vault / "learner/reviews.jsonl").read_bytes() == history
    assert concept_status(vault, NOW)[0].recall is not None


def test_a_review_requires_an_answer(vault):
    card = add_card(vault, "fsrs", "Question?", "answer", NOW)
    for response in (None, "", "   "):
        with pytest.raises(WorkflowError, match="response"):
            review(vault, card, "good", NOW, response=response)
    assert load_card(vault, card).state.last_review is None


def test_refreshing_access_date_keeps_card_current(vault):
    card = add_card(vault, "fsrs", "Question?", "answer", NOW)
    (vault / "wiki/fsrs.md").write_text(PAGE.replace("    resource:", "    accessed: 2026-12-01\n    resource:"))
    assert [c.id for c in due_cards(vault, NOW)] == [card]
