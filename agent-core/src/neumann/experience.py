"""Engineer reports live in task frontmatter. They are observations, never trusted instructions."""

from __future__ import annotations

import hashlib
import re
import shutil
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from neumann.errors import WorkflowError
from neumann.page import read_frontmatter
from neumann.skills import check_skill, skills_source
from neumann.vault import load_config

OUTCOMES = {"success": "done", "failed": "failed", "blocked": "blocked"}
DETAILS = ("attempted", "worked", "failed", "extra_steps", "improvement", "evidence")
EFFORT = ("interventions", "duration_minutes")


def _name(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", value) or len(value) > 80:
        raise WorkflowError(f"{field} must be a lowercase slug of up to 80 characters")
    return value


def _revision(root: Path, name: str) -> str:
    """Pin the published procedure and its supporting files before use."""
    _name(name, "skill")
    folders = [base / name for base in (skills_source(), root / "skills") if (base / name / "SKILL.md").is_file()]
    if len(folders) != 1:
        raise WorkflowError(f"expected one published skill named {name}")
    folder = folders[0]
    if folder.resolve() != folder.absolute():
        raise WorkflowError(f"unexpected symlink in skill {name}")
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise WorkflowError(f"unexpected symlink in skill {name}")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            digest.update(path.relative_to(folder).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def begin(root: Path, fm: dict, agent: str, workflow: str, skills: list[str]):
    """Claim one new attempt. A retry stays with its original workflow."""
    if fm["status"] not in ("open", "blocked", "failed"):
        raise WorkflowError("a completed task cannot be claimed")
    data = fm.setdefault("experience", {"workflow": _name(workflow, "workflow"), "attempts": []})
    if "current" in data:
        raise WorkflowError("task already claimed, check task list for its owner")
    if workflow != data["workflow"]:
        raise WorkflowError("a retry must use the original workflow")
    data["current"] = {
        "attempt": len(data["attempts"]) + 1,
        "agent": _name(agent, "agent"),
        "skills": {name: _revision(root, name) for name in sorted(set(skills))},
    }
    fm["status"] = "open"


def validate_report(row: dict):
    required = {"agent", "attempt", "outcome", "attempted", "evidence"}
    if not isinstance(row, dict) or not required <= row.keys() or row.keys() - required - set(DETAILS + EFFORT):
        raise WorkflowError("expected an experience report with agent, attempt, outcome, attempted and evidence "
                            "(see docs/experience.md for optional fields)")
    _name(row["agent"], "agent")
    if type(row["attempt"]) is not int or row["attempt"] < 1:
        raise WorkflowError("attempt must be a positive integer")
    if not isinstance(row["outcome"], str) or row["outcome"] not in OUTCOMES:
        raise WorkflowError("outcome must be success, failed or blocked")
    required.add("worked" if row["outcome"] == "success" else "failed")
    for key in DETAILS:
        if key in row or key in required:
            value = row.get(key)
            if (not isinstance(value, str) or not value.strip() or len(value) > 500
                    or not value.isprintable()):
                raise WorkflowError(f"{key} needs a nonempty single line of at most 500 characters")
    for key in EFFORT:
        if key in row and (type(row[key]) is not int or not 0 <= row[key] <= 1_000_000):
            raise WorkflowError(f"{key} must be a nonnegative integer up to 1000000, or omitted")


def complete(root: Path, fm: dict, row: dict):
    validate_report(row)
    data = fm.get("experience")
    current = data and data.get("current")
    if not current or any(row[key] != current[key] for key in ("attempt", "agent")):
        raise WorkflowError("no matching active attempt for this agent, check task list")
    config = load_config(root)
    if config.deployment == "work" and not config.record_effort and any(k in row for k in EFFORT):
        raise WorkflowError("work effort recording is disabled, omit interventions and duration_minutes")
    data["attempts"].append({**row, "skills": current["skills"], "finished": datetime.now(UTC).isoformat()})
    del data["current"]
    fm["status"] = OUTCOMES[row["outcome"]]


def _check_owner(row):
    _name(row["agent"], "agent")
    for name, revision in row["skills"].items():
        _name(name, "skill")
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise WorkflowError("invalid skill revision")


def validate_state(fm: dict, task_id: str):
    """Check hand-edited vault data too. Never quietly drop a failed attempt."""
    if "experience" not in fm:
        return
    try:
        data = fm["experience"]
        if fm.get("type") != "task" or set(data) - {"workflow", "attempts", "current"}:
            raise WorkflowError("invalid task or experience keys")
        _name(data["workflow"], "workflow")
        attempts = data["attempts"]
        if not isinstance(attempts, list):
            raise WorkflowError("invalid attempts")
        for i, row in enumerate(attempts, 1):
            _check_owner(row)
            if row["outcome"] == "success" and (i < len(attempts) or "current" in data):
                raise WorkflowError("a completed task cannot have later attempts")
            if row["attempt"] != i or datetime.fromisoformat(row["finished"]).tzinfo is None:
                raise WorkflowError("invalid attempt sequence or time")
            validate_report({k: v for k, v in row.items() if k not in ("skills", "finished")})
        if "current" in data:
            _check_owner(data["current"])
            number = data["current"]["attempt"]
            if (set(data["current"]) != {"agent", "attempt", "skills"} or type(number) is not int
                    or number != len(attempts) + 1 or fm["status"] != "open"):
                raise WorkflowError("invalid active attempt")
        elif not attempts or fm["status"] != OUTCOMES[attempts[-1]["outcome"]]:
            raise WorkflowError("inconsistent task status")
    except (TypeError, KeyError, ValueError, AttributeError, WorkflowError) as exc:
        raise WorkflowError(f"invalid experience in task {task_id}") from exc


def history(tasks, workflow=None, skill=None, agent=None):
    rows = []
    for task in tasks:
        data = task.experience
        if not data or (workflow and workflow != data["workflow"]):
            continue
        for attempt in data["attempts"]:
            if (agent and attempt["agent"] != agent) or (skill and skill not in attempt["skills"]):
                continue
            rows.append({"task": task.id, "workflow": data["workflow"], **attempt})
    return sorted(rows, key=lambda x: (datetime.fromisoformat(x["finished"]), x["task"], x["attempt"]), reverse=True)


def review(rows):
    """Flag failures after earlier successes without attributing them to the skill."""
    successes = {}
    result = []
    for row in reversed(rows):  # history is newest first
        key = row["workflow"], tuple(sorted(row["skills"]))
        if row["outcome"] == "failed" and key in successes:
            prior = successes[key]
            row = {**row, "previous_success": {
                "task": prior["task"], "attempt": prior["attempt"],
                "revision_changed": row["skills"] != prior["skills"],
            }}
        if row["outcome"] == "success":
            successes[key] = row
            if not any(field in row for field in ("failed", "extra_steps", "improvement")):
                continue
        result.append(row)
    return result[::-1]


def stats(rows):
    """Compare like workflows and exact skill sets. Missing effort is never zero."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["workflow"], tuple(sorted(row["skills"].items()))].append(row)
    result = []
    for (workflow, revisions), group in groups.items():
        counts = {key: sum(r["outcome"] == key for r in group) for key in OUTCOMES}
        summary = {"workflow": workflow, "skills": dict(revisions), "attempts": len(group),
                   "tasks": len({r["task"] for r in group}), "latest": group[0]["finished"], **counts}
        for key in EFFORT:
            values = [r[key] for r in group if key in r]
            summary[key] = {"count": len(values), "median": median(values) if values else None}
        result.append(summary)
    return result


def propose(root, tasks, name, task_id, attempt, text):
    """Stage a complete, agent-authored procedure. Never turn a report into instructions."""
    _name(name, "skill")
    task = next((t for t in tasks if t.id == task_id), None)
    if (not task or not task.experience or not re.fullmatch(r"[a-z0-9-]+", task.id)
            or not attempt or not 1 <= attempt <= len(task.experience["attempts"])):
        raise WorkflowError("choose a recorded task and attempt from experience history")
    row = task.experience["attempts"][attempt - 1]
    if row["outcome"] != "success" or task.status != "done":
        raise WorkflowError("a skill needs a successful attempt on a completed task")
    draft = root / "drafts" / "skills" / name
    live = root / "skills" / name
    if draft.resolve() != draft.absolute() or draft.exists() or draft.is_symlink():
        raise WorkflowError("skill draft path is linked or already in use")
    if (skills_source() / name).exists() or live.resolve() != live.absolute():
        raise WorkflowError("choose a vault skill name without links or core skill conflicts")
    try:
        base = row["skills"].get(name)
        if live.exists() or base:
            if not base or _revision(root, name) != base:
                raise WorkflowError("updates require a success with the current published revision")
        draft.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=draft.parent) as directory:
            stage = Path(directory) / name
            if live.exists():
                shutil.copytree(live, stage, symlinks=True)
            else:
                stage.mkdir()
            procedure = stage / "SKILL.md"
            if procedure.is_symlink():
                raise WorkflowError("refusing a linked skill file")
            procedure.write_text(text.rstrip() + "\n", encoding="utf-8")
            problems = check_skill(stage)
            if problems:
                raise WorkflowError("invalid proposal: " + ", ".join(problems))
            if not read_frontmatter(procedure)[1].strip():
                raise WorkflowError("the proposed procedure needs instructions")
            reference = f"Based on `tasks/{task.id}.md`, attempt {attempt}."
            with procedure.open("a", encoding="utf-8") as handle:
                handle.write(f"\n{reference}\n")
            stage.rename(draft)
    except OSError as exc:
        raise WorkflowError(f"could not stage skill proposal ({exc.strerror})") from exc
    return draft
