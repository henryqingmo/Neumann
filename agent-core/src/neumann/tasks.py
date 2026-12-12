"""Task context (the Engineer's store): one note per task under tasks/."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from neumann.errors import WorkflowError
from neumann.page import read_frontmatter, write_frontmatter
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
<!-- Link concepts with [[page-id]]. Mark resolved questions with - [x]. -->

## Learning gaps
<!-- Add an unchecked bullet for each observed learning need, with [[page-id]] and brief evidence.
     Check it off after follow-up. No learner grades or diagnoses belong here. -->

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
        if not isinstance(fm, dict):
            fm = {}
        tasks.append(Task(path.stem, fm.get("title", path.stem), fm.get("status", "?"), fm.get("started"), path))
    return tasks


def finish_task(root: Path, task_id: str, status: str) -> None:
    """Close an existing task without copying its contents into another store."""
    task = next((t for t in list_tasks(root) if t.id == task_id), None)
    if not task or task.path.is_symlink() or status not in ("done", "blocked"):
        raise WorkflowError(f"cannot finish task {task_id}")
    try:
        fm, body = read_frontmatter(task.path)
    except (ValueError, yaml.YAMLError) as exc:
        raise WorkflowError(f"invalid task header: {task_id}") from exc
    if not isinstance(fm, dict) or fm.get("type") != "task":
        raise WorkflowError(f"invalid task header: {task_id}")
    if fm.get("status") != status:
        fm["status"] = status
        write_frontmatter(task.path, fm, body)
