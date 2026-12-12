"""Cross-check task relevance against learner evidence, without recording attempts."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from neumann.cli import main
from neumann.gaps import learning_gaps
from neumann.learner import add_card, add_misconception, review, suspend
from neumann.page import write_frontmatter
from neumann.tasks import start_task
from neumann.workflow import promote

NOW = datetime(2026, 12, 12, tzinfo=UTC)


@pytest.fixture
def vault(tmp_path):
    for folder in ("wiki", "drafts", "tasks"):
        (tmp_path / folder).mkdir()
    for name, deps in [("timeout", []), ("retry", ["timeout"]), ("checkout", ["retry"]), ("other", [])]:
        fm = dict(type="concept", title=name, summary="Test", generated=dict(by="test", at=NOW.date()),
                  sources=[dict(id="s", resource="https://example.org")], depends_on=deps)
        write_frontmatter(tmp_path / f"drafts/{name}.md", fm, "Claim.[^s]\n")
        promote(tmp_path, name, NOW.date())
    return tmp_path


def note(root, lines):
    path = start_task(root, "Debug", NOW.date())
    path.write_text(path.read_text() + "\n" + lines + "\n")
    return path


def snapshot(root):
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_task_question_is_traceable_deduplicated_and_read_only(vault, capsys):
    path = note(vault, "## Open questions\n- [ ] Why does [[retry|this policy]] fail?\n- [[retry#limits]]?")
    before = snapshot(vault)
    args = ["learn", "gaps", "--task", path.stem, "--json", "--vault", str(vault)]
    assert main(args) == 0
    output = capsys.readouterr().out
    [gap] = json.loads(output)
    assert gap["concept"] == "retry"
    assert gap["reasons"] == ["open question"]
    assert len(gap["evidence"]) == 2
    for ref in gap["evidence"]:
        file, line = ref.rsplit(":", 1)
        assert "[[retry" in (vault / file).read_text().splitlines()[int(line) - 1]
    assert "this policy" not in output
    assert main(args) == 0
    assert capsys.readouterr().out == output
    assert snapshot(vault) == before
    path.write_text(path.read_text().replace("- [ ] Why", "- [x] Why").replace("- [[retry#", "- [X] [[retry#"))
    assert learning_gaps(vault, NOW) == []


def test_inferred_prerequisite_gap_clears_after_success(vault):
    task = note(vault, "## Findings\n- Investigated [[checkout]].")
    card = add_card(vault, "timeout", "Q?", "A", NOW)
    review(vault, card, "again", NOW, response="unsure")
    [gap] = learning_gaps(vault, NOW)
    assert gap.concept == "timeout" and gap.reasons == ["latest rating: again"]
    assert "checkout -> retry -> timeout" in gap.evidence[0]
    assert task.name in gap.evidence[0] and "reviews.jsonl:1" in gap.evidence[1]
    review(vault, card, "good", NOW + timedelta(minutes=2), response="A")
    assert not learning_gaps(vault, NOW + timedelta(minutes=3))


def test_misconceptions_must_be_open_and_related_to_the_task(vault):
    note(vault, "## Goal\nFix [[checkout]].")
    for concept in ["other", "retry"]:
        add_misconception(vault, concept, "belief", "evidence", "cause", NOW)
    [gap] = learning_gaps(vault, NOW)
    assert gap.concept == "retry"
    assert "open misconception" in gap.reasons
    assert "probe" in gap.action


def test_repeat_counts_distinct_tasks_and_conveys_uncertainty(vault):
    first = note(vault, "## Findings\n- [[retry]]\n- [[retry]]")
    assert not learning_gaps(vault, NOW)
    note(vault, "## Findings\n- [[retry]]")
    [gap] = learning_gaps(vault, NOW)
    assert gap.reasons == ["recurring topic without current graded practice"]
    assert learning_gaps(vault, NOW, first.stem) == [gap]
    card = add_card(vault, "retry", "Q?", "A", NOW)
    review(vault, card, "good", NOW, response="A")
    assert not learning_gaps(vault, NOW)


@pytest.mark.parametrize("obsolete", ["suspended", "outdated"])
def test_obsolete_review_does_not_create_gap(vault, obsolete):
    note(vault, "## Findings\n- [[retry]]")
    card = add_card(vault, "retry", "Q?", "A", NOW)
    review(vault, card, "hard", NOW, response="partial")
    assert learning_gaps(vault, NOW)[0].reasons == ["latest rating: hard"]
    if obsolete == "suspended":
        suspend(vault, card)
    else:
        path = vault / "wiki/timeout.md"
        path.write_text(path.read_text() + "Changed.[^s]\n")
    assert not learning_gaps(vault, NOW)


def test_ignore_examples_and_route_unknown_topics_to_triage(vault):
    note(vault, """## Learning gaps
<!-- [[retry]]
- [[checkout]] -->
~~~python
- [[timeout]]
~~~
- [x] [[other]]
- [ ] How does [[new-topic]] work?
- Question without a link
""")
    missing, triage = learning_gaps(vault, NOW)
    assert missing.concept == "new-topic" and "evidence" in missing.action
    assert triage.concept is None and len(triage.evidence) == 1


def test_empty_task_and_unknown_task(vault, capsys):
    note(vault, "")
    assert not learning_gaps(vault, NOW)
    assert main(["learn", "gaps", "--task", "unknown", "--vault", str(vault)]) == 1
    assert "unknown task" in capsys.readouterr().err


@pytest.mark.parametrize("blocked", [False, True])
def test_finishing_task_surfaces_weak_prerequisite_without_grading(vault, blocked, capsys):
    task = note(vault, "## Findings\n- Traced [[checkout]].")
    card = add_card(vault, "timeout", "Q?", "A", NOW)
    review(vault, card, "hard", NOW, response="partial")
    before = snapshot(vault)
    args = ["task", "finish", task.stem, "--vault", str(vault)]
    if blocked:
        args.append("--blocked")
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "timeout: latest rating: hard" in output
    assert ("status: blocked" if blocked else "status: done") in task.read_text()
    assert task.read_text().endswith("- Traced [[checkout]].\n")
    after = snapshot(vault)
    assert {k for k in after if after[k] != before.get(k)} == {task}
    assert main(args) == 0
    assert snapshot(vault) == after
