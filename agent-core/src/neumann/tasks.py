"""Task context (the Engineer's store): one note per task under tasks/."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from neumann.vault import slugify

TEMPLATE = """\
---
type: task
title: {title}
status: open
started: {today}
---
# {title}

## Goal

## Findings
<!-- One bullet per finding, with its evidence: code at a commit (`neumann cite repo://...`),
     a command and what it printed, or a document URL. -->

## Decisions

## Open questions

## Worth keeping
<!-- Findings useful beyond this task. Each becomes a draft wiki page (neumann-ingest rules). -->
"""


@dataclass
class Task:
    id: str
    title: str
    status: str
    started: date | None
    path: Path


def start_task(root: Path, title: str, today: date) -> Path:
    base = f"{today.isoformat()}-{slugify(title)}"
    path, n = root / "tasks" / f"{base}.md", 2
    while path.exists():
        path, n = root / "tasks" / f"{base}-{n}.md", n + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.format(title=yaml.safe_dump(title).strip().removesuffix("\n..."), today=today))
    return path


def list_tasks(root: Path) -> list[Task]:
    tasks = []
    for path in sorted((root / "tasks").glob("*.md")):
        try:
            fm = yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1]) or {}
        except (IndexError, yaml.YAMLError):
            fm = {}
        tasks.append(Task(path.stem, fm.get("title", path.stem), fm.get("status", "?"), fm.get("started"), path))
    return tasks
