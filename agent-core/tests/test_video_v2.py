"""Offline pipeline tests use synthetic slides, local HTTP fixtures and no model credentials."""
from contextlib import closing, contextmanager
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from neumann.cli import main
from neumann.skills import skills_source

SCRIPTS = skills_source() / "neumann-video/scripts"
URL = "https://www.youtube.com/watch?v=abC123-xY_Z"
BILI = "https://www.bilibili.com/video/BV1ab411c7De?p=2"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    root = tmp_path / "vault"
    assert main(["init", str(root)]) == 0
    monkeypatch.setenv("NEUMANN_VAULT", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("NEUMANN_GEMINI_FREE_KEY", raising=False)
    return root


@pytest.fixture
def clip(tmp_path):
    if not all(map(shutil.which, ("ffmpeg", "ffprobe"))):
        pytest.skip("FFmpeg not installed")
    file = tmp_path / "lecture.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=320x180:d=2",
                    "-f", "lavfi", "-i", "color=blue:s=320x180:d=2", "-filter_complex",
                    "[0:v][1:v]concat=n=2:v=1:a=0[out]", "-map", "[out]", "-c:v", "mpeg4", file], check=True)
    file.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:01,990\n红色 队列 start\n\n"
                                       "2\n00:00:02,000 --> 00:00:03,950\nblue FIFO ending\n")
    return file


@contextmanager
def server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}"
        finally:
            httpd.shutdown()
            thread.join()


@pytest.mark.skipif(not shutil.which("yt-dlp"), reason="needs yt-dlp")
@pytest.mark.parametrize("resumable", [True, False])
def test_real_part_resume_or_restart(vault, clip, resumable):
    import video_download
    ranges = []
    media = clip.read_bytes()

    class Serve(BaseHTTPRequestHandler):
        def do_GET(self):
            header = self.headers.get("Range")
            ranges.append(header)
            offset = int(header.split("=")[1].split("-")[0]) if header and resumable else 0
            self.send_response(206 if offset else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(media) - offset))
            if offset:
                self.send_header("Content-Range", f"bytes {offset}-{len(media)-1}/{len(media)}")
            self.end_headers()
            self.wfile.write(media[offset:])

    folder = video_download.private(vault, "downloads", 4)
    folder.mkdir(parents=True)
    progress = []
    with server(Serve) as base:
        url = base + "/lecture.mp4"
        def transfer():
            return video_download.transfer(url, folder, "media", lambda stage, sample: progress.append(sample))
        first = transfer()
        part = first.with_name(first.name + ".part")
        first.rename(part)
        part.write_bytes(media[:1024])
        ranges.clear()
        progress.clear()
        assert transfer().read_bytes() == media
        assert "bytes=1024-" in ranges
        assert progress and progress[-1]["percent"] == 100


@pytest.mark.skipif(not shutil.which("yt-dlp"), reason="needs yt-dlp")
def test_bilibili_download_and_resume_only_use_bounded_ranges(vault, monkeypatch):
    import video_download

    monkeypatch.setenv("XDG_STATE_HOME", str(vault / "state"))
    media = bytes(range(256)) * (11 * 4096)
    ranges = []

    class Serve(BaseHTTPRequestHandler):
        def do_GET(self):
            header = self.headers.get("Range", "")
            ranges.append(header)
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", header)
            if not match:
                self.send_error(567)
                return
            start, stop = int(match[1]), min(int(match[2]) + 1, len(media))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{stop-1}/{len(media)}")
            self.send_header("Content-Length", str(stop - start))
            self.end_headers()
            self.wfile.write(media[start:stop])

    folder = video_download.private(vault, "downloads", 1)
    folder.mkdir(parents=True)
    info = folder / "fixture.json"
    popen = subprocess.Popen

    def offline(argv, **options):
        # Give the real downloader a local stream without any extractor defaults.
        assert argv[-2:] == ["--", BILI] and "--cookies-from-browser" not in argv
        return popen([*argv[:-2], "--proxy", "", "--load-info-json", str(info)], **options)

    monkeypatch.setattr(subprocess, "Popen", offline)
    with server(Serve) as base:
        info.write_text(json.dumps({"id": "test", "title": "lecture", "formats": [
            {"url": base + "/lecture.mp4", "ext": "mp4", "format_id": "80",
             "vcodec": "avc1", "acodec": "none", "height": 720}]}))
        for offset in (0, 1024):
            ranges.clear()
            path = video_download.transfer(BILI, folder, "visual", lambda *_: None)
            assert path.read_bytes() == media
            assert len(ranges) >= 2 and ranges[0].startswith(f"bytes={offset}-")
            expected = offset
            for header in ranges:
                start, end = map(int, header.removeprefix("bytes=").split("-"))
                assert start == expected and 0 < end - start + 1 <= 10 * 1024 * 1024
                expected = end + 1
            if offset == 0:
                path.rename(path.with_name(path.name + ".part")).write_bytes(media[:1024])


@pytest.mark.skipif(not shutil.which("yt-dlp"), reason="needs yt-dlp")
def test_youtube_pipes_one_track_per_request_without_reloading_page(vault, clip, monkeypatch):
    import video_download

    requests = []
    srt = clip.with_suffix(".srt").read_bytes()

    class Serve(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.headers.get("User-Agent") != "NeumannTest":
                self.send_error(400)
                return
            if self.path != "/automatic":
                self.send_error(429)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-subrip")
            self.send_header("Content-Length", str(len(srt)))
            self.end_headers()
            self.wfile.write(srt)

    run = subprocess.run
    listings = []

    def offline(argv, **kwargs):
        if argv[0] == "yt-dlp":
            if "--dump-single-json" in argv:
                listings.append(argv[-1])
                tracks = {"id": "demo", "title": "lecture", "duration": 4, "webpage_url": URL,
                          "http_headers": {"User-Agent": "NeumannTest"},
                          "subtitles": {"zh-Hans": [{"url": base + "/manual", "ext": "srt"}]},
                          "automatic_captions": {"zh-Hans": [{"url": base + "/automatic", "ext": "srt"}]}}
                return subprocess.CompletedProcess(argv, 0, json.dumps(tracks).encode())
            assert "--load-info-json" in argv and "--skip-download" in argv
            assert URL not in argv and "webpage_url" not in json.loads(kwargs["input"])
            assert base not in str(argv)
            argv = [*argv, "--proxy", ""]
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", offline)
    with server(Serve) as base:
        folder = video_download.private(vault, "downloads", 3)
        result = video_download.fetch(folder, URL, "text", "", lambda *_: None)
    assert listings == [URL] and requests == ["/manual", "/automatic"]
    assert result.media is None and result.subtitles[0][1].read_bytes() == srt
    assert base not in (folder / "source.json").read_text()


def test_download_durable_and_caption_shortcut(vault, clip, monkeypatch):
    from neumann.video import Evidence
    from neumann.vault import load_config
    import video_download as d
    import video
    import video_queue as q
    current = []
    def fake_run(program, *args, **kw):
        assert program == "yt-dlp"
        if "--dump-single-json" in args:
            return json.dumps({"duration": 4, "title": "slides", "subtitles": {"en": [{"ext": "srt"}]}})
        path = Path(args[args.index("-o") + 1]).parent
        shutil.copyfile(clip.with_suffix(".srt"), path / "video.en.srt")
        return '4\n"slides"\n'
    actual_run = d.local_media.run
    monkeypatch.setattr(d.local_media, "run", lambda name, *a, **kw:
                        (fake_run if name == "yt-dlp" else actual_run)(name, *a, **kw))
    def transfer(url, folder, audio_only, progress):
        current.append("transfer")
        target = folder / "media.123.mp4"
        shutil.copyfile(clip, target)
        return target
    monkeypatch.setattr(d, "transfer", transfer)
    with closing(q.connect(vault)) as db:
        args = SimpleNamespace(action="add", sources=[BILI+"&token=private"], public=False, notes=False,
                               file=None, mode="text", refresh=False)
        monkeypatch.setattr(q, "start_pending", lambda *_: None)
        row = q.command(vault, db, args)["jobs"][0]
        assert row["source"] == BILI
        q.drain(vault, db, "fetch")
        q.drain(vault, db, "local")
        task = q.get(db, 1)
        assert task["status"] == "ready" and not current
        bundle = Path(task["directory"])
        assert "ending" in (bundle/"transcript.txt").read_text()
        assert Evidence.open(load_config(vault), bundle, {}).link(2) == BILI + "&t=2"
        assert not (bundle/"frames").exists()
        args.public = True
        args.mode = None
        with pytest.raises(ValueError, match="YouTube"):
            q.command(vault, db, args)
        assert not d.private(vault, "downloads", 1).exists()
    folder = d.private(vault, "downloads", 2)
    for _ in range(2):
        assert d.fetch(folder, URL, "multimodal", "", current.append).media.read_bytes() == clip.read_bytes()
    assert current.count("transfer") == 1
    assert video.normalize("https://bilibili.com/video/BV1ab411c7De?p=2&t=3")[1] == BILI


def test_media_coverage_and_grid(vault, clip):
    import visuals
    import local_media
    times = [t for t, score in visuals.sample(clip, 4, 10, 1)]
    assert len(times) == 2 and times[0] < 2 <= times[1]
    out = vault/"sample"
    out.mkdir()
    data = local_media.extract(clip, out, language="", limit=5, offline=True,
                               options={"mode":"multimodal", "interval":1})
    for size in (1, 2, 3, 4):
        jpeg = visuals.grid(out, (data["frames"] * 2)[:size])
        assert jpeg.startswith(b"\xff\xd8")


def command(capsys, *args):
    capsys.readouterr()
    assert main(["video", *args, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def wait(capsys, job):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        row = command(capsys, "show", str(job))["jobs"][0]
        if row["status"] in ("completed", "failed", "ready"):
            return row
        time.sleep(.08)
    pytest.fail(f"job did not finish {row}")


def configure(vault, base, budget=32000):
    settings = vault.parent / "neumann/config.toml"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text(f'''[video_runner]
deployment="personal"
vault="{vault}"
model="fake"
endpoint="{base}/v1/chat/completions"
context_tokens={budget}
''')


ANSWER = {"title": "Queue tutorial", "conclusion": "Use FIFO.", "reasoning": "Arrival order.",
          "sections": [{"heading": "Who gets served first?",
                        "paragraphs": ["Imagine a checkout line.", "The first customer leaves first."]}],
          "qualification": "", "moments": [
              {"section": 1, "topic": "FIFO", "start": 0, "end": 1, "claim": "First in.", "visual": ""},
              {"section": 1, "topic": "FIFO", "start": 2, "end": 3, "claim": "First out.", "visual": "Blue slide."}],
          "concepts": ["FIFO"], "prerequisites": ["Queue"], "questions": ["Which leaves first?"]}


def handler(calls, answer=ANSWER):
    class Runner(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message":{"content":json.dumps(answer)}}]}).encode())
    return Runner


def test_cli_complete_one_context_notes_search_and_import(vault, clip, capsys):
    calls = []
    with server(handler(calls)) as base:
        configure(vault, base)
        command(capsys, "add", str(clip), "--notes", "--mode", "multimodal")
        row = wait(capsys, 1)
        assert row["status"] == "completed", row
        assert len(calls) == 1
        text, grid = calls[0]["messages"][0]["content"]
        assert "队列 start" in text["text"] and "FIFO ending" in text["text"]
        assert grid["image_url"]["url"].startswith("data:image/jpeg;base64,")
        note = command(capsys, "notes", "1")
        rendered = Path(note["path"]).read_text()
        assert rendered == ("# Queue tutorial\n\nUse FIFO. Arrival order.\n\n"
                            "## Who gets served first?\n\nImagine a checkout line.\n\n"
                            "The first customer leaves first.\n")
        assert note["analysis"]["moments"][1]["image"] == "images/001.jpg"
        assert (Path(note["path"]).parent / "images/001.jpg").is_file()
        hit = command(capsys, "search", "checkout", "--job", "1")[0]
        assert hit["kind"] == "section" and hit["seconds"] is None and hit["url"] is None
        event = command(capsys, "events")["events"][-1]
        assert event["status"] == "completed"
        assert command(capsys, "events", "--after", str(event["seq"])) == {"events": []}
        assert [c["start"] for c in command(capsys, "chapters", "1")] == [0, 2]
        assert command(capsys, "search", "队列")[0]["kind"] == "transcript"
        assert command(capsys, "search", "ending", "--job", "1")[0]["seconds"] == 2
        preview = command(capsys, "ingest", "1")
        assert "fifo.md" in preview["drafts"]
        assert not list((vault/"drafts").glob("*.md"))
        report = command(capsys, "ingest", "1", "--write")
        assert report["written"]
        assert "Which leaves first?" in (vault/"drafts/fifo.md").read_text()
        assert not (vault/"wiki/fifo.md").exists() and not (vault/"learner/reviews.jsonl").exists()
        assert main(["video", "ingest", "1", "--write"]) == 1
        command(capsys, "add", "--notes", "--mode", "multimodal", str(clip))
        assert wait(capsys, 2)["note_directory"] == row["note_directory"]
        assert len(calls) == 1
    command(capsys, "remove", "1")
    assert Path(note["path"]).is_file()
    assert command(capsys, "search", "ending")
    transcript = Path(row["directory"]) / "transcript.txt"
    content = transcript.read_text()
    transcript.write_text("changed")
    assert command(capsys, "search", "ending") == []
    transcript.write_text(content)
    assert command(capsys, "search", "ending")


def test_budget_never_truncates_and_ready_without_runner(vault, clip, capsys):
    command(capsys, "add", str(clip), "--notes", "--mode", "text")
    row = wait(capsys, 1)
    assert row["status"] == "ready" and "runner" in row["message"]
    assert not (vault/"notes").exists()
    calls = []
    answer = json.loads(json.dumps(ANSWER))
    answer["moments"][1]["visual"] = ""
    with server(handler(calls, answer)) as base:
        configure(vault, base, 100)
        command(capsys, "analyze", "1")
        bad = wait(capsys, 1)
        assert bad["status"] == "failed" and "context budget" in bad["error"]
        assert not calls
        configure(vault, base)
        command(capsys, "retry", "1")
        done = wait(capsys, 1)
        assert done["status"] == "completed", done
        assert done["directory"] == row["directory"] and len(calls) == 1
        content = calls[0]["messages"][0]["content"]
        assert isinstance(content, str) and "start" in content and "ending" in content


def test_work_offline_and_runner_scope(vault, clip, capsys):
    import video_notes
    configure(vault, "http://example.org:9999")
    with pytest.raises(video_notes.NoteError):
        video_notes.runner(vault)
    (vault/"neumann.toml").write_text('deployment="work"\n')
    assert main(["video", "add", str(clip), "--notes"]) == 1
    assert main(["video", "search", "FIFO"]) == 1
    assert not (vault/"notes").exists()


def test_queue_recovers_transfer_but_discards_attempt_scratch(vault, monkeypatch):
    import video_queue as q
    from video_download import private
    monkeypatch.setattr(q, "start_pending", lambda *a: None)
    with closing(q.connect(vault)) as db:
        args = SimpleNamespace(action="add", sources=[URL], public=False, file=None, refresh=False)
        q.command(vault, db, args)
        with db:
            db.execute("UPDATE jobs SET status='running',owner='local-1' WHERE id=1")
        folder = private(vault, "downloads", 1)
        folder.mkdir(parents=True)
        partial = folder/"media.1.mp4.part"
        partial.write_bytes(b"partial")
        q.command(vault, db, SimpleNamespace(action="resume"))
        assert q.get(db, 1)["status"] == "queued" and partial.read_bytes() == b"partial"
        q.command(vault, db, SimpleNamespace(action="remove",id=1))
        assert not folder.exists()


def test_checkpoint_replays_publication_without_second_inference(vault, clip, monkeypatch):
    import video_notes as notes
    import video_queue as q
    configure(vault, "http://127.0.0.1:11434")
    monkeypatch.setattr(q, "start_pending", lambda *_: None)
    calls = []
    def infer(config, payload):
        calls.append(payload)
        return json.loads(json.dumps(ANSWER))
    monkeypatch.setattr(notes, "infer", infer)
    real_render = notes.render
    def failure(*_):
        raise OSError("disk error")
    monkeypatch.setattr(notes, "render", failure)
    with closing(q.connect(vault)) as db:
        args = SimpleNamespace(action="add", sources=[str(clip)], public=False, file=None, refresh=False, notes=True,
                               mode="multimodal")
        q.command(vault, db, args)
        q.drain(vault, db, "local")
        q.drain(vault, db, "notes")
        first = q.get(db, 1)
        assert first["status"] == "failed" and first["stage"] == "generating_notes"
        assert not list((vault/"notes").rglob("note.md"))
        monkeypatch.setattr(notes, "render", real_render)
        def lost_original(*args, **kwargs):
            raise notes.local_media.MediaError("cannot seek")
        monkeypatch.setattr(notes.local_media, "ffmpeg", lost_original)
        q.command(vault, db, SimpleNamespace(action="retry", id=1))
        q.drain(vault, db, "notes")
        final = q.get(db, 1)
        assert final["status"] == "completed" and len(calls) == 1
        assert (Path(final["note_directory"]) / "images/001.jpg").read_bytes() == (
            Path(final["directory"]) / "frames/001.jpg").read_bytes()
        assert not (vault/".git/neumann/checkpoints/1").exists()


def test_gemini_single_pass_and_qa_with_citations(vault, capsys, monkeypatch):
    import video_queue as q
    import video_notes
    import gemini_video
    monkeypatch.setattr(q, "start_pending", lambda *_: None)
    monkeypatch.setattr(q.video, "gemini_key", lambda: "only-for-test")
    calls = []
    def fake_gemini(url, key):
        calls.append(url)
        return gemini_video.validate(json.loads(json.dumps(ANSWER)))
    monkeypatch.setattr(gemini_video, "analyze", fake_gemini)
    monkeypatch.setattr(video_notes, "infer", lambda *_: pytest.fail("unexpected second pass"))
    with closing(q.connect(vault)) as db:
        args = SimpleNamespace(action="add", sources=[URL], public=True, file=None, refresh=False,
                               mode="gemini", notes=True)
        q.command(vault, db, args)
        q.drain(vault, db, "gemini")
        q.drain(vault, db, "notes")
        assert q.get(db, 1)["status"] == "completed" and calls == [URL]
    note = command(capsys, "notes", "1")
    article = Path(note["path"]).read_text()
    assert f"# [Queue tutorial]({URL})" in article and "## Who gets served first?" in article
    assert "&t=" not in article
    assert command(capsys, "chapters", "1")[1]["url"] == URL + "&t=2s"
    hits = command(capsys, "ask", "FIFO", "--job", "1")
    assert hits["answer"] is None and hits["evidence"]
    with server(handler(calls, {"answer": "Arrival order", "sources": [1]})) as base:
        configure(vault, base)
        answer = command(capsys, "ask", "FIFO", "--job", "1")
        assert answer["answer"] == "Arrival order" and answer["sources"] == [1]
        assert answer["evidence"][0]["url"].startswith(URL)
    assert not (vault/"learner/reviews.jsonl").exists()


def test_old_queue_is_migrated_without_losing_priority(vault, monkeypatch):
    import sqlite3
    import video_queue as q
    monkeypatch.setattr(q, "start_pending", lambda *_: None)
    with closing(sqlite3.connect(q.storage(vault) / "queue.sqlite3")) as old, old:
        old.executescript(q.SCHEMA)
        old.execute("""INSERT INTO jobs(source,deployment,requested,worker,priority,refresh)
                       VALUES(?,'personal','local','local',9,0)""", (URL,))
    with closing(q.connect(vault)) as db:
        old_job = q.get(db, 1)
        assert old_job["priority"] == 9 and old_job["notes"] == 0
        args = SimpleNamespace(action="add", sources=[URL], file=None, public=False, refresh=False)
        assert q.command(vault, db, args)["jobs"][0]["id"] == 1
        args.notes = True
        args.mode = "multimodal"
        assert q.command(vault, db, args)["jobs"][0]["id"] == 2
        args.mode = "text"
        assert q.command(vault, db, args)["jobs"][0]["id"] == 3


def test_transcript_retained_across_frame_failure(vault, clip, monkeypatch):
    import video_queue as q
    import local_media
    monkeypatch.setattr(q, "start_pending", lambda *_: None)
    with closing(q.connect(vault)) as db:
        args = SimpleNamespace(action="add", sources=[str(clip)], public=False, file=None, refresh=False)
        q.command(vault, db, args)
        with monkeypatch.context() as changes:
            def fail(*_):
                raise local_media.MediaError("test")
            changes.setattr(local_media, "frame_times", fail)
            q.drain(vault, db, "local")
        assert q.get(db, 1)["status"] == "failed"
        monkeypatch.setattr(local_media, "caption_text", lambda *_: pytest.fail("lost transcript"))
        q.command(vault, db, SimpleNamespace(action="retry", id=1))
        q.drain(vault, db, "local")
        assert q.get(db, 1)["status"] == "ready"


def test_parallel_download_slots_handoff_each_job_once(vault, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import video_download
    import video_queue as q

    started = threading.Barrier(2)
    calls = []

    def fetch(folder, source, *args):
        calls.append((folder.name, source))
        started.wait(timeout=5)

    def drain(slot):
        with closing(q.connect(vault)) as db:
            q.drain(vault, db, slot)

    monkeypatch.setattr(q, "start_pending", lambda *_: None)
    monkeypatch.setattr(video_download, "fetch", fetch)
    with closing(q.connect(vault)) as db:
        args = SimpleNamespace(action="add", sources=[URL, BILI, BILI], file=None, notes=True, mode="multimodal",
                               refresh=False, public=False)
        assert len(q.command(vault, db, args)["jobs"]) == 2
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(drain, q.slots(vault, "fetch")))
        assert sorted(calls) == [("1", URL), ("2", BILI)]
        for job_id in (1, 2):
            job = q.get(db, job_id)
            assert (job["worker"], job["status"], job["owner"]) == ("local", "queued", None)
            assert job["attempts"] == 1


def test_failed_transfer_backoff_and_retention(vault, monkeypatch):
    import video_download
    import video_queue as q

    waits = []
    partial = video_download.private(vault, "downloads", 1) / "media.1.mp4.part"

    def fail(folder, *args):
        assert folder == partial.parent
        folder.mkdir(parents=True, exist_ok=True)
        with partial.open("ab") as stream:
            stream.write(b"x")
        raise video_download.DownloadError("interrupted")

    monkeypatch.setattr(q, "start_pending", lambda *_: None)
    monkeypatch.setattr(q, "time", SimpleNamespace(sleep=waits.append))
    monkeypatch.setattr(video_download, "fetch", fail)
    with closing(q.connect(vault)) as db:
        args = SimpleNamespace(action="add", sources=[URL], file=None, mode="multimodal",
                               refresh=False, public=False)
        q.command(vault, db, args)
        q.drain(vault, db, "fetch")
        assert waits == [1, 2]
        assert q.get(db, 1)["status"] == "failed"
        q.command(vault, db, SimpleNamespace(action="resume"))
        assert partial.read_bytes() == b"xxx"
        q.command(vault, db, SimpleNamespace(action="retry", id=1))
        q.drain(vault, db, "fetch")
        assert partial.read_bytes() == b"xxxxxx"
        with db:
            db.execute("UPDATE jobs SET finished_at=datetime('now','-8 days') WHERE id=1")
        q.command(vault, db, SimpleNamespace(action="resume"))
        assert not partial.parent.exists()
        assert q.get(db, 1)["status"] == "failed"
