"""Mentoring is independent of the wiki index, graded reviews and user approval."""

from datetime import UTC, datetime
import json
from pathlib import Path

import pytest
import yaml

from neumann import learner, mentor
from neumann.cli import main
from neumann.dial import get_dial
from neumann.embeddings import EmbeddingError
from neumann.errors import WorkflowError
from neumann.mentor_examples import examples, initialize
from neumann.page import write_frontmatter
from neumann.retrieval import search
from neumann.tasks import start_task

NOW = datetime(2026, 12, 13, tzinfo=UTC)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / "vault"
    (root / "wiki").mkdir(parents=True)
    (root / "neumann.toml").write_text('deployment="personal"\n[dial]\ndebugging="guide"\n')
    return root


@pytest.fixture
def pack(tmp_path):
    path = tmp_path / "personal.yaml"
    path.write_text(yaml.safe_dump({
        "profile": "Start with a small diagram.",
        "examples": [{"id": "example", "strategy": "hint", "mode": "guide", "cue": "scheduler fairness",
                      "prompt": "Private prompt", "reply": "Private reply"}],
    }))
    return path


def test_default_fallback_and_idempotent_seed(vault):
    result = mentor.context(vault, NOW, "debugging", query="latency slow service")
    assert result["mode"] == "guide" and result["examples"][0]["id"] == "slow"
    assert len(result["profile"]) == 3 and all(text.strip() for text in result["profile"].values())
    assert len(examples(vault, True)) == 30
    assert not (vault / "learner").exists()
    assert len(initialize(vault)["created"]) == 3
    target = vault / "learner/profile/goals.md"
    target.write_text("My goals")
    assert initialize(vault)["created"] == []
    assert mentor.context(vault, NOW, "debugging")["profile"]["goals"] == "My goals"


def test_multiterm_query_drops_incidental_matches(vault):
    assert not mentor.context(vault, NOW, "debugging", query="satellite latency coordinate")["examples"]
    matches = mentor.context(vault, NOW, "debugging", query="latency slow service")["examples"]
    assert [e["id"] for e in matches] == ["slow"]


def test_mode_override_and_quiz_do_not_leak(vault, pack, monkeypatch):
    initialize(vault, pack)
    assert mentor.context(vault, NOW, "debugging", mode="explain")["mode"] == "explain"
    assert get_dial(vault, "debugging") == "guide"
    monkeypatch.setattr(mentor, "select", lambda *a: pytest.fail("read examples in quiz or do"))
    monkeypatch.setattr(learner, "concept_status", lambda *a: pytest.fail("read answers before recall"))
    for mode in ("quiz", "do"):
        result = mentor.context(vault, NOW, "debugging", query="scheduler", mode=mode, hybrid=True)
        assert not result["examples"] and "learner" not in result and "wiki" not in result
        assert ("profile" in result) == (mode == "quiz")
        if mode == "quiz":
            assert "engineering" in result["profile"]["personality"].lower()


def test_pack_stays_out_of_work_and_wiki(vault, pack):
    assert len(initialize(vault, pack)["created"]) == 5
    assert len(initialize(vault, pack)["kept"]) == 5
    result = mentor.context(vault, NOW, "debugging", query="scheduler fairness")
    assert result["examples"][0]["reply"] == "Private reply"
    assert "diagram" in result["profile"]["personal"]
    assert search(vault, NOW.date(), "private") == []
    (vault / "neumann.toml").write_text('deployment="work"')
    with pytest.raises(WorkflowError, match="personal vault"):
        initialize(vault, pack)
    work = mentor.context(vault, NOW, "debugging", mode="guide", query="scheduler fairness")
    assert "personal" not in work["profile"] and "Private reply" not in str(work)


@pytest.mark.parametrize("value", ["../other", "Bad id", ".", "a" * 72])
def test_pack_validates_all_files_first(vault, pack, value):
    data = yaml.safe_load(pack.read_text())
    data["examples"][0]["id"] = value
    pack.write_text(yaml.safe_dump(data))
    with pytest.raises(WorkflowError):
        initialize(vault, pack)
    assert not (vault / "learner").exists()


def test_refuse_symlinked_directories(vault, pack, tmp_path):
    (vault / "learner").symlink_to(tmp_path)
    with pytest.raises(WorkflowError, match="symlink"):
        initialize(vault, pack)
    with pytest.raises(WorkflowError, match="symlink"):
        mentor.feedback(vault, NOW, "debugging", "guide", "hint", "missed", "s1")
    assert not (tmp_path / "reflections").exists()


def test_wiki_and_current_learning_signals(vault):
    page = vault / "wiki/retry.md"
    write_frontmatter(page, {
        "type": "concept", "title": "Retries", "summary": "Retries need a budget.",
        "sources": [{"id": "ref", "resource": "https://example.org", "accessed": NOW.date()}],
        "generated": {"at": NOW.date(), "by": "test"},
    }, "Retries need a budget.[^ref]\n")
    card = learner.add_card(vault, "retry", "How?", "Private solution", NOW)
    learner.review(vault, card, "hard", NOW, response="Private answer")
    learner.add_misconception(vault, "retry", "Retry forever", "private evidence", "", NOW)
    task = start_task(vault, "Timeout", NOW.date())
    task.write_text(task.read_text().replace("## Learning gaps", "## Learning gaps\n- [ ] [[retry]]"))
    result = mentor.context(vault, NOW, "debugging", task=task.stem)
    assert result["gaps"][0]["concept"] == "retry"
    assert result["learner"][0]["reviewed"] == 1
    assert result["open_misconceptions"][0]["belief"] == "Retry forever"
    assert "private" not in json.dumps(result).lower()
    assert mentor.context(vault, NOW, "retry")["wiki"][0]["id"] == "retry"
    page.write_text(page.read_text().replace("type: concept", "type: concept\nstale_after: 2020-01-01"))
    stale = mentor.context(vault, NOW, "retry")
    assert stale["wiki"] == [] and stale["open_misconceptions"] == []
    assert stale["learner"][0]["reviewed"] == 0 and stale["learner"][0]["stale"] == 1


def test_feedback_needs_separate_sessions_review_and_approval(vault):
    def run(*args, confirm=None):
        return main(["mentor", *args, "--vault", str(vault)], confirm=confirm)

    def record(session):
        return run("feedback", "debugging", "hint", "missed", "--session", session)

    assert record("s1") == 0 and record("s1") == 1
    assert record("s2") == 0
    assert mentor.review(vault)[0]["proposal"] is None
    assert record("s3") == 0
    assert mentor.review(vault)[0]["proposal"] == "avoid"
    assert mentor.context(vault, NOW, "debugging")["preferences"] == {}
    assert run("adopt", "debugging", "hint", confirm=lambda _: None) == 1
    assert run("adopt", "debugging", "hint", confirm=lambda _: False) == 1
    assert run("adopt", "debugging", "hint", confirm=lambda _: True) == 0
    context = mentor.context(vault, NOW, "debugging", query="latency slow service")
    assert context["preferences"] == {"hint": "avoid"}
    assert not any(e["strategy"] == "hint" for e in context["examples"])
    assert mentor.context(vault, NOW, "debugging", mode="explain")["preferences"] == {}
    assert mentor.context(vault, NOW, "other", mode="guide")["preferences"] == {}
    assert run("adopt", "debugging", "hint", "--reset", confirm=lambda _: True) == 0
    assert mentor.review(vault)[0]["active"] == "neutral"
    assert not (vault / "learner/reviews.jsonl").exists()
    assert not (vault / "learner/dial.toml").exists()


def test_mixed_feedback_and_concurrent_decisions(vault):
    for i, outcome in enumerate(["helped", "missed", "helped", "missed", "helped"]):
        mentor.feedback(vault, NOW, "cache", "explain", "trace", outcome, str(i))
    assert mentor.review(vault)[0]["proposal"] is None
    for i in (5, 6):
        mentor.feedback(vault, NOW, "cache", "explain", "trace", "helped", str(i))
    suggestion = mentor.review(vault)[0]
    assert suggestion["proposal"] == "prefer"
    mentor.feedback(vault, NOW, "cache", "explain", "trace", "missed", "other")
    with pytest.raises(WorkflowError, match="changed"):
        mentor.decide(vault, NOW, suggestion)


def test_semantic_selection_private_data_and_cache(vault, pack, monkeypatch):
    initialize(vault, pack)
    from neumann import mentor_examples as bank

    requests = []

    class Encoder:
        space = "test"
        min_cosine = 0.8

        def encode(self, texts, query=False):
            requests.append((query, texts))
            return [[1, 0] if query or "fairness" in x else [0, 1] for x in texts]

    monkeypatch.setattr(bank, "configured_encoder", lambda _: Encoder())
    (vault / ".git").mkdir()
    (vault / "wiki").rmdir()  # isolate the example cache from Git-backed wiki search
    assert not mentor.context(vault, NOW, "debugging", query="starvation")["examples"]
    assert not requests
    for _ in range(2):
        result = mentor.context(vault, NOW, "debugging", query="starvation", hybrid=True)
        assert result["examples"][0]["id"] == "personal-example"
    assert sum(1 for q, batch in requests if not q and "scheduler fairness" in batch) == 1
    assert requests[-1] == (True, ["starvation"])
    assert "Private" not in str(requests) and "diagram" not in str(requests)
    assert (vault / ".git/neumann-mentor.sqlite3").exists()
    Encoder.space = "new-model"
    mentor.context(vault, NOW, "debugging", query="starvation", hybrid=True)
    assert sum(1 for q, batch in requests if not q and "scheduler fairness" in batch) == 2


def test_local_fallback_on_encoder_failure(vault, monkeypatch):
    def fail(config):
        raise EmbeddingError("encoder unavailable")

    monkeypatch.setattr("neumann.mentor_examples.configured_encoder", fail)
    result = mentor.context(vault, NOW, "debugging", query="slow service", hybrid=True)
    assert "local" in result["warning"] and result["examples"][0]["id"] == "slow"


def test_evaluation_separate_from_grading(vault, tmp_path, capsys):
    args = ["mentor", "eval", "--vault", str(vault)]
    assert main(args) == 0
    prompt = capsys.readouterr().out
    assert "one-hint" in prompt and "max_words" not in prompt and "faster" not in prompt
    path = tmp_path / "answers.yml"
    replies = {
        "one-hint": "Could two cursors travel at different speeds, with one moving faster?",
        "hypothesis": "A network partition could hide heartbeats from a healthy process.",
        "narrow": "3 by 2",
        "prediction": "Which dependency version differs between the two runs?",
        "depth": "Start with the forward pass. The backward pass can wait until training.",
        "recall": "Which cache entry would you evict first?",
        "direct": "The build passed. Integration tests were skipped.",
    }
    assert all(f"- {key} (" in prompt for key in replies)
    path.write_text(yaml.safe_dump(replies))
    assert main(args + ["--answers", str(path)]) == 0
    assert "7/7" in capsys.readouterr().out
    replies["one-hint"] += " Here is the answer in Python. ```"
    path.write_text(yaml.safe_dump(replies))
    assert main(args + ["--answers", str(path)]) == 1
    assert "one-hint  FAIL" in capsys.readouterr().out
    assert not (vault / "learner").exists()


def test_existing_vault_has_no_implicit_writes(vault, capsys):
    assert main(["mentor", "context", "debugging", "--query", "slow service", "--vault", str(vault)]) == 0
    assert json.loads(capsys.readouterr().out)["examples"][0]["id"] == "slow"
    assert not (vault / "learner").exists()


def test_feedback_log_cannot_be_silently_repaired(vault):
    mentor.feedback(vault, NOW, "cache", "guide", "hint", "helped", "first")
    path = vault / "learner" / mentor.LOG
    path.write_text(path.read_text().rstrip())
    with pytest.raises(WorkflowError, match="newline"):
        mentor.feedback(vault, NOW, "cache", "guide", "hint", "missed", "second")
    assert len(mentor.review(vault)) == 1
    path.write_text("{bad json")
    with pytest.raises(WorkflowError, match="line 1"):
        mentor.review(vault)


def test_interrupted_import_keeps_only_complete_files(vault, pack, monkeypatch):
    link = Path.hardlink_to

    def fail_example(dest, source):
        if dest.name.startswith("personal-"):
            raise OSError("interrupted")
        link(dest, source)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "hardlink_to", fail_example)
        with pytest.raises(OSError, match="interrupted"):
            initialize(vault, pack)
    assert not list((vault / "learner/examples").glob("*.md"))
    assert initialize(vault, pack)["created"] == ["personal-example.md"]
    assert len(examples(vault, True)) == 31


def test_feedback_write_failure_preserves_prior_events_and_unlocks(vault, monkeypatch):
    args = vault, NOW, "cache", "guide", "trace", "helped"
    mentor.feedback(*args, "one")
    log = vault / "learner" / mentor.LOG
    before = log.read_bytes()

    def fail(*args):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail)
        with pytest.raises(OSError, match="interrupted"):
            mentor.feedback(*args, "two")
    assert log.read_bytes() == before
    mentor.feedback(*args, "two")
    assert mentor.review(vault)[0]["helped"] == 2
