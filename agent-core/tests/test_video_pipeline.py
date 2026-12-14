"""V3 uses real synthetic media, isolated temporary vaults and offline model doubles."""
import shutil
import subprocess

import pytest

from neumann.cli import main
from neumann.skills import skills_source

SCRIPTS = skills_source() / "neumann-video/scripts"
URL = "https://www.youtube.com/watch?v=abC123-xY_Z"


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


def test_range_relay_uses_ffmpeg_and_caps_bytes(vault, lecture, monkeypatch):
    from contextlib import contextmanager
    from io import BytesIO
    import remote_frames as remote
    from local_media import MediaError
    media = lecture.read_bytes()
    requests = []

    class Stream(BytesIO):
        def getheader(self, name, default=None):
            return f"bytes {self.start}-{len(media)-1}/{len(media)}"

    @contextmanager
    def serve(url, budget, *, byte_range):
        assert url == "https://example.test/media"
        requests.append(byte_range)
        start = int(byte_range.split("=")[1].split("-")[0])
        data = Stream(media[start:])
        data.start = start
        yield data

    monkeypatch.setattr(remote, "request", serve)
    budget = remote.Budget({"max_download_mb": 1, "timeout_seconds": 10}, {"bytes": 0, "seconds": 0})
    formats = [{"ext": "mp4", "protocol": "https", "url": "https://example.test/media", "width": 320}]
    samples = remote.capture(URL, formats, [1, 3], vault, 512, budget)
    assert requests and all(r.startswith("bytes=") for r in requests)
    assert len({(vault / s["file"]).read_bytes() for s in samples}) == 2
    budget.spent["bytes"] = budget.limit
    with pytest.raises(MediaError, match="budget"):
        remote.capture(URL, formats, [1], vault, 512, budget)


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


def test_scrub_remote_probe_hosts_and_control_input(vault):
    from local_media import MediaError
    import remote_frames
    for url in ("https://127.0.0.1/a", "https://googlevideo.com.invalid/a", "file:///tmp/a",
                "https://credential@googlevideo.com/a"):
        with pytest.raises(MediaError):
            with remote_frames.request(url, None):
                pytest.fail("untrusted location reached a media probe")
