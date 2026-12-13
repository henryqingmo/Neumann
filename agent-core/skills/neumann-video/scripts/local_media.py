"""Prepare readable captions and representative stills for the agent running the skill."""

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


class MediaError(Exception):
    pass


class CommandFailed(MediaError):
    """The tool started but returned a nonzero status."""


def run(*command, timeout=600):
    # Don't pass the video skill's key to external commands.
    env = {k: v for k, v in os.environ.items() if k != "NEUMANN_GEMINI_FREE_KEY"}
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                env=env, timeout=timeout, check=True)
    except FileNotFoundError:
        raise MediaError(f"{command[0]} is missing. Install it and retry.") from None
    except subprocess.TimeoutExpired:
        raise MediaError(f"{command[0]} timed out after {timeout}s") from None
    except subprocess.CalledProcessError as error:
        # Tool output may contain signed media URLs.
        raise CommandFailed(f"{command[0]} failed (exit {error.returncode})") from None
    return result.stdout.decode("utf-8", errors="replace")


def download(url, folder, language):
    options = ["yt-dlp", "--ignore-config", "--no-playlist", "--playlist-items", "1",
               "--no-simulate", "--print", "after_move:filepath", "--no-progress",
               "-f", "bv*[height<=720]+ba/b[height<=720]/b/bv", "-o", str(folder / "video.%(ext)s")]
    subtitles = ["--write-subs", "--write-auto-subs", "--sub-format", "vtt/srt"]
    if language:
        subtitles.extend(["--sub-langs", language])
    try:
        output = run(*options, *subtitles, "--", url, timeout=1800)
    except CommandFailed:
        # Some sites rate-limit caption requests separately from the video.
        try:
            output = run(*options, "--", url, timeout=1800)
        except CommandFailed as error:
            raise MediaError(f"{error}. Check video access and yt-dlp version or provide a local video.") from None
    media = Path(output.strip())
    if media.parent != folder or not media.is_file() or media.is_symlink():
        raise MediaError("yt-dlp did not return a single video")
    return media


def ffmpeg(path, *args, seek=None):
    start = ["-ss", str(seek)] if seek is not None else []
    return run("ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
               "-protocol_whitelist", "file,pipe", *start, "-i", path, *args)


def sidecars(media, language):
    # A literal stem matters for names like "Lecture [1].mp4".
    pattern = re.compile(re.escape(media.stem) + r"(?:\.([\w-]+))?\.(?:srt|vtt)", re.I)
    matches = []
    for path in media.parent.iterdir():
        match = pattern.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        tag = match[1] or ""
        if not language or not tag or tag == language:
            matches.append((tag != language, path))
    return [path for _, path in sorted(matches)]


def captions(media, streams, language):
    for path in sidecars(media, language):
        yield path, "0:s:0", "sidecar"
    for track in streams:
        if track["codec_type"] == "subtitle":
            yield media, f"0:{track['index']}", "embedded"


def transcribe(media, scratch, offline):
    audio = scratch / "speech.wav"
    ffmpeg(media, "-vn", "-ac", "1", "-ar", "16000", audio)
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        if offline or not shutil.which("uv"):
            raise MediaError("No captions. Install faster-whisper and cache its small model, or supply an SRT/VTT sidecar.") from None
        # Only the no-caption branch needs this optional dependency. Keep it
        # isolated from Neumann and avoid executing any project in the cwd.
        try:
            return run("uv", "run", "--no-project", "--python", "3.13", "--with", "faster-whisper",
                       "python", Path(__file__).resolve(), audio, timeout=3600)
        except MediaError as error:
            raise MediaError(f"{error}. Check access to faster-whisper and its small model or supply SRT/VTT.") from None
    return recognize(WhisperModel, audio, offline)


def recognize(model_class, audio, offline):
    model = model_class("small", device="cpu", compute_type="int8", local_files_only=offline)
    segments, _ = model.transcribe(str(audio), vad_filter=True)
    return "".join(f"[{s.start:.2f}s – {s.end:.2f}s] {s.text.strip()}\n" for s in segments)


def frame_times(media, duration, limit):
    # Cheap scene scores on a reduced stream. Prefer changes within each time
    # window so one rapid sequence can't crowd out the rest of a lecture.
    filters = "fps=2,scale=240:-2,scdet=t=5:sc_pass=1,metadata=mode=print:file=-"
    scores = ffmpeg(media, "-an", "-vf", filters, "-f", "null", "-")
    scenes = [(float(t), float(score)) for score, t in re.findall(
        r"lavfi.scd.score=([\d.]+)\s+lavfi.scd.time=([\d.]+)", scores)]
    count = min(limit, max(1, math.ceil(duration / 30), len(scenes) + 1))
    width = duration / count
    for i in range(count):
        start, end = i * width, (i + 1) * width
        candidates = [(score, t) for t, score in scenes if start <= t < end]
        # Allow a slide transition to settle before reading the frame.
        if candidates:
            scene = max(candidates)[1]
            t = scene + min(0.5, (end - scene) / 2)
        else:
            t = start + width / 2
        yield round(t, 3)


def extract(source, output, *, language, limit, offline):
    with TemporaryDirectory(dir=output) as temp:
        scratch = Path(temp)
        media = source if isinstance(source, Path) else download(source, scratch, language)
        probe = json.loads(run("ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                               "-show_entries", "format=duration:stream=index,codec_type",
                               "-of", "json", media))
        streams = probe.get("streams", [])
        duration = float(probe.get("format", {}).get("duration", 0))
        if not math.isfinite(duration) or duration <= 0 or not any(s["codec_type"] == "video" for s in streams):
            raise MediaError("Expected a finite video with a duration")
        transcript, origin = "", "none"
        for path, stream, kind in captions(media, streams, language):
            try:
                transcript = ffmpeg(path, "-map", stream, "-f", "srt", "-")
            except CommandFailed:
                continue
            if transcript.strip():
                origin = kind
                break
        if not transcript.strip() and any(s["codec_type"] == "audio" for s in streams):
            transcript = transcribe(media, scratch, offline)
            origin = "faster-whisper"
        if transcript.strip():
            (output / "transcript.txt").write_text(transcript, encoding="utf-8")

        frames = []
        (output / "frames").mkdir()
        for i, seconds in enumerate(frame_times(media, duration, limit)):
            name = f"frames/{i:03}.jpg"
            ffmpeg(media, "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=min(1280\\,iw):-2",
                   "-q:v", "2", output / name, seek=seconds)
            if (output / name).is_file():
                frames.append({"seconds": seconds, "file": name})
        if not frames:
            raise MediaError("Could not decode any frames")
        return {"duration_seconds": duration, "frames": frames, "caption_source": origin,
                "transcript": "transcript.txt" if transcript.strip() else None}


if __name__ == "__main__":
    from faster_whisper import WhisperModel

    print(recognize(WhisperModel, Path(sys.argv[1]), False))
