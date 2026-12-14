"""Extract stable slides, code changes and board states, retaining repeated visits."""
import difflib
import math
import shutil

import local_media
from local_media import MediaError
import visuals

DETAIL = {"slides", "screencast", "whiteboard", "hybrid"}


def imaging():
    try:
        from PIL import Image, ImageChops, ImageStat
        return Image, ImageChops, ImageStat
    except ImportError:
        raise MediaError("install the video extra for visual extraction (uv sync --extra video)") from None


def crop_filter(region):
    if not region:
        return ""
    x, y, w, h = region
    return f"crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},"


def difference(left, right):
    _, ops, stats = imaging()
    diff = ops.difference(left, right)
    return sum(stats.Stat(diff).mean) / 3


def sample_states(media, duration, strategy, region, limit):
    """Detect changes on small frames, then seek only the high resolution representatives."""
    Image, _, _ = imaging()
    step = max(.5, math.ceil(duration / 3600) / 2)
    size = (128, 72)
    filt = crop_filter(region) + f"fps=1/{step},scale=128:72:flags=area"
    raw = local_media.run("ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
                          "-i", media, "-an", "-vf", filt, "-frames:v", "7200", "-pix_fmt", "rgb24",
                          "-f", "rawvideo", "-", binary=True)
    stride = 128 * 72 * 3
    threshold = {"slides": 2.2, "screencast": .65, "whiteboard": 1.4}.get(strategy, 2)
    states = []
    previous = None
    for offset in range(0, len(raw) - stride + 1, stride):
        t = offset // stride * step
        if t >= duration:
            break
        image = Image.frombytes("RGB", size, raw[offset:offset+stride])
        change = difference(previous, image) if previous is not None else 255
        if states and change < threshold:
            states[-1][1] = t
        else:
            states.append([t, t, change])
            previous = image
    samples = []
    for i, (start, end, score) in enumerate(states):
        if start == end and 0 < i < len(states)-1 and strategy == "slides" and step <= .5:
            continue  # skip sub-second transitions
        t = end if strategy == "whiteboard" else (start + end) / 2
        samples.append((round(t, 3), score))
    return visuals.spread(samples, limit) or [(0, 255)], len(samples)


def added_bullets(old, new):
    """Merge only additive text on a light background. Preserve state changes."""
    _, ops, _ = imaging()
    a, b = old.convert("L"), new.convert("L")
    if sum(a.histogram()[220:]) < a.width * a.height * .65:
        return False
    removed = sum(ops.subtract(b, a).histogram()[48:])
    added = sum(ops.subtract(a, b).histogram()[48:])
    return removed < 4 and added > 20


def ocr(path, settings):
    if not settings.get("ocr", True) or not shutil.which("tesseract"):
        return ""
    lang = settings.get("ocr_language", "eng")
    return local_media.run("tesseract", path, "stdout", "-l", lang, timeout=45).strip()


def thumbnail(path):
    Image, _, _ = imaging()
    with Image.open(path) as image:
        return image.convert("RGB").resize((256, 144))


def export_pdf(folder, rows):
    Image, _, _ = imaging()
    pages = []
    try:
        for row in rows:
            with Image.open(folder / row["file"]) as image:
                image.thumbnail((1440, 1080))
                pages.append(image.convert("RGB"))
        if pages:
            pages[0].save(folder / "slides.pdf", save_all=True, append_images=pages[1:], resolution=120)
    finally:
        for image in pages:
            image.close()


def extract(media, folder, duration, plan, settings, probes):
    strategy, region = plan["strategy"], plan.get("region")
    limit = settings.get("max_keyframes", 120 if strategy in DETAIL else 48)
    if plan["acquisition"] == "frames":
        samples = [(t, 255) for t in plan["frames"]]
        total = len(samples)
    elif strategy in DETAIL:
        samples, total = sample_states(media, duration, strategy, region, limit)
    else:
        samples = visuals.sample(media, duration, limit, settings.get("frame_interval", 6))
        total = len(samples)
    frames, thumbs = [], []
    (folder / "frames").mkdir(exist_ok=True)
    for t, score in samples:
        name = f"frames/{len(frames):03}.jpg"
        path = folder / name
        if media:
            local_media.ffmpeg(media, "-map", "0:v:0", "-frames:v", "1", "-vf",
                               crop_filter(region) + r"scale=min(1920\,iw):-2", "-q:v", "2", path, seek=t)
        else:
            shutil.copyfile(probes[t], path)
        if not path.is_file():
            raise MediaError("missing requested video frame")
        thumb = thumbnail(path)
        duplicate = next((i for i, prev in enumerate(thumbs) if difference(prev, thumb) < .45), None)
        if duplicate is not None:
            frames[duplicate]["occurrences"].append(t)
            path.unlink()
            continue
        visits = [t]
        if (plan["acquisition"] == "video" and strategy == "slides" and thumbs and len(frames[-1]["occurrences"]) == 1
                and added_bullets(thumbs[-1], thumb)):
            # Keep the full slide at its real timestamp, without backdating new text.
            name = frames.pop()["file"]
            path.replace(folder / name)
            path = folder / name
            thumbs.pop()
        row = {"file": name, "seconds": t, "occurrences": visits, "importance": score,
               "kind": strategy, "required": strategy in DETAIL or plan["acquisition"] == "frames"}
        if strategy in DETAIL:
            row["ocr"] = ocr(path, settings)
            if strategy in ("screencast", "whiteboard") and frames and row["ocr"]:
                row["change"] = "\n".join(difflib.unified_diff(
                    frames[-1]["ocr"].splitlines(), row["ocr"].splitlines(), n=0, lineterm=""))
        frames.append(row)
        thumbs.append(thumb)
    if strategy == "slides" and settings.get("export_pdf", True):
        export_pdf(folder, frames)
    return frames, total
