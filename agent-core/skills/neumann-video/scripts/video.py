"""Collect one video's study material. The calling agent reviews it and writes drafts."""

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib
from urllib.parse import parse_qs, urlsplit

import gemini_video
import local_media

# Resolve the linked skill back to agent-core. Never look in the caller's vault or cwd.
REPO_ENV = Path(__file__).resolve().parents[3] / ".env"


def gemini_key():
    """Read just the dedicated key, without executing the file or exporting secrets."""
    key = os.environ.get("NEUMANN_GEMINI_FREE_KEY", "").strip()
    if key:
        return key
    try:
        lines = REPO_ENV.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return ""
    for line in lines:
        match = re.fullmatch(
            r"""(?:export\s+)?NEUMANN_GEMINI_FREE_KEY\s*=\s*(['"]?)([a-zA-Z0-9_.+/=-]+)\1(?:\s+#.*)?""",
            line.strip(),
        )
        if match:
            return match[2]
    return ""


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def normalize(value, *, base=None):
    """Resolve a source without reading large files on the enqueue path."""
    url = urlsplit(value)
    if not url.scheme or Path(value).is_absolute():
        path = Path(value).expanduser()
        if base is not None:
            path = base / path
        path = path.resolve(strict=True)
        if not path.is_file():
            raise ValueError("expected a video file")
        return None, path
    if url.scheme != "https" or not url.hostname or url.username is not None or url.port is not None:
        raise ValueError("use an HTTPS video URL without credentials or a local file")
    if url.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                        "youtu.be", "www.youtube-nocookie.com"}:
        if url.hostname == "youtu.be":
            video_id = url.path.strip("/")
        elif url.path == "/watch":
            video_id = parse_qs(url.query).get("v", [""])[0]
        else:
            match = re.fullmatch(r"/(?:shorts|embed|live)/([^/]+)/?", url.path)
            video_id = match[1] if match else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            raise ValueError("provide a single YouTube video link")
        return f"youtube-{video_id}", f"https://www.youtube.com/watch?v={video_id}"
    if url.hostname in {"www.bilibili.com", "bilibili.com", "m.bilibili.com"}:
        match = re.fullmatch(r"/video/(BV[a-zA-Z0-9]{10}|av[0-9]+)/?", url.path)
        part = parse_qs(url.query).get("p", ["1"])[0]
        if not match or not re.fullmatch(r"[1-9][0-9]{0,4}", part):
            raise ValueError("provide a single bilibili.com/video/BV... link")
        suffix = "" if part == "1" else f"?p={part}"
        return f"bilibili-{match[1]}-{part}", f"https://www.bilibili.com/video/{match[1]}{suffix}"
    source = url._replace(fragment="").geturl()
    return "url-" + hashlib.sha256(source.encode()).hexdigest(), source


def identify(value):
    """Return a safe folder key and the source used for extraction and citation."""
    key, source = normalize(value)
    return key or f"file-{sha256(source)}", source


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def cached(folder, local_only, options, *, require_gemini=False):
    """Only complete, unchanged bundles count. Never repair a raw source in place."""
    for snapshot in sorted(folder.glob("*"), reverse=True):
        if not re.fullmatch(r"\d{8}T\d{12}Z", snapshot.name):
            continue
        entry = snapshot / "metadata.json"
        # A damaged refresh must never silently roll back to earlier evidence.
        if entry.resolve() != entry:
            return None
        try:
            meta = json.loads(entry.read_text(encoding="utf-8"))
            if meta["format"] != 2 or meta["id"] != folder.name:
                return None
            if folder.name.startswith("url-") and (meta["source"] is not None or not meta["needs_canonical_url"]):
                return None
            if meta["provider"] == "gemini":
                if local_only:
                    continue
                required = "analysis.json"
            elif meta["provider"] == "local":
                if require_gemini or meta["options"] != options:
                    continue
                required = "timeline.json"
            else:
                return None
            if required in meta["files"] and meta["files"] == checksums(snapshot):
                return snapshot, meta
            return None
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return None


def checksums(folder):
    return {p.relative_to(folder).as_posix(): sha256(p)
            for p in sorted(folder.rglob("*"))
            if p.name != "metadata.json" and p.is_file() and p.resolve() == p}


def settings_for(root):
    config = tomllib.loads((root / "neumann.toml").read_text(encoding="utf-8"))
    deployment = config.get("deployment")
    if deployment not in ("personal", "work"):
        raise ValueError("expected a personal or work deployment in neumann.toml")
    settings = config.get("video", {})
    if not isinstance(settings, dict):
        raise ValueError("expected a [video] table")
    if settings.get("strategy", "remote-first") not in ("remote-first", "local"):
        raise ValueError("video.strategy must be remote-first or local")
    limit = settings.get("max_keyframes", 12)
    language = settings.get("language", "")
    if type(limit) is not int or not 1 <= limit <= 60:
        raise ValueError("video.max_keyframes must be between 1 and 60")
    if not isinstance(language, str) or not re.fullmatch(r"[a-zA-Z0-9-]*", language):
        raise ValueError("video.language must be a subtitle language code")
    return deployment, settings.get("strategy", "remote-first"), {"language": language, "limit": limit}


class Downloaded(Exception):
    """Hand completed downloads to a media worker."""


class LocalFallback(Exception):
    """A queued remote attempt must hand this job to the local worker."""


@dataclass(frozen=True)
class QueueRun:
    deployment: str
    workspace: Path
    progress: Callable[..., None]
    fallback: str | None
    job_id: int
    root: Path
    worker: str
    mode: str = "default"

    @property
    def downloads(self):
        from video_download import private
        return private(self.root, "downloads", self.job_id)

    @property
    def checkpoints(self):
        from video_download import private
        folder = private(self.root, "checkpoints", self.job_id)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(p.is_symlink() for p in folder.rglob("*")):
            raise ValueError("unsafe checkpoint")
        return folder


def prepare(vault, value, *, public=False, local=False, refresh=False, queued=None):
    root = vault.resolve()
    deployment, strategy, options = settings_for(root)
    if queued and deployment != queued.deployment:
        raise ValueError("vault deployment changed since enqueue")
    progress = queued.progress if queued else None
    work = deployment == "work"
    video_id, source = identify(value)
    settings = tomllib.loads((root / "neumann.toml").read_text(encoding="utf-8")).get("video", {})
    if queued and queued.mode != "default":
        options["mode"] = queued.mode
        if queued.mode == "multimodal":
            options["limit"] = settings.get("max_keyframes", 48)
            interval = settings.get("frame_interval", 6)
            if type(interval) is not int or not 1 <= interval <= 600:
                raise ValueError("invalid frame interval")
            options["interval"] = interval
    if "whisper_model" in settings or "device" in settings:
        model = settings.get("whisper_model", "small")
        device = settings.get("device", "cpu")
        if model not in ("tiny", "base", "small", "medium", "large-v3", "turbo") or device not in ("cpu", "cuda", "auto"):
            raise ValueError("invalid Whisper model or device")
        options.update(whisper_model=model, device=device)
    if isinstance(source, Path):
        options["subtitles"] = [sha256(path) for path in local_media.sidecars(source, options["language"])]
    if public and (local or work or not video_id.startswith("youtube-")):
        raise ValueError("--public requires a personal YouTube link without --local")
    # A URL alone cannot distinguish public and unlisted YouTube videos.
    local_only = not public or strategy == "local"
    if queued and public and local_only:
        raise LocalFallback("local extraction required by current settings")
    if work:
        if not isinstance(source, Path):
            raise ValueError("work vaults accept approved local files only")
        if not (root / ".git").is_dir():
            raise ValueError("work extraction requires a vault with a local .git directory")
        folder = root / ".git" / "neumann-video"
    else:
        folder = root / "raw" / "videos" / video_id
    if folder.resolve() != folder:
        raise ValueError("video storage must not follow symlinks")
    if queued and not work:
        from video_download import save as save_checkpoint
        identity = queued.checkpoints / "input.json"
        stamp = [video_id, options]
        if identity.exists() and json.loads(identity.read_text()) != stamp:
            # A replaced local file cannot reuse its predecessor's speech or model output.
            for item in ("transcript.json", "analysis.json"):
                (queued.checkpoints / item).unlink(missing_ok=True)
        save_checkpoint(identity, stamp)
    if not work and not refresh:
        hit = cached(folder, local_only, options, require_gemini=bool(queued and public))
        if hit:
            path, meta = hit
            return {**meta, "directory": str(path), "cached": True}

    if queued and queued.worker == "fetch":
        from video_download import fetch
        fetch(queued.downloads, source, queued.mode, options["language"], progress)
        raise Downloaded
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    # Only canonical YouTube and Bilibili URLs are retained. Other
    # providers can put short-lived access tokens in their paths or queries.
    resource = source.name if isinstance(source, Path) else source
    meta = {"format": 2, "id": video_id, "created": now.isoformat(), "source": resource}
    if queued and queued.fallback:
        meta["fallback"] = queued.fallback
    if video_id.startswith("url-"):
        meta.update(source=None, needs_canonical_url=True)
    notes = None
    if not local_only:
        key = gemini_key()
        if key:
            try:
                if progress:
                    progress("analyzing")
                notes = gemini_video.analyze(source, key)
            except gemini_video.Unavailable as error:
                meta["fallback"] = str(error)
        else:
            meta["fallback"] = "NEUMANN_GEMINI_FREE_KEY is unset"
        if "fallback" in meta:
            if queued:
                raise LocalFallback(meta["fallback"])
            print(f"{meta['fallback']}. Using local extraction.", file=sys.stderr)

    # Keep scratch video/audio outside the published bundle. Publish all files in
    # one rename after successful extraction, even when refreshing an old video.
    with tempfile.TemporaryDirectory(dir=queued.workspace if queued else folder, prefix=".building-") as staging:
        bundle = Path(staging) / "bundle"
        bundle.mkdir(mode=0o700)
        if notes is not None:
            meta.update(provider="gemini", model=gemini_video.MODEL, generated=True)
            save(bundle / "analysis.json", notes)
        else:
            kwargs = {}
            if queued or "whisper_model" in options:
                kwargs = {"job": queued, "options": options}
            timeline = local_media.extract(source, bundle, language=options["language"], limit=options["limit"],
                                           offline=work, progress=progress, **kwargs)
            meta.update(provider="local", options=options)
            save(bundle / "timeline.json", timeline)
        meta["files"] = checksums(bundle)
        save(bundle / "metadata.json", meta)
        target = folder / now.strftime("%Y%m%dT%H%M%S%fZ")
        bundle.rename(target)
    return {"directory": str(target), "cached": False, **meta}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="a single HTTPS video URL or local video file")
    parser.add_argument("--vault", type=Path, required=True, help="vault from neumann status --brief")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--public", action="store_true", help="allow Gemini for this confirmed public YouTube video")
    mode.add_argument("--local", action="store_true", help="skip Gemini and any Gemini cache entries")
    parser.add_argument("--refresh", action="store_true", help="create a new immutable snapshot")
    args = parser.parse_args()
    try:
        result = prepare(args.vault, args.source, public=args.public, local=args.local, refresh=args.refresh)
    except (local_media.MediaError, OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"neumann-video: {error}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
