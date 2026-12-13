"""Stable Markdown sections for the disposable vector index."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator

from neumann.page import Page

_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
MAX_CHARS = 1200
OVERLAP = 100


def _blocks(body: str) -> Iterator[tuple[str, str]]:
    headings = []
    lines = []
    fence = ""
    for line in body.splitlines():
        match = _FENCE.match(line)
        if match:
            if not fence:
                fence = match[1]
            elif match[1].startswith(fence) and line.strip() == match[1]:
                fence = ""
        heading = None if fence else _HEADING.match(line)
        if heading:
            if lines:
                yield " / ".join(filter(None, headings)), "\n".join(lines).strip()
                lines.clear()
            level = len(heading[1])
            headings = headings[:level - 1]
            headings.extend([""] * (level - 1 - len(headings)))
            headings.append(heading[2].strip())
        else:
            lines.append(line)
    if lines:
        yield " / ".join(filter(None, headings)), "\n".join(lines).strip()


def sections(page: Page) -> list[str]:
    """Include title and heading context. Editing one heading leaves siblings reusable."""
    result = []
    for heading, text in _blocks(f"{page.summary}\n\n{page.body}"):
        if not text:
            continue
        prefix = page.title[:160] + "\n"
        if heading:
            prefix += heading[-240:] + "\n"
        room = MAX_CHARS - len(prefix)
        while len(text) > room:
            end = max(text.rfind("\n", room // 2, room), text.rfind(" ", room // 2, room))
            if end < 0:
                end = room
            result.append(prefix + text[:end])
            text = text[end - OVERLAP:]
        result.append(prefix + text)
    return result


def digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()
