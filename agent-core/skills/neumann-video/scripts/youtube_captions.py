"""Pick one usable YouTube caption track before falling back to speech recognition."""
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time

from neumann.video_evidence import cues
import local_media


def tracks(info, language):
    """Prefer original captions. Keep manual and automatic tracks distinct even with identical tags."""
    manual = info.get("subtitles") or {}
    automatic = info.get("automatic_captions") or {}
    originals = [tag.removesuffix("-orig") for tag, entries in automatic.items()
                 if entries and tag.endswith("-orig")]
    spoken = info.get("language") or (originals[0] if originals else "")
    candidates = []
    for auto, catalog in ((False, manual), (True, automatic)):
        for tag, formats in catalog.items():
            # yt-dlp treats --sub-langs as regexes and "all" as a special selector.
            if (not formats or tag.lower() == "all" or not re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]+)*", tag)
                    or (auto and tag in originals)):
                continue
            rank = local_media.language_rank(tag, language)
            if rank is None:
                continue
            original = not spoken or local_media.language_rank(tag, spoken) is not None
            translated = auto and (
                any(re.search(r"[?&]tlang=", f.get("url") or "") for f in formats)
                or any(tag.endswith("-" + source) for source in manual)
            )
            if translated:
                # A video can offer hundreds of machine translations. Never request the entire list.
                if not language and tag.split("-")[0] not in ("en", "zh"):
                    continue
                priority = 4
            elif auto:
                priority = 1 if original or tag.endswith("-orig") else 3
            else:
                priority = 0 if original else 2
            candidates.append((priority, rank, auto, tag))
    for _, _, auto, tag in sorted(candidates):
        yield "--write-auto-subs" if auto else "--write-subs", tag


def fetch(url, folder, language, *, discover=False):
    """Keep signed track URLs in memory and publish only a validated sidecar."""
    base = ["yt-dlp", "--ignore-config", "--no-playlist", "--playlist-items", "1", "--skip-download"]
    deadline = time.monotonic() + 180
    try:
        # Simulation lists translated tracks without downloading any of them.
        info = json.loads(local_media.run(*base, "--simulate", "--write-auto-subs", "--dump-single-json",
                                         "--", url, timeout=180))
    except (local_media.CommandFailed, local_media.CommandTimeout, ValueError):
        return {"duration": None, "title": ""}, []
    if not isinstance(info, dict):
        raise local_media.MediaError("Could not read the YouTube caption list. Retry later.")
    duration = info.get("duration")
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
        duration = None
    meta = {"duration": duration, "title": (info.get("title") or "")[:500]}
    if discover:
        import resources
        meta.update(resources.metadata(info.get("description"), info.get("chapters"), info.get("thumbnail")))

    for flag, tag in tracks(info, language):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        # Reuse the listing. Including webpage_url would let yt-dlp re-extract on failure.
        catalog = "subtitles" if flag == "--write-subs" else "automatic_captions"
        packet = {"id": info.get("id") or url.rsplit("=", 1)[-1], "title": "video",
                  catalog: {tag: info[catalog][tag]}}
        if info.get("http_headers"):
            packet["http_headers"] = info["http_headers"]
        # Isolate partial, empty and failed conversions, including attempts with the same language tag.
        with TemporaryDirectory(dir=folder) as tmp:
            target = Path(tmp) / "video.%(ext)s"
            try:
                local_media.run(*base, "--no-simulate", flag, "--sub-langs", tag, "--sub-format", "srt/vtt/best",
                                "--convert-subs", "srt", "-o", str(target), "--ignore-no-formats-error",
                                "--load-info-json", "-", subtitle_info=packet, timeout=min(60, remaining))
                for rank, path in local_media.ranked_sidecars(Path(tmp) / "video.mp4", language):
                    text = local_media.ffmpeg(path, "-map", "0:s:0", "-f", "srt", "-")
                    last = max((b for a, b, line in cues(text) if a < b and line.strip()), default=None)
                    if last:
                        saved = path.replace(folder / path.name)
                        meta["duration"] = duration or last
                        return meta, [(rank, saved)]
            except (local_media.CommandFailed, local_media.CommandTimeout):
                continue
    return meta, []
