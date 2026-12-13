"""Teaching context and explicit style feedback, separate from recall and card scheduling."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from neumann import dial, learner
from neumann.errors import WorkflowError
from neumann.gaps import learning_gaps
from neumann.mentor_examples import MODES, STRATEGIES, local, profile, select
from neumann.retrieval import search
from neumann.vault import load_config

LOG = "reflections/teaching-feedback.jsonl"


def _topic(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w.-]{1,100}", value) or not re.search(r"\w", value):
        raise WorkflowError("use a short topic ID and pass natural language with --query")
    return value


def _key(topic, mode, strategy):
    if mode not in MODES or strategy not in STRATEGIES:
        raise WorkflowError("use guide or explain mode and a known teaching strategy")
    return _topic(topic), mode, strategy


def _history(root):
    path = local(root, LOG)
    if not path.exists():
        return []
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            row = json.loads(line)
            _key(row["topic"], row["mode"], row["strategy"])
            if row["event"] in ("helped", "missed"):
                if not re.fullmatch(r"[\w.-]{1,80}", row["session"]):
                    raise ValueError
            elif row["event"] not in ("prefer", "avoid", "neutral"):
                raise ValueError
        except (ValueError, KeyError, TypeError, WorkflowError) as exc:
            raise WorkflowError(f"invalid teaching feedback at line {number}") from exc
        rows.append(row)
    return rows


@contextmanager
def _edit(root):
    """Serialize competing agents without holding a lock during human review."""
    path = local(root, LOG)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Use a stable inode. Closing the descriptor releases the advisory lock
    # even after process death. Never unlink a lock another writer may hold.
    git = root / ".git"
    lock = (git / "neumann-mentor.lock" if git.is_dir() and not git.is_symlink()
            else local(root, "reflections/teaching-feedback.lock"))
    if lock.is_symlink():
        raise WorkflowError("expected a local feedback lock")
    with lock.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield path


def _append(path, now, key, event, **details):
    topic, mode, strategy = key
    entry = dict(at=now.isoformat(), topic=topic, mode=mode, strategy=strategy, event=event, **details)
    previous = path.read_bytes() if path.exists() else b""
    if previous and not previous.endswith(b"\n"):
        raise WorkflowError("check the last teaching feedback entry and restore its newline")
    with TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp) / "record"
        with stage.open("wb") as stream:
            stream.write(previous)
            stream.write(json.dumps(entry).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        stage.replace(path)


def feedback(root, now, topic, mode, strategy, outcome, session):
    key = _key(topic, mode, strategy)
    if outcome not in ("helped", "missed") or not re.fullmatch(r"[\w.-]{1,80}", session):
        raise WorkflowError("expected helped or missed and a short session ID")
    with _edit(root) as path:
        if any((r["topic"], r["mode"], r["strategy"]) == key and r.get("session") == session
               for r in _history(root)):
            raise WorkflowError("this session already gave feedback for that strategy")
        _append(path, now, key, outcome, session=session)


def review(root):
    """A decision starts a new observation window. One session can never change a preference."""
    votes, active = defaultdict(list), {}
    for row in _history(root):
        key = row["topic"], row["mode"], row["strategy"]
        if row["event"] in ("helped", "missed"):
            votes[key].append(row["event"])
        else:
            votes[key].clear()
            active[key] = row["event"]
    result = []
    for key, history in sorted(votes.items()):
        recent = history[-5:]
        yes, no = recent.count("helped"), recent.count("missed")
        candidate = None
        if yes >= 3 and yes - no >= 2:
            candidate = "prefer"
        elif no >= 3 and no - yes >= 2:
            candidate = "avoid"
        current = active.get(key, "neutral")
        result.append(dict(topic=key[0], mode=key[1], strategy=key[2], helped=yes, missed=no,
                           active=current, proposal=candidate if candidate != current else None))
    return result


def decide(root, now, item, reset=False):
    key = _key(item["topic"], item["mode"], item["strategy"])
    choice = "neutral" if reset else item["proposal"]
    if not choice:
        raise WorkflowError("no change to approve")
    with _edit(root) as path:
        if item not in review(root):
            raise WorkflowError("teaching feedback changed during confirmation, review again")
        _append(path, now, key, choice)


def context(root: Path, now: datetime, topic: str, *, query="", mode=None, task=None, hybrid=False):
    config = load_config(root)
    mode = mode or dial.get_dial(root, topic)
    if mode not in (*dial.SETTINGS, "quiz"):
        raise WorkflowError("unknown teaching mode")
    result = {"topic": topic, "mode": mode, "examples": []}
    if mode == "do":
        return result
    result["profile"] = profile(root, config.deployment == "personal")
    if mode == "quiz":
        # Keep pre-answer retrieval blind. Never include worked examples or card solutions.
        return result

    _topic(topic)
    preferences = {r["strategy"]: r["active"] for r in review(root)
                   if r["topic"] == topic and r["mode"] == mode and r["active"] != "neutral"}
    terms = query.strip() or topic
    if not re.search(r"\w", terms) or len(terms) > 500 or len(re.findall(r"\w+", terms)) > 60:
        raise WorkflowError("use a short topic or a query of up to 500 characters")
    examples, warning = select(config, mode, terms, preferences, hybrid)
    result.update(preferences=preferences, examples=[asdict(e) for e in examples])
    if warning:
        result["warning"] = warning

    # Wiki and learner signals stay local even when example matching uses the encoder.
    if task:
        result["gaps"] = [asdict(g) for g in learning_gaps(root, now, task)[:3]]
    names = {topic}
    names.update(g["concept"] for g in result.get("gaps", []) if g["concept"])
    if (root / "wiki").is_dir():
        lookup = f"{topic} {terms}" if terms != topic else topic
        hits = search(root, now.date(), lookup, limit=3, related=1)
        result["wiki"] = [{"id": h.id, "title": h.title, "trust": h.trust} for h in hits]
        names.update(h.id for h in hits)
    result["learner"] = [asdict(s) for s in learner.concept_status(root, now) if s.concept in names]
    result["open_misconceptions"] = [
        {"id": m["id"], "concept": m["concept"], "belief": m["belief"]}
        for m in learner.misconceptions(root)
        if m.get("status") == "open" and m["concept"] in names and learner.current_revision(root, m["concept"], now)
    ][:3]
    return result
