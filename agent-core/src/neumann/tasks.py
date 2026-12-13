"""Task context (the Engineer's store): one note per task under tasks/."""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from neumann import experience
from neumann.errors import WorkflowError
from neumann.page import read_frontmatter, write_frontmatter
from neumann.vault import slugify

TEMPLATE = """\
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
    experience: dict | None = None


def _folder(root):
    path = root / "tasks"
    if path.is_symlink():
        raise WorkflowError("refusing a linked tasks folder")
    return path


@contextmanager
def _writer(root):
    """Serialize local CLI writers across atomic replacements, including competing claims."""
    folder = _folder(root)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            import msvcrt
            with (folder / ".neumann.lock").open("a+b") as handle:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                yield folder
        else:
            import fcntl
            fd = os.open(folder, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield folder
            finally:
                os.close(fd)
    except OSError as exc:
        raise WorkflowError(f"could not write task ({exc.strerror})") from exc


def _save(path, fm, body):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        write_frontmatter(temp, fm, body)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def start_task(root: Path, title: str, today: date, *, agent=None, workflow=None, skills=()) -> Path:
    fm = {"type": "task", "title": title, "status": "open", "started": today}
    base = f"{today.isoformat()}-{slugify(title)}"
    with _writer(root) as folder:
        if agent is not None or workflow is not None or skills:
            experience.begin(root, fm, agent, workflow, skills)
        path, n = folder / f"{base}.md", 2
        while path.exists() or path.is_symlink():
            path, n = folder / f"{base}-{n}.md", n + 1
        _save(path, fm, TEMPLATE.format(title=title.replace("\n", " ")))
        return path


def list_tasks(root: Path) -> list[Task]:
    tasks = []
    for path in sorted(_folder(root).glob("*.md")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            fm, _ = read_frontmatter(path)
        except (ValueError, yaml.YAMLError):
            fm = {}
        if not isinstance(fm, dict):
            fm = {}
        experience.validate_state(fm, path.stem)
        tasks.append(Task(path.stem, fm.get("title", path.stem), fm.get("status", "?"),
                          fm.get("started"), path, fm.get("experience")))
    return tasks


@contextmanager
def _edit(root, task_id):
    with _writer(root) as folder:
        path = folder / f"{task_id}.md"
        if path.parent != folder or path.is_symlink() or not path.is_file():
            raise WorkflowError(f"unknown task: {task_id}")
        try:
            fm, body = read_frontmatter(path)
        except (ValueError, yaml.YAMLError) as exc:
            raise WorkflowError(f"invalid task header: {task_id}") from exc
        if not isinstance(fm, dict) or fm.get("type") != "task" or "status" not in fm:
            raise WorkflowError(f"invalid task header: {task_id}")
        experience.validate_state(fm, task_id)
        yield fm
        experience.validate_state(fm, task_id)
        _save(path, fm, body)


def claim_task(root: Path, task_id: str, agent: str, workflow: str, skills=()) -> int:
    with _edit(root, task_id) as fm:
        experience.begin(root, fm, agent, workflow, skills)
        return fm["experience"]["current"]["attempt"]


def finish_task(root: Path, task_id: str, status: str, *, report=None) -> str:
    """Publish an attempt and its status together, preserving the task body."""
    with _edit(root, task_id) as fm:
        if report is not None:
            experience.complete(root, fm, report)
        elif "experience" in fm:
            raise WorkflowError("claimed tasks require --experience with the active agent and attempt")
        elif status in ("done", "blocked"):
            fm["status"] = status
        else:
            raise WorkflowError(f"cannot finish task {task_id}")
        return fm["status"]
