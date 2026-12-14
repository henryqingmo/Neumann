"""Scan small thumbnails once, then seek only the selected high resolution frames."""
import math
from pathlib import Path

import local_media


def fingerprint(rgb):
    # Difference hash plus average colour so plain slides of different colours survive.
    pixels = [sum(rgb[i:i + 3]) for i in range(0, len(rgb), 3)]
    bits = sum(1 << i for i in range(71) if i % 9 != 8 and pixels[i] > pixels[i + 1])
    return bits, tuple(sum(rgb[i::3]) // 72 for i in range(3))


def distance(a, b):
    return (a[0] ^ b[0]).bit_count() + max(abs(x - y) for x, y in zip(a[1], b[1])) / 4


def spread(items, limit):
    """Keep coverage to the end. Rank scene changes within each time band."""
    if len(items) <= limit:
        return items
    if limit <= 1:
        return items[:limit]
    # Reserve the first and last observations, then keep the strongest change
    # in each group of intermediate candidates.
    indices = [0]
    for i in range(limit - 2):
        a = 1 + i * (len(items) - 2) // (limit - 2)
        b = 1 + (i + 1) * (len(items) - 2) // (limit - 2)
        indices.append(max(range(a, b), key=lambda n: items[n][1]))
    return [items[i] for i in indices] + [items[-1]]


def sample(media, duration, limit, interval):
    step = max(1, math.ceil(duration / 18000)) / 2
    if duration < step:
        return [(0.0, 64)]
    thumbs = local_media.run("ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
                             "-i", media, "-an", "-vf", f"fps=1/{step},scale=9:8:flags=area",
                             "-frames:v", "36001", "-pix_fmt", "rgb24", "-f", "rawvideo", "-", binary=True)
    selected = []
    previous = last = None
    for i in range(0, len(thumbs) - 215, 216):
        t = (i // 216) * step
        if t >= duration:
            break
        current = fingerprint(thumbs[i:i + 216])
        change = distance(previous, current) if previous else 64
        previous = current
        if last is not None and change < 10 and t - selected[-1][0] < interval:
            continue
        if last is not None and distance(last, current) < 4:
            continue
        selected.append((t, change))
        last = current
    return spread(selected, limit) or [(0.0, 64)]


def grid(folder: Path, frames: list[dict], width=768):
    """Make a labelled JPEG in memory. Preserve an incomplete last row."""
    cols = min(2, len(frames))
    h = width * 9 // 16
    args, filters = [], []
    for i, frame in enumerate(frames):
        args.extend(["-i", folder / frame["file"]])
        secs = float(frame["seconds"])
        label = f"{int(secs // 60):02d}\\:{secs % 60:05.2f}"
        filters.append(f"[{i}:v]scale={width}:{h}:force_original_aspect_ratio=decrease,"
                       f"pad={width}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                       f"drawtext=text='{label}':x=5:y=5:fontsize=22:fontcolor=white:box=1:boxcolor=black[g{i}]")
    if len(frames) > 1:
        positions = "|".join(f"{i % cols * width}_{i // cols * h}" for i in range(len(frames)))
        filters.append("".join(f"[g{i}]" for i in range(len(frames))) +
                       f"xstack=inputs={len(frames)}:layout={positions}:fill=black[out]")
    else:
        filters.append("[g0]null[out]")
    return local_media.run("ffmpeg", "-v", "error", "-nostdin", *args, "-filter_complex", ";".join(filters),
                           "-map", "[out]", "-frames:v", "1", "-q:v", "3", "-f", "mjpeg", "-", binary=True)
