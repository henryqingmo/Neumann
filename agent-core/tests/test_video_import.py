"""Exercise both video providers through the normal vault review gates."""

from datetime import date
from io import StringIO
import json
from pathlib import Path
import sys

import pytest

from neumann.cli import main
from neumann.errors import WorkflowError
from neumann.freshness import DependencyGraph
from neumann.lint import lint_vault
from neumann.page import read_frontmatter, write_frontmatter
from neumann.retrieval import related_pages, search
from neumann.skills import check_skill, skills_source
from neumann.tasks import finish_task, start_task
from neumann.vault import load_config
from neumann.vaultgit import init_vault
from neumann.video import import_video
from neumann.workflow import check_drafts, promote

TODAY = date.today()


@pytest.fixture
def plan():
    return {
        "id": "queue-lecture", "title": "Queues", "summary": "A queue demonstration.", "by": "test-agent",
        "concepts": [
            {"id": "fifo", "title": "FIFO", "summary": "Arrival order.", "depends_on": ["queue"],
             "moments": [{"start": 8, "end": 12, "claim": "A exits before B.", "evidence": "frames/000.jpg"}],
             "questions": ["Which item would leave next?"]},
            {"id": "queue", "title": "Queue", "summary": "Pending work.",
             "moments": [{"start": 0, "end": 4, "claim": "The queue holds two items."}]},
        ],
    }


@pytest.fixture
def prepare(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(skills_source() / "neumann-video/scripts"))
    import video

    def extract(source, output, **kwargs):
        (output / "frames").mkdir()
        (output / "frames/000.jpg").write_bytes(b"frame")
        (output / "transcript.txt").write_text("1\n00:00:00,000 --> 00:00:04,000\nTwo items\n")
        return {"duration_seconds": 20, "transcript": "transcript.txt", "caption_source": "embedded",
                "frames": [{"file": "frames/000.jpg", "seconds": 10}]}

    def run(*, work=False, gemini=False, url=None, refresh=False):
        if not (tmp_path / "neumann.toml").exists():
            init_vault(tmp_path, "work" if work else "personal", TODAY)
        media = tmp_path / "recording.mp4"
        media.write_bytes(b"video")
        if gemini:
            url = "https://youtu.be/abC123-xY_Z?si=tracking"
        result = video.prepare(tmp_path, url or str(media), public=gemini, refresh=refresh)
        return Path(result["directory"])

    monkeypatch.setenv("NEUMANN_GEMINI_FREE_KEY", "test-only")
    monkeypatch.setattr(video.local_media, "extract", extract)
    monkeypatch.setattr(video.gemini_video, "analyze", lambda *args: {
        "summary": "Unreviewed text", "moments": [{"start": 0, "end": 12, "claim": "Unreviewed claim"}],
    })
    return run


def test_preview_write_and_promote_in_dependency_order(prepare, plan, tmp_path, monkeypatch, capsys):
    bundle = prepare()
    args = ["video", str(bundle), "--plan", "-", "--vault", str(tmp_path)]
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(plan)))
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["written"] and preview["review_order"] == ["queue-lecture", "queue", "fifo"]
    assert not list((tmp_path / "drafts").glob("*.md"))
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(plan)))
    assert main(args + ["--write"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["written"] and report["updates"] == []
    for name, text in preview["drafts"].items():
        assert (tmp_path / "drafts" / name).read_text() == text
    source = preview["drafts"]["queue-lecture.md"]
    assert source.index("00:00") < source.index("00:08")
    assert "[[fifo]]" in source and "[[queue]]" in source
    assert "Which item would leave next?" in preview["drafts"]["fifo.md"]
    assert set(p.name for p in (tmp_path / "wiki").glob("*.md")) == {"index.md", "log.md"}
    assert not list((tmp_path / "learner").glob("[!.]*"))
    with pytest.raises(WorkflowError, match="dependency-stale"):
        promote(tmp_path, "fifo", TODAY)
    for name in report["review_order"]:
        assert not check_drafts(tmp_path, [name], TODAY)[0].errors
        promote(tmp_path, name, TODAY)
    graph = DependencyGraph(load_config(tmp_path), TODAY)
    fifo = graph.page("fifo")
    assert fifo.dependency_revisions == {"queue": graph.page("queue").revision}
    assert fifo.sources[0].resource.endswith("frames/000.jpg")
    assert graph.page("queue").sources[0].resource.endswith("transcript.txt")
    assert not lint_vault(tmp_path, TODAY)
    assert "fifo" in {hit.id for hit in search(tmp_path, TODAY, "FIFO")}
    assert "queue" in {hit.id for hit in related_pages(tmp_path, TODAY, "fifo", relation="depends_on")}
    with pytest.raises(WorkflowError, match="already been imported"):
        import_video(tmp_path, bundle, plan, TODAY, write=True)


def existing_page(root, name, kind):
    write_frontmatter(root / "wiki" / f"{name}.md", {
        "title": name, "type": kind, "summary": "Prior summary.", "tags": ["retained"],
        "generated": {"by": "test", "at": TODAY},
        "sources": [{"id": "old", "resource": "https://example.org/old", "accessed": TODAY}],
    }, "# Old content\n\nHistorical claim.[^old]\n")


def test_existing_concept_and_engineering_connection(prepare, plan, tmp_path):
    bundle = prepare()
    existing_page(tmp_path, "queue", "concept")
    existing_page(tmp_path, "worker", "service")
    plan["concepts"][1]["links"] = ["worker"]
    before = (tmp_path / "wiki/queue.md").read_bytes()
    result = import_video(tmp_path, bundle, plan, TODAY, write=True)
    assert result["updates"] == ["queue"]
    fm, body = read_frontmatter(tmp_path / "drafts/queue.md")
    assert fm["tags"] == ["retained"] and len(fm["sources"]) == 2
    assert "Historical claim.[^old]" in body and "[[worker]]" in body
    assert "[[queue-lecture]]" in body and "verified" not in fm
    assert (tmp_path / "wiki/queue.md").read_bytes() == before


def test_gemini_cites_video_never_model_output(prepare, plan, tmp_path):
    bundle = prepare(gemini=True)
    del plan["concepts"][0]["moments"][0]["evidence"]
    result = import_video(tmp_path, bundle, plan, TODAY)
    source = result["drafts"]["queue-lecture.md"]
    assert "https://www.youtube.com/watch?v=abC123-xY_Z&t=8s" in source
    assert "Model-reported" in source
    assert all(s not in source for s in ("analysis.json", "Unreviewed", "tracking"))
    plan["concepts"][0]["moments"][0]["end"] = 13
    with pytest.raises(WorkflowError, match="outside"):
        import_video(tmp_path, bundle, plan, TODAY, write=True)


def test_work_requires_versioned_pointer_and_keeps_scratch_out(prepare, plan, tmp_path):
    bundle = prepare(work=True)
    plan["url"] = "https://docs.example.org/recording"
    with pytest.raises(WorkflowError, match="revision"):
        import_video(tmp_path, bundle, plan, TODAY, write=True)
    plan["revision"] = "v2"
    with pytest.raises(WorkflowError, match="stable HTTPS"):
        import_video(tmp_path, bundle, {**plan, "url": plan["url"] + "?secret=yes"}, TODAY, write=True)
    import_video(tmp_path, bundle, plan, TODAY, write=True)
    fm, body = read_frontmatter(tmp_path / "drafts/queue-lecture.md")
    assert len(fm["sources"]) == 1 and fm["sources"][0]["resource"] == plan["url"]
    assert fm["sources"][0]["revision"] == "v2"
    assert all(s not in str(fm) + body for s in (".git/", "raw/", "recording.mp4", "transcript.txt", ".jpg"))
    assert not list((tmp_path / "raw").glob("[!.]*"))


@pytest.mark.parametrize("problem", [
    "cycle", "missing", "link", "id", "collision", "tamper", "outside", "frame", "symlink", "limit", "caption",
])
def test_invalid_batch_preserves_inbox(prepare, plan, tmp_path, problem):
    bundle = prepare()
    drafts = tmp_path / "drafts"
    fifo, queue = plan["concepts"]
    if problem == "cycle":
        queue["depends_on"] = ["fifo"]
    elif problem == "missing":
        fifo["depends_on"] = ["unknown"]
    elif problem == "link":
        fifo["links"] = ["unknown"]
    elif problem == "id":
        fifo["id"] = "../escape"
    elif problem == "collision":
        (drafts / "fifo.md").write_text("pending")
    elif problem == "tamper":
        (bundle / "transcript.txt").write_text("changed")
    elif problem == "outside":
        bundle = tmp_path
    elif problem == "frame":
        fifo["moments"][0]["end"] = 9
    elif problem == "caption":
        queue["moments"][0].update(start=6, end=7)
    elif problem == "symlink":
        (drafts / "fifo.md").symlink_to(tmp_path / "escape.md")
    elif problem == "limit":
        config = tmp_path / "neumann.toml"
        config.write_text(config.read_text().replace("max_drafts = 15", "max_drafts = 2"))
    before = set(drafts.rglob("*"))
    with pytest.raises(WorkflowError):
        import_video(tmp_path, bundle, plan, TODAY, write=True)
    assert set(drafts.rglob("*")) == before
    if problem == "collision":
        assert (drafts / "fifo.md").read_text() == "pending"
    assert not (tmp_path / "escape.md").exists()


def test_procedure_needs_demonstration_and_completed_task_evidence(prepare, plan, tmp_path):
    bundle = prepare()
    task = start_task(tmp_path, "Test FIFO", TODAY)
    proposal = {"name": "test-fifo", "description": "Use when checking queue order.",
                "steps": ["Push A then B.", "Check that A leaves first."], "task": task.stem,
                "demo": 10, "validation": "Validated [[fifo]] with the queue-order test. A left before B."}
    plan["concepts"][0]["procedure"] = proposal
    with pytest.raises(WorkflowError, match="completed"):
        import_video(tmp_path, bundle, plan, TODAY, write=True)
    finish_task(tmp_path, task.stem, "done")
    with pytest.raises(WorkflowError, match="Findings"):
        import_video(tmp_path, bundle, plan, TODAY, write=True)
    task.write_text(task.read_text().replace("## Findings", "## Findings\n\n- " + proposal["validation"]))
    proposal["demo"] = 17
    with pytest.raises(WorkflowError, match="demo"):
        import_video(tmp_path, bundle, plan, TODAY, write=True)
    proposal["demo"] = 10
    result = import_video(tmp_path, bundle, plan, TODAY, write=True)
    assert result["skill_drafts"] == ["test-fifo"]
    folder = tmp_path / "drafts/skills/test-fifo"
    assert check_skill(folder) == [] and task.stem in (folder / "SKILL.md").read_text()
    assert not (tmp_path / "skills/test-fifo").exists()


def test_documented_plan_and_signed_media(prepare, tmp_path):
    bundle = prepare(url="https://example.org/private-token/recording.mp4")
    reference = skills_source() / "neumann-video/references/import.md"
    plan = json.loads(reference.read_text().split("```json\n")[1].split("```")[0])
    report = import_video(tmp_path, bundle, plan, TODAY)
    assert "private-token" not in json.dumps(report)
    assert "raw/videos/url-" in report["drafts"]["queue-lecture.md"]


def test_publication_interrupted_rolls_back(prepare, plan, tmp_path, monkeypatch):
    bundle = prepare()
    link = Path.hardlink_to
    created = []

    def fail_second(dest, source):
        if created:
            raise OSError("simulated interruption")
        link(dest, source)
        created.append(dest)

    monkeypatch.setattr(Path, "hardlink_to", fail_second)
    with pytest.raises(OSError, match="interruption"):
        import_video(tmp_path, bundle, plan, TODAY, write=True)
    assert created and not any(p.exists() for p in created)
    assert not list(tmp_path.glob(".video-review-*"))
