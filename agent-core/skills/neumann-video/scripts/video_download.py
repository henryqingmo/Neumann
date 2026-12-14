"""Durable, job-private yt-dlp downloads. Only the queue can opt into retention."""
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import local_media


class DownloadError(local_media.MediaError):
    """A failed transfer can be retried with the same part files."""


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False, encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(f.name, path)


def private(root, section, job_id):
    base = root / ".git" / "neumann" / section
    path = base / str(int(job_id))
    if path.resolve() != path or not (root / ".git").is_dir():
        raise ValueError("expected private video storage")
    return path


def discard(root, job_id):
    for section in ("downloads", "checkpoints"):
        path = private(root, section, job_id)
        if path.exists():
            shutil.rmtree(path)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


@dataclass
class Transfer:
    media: Path | None
    subtitles: list[tuple[int, Path]]
    duration: float | None
    title: str
    metadata: dict | None = None


# Only numbers from progress messages reach SQLite. Never persist stream URLs or stderr.
PROGRESS = ("download:NEUMANN %(progress.downloaded_bytes)s %(progress.total_bytes)s "
            "%(progress.total_bytes_estimate)s %(progress.speed)s %(progress.eta)s")


def parse_progress(line):
    def number(value):
        try:
            n = float(value)
            return n if math.isfinite(n) and 0 <= n < 2**63 else None
        except ValueError:
            return None
    fields = line.split()
    if len(fields) != 6 or fields[0] != "NEUMANN":
        return None
    done, total, estimate, speed, eta = map(number, fields[1:])
    total = total or estimate
    return {"downloaded_bytes": done, "total_bytes": total, "speed": speed, "eta": eta,
            "percent": min(100, round(100 * done / total, 1)) if total and done is not None else None}


def transfer(url, folder, kind, progress):
    credentials = local_media.yt_credentials(url)
    # Format ID keeps different representations from appending to the same .part file.
    fmt = {"audio": "ba", "prefer_audio": "ba/b",
           "visual": "bv[height<=1080]/b[height<=1080]/bv/b",
           "media": "bv*[height<=720]+ba/b[height<=720]/b/bv"}[kind]
    args = ["yt-dlp", "--ignore-config", *credentials, "--no-playlist", "--playlist-items", "1",
            *local_media.yt_transfer_args(url), "--continue", "--part", "--no-simulate",
            "--abort-on-unavailable-fragments",
            "--retries", "2", "--fragment-retries", "2", "--socket-timeout", "30",
            "--newline", "--progress", "--progress-template", PROGRESS,
            "--print", "after_move:FILE %(filepath)s", "-f", fmt,
            "-o", str(folder / "media.%(format_id)s.%(ext)s"), "--", url]
    env = {k: v for k, v in os.environ.items() if k != "NEUMANN_GEMINI_FREE_KEY"}
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, text=True, errors="replace", shell=False)
    except FileNotFoundError:
        raise local_media.MediaError("yt-dlp is missing. Install it and retry.") from None
    path = None
    last = 0
    with proc:
        try:
            for line in proc.stdout:
                if line.startswith("FILE "):
                    path = Path(line[5:].rstrip())
                elif (sample := parse_progress(line)) and (time.monotonic() - last >= .5 or sample["percent"] == 100):
                    progress("downloading", sample)
                    last = time.monotonic()
        finally:
            if proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
    if (proc.returncode or not path or path.parent != folder or path.is_symlink()
            or not path.is_file() or not path.stat().st_size or not path.name.startswith("media.")):
        detail = f"exit {proc.returncode}" if proc.returncode else "invalid or missing output"
        raise DownloadError(f"yt-dlp transfer failed ({detail}). Check access and retry to resume.")
    return path


def usable_subtitles(folder, language, *, timed):
    usable = []
    for rank, path in local_media.ranked_sidecars(folder / "video.mp4", language):
        try:
            text = local_media.ffmpeg(path, "-map", "0:s:0", "-f", "srt", "-")
        except local_media.CommandFailed:
            continue
        if timed:
            from neumann.video_evidence import cues
            if not any(a < b and line.strip() for a, b, line in cues(text)):
                continue
        if text.strip():
            usable.append((rank, path))
    return usable


def fetch(folder, source, mode, language, progress):
    """Resume transfer in place. A verified completed file survives downstream failures."""
    if folder.resolve() != folder or any(p.is_symlink() for p in folder.rglob("*")):
        raise ValueError("unsafe video download directory")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = hashlib.sha256(json.dumps([source, mode, language]).encode()).hexdigest()
    identity = folder / "identity.json"
    if identity.exists() and json.loads(identity.read_text()) != key:
        raise local_media.MediaError("source or settings changed. Start a new job.")
    save(identity, key)
    progress("subtitles")
    info = folder / "source.json"
    youtube = local_media.is_youtube(source)
    usable = usable_subtitles(folder, language, timed=youtube or mode == "discover") if info.exists() else []
    # A previous failed batch may have left metadata but no usable captions. Allow a retry.
    if info.exists() and (not youtube or usable or (folder / "complete.json").exists()):
        meta = json.loads(info.read_text())
    elif youtube:
        import youtube_captions
        meta, usable = youtube_captions.fetch(source, folder, language, discover=mode == "discover")
        if meta["duration"]:
            save(info, meta)
    else:
        # No cookies or signed URLs in the metadata cache.
        args = ["yt-dlp", "--ignore-config", "--no-playlist", "--playlist-items", "1",
                "--no-simulate", "--skip-download", "--write-subs", "--write-auto-subs", "--sub-format", "srt/vtt/best",
                "--sub-langs", local_media.subtitle_languages(source, language) or "en.*,zh.*",
                "--convert-subs", "srt", "--print", "%(duration)s", "--print", "%(title)j",
                "-o", str(folder / "video.%(ext)s"), "--", source]
        if mode == "discover":
            args[args.index("-o"):args.index("-o")] = [
                "--print", "%(description)j", "--print", "%(chapters)j", "--print", "%(thumbnail)j"]
        meta = {"duration": None, "title": ""}
        try:
            result = local_media.run(*args, timeout=180).splitlines()
            duration = float(result[0])
            title = json.loads(result[1])
            if math.isfinite(duration) and duration > 0 and isinstance(title, str):
                meta = {"duration": duration, "title": title[:500]}
                if mode == "discover" and len(result) >= 5:
                    import resources
                    meta.update(resources.metadata(*[json.loads(v) if v != "NA" else None for v in result[2:5]]))
                save(info, meta)
        except (local_media.CommandFailed, ValueError, IndexError):
            pass  # Captions may fail independently of audio.
        usable = usable_subtitles(folder, language, timed=mode == "discover")
    result = Transfer(None, usable, meta["duration"], meta["title"], meta)
    if mode == "discover":
        return result
    if mode == "text" and usable and result.duration:
        return result

    return acquire(folder, source, result, "prefer_audio" if mode == "text" else "media", progress)


def acquire(folder, source, result, kind, progress):
    if folder.resolve() != folder or any(p.is_symlink() for p in folder.rglob("*")):
        raise ValueError("unsafe video download directory")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    manifest = folder / "complete.json"
    if manifest.is_file():
        recorded = json.loads(manifest.read_text())
        path = folder / recorded["name"]
        if path.parent != folder or not path.name.startswith("media."):
            raise ValueError("invalid download manifest")
        if path.is_file() and digest(path) == recorded["sha256"]:
            result.media = path
            return result
        # Do not let yt-dlp skip a corrupt file as already downloaded.
        if path.is_file():
            path.unlink()
    progress("downloading")
    result.media = transfer(source, folder, kind, progress)
    try:
        local_media.probe(result.media, audio_ok=kind in ("prefer_audio", "audio"))
    except local_media.MediaError:
        result.media.unlink(missing_ok=True)
        raise DownloadError("downloaded media could not be verified") from None
    save(manifest, {"name": result.media.name, "sha256": digest(result.media)})
    return result
