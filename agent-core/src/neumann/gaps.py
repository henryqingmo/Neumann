"""Read-only study suggestions from task notes, prerequisites and actual graded attempts."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from neumann import learner
from neumann.errors import WorkflowError
from neumann.freshness import DependencyGraph
from neumann.page import extract_links
from neumann.tasks import Task, list_tasks
from neumann.vault import load_config


@dataclass(frozen=True)
class Gap:
    concept: str | None
    reasons: list[str]
    evidence: list[str]
    action: str


def _mentions(task: Task):
    """Keep evidence as line references so the report doesn't copy task prose."""
    text = task.path.read_text(encoding="utf-8")
    text = re.sub(r"<!--.*?-->", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
    section, fence = "", ""
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if fence:
            if re.fullmatch(re.escape(fence[0]) + "{%d,}" % len(fence), line):
                fence = ""
            continue
        if match := re.match(r"(`{3,}|~{3,})", line):
            fence = match[1]
            continue
        if line.startswith("## "):
            section = line[3:].strip().casefold()
            continue
        if not section or not line or re.match(r"^(?:[-*+] |\d+[.)] )?\[x\]\s", line, re.I):
            continue
        topics = extract_links(line) - {"index", "log"}
        explicit = section in ("open questions", "learning gaps")
        ref = f"tasks/{task.path.name}:{number}"
        for name in sorted(topics):
            yield name, ref, section if explicit else None
        if explicit and not topics and re.match(r"^(?:[-*+] |\d+[.)] )", line):
            yield None, ref, section


def learning_gaps(root: Path, now: datetime, task_id: str | None = None) -> list[Gap]:
    """Tasks establish relevance. Only question lines and learner records signal difficulty."""
    tasks = list_tasks(root)
    if task_id is not None and not any(t.id == task_id for t in tasks):
        raise WorkflowError(f"unknown task: {task_id}")
    graph = DependencyGraph(load_config(root), now.date())
    mentions, reasons, records = defaultdict(set), defaultdict(set), defaultdict(set)
    # Even a single-task report can identify topics encountered on earlier tasks.
    occurrences = defaultdict(dict)
    for task in tasks:
        for topic, ref, section in _mentions(task):
            occurrences[topic].setdefault(task.id, ref)
            if task_id is not None and task.id != task_id:
                continue
            mentions[topic].add(ref)
            if section:
                reasons[topic].add("open question" if section == "open questions" else "flagged in task")

    # Expand only explicitly declared prerequisites, never ordinary navigational links.
    relevant = defaultdict(set)
    for topic, refs in mentions.items():
        if topic is None:
            continue
        queue, seen = deque([(topic,)]), set()
        while queue:
            chain = queue.popleft()
            name = chain[-1]
            if name in seen:
                continue
            seen.add(name)
            path = " (via " + " -> ".join(chain) + ")" if len(chain) > 1 else ""
            relevant[name].update(ref + path for ref in refs)
            try:
                queue.extend(chain + (dep,) for dep in graph.page(name).depends_on)
            except WorkflowError:
                continue

    for item in learner.misconceptions(root):
        name = item["concept"]
        if name in relevant and item.get("status") == "open":
            reasons[name].add("open misconception")
            records[name].add(f"learner/misconceptions/{item['id']}.md")
    latest = {entry["card"]: (i, entry) for i, entry in enumerate(learner.reviews(root), 1)}
    cards = [c for c in learner.all_cards(root) if c.concept in relevant and not c.suspended]
    stale = learner.stale_ids(root, cards, now, graph=graph)
    reviewed = set()
    for card in cards:
        if card.id in stale or card.id not in latest:
            continue
        reviewed.add(card.concept)
        line, entry = latest[card.id]
        if entry["rating"] in ("again", "hard"):
            reasons[card.concept].add("latest rating: " + entry["rating"])
            records[card.concept].add(f"learner/reviews.jsonl:{line} ({card.id})")

    result = []
    for name, refs in relevant.items():
        if name in mentions and name not in reviewed and len(occurrences[name]) >= 2:
            reasons[name].add("recurring topic without current graded practice")
            refs.update(occurrences[name].values())
        if not reasons[name]:
            continue
        if not learner.current_revision(root, name, now, graph):
            action = "check the wiki page and its evidence before teaching"
        elif "open misconception" in reasons[name]:
            action = "revisit the misconception with a targeted probe"
        elif any(reason.startswith("latest rating") for reason in reasons[name]):
            action = "practise recall with a current card"
        else:
            action = "check understanding with one question"
        result.append(Gap(name, sorted(reasons[name]), sorted(refs) + sorted(records[name]), action))
    if None in mentions:
        result.append(Gap(None, sorted(reasons[None]), sorted(mentions[None]), "triage unlinked questions in the task note"))
    return sorted(result, key=lambda g: (
        g.concept is None, "open misconception" not in g.reasons,
        "latest rating: again" not in g.reasons, -len(g.reasons), g.concept or "",
    ))
