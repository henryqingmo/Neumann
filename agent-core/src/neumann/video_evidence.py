"""Time and provenance shared by queued video preparation, notes and retrieval."""
import re
from collections import Counter


def cues(text):
    """Yield complete cues for FFmpeg SRT or faster-whisper output."""
    def secs(stamp):
        h, m, s = stamp.replace(",", ".").split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    clock = r"(\d+:\d\d:\d\d[.,]\d+)"
    for block in re.split(r"\n\s*\n", text):
        match = re.search(rf"^{clock} --> {clock}[^\n]*\n(.+)", block, re.M | re.S)
        if match:
            yield secs(match[1]), secs(match[2]), " ".join(match[3].split())
        else:
            for a, b, line in re.findall(r"^\[([\d.]+)s – ([\d.]+)s\] (.+)", block, re.M):
                yield float(a), float(b), line


def sightings(frame):
    return frame.get("occurrences", [frame["seconds"]])


def within(frame, start, end):
    return any(start <= t <= end for t in sightings(frame))


def _terms(text):
    text = text.casefold()
    words = re.findall(r"[a-z0-9_]{3,}", text)
    for phrase in re.findall(r"[\u3400-\u9fff]+", text):
        words.extend(phrase[i:i+2] for i in range(len(phrase)-1))
    return set(words)


def align(transcript, frames, pages, duration):
    """Keep every visit. Associate document text only where uncommon terms agree."""
    speech = list(cues(transcript))
    timeline = []
    visits = sorted((t, frame["file"]) for frame in frames for t in sightings(frame))
    for i, (start, name) in enumerate(visits):
        end = visits[i+1][0] if i+1 < len(visits) else duration
        timeline.append({"start": start, "end": end, "file": name,
                         "cues": [j for j, (a, b, _) in enumerate(speech) if a < end and b >= start]})
    windows = {}
    for start, _, line in speech:
        windows.setdefault(int(start // 20) * 20, set()).update(_terms(line))
    counts = Counter(term for words in windows.values() for term in words)
    for page in pages:
        if page.get("seconds") is not None:
            continue
        terms = _terms(page["text"])
        scores = []
        for time, words in windows.items():
            shared = words & terms
            if len(shared) >= 2:
                scores.append((sum(1/counts[w] for w in sorted(shared)), time))
        scores.sort(reverse=True)
        if scores and (len(scores) == 1 or scores[0][0] > scores[1][0] * 1.2):
            page.update(seconds=scores[0][1], alignment="keyword estimate")
    return {"version": 1, "cue_count": len(speech), "visuals": timeline, "documents": pages}
