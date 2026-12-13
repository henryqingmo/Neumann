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


def run(program, *args, timeout=600):
    # Media names and URLs are arguments only. Keep the program list closed,
    # use no shell, and never pass the video skill's key to subprocesses.
    env = {k: v for k, v in os.environ.items() if k != "NEUMANN_GEMINI_FREE_KEY"}
    options = dict(stdin=subprocess.DEVNULL, capture_output=True, shell=False,
                   env=env, timeout=timeout, check=True)
    try:
        if program == "ffmpeg":
            result = subprocess.run(["ffmpeg", *args], **options)
        elif program == "ffprobe":
            result = subprocess.run(["ffprobe", *args], **options)
        elif program == "yt-dlp":
            result = subprocess.run(["yt-dlp", *args], **options)
        elif program == "uv":
            result = subprocess.run(["uv", *args], **options)
        else:
            raise MediaError("unsupported media program")
    except FileNotFoundError:
        raise MediaError(f"{program} is missing. Install it and retry.") from None
    except subprocess.TimeoutExpired:
        raise MediaError(f"{program} timed out after {timeout}s") from None
    except subprocess.CalledProcessError as error:
        # Tool output may contain signed media URLs.
        raise CommandFailed(f"{program} failed (exit {error.returncode})") from None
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


# FFprobe usually reports ISO 639-2 while sidecars often use BCP 47.
LANGUAGES = {"eng": "en", "chi": "zh", "zho": "zh", "spa": "es", "fra": "fr",
             "fre": "fr", "jpn": "ja", "kor": "ko", "deu": "de", "ger": "de",
             "por": "pt", "rus": "ru", "ita": "it", "ara": "ar", "hin": "hi"}


def language_rank(tag, requested):
    def normalize(code):
        base, sep, region = code.lower().replace("_", "-").partition("-")
        return LANGUAGES.get(base, base) + sep + region

    tag, requested = normalize(tag), normalize(requested)
    if not requested or tag == requested:
        return 0
    if tag in ("", "und"):
        return 2
    if tag.split("-")[0] == requested.split("-")[0]:
        return 1
    return None


def ranked_sidecars(media, language):
    # A literal stem matters for names like "Lecture [1].mp4".
    pattern = re.compile(re.escape(media.stem) + r"(?:\.([\w-]+))?\.(?:srt|vtt)", re.I)
    matches = []
    for path in media.parent.iterdir():
        match = pattern.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        rank = language_rank(match[1] or "", language)
        if rank is not None:
            matches.append((rank, path))
    return sorted(matches)


def sidecars(media, language):
    return [path for _, path in ranked_sidecars(media, language)]


def captions(media, streams, language):
    candidates = [(rank, path, "0:s:0", "sidecar") for rank, path in ranked_sidecars(media, language)]
    for track in streams:
        if track["codec_type"] == "subtitle":
            rank = language_rank(track.get("tags", {}).get("language", ""), language)
            if rank is not None:
                candidates.append((rank, media, f"0:{track['index']}", "embedded"))
    for _, path, stream, kind in sorted(candidates, key=lambda item: item[0]):
        yield path, stream, kind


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
    # Always sample the opening scene. Reserve a slot for each subsequent
    # change when possible, then fill the longest uncovered intervals.
    filters = "fps=2,scale=240:-2,scdet=t=5:sc_pass=1,metadata=mode=print:file=-"
    scores = ffmpeg(media, "-an", "-vf", filters, "-f", "null", "-")
    scenes = [(float(t), float(score)) for score, t in re.findall(
        r"lavfi.scd.score=([\d.]+)\s+lavfi.scd.time=([\d.]+)", scores)]
    scores_by_time = {t: score for t, score in scenes if 0 < t < duration}
    cuts = [0.0, *sorted(scores_by_time), duration]
    spans = list(zip(cuts, cuts[1:]))
    if len(spans) > limit:
        # Reserve the opening slot, then choose a strong cut per group.
        selected = [spans[0]]
        for i in range(limit - 1):
            first = 1 + i * (len(spans) - 1) // (limit - 1)
            last = 1 + (i + 1) * (len(spans) - 1) // (limit - 1)
            selected.append(max(spans[first:last], key=lambda span: scores_by_time[span[0]]))
        spans = selected
    counts = [1] * len(spans)
    for _ in range(min(limit, math.ceil(duration / 30)) - len(spans)):
        longest = max(range(len(spans)), key=lambda i: (spans[i][1] - spans[i][0]) / counts[i])
        counts[longest] += 1
    for (start, end), count in zip(spans, counts):
        width = (end - start) / count
        for i in range(count):
            # Allow each transition to settle. Sample long scenes throughout.
            offset = min(0.5, width / 2) if i == 0 else (i + 0.5) * width
            yield round(start + offset, 3)


def extract(source, output, *, language, limit, offline, progress=None):
    with TemporaryDirectory(dir=output) as temp:
        scratch = Path(temp)
        if progress and not isinstance(source, Path):
            progress("downloading")
        media = source if isinstance(source, Path) else download(source, scratch, language)
        if progress:
            progress("captions")
        probe = json.loads(run("ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                               "-show_entries", "format=duration:stream=index,codec_type:stream_tags=language",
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
            if progress:
                progress("transcribing")
            transcript = transcribe(media, scratch, offline)
            origin = "faster-whisper"
        if transcript.strip():
            (output / "transcript.txt").write_text(transcript, encoding="utf-8")

        if progress:
            progress("frames")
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
