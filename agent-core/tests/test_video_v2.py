"""Offline pipeline tests use synthetic slides, local HTTP fixtures and no model credentials."""
from contextlib import closing, contextmanager
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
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
            return video_download.transfer(url, folder, False, lambda stage, sample: progress.append(sample))
        first = transfer()
        part = first.with_name(first.name + ".part")
        first.rename(part)
        part.write_bytes(media[:1024])
        ranges.clear()
        progress.clear()
        assert transfer().read_bytes() == media
        assert "bytes=1024-" in ranges
        assert progress and progress[-1]["percent"] == 100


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
