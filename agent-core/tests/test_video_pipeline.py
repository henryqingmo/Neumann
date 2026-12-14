"""V3 uses real synthetic media, isolated temporary vaults and offline model doubles."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from neumann.cli import main
from neumann.skills import skills_source
from neumann.video_evidence import compact_transcript

SCRIPTS = skills_source() / "neumann-video/scripts"
URL = "https://www.youtube.com/watch?v=abC123-xY_Z"
NOTE = {"title": "Scheduling", "conclusion": "Queues preserve order.", "reasoning": "FIFO.",
        "qualification": "", "concepts": ["FIFO"], "prerequisites": [], "questions": [],
        "sections": [{"heading": "Arrival order", "paragraphs": ["New arrivals join the back."]}],
        "moments": [{"section": 1, "start": 0, "end": 1, "claim": "First in.", "visual": "", "topic": "FIFO"}]}


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    path = tmp_path / "vault"
    assert main(["init", str(path)]) == 0
    monkeypatch.setenv("NEUMANN_VAULT", str(path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return path


@pytest.fixture
def lecture(tmp_path):
    if not all(map(shutil.which, ("ffmpeg", "ffprobe"))):
        pytest.skip("requires FFmpeg")
    path = tmp_path / "lecture.mp4"
    subprocess.run(["ffmpeg", "-v", "error", *[arg for color in ("red", "blue", "red")
                    for arg in ("-f", "lavfi", "-i", f"color={color}:s=320x180:d=2")],
                    "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[out]",
                    "-map", "[out]", "-c:v", "mpeg4", path], check=True)
    path.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:01,900\n队列 FIFO start\n\n"
                                        "2\n00:00:02,000 --> 00:00:03,900\nAlternate view\n\n"
                                        "3\n00:00:04,000 --> 00:00:05,900\nBack to FIFO ending\n")
    return path


def cli(capsys, *args):
    capsys.readouterr()
    assert main(["video", *map(str, args), "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def wait(capsys, expected, job=1):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        row = cli(capsys, "show", job)["jobs"][0]
        if row["status"] not in ("queued", "running"):
            assert row["status"] == expected, row
            return row
        time.sleep(.05)
    pytest.fail(f"job stuck {row}")


def submit(vault, capsys, name, data, *, fail=False):
    request = vault.parent / "input.json"
    request.write_text(json.dumps(data))
    if fail:
        assert main(["video", name, "1", "--submit", str(request)]) == 1
        return
    cli(capsys, name, "1", "--submit", request)


@pytest.mark.parametrize("lines, expected", [
    (["介绍第一段", "第一个要点。", "如果你去中国", "传媒大学读书的话，", "还有不少", "要考虑的事。"],
     "[0-10] 介绍第一段第一个要点。\n[10-30] 如果你去中国传媒大学读书的话，还有不少要考虑的事。"),
    (["第一步", "先算完了", "如果气温降低", "就重新调整", "其他情况照旧", "流程结束"],
     "[0-10] 第一步 先算完了\n[10-30] 如果气温降低 就重新调整 其他情况照旧 流程结束"),
    (["先看第一张图", "这是横坐标", "纵坐标表示它的", "实际成本", "接下来换个例子", "说完了"],
     "[0-20] 先看第一张图 这是横坐标 纵坐标表示它的 实际成本\n[20-30] 接下来换个例子 说完了"),
    (["First", "Done.”", "Look at the", "blue one", "and the green one", "together."],
     "[0-10] First Done.”\n[10-30] Look at the blue one and the green one together."),
])
def test_caption_boundaries_follow_content_around_fifteen_seconds(lines, expected):
    raw = "\n".join(f"[{i*5}.00s – {i*5+5}.00s] {line}" for i, line in enumerate(lines))
    assert compact_transcript(raw) == expected


def test_join_wrapped_and_mixed_language_captions():
    raw = ("1\n00:00:00,000 --> 00:00:03,000\n今天我们讲\n消息队列，\n\n"
           "2\n00:00:03,000 --> 00:00:05,000\nFirst\nIn, First\n\n"
           "3\n00:00:05,000 --> 00:00:09,000\nOut\n。")
    assert compact_transcript(raw) == "[0-9] 今天我们讲消息队列，First In, First Out。"
    assert compact_transcript("[0s – 1s] It\n[1s – 2s] 's ready\n[2s – 3s] !") == "[0-3] It's ready!"
    assert compact_transcript("[0s – 1s] Say\n[1s – 2s] 'start'.") == "[0-2] Say 'start'."
    assert compact_transcript("[0s – 1s] 好,\n[1s – 2s] 继续") == "[0-2] 好,继续"


def test_caption_ranges_preserve_precision_overlaps_repetitions_and_silence():
    raw = ("1\n01:00:00,040 --> 01:00:09,125\nOne  line\nand another\n\n"
           "2\n01:00:03,250 --> 01:00:08,500\nRepeat\n\n"
           "3\n01:00:12,500 --> 01:00:16,555\nRepeat\n\n"
           "4\n01:00:16,555 --> 01:00:49,100\nLong single cue\n")
    assert compact_transcript(raw.replace("\n", "\r\n")) == (
        "[3600.04-3609.125] One  line and another Repeat\n"
        "[3612.5-3616.555] Repeat\n[3616.555-3649.1] Long single cue")


@pytest.mark.parametrize("raw", [
    "", "plain transcript", "unrecognized\n\n1\n00:00:00,000 --> 00:00:01,000\nFirst",
    "[0.00s – 1.00s] First\nuntimed middle\n[1.00s – 2.00s] Last",
    "[1.00s – 0.00s] Reversed", "[2s – 3s] First\n[0s – 1s] Earlier",
    "1\n00:00:00,000 --> 00:00:01,000 extra text\nFirst",
    "1\n00:00:00,000 --> 00:00:01,000\nFirst\n2\n00:00:01,000 --> 00:00:02,000\nSecond",
])
def test_incomplete_transcript_is_passed_through_intact(raw):
    assert compact_transcript(raw) == raw


def test_compact_before_budgeting_without_truncation(vault):
    from types import SimpleNamespace
    import video_notes
    from local_media import MediaError
    raw = "".join(f"[{i}.00s – {i+1}.00s] line {i}\n" for i in range(150))
    (vault / "transcript.txt").write_text(raw)
    evidence = SimpleNamespace(folder=vault, files={"transcript.txt"}, manifest={},
                               data={"transcript": "transcript.txt", "frames": [],
                                     "duration_seconds": 150, "caption_source": "faster-whisper"})
    settings = video_notes.agent_settings({})
    payload, _ = video_notes.context(evidence, settings, "Test")
    text = payload["messages"][0]["content"]
    compact = compact_transcript(raw)
    assert text.endswith(compact) and len(compact) < len(raw)
    assert compact.count("line ") == 150 and text.endswith("line 149")
    settings["context_tokens"] = len(text.encode()) + settings["output_tokens"] + 512
    assert video_notes.context(evidence, settings, "Test")[0] == payload
    settings["context_tokens"] -= 1
    with pytest.raises(MediaError, match="context budget"):
        video_notes.context(evidence, settings, "Test")
    assert (vault / "transcript.txt").read_text() == raw


def test_interactive_full_workflow(vault, lecture, capsys):
    pytest.importorskip("PIL")
    companion = vault.parent / "handout.md"
    companion.write_text("FIFO ending. Supplemental QueueTheory.")
    cli(capsys, "add", "--notes", "--resource", companion, lecture)
    wait(capsys, "awaiting_planning")
    assert cli(capsys, "add", "--notes", "--resource", companion, lecture)["jobs"][0]["id"] == 1
    info = cli(capsys, "plan", 1)
    compact = "[0-5.9] 队列 FIFO start Alternate view Back to FIFO ending"
    assert info["transcript"] == compact
    discovery = json.loads((Path(info["folder"]) / "discovery.json").read_text())
    assert discovery["transcript"].count("-->") == 3
    submit(vault, capsys, "probe", {"kind": "frames", "times": [-1]}, fail=True)
    submit(vault, capsys, "probe", {"kind": "frames", "times": [0, 2.5, 4.5]})
    wait(capsys, "awaiting_planning")
    info = cli(capsys, "plan", 1)
    assert len(info["samples"]) == 3 and info["spent"]["frames"] == 3
    assert all((Path(info["folder"])/s["file"]).exists() for s in info["samples"])
    submit(vault, capsys, "probe", {"kind": "document", "id": "d1"})
    wait(capsys, "awaiting_planning")
    assert cli(capsys, "plan", 1)["documents"]["d1"]["pages"][0]["text"] == companion.read_text()
    submit(vault, capsys, "plan", {"strategy": "slides", "acquisition": "video", "resources": ["d1"],
                                    "reason": "Transitions matter"})
    row = wait(capsys, "awaiting_understanding")
    assert (Path(row["directory"]) / "transcript.txt").read_text() == discovery["transcript"]
    packet = cli(capsys, "context", 1)
    assert "QueueTheory" in packet["text"] and compact in packet["text"]
    assert "Organize sections by ideas" in packet["text"] and '"paragraphs"' in packet["text"]
    assert len(packet["images"]) == 2
    evidence = cli(capsys, "evidence", 1)
    assert [row["file"] for row in evidence["visuals"]] == ["frames/000.jpg", "frames/001.jpg", "frames/000.jpg"]
    assert evidence["visuals"][2]["cues"] == [2]
    assert cli(capsys, "plan", 1)["strategy"] == "slides"
    assert Path(cli(capsys, "export", 1)["pdf"]).read_bytes().startswith(b"%PDF")
    submit(vault, capsys, "complete", NOTE, fail=True)
    response = {**NOTE, "context_id": packet["context_id"],
                "moments": [{**NOTE["moments"][0], "start": 4, "end": 5.9,
                             "visual": "red slide", "sources": ["d1:p1"]}]}
    submit(vault, capsys, "complete", response)
    wait(capsys, "completed")
    note = cli(capsys, "notes", 1)
    assert "## Arrival order" in Path(note["path"]).read_text()
    assert note["analysis"]["moments"][0]["sources"] == ["d1:p1"]
    assert evidence["documents"][0]["source"] == "handout.md"
    assert cli(capsys, "search", "QueueTheory")[0]["kind"] == "document:d1:p1"
    preview = cli(capsys, "ingest", 1)["drafts"]
    assert "documents/d1.txt" in preview["fifo.md"]
    assert not (vault / ".git/neumann/checkpoints/1").exists()


def test_no_video_and_inspect(vault, lecture, capsys):
    cli(capsys, "inspect", lecture, "--no-video")
    wait(capsys, "awaiting_planning")
    submit(vault, capsys, "probe", {"kind": "hd", "times": [1]}, fail=True)
    submit(vault, capsys, "plan", {"strategy": "visual", "acquisition": "video"}, fail=True)
    submit(vault, capsys, "plan", {"strategy": "talk", "acquisition": "transcript", "resources": ["d1"]}, fail=True)
    submit(vault, capsys, "plan", {"strategy": "talk", "acquisition": "transcript"})
    wait(capsys, "ready")
    assert not cli(capsys, "evidence", 1)["frames"]
    cli(capsys, "analyze", 1)
    wait(capsys, "awaiting_understanding")
    packet = cli(capsys, "context", 1)
    assert not packet["images"]
    response = {**NOTE, "context_id": packet["context_id"],
                "sections": [{"heading": "The result", "paragraphs": ["Equal priority.", "Stable order."]},
                             {"heading": "The mechanism", "paragraphs": ["Join at the back."]}],
                "moments": [{**NOTE["moments"][0], "start": 4, "end": 5},
                            {**NOTE["moments"][0], "start": 2, "end": 3, "section": 2},
                            NOTE["moments"][0]]}
    submit(vault, capsys, "complete", response)
    wait(capsys, "completed")
    note = cli(capsys, "notes", 1)
    assert note["analysis"]["sections"] == response["sections"]
    assert [m["section"] for m in note["analysis"]["moments"]] == [1, 2, 1]
    assert [c["start"] for c in cli(capsys, "chapters", 1)] == [0, 2, 4]
    article = Path(note["path"]).read_text()
    assert article.count("## The result") == 1
    assert article.index("The result") < article.index("The mechanism")


@pytest.mark.parametrize("bad", [
    {"sections": []}, {"sections": [{"heading": "Heading", "paragraphs": [" "]}]},
    {"sections": [{"heading": "", "paragraphs": ["Text"]}]},
    {"sections": NOTE["sections"] * 2},
    {"moments": [{**NOTE["moments"][0], "section": True}]},
    {"moments": [{**NOTE["moments"][0], "section": 0}]},
])
def test_article_requires_prose_and_valid_section_evidence(vault, bad):
    import gemini_video
    with pytest.raises(ValueError):
        gemini_video.validate({**NOTE, **bad})


def test_legacy_note_groups_repeated_concepts_without_playback_labels(vault):
    from types import SimpleNamespace
    from neumann.video_library import render
    moments = [{"topic": topic, "claim": claim} for topic, claim in (
        ("FIFO", "First in."), ("Priority", "Higher first."), ("FIFO", "First out."))]
    text = render({"title": "Queues", "summary": "Order matters.", "moments": moments},
                  SimpleNamespace(url=None))
    assert text == ("# Queues\n\nOrder matters.\n\n## FIFO\n\nFirst in.\n\nFirst out.\n\n"
                    "## Priority\n\nHigher first.\n")


def test_budget_preserves_entire_transcript_and_required_frames(vault, lecture, capsys):
    pytest.importorskip("PIL")
    with (vault/"neumann.toml").open("a") as out:
        out.write("\n[video.understanding]\nmax_images=1\n")
    cli(capsys, "add", "--notes", "--strategy", "slides", lecture)
    failed = wait(capsys, "failed")
    assert "context budget" in failed["error"]
    cfg = vault / "neumann.toml"
    cfg.write_text(cfg.read_text().replace("max_images=1", "max_images=2"))
    cli(capsys, "retry", 1)
    row = wait(capsys, "awaiting_understanding")
    assert row["directory"] == failed["directory"]
    packet = cli(capsys, "context", 1)
    assert len(packet["images"]) == 2 and "ending" in packet["text"]


def test_work_cannot_opt_in(vault, lecture, capsys):
    (vault/"neumann.toml").write_text('deployment="work"\n')
    for command in (["inspect", str(lecture)], ["add", "--strategy", "talk", str(lecture)],
                    ["add", "--allow-resources", str(lecture)]):
        assert main(["video", *command]) == 1
    assert not cli(capsys, "list")["jobs"]


def test_configured_model_inspects_then_uses_one_full_context(vault, lecture, capsys):
    pytest.importorskip("PIL")
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    calls = []
    responses = [{"probe": {"kind": "frames", "times": [0, 2.5]}},
                 {"strategy": "hybrid", "acquisition": "frames", "frames": [2.5]}, NOTE]

    class Server(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            body = {"choices": [{"message": {"content": json.dumps(responses[len(calls)-1])}}]}
            self.wfile.write(json.dumps(body).encode())

    with (vault/"neumann.toml").open("a") as stream:
        stream.write('\n[video.planner]\nprovider="configured"\nreasoning="medium"\n'
                     '[video.understanding]\nprovider="configured"\nreasoning="high"\n')
    with ThreadingHTTPServer(("127.0.0.1", 0), Server) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            user = vault.parent/"neumann/config.toml"
            user.parent.mkdir(exist_ok=True)
            user.write_text("".join(f'[{role}]\ndeployment="personal"\nvault="{vault}"\nmodel="{model}"\n'
                                    f'endpoint="http://127.0.0.1:{server.server_port}/v1/chat/completions"\n'
                                    for role, model in [("video_planner", "planner"), ("video_runner", "main")]))
            cli(capsys, "add", "--notes", lecture)
            row = wait(capsys, "completed")
            assert row["decision"]["frames"] == [2.5]
            cli(capsys, "add", "--notes", lecture)
            assert wait(capsys, "completed", 2)["cached"]
        finally:
            server.shutdown()
            thread.join()
    assert [c["model"] for c in calls] == ["planner", "planner", "main"]
    assert [c["reasoning_effort"] for c in calls] == ["medium", "medium", "high"]
    assert len(calls[1]["messages"][0]["content"]) == 3
    for call in calls:
        assert "[0-5.9] 队列 FIFO start Alternate view Back to FIFO ending" in json.dumps(
            call["messages"], ensure_ascii=False)
    text, image = calls[2]["messages"][0]["content"]
    assert "FIFO start" in text["text"] and "ending" in text["text"]
    assert image["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_plan_policy_and_resource_discovery(vault):
    import planner
    import resources
    from local_media import MediaError
    data = resources.metadata("See https://example.org/book.pdf and https://github.com/a/b "
                              "https://example.org/private.pdf?token=hidden", [], None)
    assert "hidden" not in json.dumps(data)
    assert [item["type"] for item in data["resources"]] == ["pdf", "github"]
    state = {"duration": 30, "limits": planner.LIMITS, "no_video": False, "transcript": "x",
             "spent": {"rounds": 0, "frames": 0}, "resources": resources.inventory(data, [], False)}
    with pytest.raises(MediaError):
        planner.plan({"strategy": "talk", "acquisition": "transcript", "resources": ["d1"]}, state)
    with pytest.raises(MediaError):
        planner.probe_spec({"kind": "frames", "times": [1], "url": "https://example.org"}, state)
    with pytest.raises(MediaError):
        planner.plan({"strategy": "talk", "acquisition": "frames", "frames": [float("nan")]}, state)
    state["spent"]["rounds"] = 3
    with pytest.raises(MediaError):
        planner.probe_spec({"kind": "hd", "times": [0]}, state)


def test_subtitle_first_without_media_or_secrets(vault, lecture, monkeypatch, capsys):
    import video_queue as queue
    import video_download
    import local_media
    original = local_media.run
    calls = []

    def fake(program, *args, **kwargs):
        if program != "yt-dlp":
            return original(program, *args, **kwargs)
        calls.append(args)
        assert "--skip-download" in args
        if "--dump-single-json" in args:
            return json.dumps({"duration": 6, "title": "lecture", "description": "See https://example.org/lecture.pdf",
                               "subtitles": {"en": [{"url": "https://example.org/s?token=secret"}]}})
        folder = Path(args[args.index("-o") + 1]).parent
        shutil.copyfile(lecture.with_suffix(".srt"), folder / "video.en.srt")
        return ""

    monkeypatch.setattr(local_media, "run", fake)
    monkeypatch.setattr(video_download, "transfer", lambda *_: pytest.fail("downloaded media"))
    cli(capsys, "pause")
    cli(capsys, "add", "--strategy", "talk", URL+"&token=secret")
    monkeypatch.setattr(queue, "start_pending", lambda *_: None)
    from types import SimpleNamespace
    with closing(queue.connect(vault)) as db:
        queue.command(vault, db, SimpleNamespace(action="resume"))
        for worker in ("discover", "fetch", "local"):
            queue.drain(vault, db, worker)
        row = queue.get(db, 1)
        assert row["status"] == "ready", dict(row)
        assert len(calls) == 2
        assert calls[1][calls[1].index("--sub-langs") + 1] == "en"
        assert "secret" not in str(dict(row))
    assert cli(capsys, "evidence", 1)["cue_count"] == 3


def serve_ranges(monkeypatch, media):
    from contextlib import contextmanager
    from io import BytesIO
    import remote_frames as remote
    requests = []

    @contextmanager
    def serve(url, budget, *, byte_range):
        assert url == "https://test.bilivideo.com/media"
        requests.append(byte_range)
        first, last = byte_range.removeprefix("bytes=").split("-")
        start = int(first)
        end = min(int(last) if last else len(media)-1, len(media)-1)
        data = BytesIO(media[start:end+1])
        data.getheader = lambda *_: f"bytes {start}-{end}/{len(media)}"
        yield data

    monkeypatch.setattr(remote, "request", serve)
    return requests


@pytest.mark.parametrize("source", [URL, "https://www.bilibili.com/video/BV1ab411c7De?p=2"])
def test_range_relay_uses_ffmpeg_and_caps_bytes(vault, lecture, monkeypatch, source):
    import remote_frames as remote
    from local_media import MediaError
    requests = serve_ranges(monkeypatch, lecture.read_bytes())
    monkeypatch.setattr(remote, "BILIBILI_PROBE_CHUNK", 4096)
    budget = remote.Budget({"max_download_mb": 1, "timeout_seconds": 10}, {"bytes": 0, "seconds": 0})
    formats = [{"ext": "mp4", "protocol": "https", "url": "https://test.bilivideo.com/media", "width": 320}]
    if source != URL:
        formats.insert(0, {**formats[0], "url": "https://unsupported.test/media", "width": 512})
    samples = remote.capture(source, formats, [1, 3], vault, 512, budget)
    assert requests and all(r.startswith("bytes=") for r in requests)
    if source == URL:
        assert requests[0] == "bytes=0-"
    else:
        for header in requests:
            start, end = map(int, header.removeprefix("bytes=").split("-"))
            assert 0 < end - start + 1 <= 4096
    assert len({(vault / s["file"]).read_bytes() for s in samples}) == 2
    budget.spent["bytes"] = budget.limit
    with pytest.raises(MediaError, match="budget"):
        remote.capture(source, formats, [1], vault, 512, budget)


def test_probe_relay_honors_requested_end_eof_and_remaining_bytes(vault, monkeypatch):
    from http.client import HTTPConnection, IncompleteRead
    from urllib.parse import urlsplit
    import remote_frames as remote

    data = bytes(range(32))
    requests = serve_ranges(monkeypatch, data)
    budget = remote.Budget({"max_download_mb": 1, "timeout_seconds": 10}, {"bytes": 0, "seconds": 0})
    with remote.range_source("https://test.bilivideo.com/media", budget, chunk_size=8) as uri:
        parts = urlsplit(uri)

        def read(wanted):
            with closing(HTTPConnection(parts.netloc, timeout=3)) as client:
                client.request("GET", parts.path, headers={"Range": wanted})
                with client.getresponse() as response:
                    assert response.status == 206
                    return response.read()

        assert read("bytes=4-16") == data[4:17]
        assert read("bytes=29-") == data[29:]
        assert requests == ["bytes=4-11", "bytes=12-16", "bytes=29-31"]
        assert budget.spent["bytes"] == 16
        budget.spent["bytes"] = budget.limit - 3
        with pytest.raises(IncompleteRead) as exc:
            read("bytes=10-")
        assert exc.value.partial == data[10:13]
        assert requests[-1] == "bytes=10-12"
        assert budget.spent["bytes"] == budget.limit


def test_probe_relay_handles_seek_while_previous_response_is_unread(vault, monkeypatch):
    from http.client import HTTPConnection
    from urllib.parse import urlsplit
    import remote_frames as remote

    media = bytes(16 * 1024 * 1024) + b"tail"
    requests = serve_ranges(monkeypatch, media)
    budget = remote.Budget({"max_download_mb": 10, "timeout_seconds": 10}, {"bytes": 0, "seconds": 0})
    with remote.range_source("https://test.bilivideo.com/media", budget, chunk_size=512*1024) as uri:
        parts = urlsplit(uri)
        with closing(HTTPConnection(parts.netloc, timeout=3)) as first, \
                closing(HTTPConnection(parts.netloc, timeout=3)) as seek:
            first.request("GET", parts.path, headers={"Range": "bytes=0-"})
            with first.getresponse() as old:
                assert old.status == 206
                seek.request("GET", parts.path, headers={"Range": f"bytes={len(media)-4}-"})
                with seek.getresponse() as new:
                    assert new.read() == b"tail"
            assert requests[-1] == f"bytes={len(media)-4}-{len(media)-1}"
            assert budget.spent["bytes"] < budget.limit


def test_attached_pdf_ocr_and_no_video(vault, lecture, capsys):
    if not all(map(shutil.which, ("pdftoppm", "pdftotext"))):
        pytest.skip("requires Poppler")
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw, ImageFont
    path = vault.parent / "slides.pdf"
    page = Image.new("RGB", (900, 500), "white")
    ImageDraw.Draw(page).text((70, 80), "QUEUE THEORY", font=ImageFont.load_default(66), fill="black")
    page.save(path)
    cli(capsys, "add", "--notes", "--no-video", "--resource", path, lecture)
    wait(capsys, "awaiting_planning")
    submit(vault, capsys, "probe", {"kind": "document", "id": "d1"})
    wait(capsys, "awaiting_planning")
    assert cli(capsys, "plan", 1)["samples"][0]["document"] == "d1:p1"
    submit(vault, capsys, "plan", {"strategy": "slides", "acquisition": "transcript", "resources": ["d1"]})
    wait(capsys, "awaiting_understanding")
    packet = cli(capsys, "context", 1)
    assert len(packet["images"]) == 1 and "d1:p1" in packet["text"]
    if shutil.which("tesseract"):
        assert "QUEUE" in packet["text"]
    assert Path(cli(capsys, "export", 1)["pdf"]).read_bytes() == path.read_bytes()
    cli(capsys, "add", "--no-video", "--strategy", "slides", "--resource", path, lecture)
    wait(capsys, "ready", 2)
    assert cli(capsys, "plan", 2)["acquisition"] == "transcript"


def test_storyboard_sprite_tiling(vault, monkeypatch):
    pytest.importorskip("PIL")
    from PIL import Image
    from io import BytesIO
    import remote_frames as remote
    stream = BytesIO()
    board = Image.new("RGB", (40, 20), "red")
    board.paste("blue", (20, 0, 40, 20))
    board.save(stream, "JPEG")
    requests = []
    monkeypatch.setattr(remote, "download", lambda url, budget: requests.append(url) or stream.getvalue())
    formats = [{"format_note": "storyboard", "width": 20, "fps": .5, "columns": 2, "rows": 1,
                "fragments": [{"url": "sprite"}]}]
    samples = remote.storyboard(formats, [0, 2], vault, None)
    assert requests == ["sprite"]
    assert len({(vault / f["file"]).read_bytes() for f in samples}) == 2


def test_adaptive_download_only_fetches_the_missing_track(vault, lecture, monkeypatch, capsys):
    from types import SimpleNamespace
    pytest.importorskip("PIL")
    import video_queue as queue
    import video_download
    import local_media
    original = local_media.run
    requests = []

    def fake(program, *args, **kwargs):
        if program != "yt-dlp":
            return original(program, *args, **kwargs)
        assert "--dump-single-json" in args
        return json.dumps({"duration": 6, "title": "lecture", "description": "demo"})

    def transfer(source, folder, kind, progress):
        requests.append(kind)
        path = folder / "media.track.mp4"
        shutil.copyfile(lecture, path)
        return path

    monkeypatch.setattr(local_media, "run", fake)
    monkeypatch.setattr(video_download, "transfer", transfer)
    monkeypatch.setattr(local_media, "caption_text", lambda *_: (lecture.with_suffix(".srt").read_text(), "faster-whisper"))
    monkeypatch.setattr(queue, "start_pending", lambda *_: None)
    cli(capsys, "pause")
    cli(capsys, "add", "--strategy", "slides", URL)
    with closing(queue.connect(vault)) as db:
        queue.command(vault, db, SimpleNamespace(action="resume"))
        for worker in ("discover", "fetch", "local"):
            queue.drain(vault, db, worker)
        row = queue.get(db, 1)
        assert row["status"] == "ready", dict(row)
    assert requests == ["audio", "visual"]
    assert cli(capsys, "evidence", 1)["acquisition"]["video_bytes"] == lecture.stat().st_size


def test_scrub_remote_probe_hosts_and_control_input(vault):
    from local_media import MediaError
    import remote_frames
    for url in ("https://127.0.0.1/a", "https://googlevideo.com.invalid/a", "file:///tmp/a",
                "https://credential@googlevideo.com/a"):
        with pytest.raises(MediaError):
            with remote_frames.request(url, None):
                pytest.fail("untrusted location reached a media probe")


@pytest.mark.parametrize("strategy", ["whiteboard", "screencast", "hybrid"])
def test_detail_presets_keep_changed_states(vault, lecture, capsys, strategy):
    pytest.importorskip("PIL")
    cli(capsys, "add", "--strategy", strategy, lecture)
    wait(capsys, "ready")
    info = cli(capsys, "evidence", 1)
    assert len(info["frames"]) == 2 and len(info["visuals"]) == 3
    assert all(row["required"] and row["kind"] == strategy for row in info["frames"])


def test_document_alignment_requires_distinctive_terms():
    from neumann.video_evidence import align
    speech = ("[0.00s – 2.00s] FIFO introduction\n"
              "[30.00s – 34.00s] Queue priority 谈谈检查点\n"
              "[65.00s – 68.00s] FIFO introduction\n")
    pages = [{"text": "Queue priority"}, {"text": "检查点"},
             {"text": "FIFO introduction"}, {"text": "irrelevant"}]
    result = align(speech, [], pages, 70)
    assert [page.get("seconds") for page in result["documents"]] == [20, 20, None, None]


def test_mixed_video_frame_reuse_without_full_transfer(vault, lecture, capsys, monkeypatch):
    from types import SimpleNamespace
    pytest.importorskip("PIL")
    import video_queue as queue
    import video_download
    import local_media
    import remote_frames
    original = local_media.run
    capture = remote_frames.capture
    calls = []

    def fake(program, *args, **kwargs):
        if program != "yt-dlp":
            return original(program, *args, **kwargs)
        if "--dump-single-json" in args:
            return json.dumps({"duration": 6, "title": "lecture", "subtitles": {"en": [{"ext": "srt"}]}})
        folder = Path(args[args.index("-o") + 1]).parent
        shutil.copyfile(lecture.with_suffix(".srt"), folder / "video.en.srt")
        return ""

    def selected(source, formats, times, folder, width, budget):
        calls.append((times, width))
        return capture(lecture, [], times, folder, width, budget)

    monkeypatch.setattr(local_media, "run", fake)
    monkeypatch.setattr(remote_frames, "formats", lambda *_: [])
    monkeypatch.setattr(remote_frames, "capture", selected)
    monkeypatch.setattr(video_download, "transfer", lambda *_: pytest.fail("full transfer"))
    monkeypatch.setattr(queue, "start_pending", lambda *_: None)
    cli(capsys, "pause")
    cli(capsys, "add", "--strategy", "auto", URL)
    with closing(queue.connect(vault)) as db:
        queue.command(vault, db, SimpleNamespace(action="resume"))
        queue.drain(vault, db, "discover")
        queue.command(vault, db, SimpleNamespace(action="probe", id=1, submit={"kind": "hd", "times": [1]}))
        queue.drain(vault, db, "discover")
        queue.command(vault, db, SimpleNamespace(action="plan", id=1, submit={
            "strategy": "hybrid", "acquisition": "frames", "frames": [1, 3]}))
        for worker in ("discover", "fetch", "local"):
            queue.drain(vault, db, worker)
        row = queue.get(db, 1)
        assert row["status"] == "ready", dict(row)
    assert calls == [([1], 1920), ([3], 1920)]
    assert cli(capsys, "evidence", 1)["acquisition"]["video_bytes"] == 0
