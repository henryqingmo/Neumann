"""The video skill runs separately from the CLI. No test needs a key, network or model."""

from io import BytesIO
import json
import os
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
    "conclusion": "A queue serves items in arrival order.",
    "reasoning": "New items join the back and leave from the front.",
    "qualification": "",
    "moments": [{"start": "00:10", "end": "00:20", "claim": "The queue is FIFO.", "visual": "A queue."}],
    "concepts": ["FIFO"], "prerequisites": [], "questions": ["Which element comes out first?"],
}


@pytest.fixture
def video(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import video

    # Keep tests independent of the developer's actual .env, even with the variable unset.
    monkeypatch.setattr(video, "REPO_ENV", tmp_path / "checkout" / ".env")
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
    result = video.prepare(tmp_path, "https://youtu.be/abC123-xY_Z?t=60&si=tracking", public=True)
    bundle = Path(result["directory"])
    assert {p.name for p in bundle.iterdir()} == {"metadata.json", "analysis.json"}
    assert result["provider"] == "gemini" and result["source"] == URL and result["generated"]
    saved = json.loads((bundle / "analysis.json").read_text())
    assert saved["summary"] == "A queue serves items in arrival order. New items join the back and leave from the front."
    assert saved["moments"] == [{**NOTES["moments"][0], "start": 10, "end": 20}]
    assert set(saved) == {"summary", "moments", "concepts", "prerequisites", "questions"}
    assert "test-only" not in (bundle / "metadata.json").read_text()
    req = requests[0]
    assert req.full_url.startswith("https://generativelanguage.googleapis.com/")
    assert req.get_header("X-goog-api-key") == "test-only"
    body = json.loads(req.data)
    assert body["input"] == [
        {"type": "video", "uri": URL},
        {"type": "text", "text": video.gemini_video.PROMPT},
    ]
    assert body["store"] is False
    assert body["response_format"]["mime_type"] == "application/json"
    assert "tracking" not in str(body) and "test-only" not in str(body)
    assert video.prepare(tmp_path, URL, public=True)["cached"]
    assert len(requests) == 1
    new = video.prepare(tmp_path, URL, public=True, refresh=True)
    assert new["directory"] != str(bundle)
    assert len(requests) == 2 and (bundle / "analysis.json").exists()
    assert not (tmp_path / "wiki").exists()


def test_video_clock_saved_as_elapsed_seconds(video, tmp_path, monkeypatch):
    moment = {**NOTES["moments"][0], "start": "12:34", "end": "92:05"}
    caveat = "Priority queues use a different rule."
    fake_gemini(video, monkeypatch, response({**NOTES, "qualification": caveat, "moments": [moment]}))
    bundle = Path(video.prepare(tmp_path, URL, public=True)["directory"])
    saved = json.loads((bundle / "analysis.json").read_text())
    assert saved["moments"] == [{**moment, "start": 754, "end": 5525}]
    assert saved["summary"].endswith(caveat)


@pytest.mark.parametrize("failure", [
    HTTPError(URL, 429, "quota", {}, None),
    HTTPError(URL, 403, "key", {}, None),
    BytesIO(b'{"status":"failed"}'),
    BytesIO(b'not JSON'),
    response({**NOTES, "conclusion": ""}),
    response({**NOTES, "reasoning": " "}),
    response({**NOTES, "moments": []}),
    response({**NOTES, "moments": [{**NOTES["moments"][0], "end": "02:60"}]}),
    response({**NOTES, "moments": [{**NOTES["moments"][0], "start": "00:21"}]}),
])
def test_bad_api_result_falls_back_once(video, local, tmp_path, monkeypatch, failure):
    requests = fake_gemini(video, monkeypatch, failure)
    result = video.prepare(tmp_path, URL, public=True)
    assert len(requests) == len(local) == 1
    assert result["provider"] == "local" and result["fallback"]
    assert "analysis.json" not in result["files"]


def test_transient_failure_retried_once(video, local, tmp_path, monkeypatch):
    requests = fake_gemini(video, monkeypatch, TimeoutError(), response())
    assert video.prepare(tmp_path, URL, public=True)["provider"] == "gemini"
    assert len(requests) == 2 and not local
    requests = fake_gemini(video, monkeypatch, TimeoutError(), TimeoutError())
    assert video.prepare(tmp_path, URL, public=True, refresh=True)["provider"] == "local"
    assert len(requests) == 2 and len(local) == 1


def test_local_override_bypasses_gemini_cache(video, local, tmp_path, monkeypatch):
    requests = fake_gemini(video, monkeypatch, response())
    video.prepare(tmp_path, URL, public=True)
    assert video.prepare(tmp_path, URL, local=True)["provider"] == "local"
    assert len(requests) == 1 and len(local) == 1


def test_repo_key_from_another_directory(video, tmp_path, monkeypatch):
    monkeypatch.delenv("NEUMANN_GEMINI_FREE_KEY")
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("NEUMANN_GEMINI_FREE_KEY=wrong-vault\n")
    video.REPO_ENV.parent.mkdir()
    video.REPO_ENV.write_text(
        "GEMINI_API_KEY=ignored\nexport NEUMANN_GEMINI_FREE_KEY = 'repo-key' # personal\n"
    )
    requests = fake_gemini(video, monkeypatch, response(), response())
    result = video.prepare(tmp_path, URL, public=True)
    assert requests[0].get_header("X-goog-api-key") == "repo-key"
    assert "NEUMANN_GEMINI_FREE_KEY" not in os.environ
    assert "repo-key" not in str(result)
    monkeypatch.setenv("NEUMANN_GEMINI_FREE_KEY", "override")
    video.prepare(tmp_path, URL, public=True, refresh=True)
    assert requests[1].get_header("X-goog-api-key") == "override"


def test_local_and_work_skip_key_lookup(video, local, tmp_path, monkeypatch):
    monkeypatch.setattr(video, "gemini_key", lambda: pytest.fail("unexpected key lookup"))
    video.prepare(tmp_path, URL)
    video.prepare(tmp_path, URL, local=True, refresh=True)
    (tmp_path / "neumann.toml").write_text('deployment = "work"\n')
    (tmp_path / ".git").mkdir()
    media = tmp_path / "lecture.mp4"
    media.write_bytes(b"video")
    video.prepare(tmp_path, str(media))
    assert len(local) == 3


def test_never_use_general_key_or_send_other_hosts(video, local, tmp_path, monkeypatch):
    url = "https://youtube.com.example.org/watch?v=abC123-xY_Z"
    video.prepare(tmp_path, url)
    monkeypatch.delenv("NEUMANN_GEMINI_FREE_KEY")
    monkeypatch.setenv("GEMINI_API_KEY", "could-be-billed")
    video.REPO_ENV.parent.mkdir()
    video.REPO_ENV.write_text("GEMINI_API_KEY=ignored\nNEUMANN_GEMINI_FREE_KEY=\n")
    video.prepare(tmp_path, URL, public=True)
    assert [c[0] for c in local] == [url, URL]


def test_config_and_broken_cache(video, local, tmp_path):
    (tmp_path / "neumann.toml").write_text(
        'deployment="personal"\n[video]\nstrategy="local"\nlanguage="zh-CN"\nmax_keyframes=4\n')
    result = video.prepare(tmp_path, URL)
    assert local == [(URL, {"limit": 4, "language": "zh-CN", "offline": False, "progress": None})]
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
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({
        "id": "slides", "title": "Two slides", "summary": "Colour changes.", "by": "test",
        "concepts": [{"id": "colour", "title": "Colour", "summary": "Red and blue.",
                      "moments": [{"start": 0, "end": 0.9, "claim": "Red slide."},
                                  {"start": 1, "end": 2, "claim": "Blue slide.", "evidence": second["file"]}]}],
    }))
    assert main(["video", str(bundle), "--vault", str(tmp_path), "--plan", str(plan), "--write"]) == 0
    assert main(["check", "--vault", str(tmp_path)]) == 0
    draft = (tmp_path / "drafts/colour.md").read_text()
    assert resource in draft and second["file"] in draft and "00:00.900" in draft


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


@pytest.mark.parametrize("value", ["https://example.org/file.mp4?token=some-secret",
                                   "https://example.org/some-secret/file.mp4"])
def test_signed_link_not_saved(video, local, tmp_path, value):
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
            if "--dump-single-json" in args:
                assert args[-1] == URL
                return json.dumps({"subtitles": {"zh": [{"ext": "vtt"}]}})
            path = Path(args[args.index("-o") + 1].replace("%(ext)s", "mp4"))
            if "--skip-download" in args:
                assert "--write-subs" in args and args[args.index("--sub-langs") + 1] == "zh"
                path.with_suffix(".zh.vtt").write_text("WEBVTT")
                return ""
            assert args[-1] == URL and "--write-subs" not in args and "--write-auto-subs" not in args
            path.write_bytes(b"temporary video")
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
    bundle = Path(video.prepare(tmp_path, URL, public=True)["directory"])
    assert len(requests) == 1 and commands.count("yt-dlp") == 3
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


@pytest.mark.parametrize("source", [URL, "https://www.bilibili.com/video/BV1ab411c7De"])
def test_retry_download_without_rate_limited_captions(video, tmp_path, monkeypatch, source):
    calls = []

    def run(*args, timeout, **kwargs):
        calls.append(args)
        if "--dump-single-json" in args:
            return json.dumps({"subtitles": {"zh": [{"ext": "srt"}]}})
        if "--write-subs" in args:
            raise video.local_media.CommandFailed("yt-dlp failed")
        downloaded = tmp_path / "video.mp4"
        downloaded.write_bytes(b"downloaded")
        return str(downloaded)

    monkeypatch.setattr(video.local_media, "run", run)
    assert video.local_media.download(source, tmp_path, "zh").name == "video.mp4"
    assert len(calls) == (3 if source == URL else 2)
    assert "--write-auto-subs" not in calls[-1] and "--write-subs" not in calls[-1]
    for args in calls:
        assert "--no-playlist" in args
        if "--load-info-json" in args:
            assert source == URL and args[-2:] == ("--load-info-json", "-")
        else:
            assert args[-2:] == ("--", source)
        if source == URL:
            assert "--http-chunk-size" not in args
        else:
            assert args[args.index("--http-chunk-size") + 1] == "10M"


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

def test_unlisted_by_default_even_with_key_and_prior_analysis(video, local, tmp_path, monkeypatch):
    requests = fake_gemini(video, monkeypatch, response())
    video.prepare(tmp_path, URL, public=True)
    result = video.prepare(tmp_path, URL)
    assert result["provider"] == "local" and not result["cached"]
    assert len(requests) == len(local) == 1
    with pytest.raises(ValueError, match="personal YouTube"):
        video.prepare(tmp_path, "https://example.org/media", public=True)


@pytest.mark.parametrize("corrupt", ["timeline.json", "metadata.json"])
def test_damaged_refresh_does_not_revive_old_snapshot(video, local, tmp_path, corrupt):
    old = video.prepare(tmp_path, URL)
    new = video.prepare(tmp_path, URL, refresh=True)
    (Path(new["directory"]) / corrupt).unlink()
    result = video.prepare(tmp_path, URL)
    assert result["directory"] not in (new["directory"], old["directory"])
    assert not result["cached"] and len(local) == 3


def test_caption_priority_crosses_sidecar_and_embedded_tracks(video, tmp_path):
    media = tmp_path / "screen.mp4"
    sidecar = media.with_suffix(".srt")
    sidecar.touch()
    tracks = [{"index": i, "codec_type": "subtitle", "tags": {"language": tag}}
              for i, tag in enumerate(["eng", "zho", "zh-CN"])]
    assert list(video.local_media.captions(media, tracks, "zh-CN")) == [
        (media, "0:2", "embedded"), (media, "0:1", "embedded"), (sidecar, "0:s:0", "sidecar"),
    ]


def test_sampling_respects_frame_budget_and_long_scenes(video, monkeypatch):
    media = video.local_media
    cuts = [3, 5, 10, 35, 48, 80]
    monkeypatch.setattr(media, "ffmpeg", lambda *_: "".join(
        f"lavfi.scd.score=12.0\nlavfi.scd.time={t}\n" for t in cuts
    ))
    assert list(media.frame_times("sample", 90, 1)) == [0.5]
    samples = list(media.frame_times("sample", 90, 3))
    assert len(samples) == 3 and samples[0] < 3 and samples[-1] >= 35
    cuts.clear()
    samples = list(media.frame_times("sample", 90, 4))
    assert len(samples) == 3 and samples[-1] >= 60


def test_media_runner_only_invokes_known_programs(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import local_media

    calls = []

    def capture(argv, **options):
        calls.append(argv)
        assert options["shell"] is False and options["stdin"] == subprocess.DEVNULL
        assert "NEUMANN_GEMINI_FREE_KEY" not in options["env"]
        return subprocess.CompletedProcess(argv, 0, b"ok")

    monkeypatch.setenv("NEUMANN_GEMINI_FREE_KEY", "test-only")
    monkeypatch.setattr(subprocess, "run", capture)
    with pytest.raises(local_media.MediaError, match="unsupported"):
        local_media.run("other-program", "--version")
    assert not calls
    for program in ("ffmpeg", "ffprobe", "yt-dlp", "uv"):
        assert local_media.run(program, "lecture & notes.mp4") == "ok"
        assert calls[-1] == [program, "lecture & notes.mp4"]


@pytest.mark.skipif(not all(map(shutil.which, ("ffmpeg", "ffprobe"))), reason="FFmpeg tools unavailable")
def test_short_opening_slide_and_second_language_track(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import video

    (tmp_path / "neumann.toml").write_text('deployment="personal"\n[video]\nlanguage="en"\n')
    media = tmp_path / "lecture.mp4"
    for lang in ("English", "Spanish"):
        (tmp_path / f"{lang}.srt").write_text(f"1\n00:00:00,000 --> 00:00:02,000\n{lang}\n")
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=white:s=192x108:r=4:d=10",
        "-f", "lavfi", "-i", "color=black:s=192x108:r=4:d=80",
        "-i", tmp_path / "Spanish.srt", "-i", tmp_path / "English.srt",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[out]", "-map", "[out]", "-map", "2:s:0",
        "-map", "3:s:0", "-metadata:s:s:0", "language=spa", "-metadata:s:s:1", "language=eng",
        "-c:v", "mpeg4", "-c:s", "mov_text", media,
    ], check=True)
    bundle = Path(video.prepare(tmp_path, str(media))["directory"])
    assert "English" in (bundle / "transcript.txt").read_text()
    frames = json.loads((bundle / "timeline.json").read_text())["frames"]
    assert frames[0]["seconds"] < 10 <= frames[1]["seconds"]
    assert (bundle / frames[0]["file"]).read_bytes() != (bundle / frames[1]["file"]).read_bytes()
