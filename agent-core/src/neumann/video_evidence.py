"""Time and provenance shared by queued video preparation, notes and retrieval."""
import math
import re
from collections import Counter


def cues(text, *, strict=False):
    """Read FFmpeg SRT or faster-whisper. Strict readers need every line accounted for."""
    def secs(stamp):
        h, m, s = stamp.replace(",", ".").split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    clock = r"(\d+:[0-5]\d:[0-5]\d[.,]\d{1,3})" if strict else r"(\d+:\d\d:\d\d[.,]\d+)"
    elapsed = r"(\d+(?:\.\d{1,3})?)" if strict else r"([\d.]+)"
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").removeprefix("\ufeff")):
        if not block.strip():
            continue
        match = re.search(rf"^{clock} --> {clock}([^\n]*)\n(.+)", block, re.M | re.S)
        if match:
            if strict and (not re.fullmatch(r"(?:\d+\n)?", block[:match.start()])
                           or match[3].strip() or "-->" in match[4]):
                raise ValueError("unrecognized SRT block")
            body = match[4].rstrip("\n") if strict else " ".join(match[4].split())
            yield secs(match[1]), secs(match[2]), body
        else:
            for line in block.splitlines():
                stamp = re.fullmatch(rf"\[{elapsed}s – {elapsed}s\] (.+)", line)
                if stamp:
                    yield float(stamp[1]), float(stamp[2]), stamp[3]
                elif strict:
                    raise ValueError("unrecognized transcript line")


def _break_cost(left, right, gap):
    """Prefer a sentence or pause, and discourage cuts inside lists and clauses."""
    left = left.rstrip().rstrip("”’」』）】\"')")
    right = right.lstrip()
    if left.endswith(tuple("。！？.!?…")):
        return 0
    if gap >= 0.6:
        return 2
    if re.match(r"接下来|下面我们|另外|再来看|换句话说|(?:next|finally|in summary)\b", right, re.I):
        return 3
    if (re.search(r"(?:如果|假如|虽然|因为|包括|以及|一个|[的和与或把被在给]|"
                  r"\b(?:a|an|the|of|to|and|or|if|because|with|for))$", left, re.I)
            or re.match(r"因为|所以|那么|就|才|而且|以及|的话|(?:and|or|then|which|that)\b", right, re.I)
            or left.endswith(("、", "：", ":"))):
        return 18
    if left.endswith(tuple("吗呢吧呀啊呐嘛哦啦了")):
        return 5
    if left.endswith(tuple("，,；;")):
        return 6
    return 10


def _passages(rows):
    """Minimize total break and duration costs so a local cut won't strand a short tail."""
    n = len(rows)
    costs = [0] + [math.inf] * n
    previous = [0] * (n + 1)
    gaps = [round(rows[i+1][0] - row[1], 3) for i, row in enumerate(rows[:-1])]
    cuts = [_break_cost(rows[i][2], rows[i+1][2], gap) for i, gap in enumerate(gaps)] + [0]
    for i, (start, end, _) in enumerate(rows):
        for j in range(i, n):
            end = max(end, rows[j][1])
            duration = round(end - start, 3)
            # A single long cue is indivisible. Never bridge a long silence.
            if j > i and duration > 25:
                break
            # Prefer two complete 10s and 20s passages over two 15s ones cut mid-sentence.
            # Outside 10–20s the duration penalty grows more steeply.
            deviation = abs(duration - 15)
            cost = costs[i] + deviation**2 / 6 + max(0, deviation - 5)**2 + cuts[j]
            if cost < costs[j+1]:
                costs[j+1] = cost
                previous[j+1] = i
            if j == n-1 or gaps[j] >= 2:
                break
    spans = []
    while n:
        spans.append((previous[n], n))
        n = previous[n]
    return reversed(spans)


def _paragraph(group):
    """Remove subtitle wrapping, keeping word breaks and unpunctuated speech readable."""
    lines = [line.strip() for _, _, body in group for line in body.splitlines() if line.strip()]
    punctuated = any(re.search(r"[，。！？；：、…]|[\u3400-\u9fff][,.!?:;]", line) for line in lines)
    parts = [lines[0]]
    for line in lines[1:]:
        left = parts[-1][-1]
        right = line[0]
        attach = (left in "（【「『《“‘([{" or right in "，。！？；：、…）】」』》”’.,!?;:)]}"
                  or re.match(r"(?:'(?:s|t|re|ve|ll|d|m)|n['’]t)\b", line, re.I))
        # Chinese auto-captions often have no punctuation at all. In that case
        # the original cue boundaries are useful spaces between phrases.
        continuous = punctuated and (left in "，。！？；：、…）】」』》”’"
                                      or re.search(r"[\u3400-\u9fff]", left + right))
        if not attach and not continuous:
            parts.append(" ")
        parts.append(line)
    return "".join(parts)


def compact_transcript(text):
    """Share elapsed-second ranges in model input only. Fall back intact on partial parsing."""
    try:
        rows = list(cues(text, strict=True))
    except (ValueError, OverflowError):
        return text
    for i, (start, end, line) in enumerate(rows):
        if not (0 <= start < end < math.inf and line.strip()) or (i and start < rows[i-1][0]):
            return text
    if not rows:
        return text

    def seconds(value):
        return f"{value:.3f}".rstrip("0").rstrip(".")

    parts = []
    for i, j in _passages(rows):
        group = rows[i:j]
        first, last = group[0][0], max(end for _, end, _ in group)
        parts.append(f"[{seconds(first)}-{seconds(last)}] {_paragraph(group)}")
    return "\n".join(parts)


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
