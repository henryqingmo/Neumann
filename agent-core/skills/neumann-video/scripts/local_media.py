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

import bilibili_auth


class MediaError(Exception):
    pass


class CommandFailed(MediaError):
    """The tool started but returned a nonzero status."""


class CommandTimeout(MediaError):
    """The tool did not finish within its time limit."""


def yt_credentials(url, *, verify=False):
    try:
        return bilibili_auth.yt_dlp_args(url, verify=verify)
    except bilibili_auth.LoginError as error:
        raise MediaError(str(error)) from None


def is_bilibili(url):
    return bilibili_auth.VIDEO.fullmatch(url) is not None


def is_youtube(url):
    return re.fullmatch(r"https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}", url) is not None


def yt_transfer_args(url):
    # Older yt-dlp executables on PATH can send an unbounded request even on resume.
    return ["--http-chunk-size", "10M"] if is_bilibili(url) else []


def run(program, *args, timeout=600, binary=False, subtitle_info=None):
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
            url = args[-1] if len(args) >= 2 and args[-2] == "--" else ""
            if subtitle_info is not None:
                # Pass a single track by pipe. Signed URLs must stay out of argv and files.
                del options["stdin"]
                options["input"] = json.dumps(subtitle_info).encode()
            # Catch an expired login before missing captions trigger a media download.
            credentials = yt_credentials(url, verify="--write-subs" in args)
            result = subprocess.run(["yt-dlp", *credentials, *args], **options)
        elif program == "pdftotext":
            result = subprocess.run(["pdftotext", *args], **options)
        elif program == "pdftoppm":
            result = subprocess.run(["pdftoppm", *args], **options)
        elif program == "tesseract":
            result = subprocess.run(["tesseract", *args], **options)
        elif program == "uv":
            result = subprocess.run(["uv", *args], **options)
        else:
            raise MediaError("unsupported media program")
    except FileNotFoundError:
        raise MediaError(f"{program} is missing. Install it and retry.") from None
    except subprocess.TimeoutExpired:
        raise CommandTimeout(f"{program} timed out after {timeout}s") from None
    except subprocess.CalledProcessError as error:
        # Tool output may contain signed media URLs.
        if (program == "yt-dlp" and is_youtube(url)
                and b"sign in to confirm" in (error.stderr or b"").lower()):
            raise MediaError("YouTube requires sign-in verification. Retry later or provide a local video "
                             "with an SRT/VTT sidecar.") from None
        raise CommandFailed(f"{program} failed (exit {error.returncode})") from None
    return result.stdout if binary else result.stdout.decode("utf-8", errors="replace")


def subtitle_languages(url, language):
    if is_bilibili(url):
        if not language:
            return "zh-Hans,zh,ai-zh,en"
        if language.lower().split("-")[0] == "zh":
            return ",".join(dict.fromkeys([language, "zh-Hans", "zh", "ai-zh"]))
    return language


def download(url, folder, language):
    options = ["yt-dlp", "--ignore-config", "--no-playlist", "--playlist-items", "1",
               *yt_transfer_args(url), "--no-simulate", "--print", "after_move:filepath", "--no-progress",
               "-f", "bv*[height<=720]+ba/b[height<=720]/b/bv", "-o", str(folder / "video.%(ext)s")]
    attempts = [[]]
    if is_youtube(url):
        import youtube_captions
        youtube_captions.fetch(url, folder, language)
    else:
        # Some sites rate-limit caption requests separately from the video.
        subtitles = ["--write-subs", "--write-auto-subs", "--sub-format", "vtt/srt"]
        languages = subtitle_languages(url, language)
        if languages:
            subtitles.extend(["--sub-langs", languages])
        attempts.insert(0, subtitles)
    for flags in attempts:
        try:
            output = run(*options, *flags, "--", url, timeout=1800)
            break
        except CommandFailed as error:
            if not flags:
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
    if tag == "ai-zh" and requested.split("-")[0] == "zh":
        return 2
    if tag in ("", "und"):
        return 3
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


def transcribe(media, scratch, offline, model="small", device="cpu"):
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
                       "python", Path(__file__).resolve(), model, device, audio, timeout=3600)
        except MediaError as error:
            raise MediaError(f"{error}. Check access to faster-whisper and its small model or supply SRT/VTT.") from None
    return recognize(WhisperModel, audio, offline, model, device)


def recognize(model_class, audio, offline, model="small", device="cpu"):
    model = model_class(model, device=device, compute_type="int8" if device == "cpu" else "default", local_files_only=offline)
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


def probe(media, *, audio_ok=False):
    data = json.loads(run("ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                          "-show_entries", "format=duration:stream=index,codec_type:stream_tags=language",
                          "-of", "json", media))
    streams = data.get("streams", [])
    duration = float(data.get("format", {}).get("duration", 0))
    accepted = {"video", "audio"} if audio_ok else {"video"}
    if not math.isfinite(duration) or duration <= 0 or not any(s["codec_type"] in accepted for s in streams):
        raise MediaError("Expected finite media with a duration")
    return duration, streams


def caption_text(media, scratch, streams, language, offline, progress, options, subtitles):
    candidates = [(path, "0:s:0", "platform") for _, path in subtitles]
    if media:
        candidates.extend(captions(media, streams, language))
    for path, stream, kind in candidates:
        try:
            text = ffmpeg(path, "-map", stream, "-f", "srt", "-")
        except CommandFailed:
            continue
        if text.strip():
            return text, kind
    if any(s["codec_type"] == "audio" for s in streams):
        if progress:
            progress("transcribing")
        return transcribe(media, scratch, offline, options.get("whisper_model", "small"),
                          options.get("device", "cpu")), "faster-whisper"
    return "", "none"


def extract(source, output, *, language, limit, offline, progress=None, job=None, options=None):
    options = options or {}
    text_only = options.get("mode") == "text"
    with TemporaryDirectory(dir=output) as temp:
        scratch = Path(temp)
        remote = None
        if isinstance(source, Path):
            media = source
        elif job and not offline:
            from video_download import fetch
            remote = fetch(job.downloads, source, options.get("mode", "default"), language, progress)
            media = remote.media
        else:
            media = download(source, scratch, language)
        if progress:
            progress("captions")
        duration, streams = probe(media, audio_ok=text_only) if media else (remote.duration, [])
        def get_text():
            return caption_text(media, scratch, streams, language, offline, progress, options,
                                remote.subtitles if remote else [])
        if job and not offline:
            from video_download import save
            checkpoint = job.checkpoints / "transcript.json"
            if checkpoint.exists():
                transcript, origin = json.loads(checkpoint.read_text())
            else:
                transcript, origin = get_text()
                save(checkpoint, [transcript, origin])
        else:
            transcript, origin = get_text()
        timeline = {"duration_seconds": duration, "frames": [], "caption_source": origin,
                    "transcript": "transcript.txt" if transcript.strip() else None}
        if remote and remote.title:
            timeline["title"] = remote.title
        if transcript.strip():
            (output / "transcript.txt").write_text(transcript, encoding="utf-8")
        if text_only:
            if not transcript.strip():
                raise MediaError("no usable captions or speech for text mode")
            return timeline
        if progress:
            progress("frames")
        (output / "frames").mkdir()
        if options.get("mode") == "multimodal":
            import visuals
            samples = visuals.sample(media, duration, limit, options["interval"])
        else:
            samples = [(t, None) for t in frame_times(media, duration, limit)]
        for i, (seconds, importance) in enumerate(samples):
            name = f"frames/{i:03}.jpg"
            ffmpeg(media, "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=min(1280\\,iw):-2",
                   "-q:v", "2", output / name, seek=seconds)
            if (output / name).is_file():
                frame = {"seconds": seconds, "file": name}
                if importance is not None:
                    frame["importance"] = importance
                timeline["frames"].append(frame)
        if not timeline["frames"]:
            raise MediaError("Could not decode any frames")
        return timeline


if __name__ == "__main__":
    from faster_whisper import WhisperModel

    print(recognize(WhisperModel, Path(sys.argv[3]), False, sys.argv[1], sys.argv[2]))
