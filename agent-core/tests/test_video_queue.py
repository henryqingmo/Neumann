"""Exercise the detached queue with synthetic files. Never send anything to Gemini."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace

import pytest

from neumann.cli import main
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


def cli(capsys, *args):
    assert main(["video", *args, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def request(queue, vault, action, *sources, public=False, job_id=None, refresh=False):
    args = SimpleNamespace(action=action, sources=sources, file=None, public=public, id=job_id, refresh=refresh)
    with closing(queue.connect(vault)) as db:
        return queue.command(vault, db, args)["jobs"]


def drain(queue, vault, worker="local"):
    with closing(queue.connect(vault)) as db:
        queue.drain(vault, db, worker)


def wait_for_workers(capsys):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        jobs = cli(capsys, "list")["jobs"]
        if all(job["status"] in ("ready", "failed") for job in jobs):
            return {job["id"]: job for job in jobs}
        time.sleep(0.05)
    pytest.fail(f"worker did not finish: {jobs}")


def test_cli_persists_order_batch_paths_and_consent(vault, capsys):
    assert cli(capsys, "pause", "--vault", str(vault))["paused"]
    folder = vault / "watch lists"
    folder.mkdir()
    media = folder / "two slides.mp4"
    media.write_bytes(b"content")
    batch = folder / "lectures.txt"
    batch.write_text(f"\ufeff# queue\n\ntwo slides.mp4\n{LINK}\n{URL}\n", encoding="utf-8")
    result = cli(capsys, "add", "--file", str(batch))
    assert result["paused"]
    assert [row["source"] for row in result["jobs"]] == [str(media), URL]
    assert {row["worker"] for row in result["jobs"]} == {"local"}
    assert cli(capsys, "add", "--local", URL)["jobs"][0]["id"] == 2
    assert cli(capsys, "add", "--public", LINK)["jobs"][0]["worker"] == "gemini"
    assert cli(capsys, "prioritize", "2")["jobs"][0]["priority"] > 0
    assert [row["id"] for row in cli(capsys, "--vault", str(vault), "list")["jobs"]] == [2, 1, 3]
    assert cli(capsys, "show", "2")["jobs"][0]["status"] == "queued"
    assert cli(capsys, "remove", "3")["removed"] == 3
    assert main(["video", "retry", "2"]) == 1
    assert "failed" in capsys.readouterr().err
    assert main(["video", "remove", "3"]) == 1
    assert "no video job" in capsys.readouterr().err
    assert not (vault / "raw").exists()
    for path in (vault / ".git").rglob("*"):
        if path.is_file():
            assert b"secret" not in path.read_bytes()


def test_rejected_batch_is_atomic_and_credentials_are_omitted(vault, capsys):
    cli(capsys, "pause")
    for source in ("https://example.org/signed-secret/abc", "https://example.org/?key=signed-secret",
                   "https://signed-secret@example.org/file"):
        assert main(["video", "add", URL, source]) == 1
        assert "signed-secret" not in capsys.readouterr().err
    assert main(["video", "add", "--public", str(vault / "neumann.toml")]) == 1
    capsys.readouterr()
    assert main(["video", "add"]) == 1
    capsys.readouterr()
    assert cli(capsys, "list")["jobs"] == []
    assert not (vault / "raw").exists()


def test_queue_storage_never_follows_symlink(vault, capsys):
    (vault / ".git/neumann").symlink_to(vault)
    assert main(["video", "list"]) == 1
    assert "symlink" in capsys.readouterr().err
    assert not (vault / "video-queue").exists()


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


def test_detached_gemini_starts_local_worker_on_fallback(vault, capsys, monkeypatch):
    # Run the actual child processes with offline stand-ins for both providers.
    scripts = vault / "skills/neumann-video/scripts"
    scripts.mkdir(parents=True)
    for name in ("video_queue.py", "video.py", "video_download.py"):
        shutil.copyfile(SCRIPTS / name, scripts / name)
    (scripts / "gemini_video.py").write_text(f"""
MODEL = 'fake'
class Unavailable(Exception):
    pass

def analyze(url, key):
    if url == {URL!r}:
        raise Unavailable("Gemini HTTP 429")
    return {{"summary": "test"}}
""")
    (scripts / "local_media.py").write_text("""
class MediaError(Exception): pass
def extract(source, output, **kwargs):
    return {"frames": []}
""")
    monkeypatch.setattr("neumann.cli.skills_source", lambda: vault / "skills")
    monkeypatch.setenv("NEUMANN_GEMINI_FREE_KEY", "test-only")
    cli(capsys, "add", "--public", LINK, OTHER)
    jobs = wait_for_workers(capsys)
    assert jobs[1]["provider"] == "local" and jobs[1]["fallback"] == "Gemini HTTP 429"
    assert jobs[2]["provider"] == "gemini" and not jobs[2]["fallback"]
    assert "test-only" not in str(jobs)
    assert not (vault / "drafts").exists()


@pytest.mark.skipif(not all(map(shutil.which, ("ffmpeg", "ffprobe"))), reason="FFmpeg tools unavailable")
def test_cli_detached_local_batch_retry_cache_and_refresh(vault, capsys):
    bad = vault / "broken.mp4"
    bad.write_bytes(b"not a video")
    media = vault / "local lecture.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=128x72:d=1",
                    "-c:v", "mpeg4", str(media)], check=True)
    media.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:00,900\nTest clip\n")
    cli(capsys, "add", str(bad), str(media))
    jobs = wait_for_workers(capsys)
    assert jobs[1]["status"] == "failed" and "ffprobe" in jobs[1]["error"]
    assert jobs[2]["status"] == "ready"
    folder = Path(jobs[2]["directory"])
    assert "Test clip" in (folder / "transcript.txt").read_text()
    shutil.copyfile(media, bad)
    assert cli(capsys, "retry", "1")["jobs"][0]["status"] == "queued"
    cli(capsys, "add", str(media))
    jobs = wait_for_workers(capsys)
    assert jobs[1]["status"] == "ready"
    assert jobs[3]["cached"] and jobs[3]["directory"] == str(folder)
    cli(capsys, "add", "--refresh", str(media))
    assert wait_for_workers(capsys)[4]["directory"] != str(folder)
    cli(capsys, "remove", "2")
    assert folder.exists() and media.exists()
    assert not (vault / "drafts").exists()
