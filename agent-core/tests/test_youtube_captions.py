"""Offline YouTube subtitle selection and queue handoff."""
import json
from pathlib import Path
import subprocess

import pytest

from neumann.skills import skills_source

URL = "https://www.youtube.com/watch?v=_i-iZBEZEIk"
CUE = "1\n00:00:00,100 --> 00:00:05,500\nTest caption\n"
TRACK = [{"ext": "vtt", "url": "https://example.org/sub?token=secret"}]
TRANSLATION = [{"ext": "srt", "url": "https://example.org/sub?lang=zh-Hans&tlang=en"}]


@pytest.fixture
def captions(monkeypatch):
    monkeypatch.syspath_prepend(str(skills_source() / "neumann-video/scripts"))
    import youtube_captions
    return youtube_captions


def test_youtube_track_order_respects_language_and_skips_duplicates(captions):
    info = {"subtitles": {"de": TRACK, "zh-Hans": TRACK, "live_chat": TRACK, "all": TRACK, ".*": TRACK},
            "automatic_captions": {"en-zh-Hans": TRANSLATION, "zh-Hans": TRACK, "zh-Hans-orig": TRACK,
                                   "fr": TRANSLATION, "en": TRANSLATION}}
    assert list(captions.tracks(info, "")) == [
        ("--write-subs", "zh-Hans"), ("--write-auto-subs", "zh-Hans-orig"),
        ("--write-subs", "de"), ("--write-auto-subs", "en"), ("--write-auto-subs", "en-zh-Hans")]
    assert list(captions.tracks(info, "zh")) == [
        ("--write-subs", "zh-Hans"), ("--write-auto-subs", "zh-Hans-orig")]
    assert list(captions.tracks(info, "fr")) == [("--write-auto-subs", "fr")]
    assert list(captions.tracks(info, "ja")) == []


@pytest.mark.parametrize("failure", [None, "429", "timeout", "empty", "invalid", "all"])
def test_youtube_one_track_at_a_time_and_cache(captions, tmp_path, monkeypatch, failure):
    import video_download
    media = captions.local_media
    info = {"title": "lecture", "duration": 6, "subtitles": {"zh-Hans": TRACK},
            "automatic_captions": {"en-zh-Hans": TRANSLATION, "zh-Hans": TRACK}}
    calls = []

    def run(cmd, *args, timeout, subtitle_info=None):
        assert cmd == "yt-dlp"
        assert "--skip-download" in args
        if "--dump-single-json" in args:
            assert "--simulate" in args and args[-2:] == ("--", URL) and subtitle_info is None
            calls.append("list")
            return json.dumps(info)
        auto = "--write-auto-subs" in args
        assert auto != ("--write-subs" in args)
        tag = args[args.index("--sub-langs") + 1]
        assert args[-2:] == ("--load-info-json", "-") and URL not in args
        catalog = "automatic_captions" if auto else "subtitles"
        assert subtitle_info == {"id": "_i-iZBEZEIk", "title": "video", catalog: {tag: info[catalog][tag]}}
        calls.append((tag, auto))
        path = Path(args[args.index("-o") + 1]).parent / f"video.{tag}.srt"
        assert not path.exists()
        if failure == "all" or (not auto and failure == "429"):
            path.write_text("partial")
            raise media.CommandFailed("HTTP 429")
        if not auto and failure == "timeout":
            raise media.CommandTimeout("timeout")
        path.write_text(CUE if auto or not failure else ("" if failure == "empty" else "bad timestamps"))
        return ""

    monkeypatch.setattr(media, "run", run)
    monkeypatch.setattr(media, "ffmpeg", lambda path, *_: path.read_text())
    monkeypatch.setattr(video_download, "transfer", lambda *_: pytest.fail("unexpected media"))
    folder = tmp_path / "job"
    result = video_download.fetch(folder, URL, "discover", "", lambda *_: None)
    expected = ["list", ("zh-Hans", False)]
    if failure:
        expected.append(("zh-Hans", True))
    if failure == "all":
        expected.append(("en-zh-Hans", True))
        assert not result.subtitles and not list(folder.glob("*.srt"))
    else:
        assert result.subtitles == [(0, folder / "video.zh-Hans.srt")]
        assert result.subtitles[0][1].read_text() == CUE
        assert video_download.fetch(folder, URL, "discover", "", lambda *_: None).subtitles == result.subtitles
    assert calls == expected
    assert result.duration == 6 and result.title == "lecture"
    assert "secret" not in (folder / "source.json").read_text()
    assert not any(p.is_dir() for p in folder.iterdir())


def test_youtube_text_retries_incomplete_cache_and_uses_last_cue(captions, tmp_path, monkeypatch):
    import video_download
    media = captions.local_media
    (tmp_path / "source.json").write_text('{"duration": 6, "title": "old"}')
    (tmp_path / "video.en.srt").write_text("bad timestamps")

    def run(cmd, *args, **kwargs):
        if "--dump-single-json" in args:
            return json.dumps({"automatic_captions": {"en": TRACK}})
        assert "--write-auto-subs" in args
        (Path(args[args.index("-o") + 1]).parent / "video.en.srt").write_text(CUE)
        return ""

    monkeypatch.setattr(media, "run", run)
    monkeypatch.setattr(media, "ffmpeg", lambda path, *_: path.read_text())
    monkeypatch.setattr(video_download, "transfer", lambda *_: pytest.fail("unexpected audio"))
    result = video_download.fetch(tmp_path, URL, "text", "en", lambda *_: None)
    assert result.duration == 5.5 and result.media is None
    assert result.subtitles[0][1].read_text() == CUE


def test_youtube_verification_is_not_a_missing_caption(captions, tmp_path, monkeypatch):
    import video_download

    def blocked(argv, **kwargs):
        assert "--skip-download" in argv
        raise subprocess.CalledProcessError(1, argv, stderr=b"Sign in to confirm you're not a bot. token=secret")

    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr(video_download, "transfer", lambda *_: pytest.fail("unexpected audio"))
    with pytest.raises(captions.local_media.MediaError, match="sign-in verification") as exc:
        video_download.fetch(tmp_path, URL, "text", "", lambda *_: None)
    assert "secret" not in str(exc.value)
    assert not (tmp_path / "source.json").exists()
