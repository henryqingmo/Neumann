"""Exercise the detached queue with synthetic files. Never send anything to Gemini."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
from types import SimpleNamespace

import pytest

from neumann.skills import skills_source


SCRIPTS = skills_source() / "neumann-video" / "scripts"
LINK = "https://youtu.be/abC123-xY_Z?t=5&si=secret"
URL = "https://www.youtube.com/watch?v=abC123-xY_Z"
OTHER = "https://www.youtube.com/watch?v=abC123-xY_2"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "neumann.toml").write_text('deployment = "personal"\n')
    monkeypatch.setenv("NEUMANN_VAULT", str(tmp_path))
    return tmp_path


@pytest.fixture
def queue(vault, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import video_queue as queue

    monkeypatch.setattr(queue.video, "REPO_ENV", vault / "nonexistent")
    monkeypatch.setattr(queue.video.gemini_video, "build_opener", lambda *_: pytest.fail("unexpected request"))
    monkeypatch.setattr(queue.video.local_media, "run", lambda *_a, **_kw: pytest.fail("unexpected media tool"))
    monkeypatch.setattr(queue, "start_pending", lambda *_: None)
    return queue


def request(queue, vault, action, *sources, public=False, job_id=None, refresh=False):
    args = SimpleNamespace(action=action, sources=sources, file=None, public=public, id=job_id, refresh=refresh)
    with closing(queue.connect(vault)) as db:
        return queue.command(vault, db, args)["jobs"]


def drain(queue, vault, worker="local"):
    with closing(queue.connect(vault)) as db:
        queue.drain(vault, db, worker)


def test_gemini_failure_hands_off_then_continues(queue, vault, monkeypatch):
    calls = []

    def analyze(url, key):
        calls.append(url)
        if url == URL:
            raise queue.video.gemini_video.Unavailable("Gemini HTTP 429")
        return {"summary": "model notes"}

    def extract(source, output, **options):
        calls.append(("local", source))
        return {"frames": []}

    monkeypatch.setenv("NEUMANN_GEMINI_FREE_KEY", "test-only")
    monkeypatch.setattr(queue.video.gemini_video, "analyze", analyze)
    monkeypatch.setattr(queue.video.local_media, "extract", extract)
    request(queue, vault, "add", LINK, OTHER, public=True)
    drain(queue, vault, "gemini")
    pending, done = request(queue, vault, "list")
    assert calls == [URL, OTHER]
    assert pending["worker"] == "local" and pending["status"] == "queued"
    assert pending["fallback"] == "Gemini HTTP 429"
    assert done["provider"] == "gemini" and done["status"] == "ready"
    drain(queue, vault)
    result = request(queue, vault, "show", job_id=1)[0]
    assert result["provider"] == "local" and result["status"] == "ready"
    assert calls[-1] == ("local", URL)
    assert json.loads((Path(result["directory"]) / "metadata.json").read_text())["fallback"] == "Gemini HTTP 429"
    # A Gemini snapshot cannot satisfy a subsequent local-only request.
    request(queue, vault, "add", OTHER)
    drain(queue, vault)
    assert calls[-1] == ("local", OTHER)
    assert not (vault / "drafts").exists()


def test_recheck_strategy_and_deployment_at_processing(queue, vault, monkeypatch):
    monkeypatch.setattr(queue.video, "gemini_key", lambda: pytest.fail("looked up a key"))
    config = vault / "neumann.toml"
    request(queue, vault, "add", LINK, public=True)
    config.write_text('deployment="personal"\n[video]\nstrategy="local"\n')
    assert request(queue, vault, "add", OTHER, public=True)[0]["worker"] == "local"
    drain(queue, vault, "gemini")
    assert {row["worker"] for row in request(queue, vault, "list")} == {"local"}
    config.write_text('deployment="work"\n')
    drain(queue, vault)
    assert {row["status"] for row in request(queue, vault, "list")} == {"failed"}
    assert not (vault / "raw").exists()


def test_offline_work_review_removes_only_temporary_bundle(queue, vault, monkeypatch):
    (vault / "neumann.toml").write_text('deployment="work"\n')
    with pytest.raises(ValueError, match="local files"):
        request(queue, vault, "add", URL, public=True)
    media = vault / "screen.mp4"
    media.write_bytes(b"test")

    def extract(source, output, **options):
        assert source == media and options["offline"]
        return {"frames": []}

    monkeypatch.setattr(queue.video.local_media, "extract", extract)
    request(queue, vault, "add", str(media))
    drain(queue, vault)
    folder = Path(request(queue, vault, "show", job_id=1)[0]["directory"])
    assert folder.parent == vault / ".git/neumann-video"
    sibling = folder.parent / "other"
    sibling.mkdir()
    request(queue, vault, "remove", job_id=1)
    assert not folder.exists() and media.exists() and sibling.exists()
    assert not (vault / "raw").exists()


def test_workers_overlap_once_and_pause_between_jobs(queue, vault, monkeypatch):
    started, release = Event(), Event()
    processed = []

    def extract(source, output, *, progress, **options):
        processed.append(source)
        progress("transcribing")
        started.set()
        assert release.wait(timeout=5)
        return {"frames": []}

    monkeypatch.setenv("NEUMANN_GEMINI_FREE_KEY", "test-only")
    monkeypatch.setattr(queue.video.gemini_video, "analyze", lambda *_: {"summary": "test"})
    monkeypatch.setattr(queue.video.local_media, "extract", extract)
    request(queue, vault, "add", LINK)
    request(queue, vault, "add", OTHER, public=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        active = pool.submit(drain, queue, vault)
        try:
            assert started.wait(timeout=5)
            drain(queue, vault, "gemini")
            request(queue, vault, "add", OTHER)
            drain(queue, vault)  # another local worker cannot claim a second job
            running, queued, ready = request(queue, vault, "pause")
            assert running["stage"] == "transcribing" and running["status"] == "running"
            assert queued["status"] == "queued" and ready["provider"] == "gemini"
            with pytest.raises(ValueError, match="running"):
                request(queue, vault, "remove", job_id=1)
        finally:
            release.set()
        active.result(timeout=5)
    assert processed == [URL]
    request(queue, vault, "resume")
    drain(queue, vault)
    assert processed == [URL, OTHER]


def test_crashed_worker_releases_ownership_and_resumes(queue, vault, monkeypatch):
    request(queue, vault, "add", URL)
    code = """import os, pathlib, sys, video_queue as queue
vault = pathlib.Path(sys.argv[1])
def crash(source, output, **kwargs):
    (output / "partial.mp4").write_bytes(b"temporary")
    os._exit(73)
queue.video.local_media.extract = crash
queue.drain(vault, queue.connect(vault), 'local')
"""
    assert subprocess.run([sys.executable, "-c", code, str(vault)], cwd=SCRIPTS).returncode == 73
    assert list((vault / ".git").rglob("partial.mp4"))
    job = request(queue, vault, "list")[0]
    assert job["status"] == "queued" and job["stage"] == "interrupted"
    assert not list(vault.rglob("partial.mp4"))
    monkeypatch.setattr(queue.video.local_media, "extract", lambda *_a, **_kw: {"frames": []})
    request(queue, vault, "resume")
    drain(queue, vault)
    job = request(queue, vault, "list")[0]
    assert job["status"] == "ready" and job["id"] == 1
