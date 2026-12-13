"""The video skill runs separately from the CLI. No test needs a key, network or model."""

from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.error import HTTPError

import pytest

from neumann.cli import main
from neumann.skills import check_skill, skills_source

SKILL = skills_source() / "neumann-video"
SCRIPTS = SKILL / "scripts"
URL = "https://www.youtube.com/watch?v=abC123-xY_Z"
NOTES = {
    "summary": "Two algorithms for a queue.",
    "moments": [{"start": 10, "end": 20, "claim": "The queue is FIFO.", "visual": "A queue."}],
    "concepts": ["FIFO"], "prerequisites": [], "questions": ["Which element comes out first?"],
}


@pytest.fixture
def video(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import video

    monkeypatch.setenv("NEUMANN_GEMINI_FREE_KEY", "test-only")
    (tmp_path / "neumann.toml").write_text('deployment = "personal"\n')
    # Guard even negative tests against contacting a provider or downloading models.
    monkeypatch.setattr(video.gemini_video, "build_opener", lambda *_: pytest.fail("unexpected Gemini request"))
    monkeypatch.setattr(video.local_media, "run", lambda *_a, **_kw: pytest.fail("unexpected media command"))
    return video


def response(notes=NOTES):
    return BytesIO(json.dumps({"status": "completed", "steps": [
        {"type": "user_input", "content": [{"type": "text", "text": "untrusted input"}]},
        {"type": "model_output", "content": [{"type": "text", "text": json.dumps(notes)}]},
    ]}).encode())


def fake_gemini(video, monkeypatch, *results):
    requests = []
    replies = iter(results)

    class Client:
        def open(self, request, timeout):
            requests.append(request)
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

    monkeypatch.setattr(video.gemini_video, "build_opener", lambda *_: Client())
    monkeypatch.setattr(video.gemini_video.time, "sleep", lambda _: None)
    return requests


@pytest.fixture
def local(video, monkeypatch):
    calls = []

    def extract(source, output, **kwargs):
        calls.append((source, kwargs))
        return {"duration_seconds": 60, "frames": [], "transcript": None}

    monkeypatch.setattr(video.local_media, "extract", extract)
    return calls


def test_gemini_one_canonical_url_only_then_cache_and_refresh(video, tmp_path, monkeypatch):
    requests = fake_gemini(video, monkeypatch, response(), response())
    result = video.prepare(tmp_path, "https://youtu.be/abC123-xY_Z?t=60&si=tracking")
    bundle = Path(result["directory"])
    assert {p.name for p in bundle.iterdir()} == {"metadata.json", "analysis.json"}
    assert result["provider"] == "gemini" and result["source"] == URL and result["generated"]
    assert json.loads((bundle / "analysis.json").read_text()) == NOTES
    assert "test-only" not in (bundle / "metadata.json").read_text()
    req = requests[0]
    assert req.full_url.startswith("https://generativelanguage.googleapis.com/")
    assert req.get_header("X-goog-api-key") == "test-only"
    body = json.loads(req.data)
    assert body["input"][0] == {"type": "video", "uri": URL}
    assert body["store"] is False
    assert body["response_format"]["mime_type"] == "application/json"
    assert "tracking" not in str(body) and "test-only" not in str(body)
    assert video.prepare(tmp_path, URL)["cached"]
    assert len(requests) == 1
    new = video.prepare(tmp_path, URL, refresh=True)
    assert new["directory"] != str(bundle)
    assert len(requests) == 2 and (bundle / "analysis.json").exists()
    assert not (tmp_path / "wiki").exists()


@pytest.mark.parametrize("failure", [
    HTTPError(URL, 429, "quota", {}, None),
    HTTPError(URL, 403, "key", {}, None),
    BytesIO(b'{"status":"failed"}'),
    BytesIO(b'not JSON'),
    response({**NOTES, "moments": []}),
    response({**NOTES, "moments": [{**NOTES["moments"][0], "start": 21}]}),
])
def test_bad_api_result_falls_back_once(video, local, tmp_path, monkeypatch, failure):
    requests = fake_gemini(video, monkeypatch, failure)
    result = video.prepare(tmp_path, URL)
    assert len(requests) == len(local) == 1
    assert result["provider"] == "local" and result["fallback"]
    assert "analysis.json" not in result["files"]


def test_transient_failure_retried_once(video, local, tmp_path, monkeypatch):
    requests = fake_gemini(video, monkeypatch, TimeoutError(), response())
    assert video.prepare(tmp_path, URL)["provider"] == "gemini"
    assert len(requests) == 2 and not local
    requests = fake_gemini(video, monkeypatch, TimeoutError(), TimeoutError())
    assert video.prepare(tmp_path, URL, refresh=True)["provider"] == "local"
    assert len(requests) == 2 and len(local) == 1


def test_local_override_bypasses_gemini_cache(video, local, tmp_path, monkeypatch):
    requests = fake_gemini(video, monkeypatch, response())
    video.prepare(tmp_path, URL)
    assert video.prepare(tmp_path, URL, local=True)["provider"] == "local"
    assert len(requests) == 1 and len(local) == 1


def test_never_use_general_key_or_send_other_hosts(video, local, tmp_path, monkeypatch):
    url = "https://youtube.com.example.org/watch?v=abC123-xY_Z"
    video.prepare(tmp_path, url)
    monkeypatch.delenv("NEUMANN_GEMINI_FREE_KEY")
    monkeypatch.setenv("GEMINI_API_KEY", "could-be-billed")
    video.prepare(tmp_path, URL)
    assert [c[0] for c in local] == [url, URL]


def test_config_and_broken_cache(video, local, tmp_path):
    (tmp_path / "neumann.toml").write_text(
        'deployment="personal"\n[video]\nstrategy="local"\nlanguage="zh-CN"\nmax_keyframes=4\n')
    result = video.prepare(tmp_path, URL)
    assert local == [(URL, {"limit": 4, "language": "zh-CN", "offline": False})]
    assert video.prepare(tmp_path, URL)["cached"]
    timeline = Path(result["directory"]) / "timeline.json"
    timeline.write_text("broken")
    assert not video.prepare(tmp_path, URL)["cached"]
    assert timeline.read_text() == "broken"


def test_work_local_only_and_no_raw(video, local, tmp_path):
    (tmp_path / "neumann.toml").write_text('deployment="work"\n')
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="local files"):
        video.prepare(tmp_path, URL)
    recording = tmp_path / "recording.mp4"
    recording.write_bytes(b"input")
    result = video.prepare(tmp_path, str(recording))
    assert local[0][1]["offline"]
    assert Path(result["directory"]).is_relative_to(tmp_path / ".git")
    assert not (tmp_path / "raw").exists()


def test_unconfigured_vault_and_symlink_rejected(video, local, tmp_path):
    config = tmp_path / "neumann.toml"
    config.write_text("")
    with pytest.raises(ValueError, match="deployment"):
        video.prepare(tmp_path, URL)
    config.write_text('deployment="personal"\n')
    (tmp_path / "raw").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="symlinks"):
        video.prepare(tmp_path, URL)
    assert not local


def test_scratch_cleanup_on_error(video, monkeypatch, tmp_path):
    def fail(source, output, **kwargs):
        (output / "partial.mp4").write_bytes(b"partial")
        raise video.local_media.MediaError("failed")

    monkeypatch.setattr(video.local_media, "extract", fail)
    with pytest.raises(video.local_media.MediaError):
        video.prepare(tmp_path, URL, local=True)
    assert not any(p.is_file() for p in (tmp_path / "raw").rglob("*"))


def test_link_and_validate_shared_video_skill(tmp_path):
    assert check_skill(SKILL) == []
    targets = [tmp_path / name / "skills" for name in (".agents", ".claude")]
    assert main(["skills", "link", "--dir", str(targets[0]), "--dir", str(targets[1])]) == 0
    for target in targets:
        assert (target / SKILL.name / "scripts" / "video.py").resolve() == SCRIPTS / "video.py"


@pytest.mark.skipif(not all(map(shutil.which, ("ffmpeg", "ffprobe"))), reason="FFmpeg tools unavailable")
def test_local_end_to_end(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("NEUMANN_GEMINI_FREE_KEY", raising=False)
    (tmp_path / "neumann.toml").write_text('deployment="personal"\n')
    media = tmp_path / "two slides.mp4"
    subtitles = tmp_path / "source.srt"
    subtitles.write_text("1\n00:00:00,000 --> 00:00:00,950\nRed slide\n\n"
                         "2\n00:00:01,000 --> 00:00:01,900\nBlue slide\n")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=128x72:d=1",
                    "-f", "lavfi", "-i", "color=blue:s=128x72:d=1", "-i", str(subtitles),
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[out]", "-map", "[out]",
                    "-map", "2:s:0", "-c:v", "mpeg4", "-c:s", "mov_text", str(media)], check=True)
    cmd = [sys.executable, str(SCRIPTS / "video.py"), "--vault", str(tmp_path), str(media)]
    result = json.loads(subprocess.check_output(cmd))
    bundle = Path(result["directory"])
    data = json.loads((bundle / "timeline.json").read_text())
    assert data["caption_source"] == "embedded"
    assert "Blue slide" in (bundle / data["transcript"]).read_text()
    assert len(data["frames"]) == 2
    first, second = data["frames"]
    assert first["seconds"] < 1 <= second["seconds"]
    assert (bundle / first["file"]).read_bytes() != (bundle / second["file"]).read_bytes()
    assert json.loads(subprocess.check_output(cmd))["cached"]
    resource = (bundle / data["transcript"]).relative_to(tmp_path).as_posix()
    assert main(["cite", resource, "--vault", str(tmp_path)]) == 0
    assert result["files"][data["transcript"]] in capsys.readouterr().out


def test_local_caption_changes_invalidate_snapshot(video, local, tmp_path):
    media = tmp_path / "Lecture [1].mp4"
    media.write_bytes(b"fake video")
    first = video.prepare(tmp_path, str(media))
    caption = media.with_suffix(".en.vtt")
    caption.write_text("version one")
    second = video.prepare(tmp_path, str(media))
    assert video.prepare(tmp_path, str(media))["cached"]
    caption.write_text("version two")
    third = video.prepare(tmp_path, str(media))
    assert len({r["directory"] for r in (first, second, third)}) == len(local) == 3


def test_signed_link_not_saved(video, local, tmp_path):
    value = "https://example.org/file.mp4?token=some-secret"
    result = video.prepare(tmp_path, value)
    assert local[0][0] == value
    assert result["needs_canonical_url"] and "some-secret" not in str(result)
    assert "some-secret" not in (Path(result["directory"]) / "metadata.json").read_text()


def test_quota_to_download_to_agent_material(video, tmp_path, monkeypatch):
    requests = fake_gemini(video, monkeypatch, HTTPError(URL, 429, "quota", {}, None))
    commands = []

    def run(name, *args, **kwargs):
        commands.append(name)
        if name == "yt-dlp":
            assert args[-1] == URL and "--write-subs" in args
            path = Path(args[args.index("-o") + 1].replace("%(ext)s", "mp4"))
            path.write_bytes(b"temporary video")
            path.with_suffix(".zh.vtt").write_text("WEBVTT")
            return str(path)
        if name == "ffprobe":
            return json.dumps({"format": {"duration": "10"}, "streams": [{"codec_type": "video"},
                                                                          {"codec_type": "audio"}]})
        assert name == "ffmpeg"
        if "srt" in args:
            return "1\n00:00:00,000 --> 00:00:01,000\n你好\n"
        if "-frames:v" in args:
            args[-1].write_bytes(b"frame")
        return ""

    monkeypatch.setattr(video.local_media, "run", run)
    bundle = Path(video.prepare(tmp_path, URL)["directory"])
    assert len(requests) == commands.count("yt-dlp") == 1
    assert json.loads((bundle / "timeline.json").read_text())["caption_source"] == "sidecar"
    assert "你好" in (bundle / "transcript.txt").read_text()
    assert (bundle / "frames/000.jpg").is_file()
    assert not list(tmp_path.rglob("*.mp4")) and not list(tmp_path.rglob("*.vtt"))


def test_whisper_timestamped_offline_inference(video, tmp_path, monkeypatch):
    from types import SimpleNamespace

    class Whisper:
        def __init__(self, model, **options):
            assert model == "small" and options["local_files_only"] and options["device"] == "cpu"

        def transcribe(self, path, vad_filter):
            assert path.endswith("speech.wav") and vad_filter
            return iter([SimpleNamespace(start=2, end=3.5, text=" Hello ")]), None

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Whisper))
    monkeypatch.setattr(video.local_media, "ffmpeg", lambda *args: None)
    result = video.local_media.transcribe(tmp_path / "test.mp4", tmp_path, offline=True)
    assert result == "[2.00s – 3.50s] Hello\n"


def test_work_never_bootstraps_whisper(video, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setattr(video.local_media, "ffmpeg", lambda *args: None)
    with pytest.raises(video.local_media.MediaError, match="faster-whisper"):
        video.local_media.transcribe(tmp_path / "test.mp4", tmp_path, offline=True)


def test_retry_download_without_rate_limited_captions(video, tmp_path, monkeypatch):
    calls = []

    def run(*args, timeout):
        calls.append(args)
        if "--write-subs" in args:
            raise video.local_media.CommandFailed("yt-dlp failed")
        downloaded = tmp_path / "video.mp4"
        downloaded.write_bytes(b"downloaded")
        return str(downloaded)

    monkeypatch.setattr(video.local_media, "run", run)
    assert video.local_media.download(URL, tmp_path, "zh").name == "video.mp4"
    assert len(calls) == 2 and "--write-auto-subs" not in calls[1]
    assert all("--no-playlist" in args and args[-2:] == ("--", URL) for args in calls)


def test_on_demand_whisper_only_for_audio_without_captions(video, tmp_path, monkeypatch):
    media = tmp_path / "talk.mp4"
    media.write_bytes(b"input")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/uv" if name == "uv" else None)

    def run(name, *args, **kwargs):
        if name == "ffprobe":
            return json.dumps({"format": {"duration": "10"}, "streams": [
                {"codec_type": "video"}, {"codec_type": "audio"}]})
        if name == "uv":
            assert "--no-project" in args and "faster-whisper" in args
            assert args[-1].read_bytes() == b"work audio"
            return "[1.00s – 2.00s] Hello"
        assert name == "ffmpeg"
        if "-frames:v" in args:
            args[-1].write_bytes(b"frame")
        if "-vn" in args:
            args[-1].write_bytes(b"work audio")
        return ""

    monkeypatch.setattr(video.local_media, "run", run)
    timeline = video.local_media.extract(media, bundle, language="", limit=2, offline=False)
    assert timeline["caption_source"] == "faster-whisper"
    assert "Hello" in (bundle / timeline["transcript"]).read_text()
    assert not list(bundle.rglob("*.wav"))
