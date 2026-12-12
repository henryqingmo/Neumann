"""The learner model (the Mentor's store): what the user actually remembers, measured by graded recall.

- learner/cards/<concept>-<n>.md: one card per file, tied to a wiki page, with its FSRS state.
- learner/reviews.jsonl: every graded attempt, append-only, with the rating the agent proposed.
- learner/misconceptions/<concept>-<n>.md: a specific wrong belief, resolved only when its
  targeted probe card is answered correctly after the misconception was recorded.

Mastery is never an LLM's impression: it is FSRS retrievability computed from these reviews.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import fsrs

from neumann.errors import WorkflowError
from neumann.page import read_frontmatter, write_frontmatter
from neumann.vault import find_page_file

RATINGS = {"again": fsrs.Rating.Again, "hard": fsrs.Rating.Hard, "good": fsrs.Rating.Good, "easy": fsrs.Rating.Easy}
_SCHEDULER = fsrs.Scheduler(enable_fuzzing=False)  # FSRS-6 defaults; a 12-week deck can't fit personal ones


@dataclass
class LearnerCard:
    id: str
    concept: str
    question: str
    answer: str
    probe_for: str | None
    suspended: bool
    state: fsrs.Card
    path: Path

    @property
    def due(self) -> datetime:
        return self.state.due


@dataclass
class ConceptStatus:
    concept: str
    cards: int
    reviewed: int
    due: int
    recall: float | None  # mean retrievability of reviewed cards now; None until something is reviewed
    lapses: int
    open_misconceptions: int


def _dir(root: Path, kind: str) -> Path:
    path = root / "learner" / kind
    path.mkdir(parents=True, exist_ok=True)
    return path


def _next_id(folder: Path, concept: str) -> str:
    numbers = [int(m.group(1)) for p in folder.glob(f"{concept}-*.md") if (m := re.fullmatch(rf"{re.escape(concept)}-(\d+)", p.stem))]
    return f"{concept}-{max(numbers, default=0) + 1}"


def _require_concept(root: Path, concept: str) -> None:
    if find_page_file(root, concept) is None:
        raise WorkflowError(f"`{concept}` is not a wiki page; cards and misconceptions belong to a wiki concept")


def _rating(name: str | None) -> str | None:
    if name is not None and name not in RATINGS:
        raise WorkflowError(f"rating `{name}` is not one of {', '.join(RATINGS)}")
    return name


# --- cards ---------------------------------------------------------------


def add_card(root: Path, concept: str, question: str, answer: str, now: datetime, probe_for: str | None = None) -> str:
    _require_concept(root, concept)
    if probe_for is not None and not (_dir(root, "misconceptions") / f"{probe_for}.md").exists():
        raise WorkflowError(f"no misconception `{probe_for}` to probe")
    folder = _dir(root, "cards")
    card_id = _next_id(folder, concept)
    state = fsrs.Card(card_id=int(now.timestamp() * 1000), due=now)
    fm = {"concept": concept, "question": question, "answer": answer, "created": now.isoformat(),
          "probe_for": probe_for, "suspended": False, "fsrs": state.to_dict()}
    write_frontmatter(folder / f"{card_id}.md", fm, "")
    if probe_for is not None:
        _update(_dir(root, "misconceptions") / f"{probe_for}.md", probe=card_id)
    return card_id


def load_card(root: Path, card_id: str) -> LearnerCard:
    path = root / "learner" / "cards" / f"{card_id}.md"
    if not path.exists():
        raise WorkflowError(f"no card `{card_id}`")
    fm, _ = read_frontmatter(path)
    return LearnerCard(card_id, fm["concept"], fm["question"], fm["answer"], fm.get("probe_for"),
                       bool(fm.get("suspended")), fsrs.Card.from_dict(fm["fsrs"]), path)


def all_cards(root: Path) -> list[LearnerCard]:
    folder = root / "learner" / "cards"
    return [load_card(root, p.stem) for p in sorted(folder.glob("*.md"))] if folder.is_dir() else []


def due_cards(root: Path, now: datetime) -> list[LearnerCard]:
    due = [c for c in all_cards(root) if not c.suspended and c.due <= now]
    return sorted(due, key=lambda c: (c.due, c.id))


def suspend(root: Path, card_id: str) -> None:
    _update(load_card(root, card_id).path, suspended=True)


def review(root: Path, card_id: str, rating: str, now: datetime,
           proposed: str | None = None, response: str | None = None) -> LearnerCard:
    """Record one graded attempt. `rating` is the one the user accepted; `proposed` the agent's."""
    _rating(rating)
    _rating(proposed)
    card = load_card(root, card_id)
    state, _log = _SCHEDULER.review_card(card.state, RATINGS[rating], now)
    _update(card.path, fsrs=state.to_dict())
    entry = {"card": card_id, "concept": card.concept, "at": now.isoformat(), "rating": rating,
             "proposed": proposed, "response": response}
    with (root / "learner" / "reviews.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\n")
    return load_card(root, card_id)


def reviews(root: Path) -> list[dict]:
    path = root / "learner" / "reviews.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


# --- misconceptions ------------------------------------------------------


def add_misconception(root: Path, concept: str, belief: str, evidence: str, cause: str, now: datetime) -> str:
    _require_concept(root, concept)
    folder = _dir(root, "misconceptions")
    mid = _next_id(folder, concept)
    fm = {"concept": concept, "belief": belief, "evidence": [{"at": now.isoformat(), "note": evidence}],
          "cause": cause, "probe": None, "status": "open", "created": now.isoformat()}
    write_frontmatter(folder / f"{mid}.md", fm, "")
    return mid


def misconceptions(root: Path) -> list[dict]:
    folder = root / "learner" / "misconceptions"
    return [{"id": p.stem, **read_frontmatter(p)[0]} for p in sorted(folder.glob("*.md"))] if folder.is_dir() else []


def resolve_misconception(root: Path, mid: str) -> None:
    path = root / "learner" / "misconceptions" / f"{mid}.md"
    if not path.exists():
        raise WorkflowError(f"no misconception `{mid}`")
    fm, _ = read_frontmatter(path)
    if not fm.get("probe"):
        raise WorkflowError(f"`{mid}` has no probe card yet; add one with `neumann learn add --probe-for {mid}`")
    created = datetime.fromisoformat(fm["created"])
    attempts = [r for r in reviews(root) if r["card"] == fm["probe"] and datetime.fromisoformat(r["at"]) >= created]
    if not attempts or attempts[-1]["rating"] not in ("good", "easy"):
        raise WorkflowError(f"`{mid}` stays open until its probe card `{fm['probe']}` is answered correctly")
    _update(path, status="resolved", resolved=attempts[-1]["at"])


# --- mastery -------------------------------------------------------------


def concept_status(root: Path, now: datetime) -> list[ConceptStatus]:
    cards, log, open_mis = all_cards(root), reviews(root), misconceptions(root)
    result = []
    for concept in sorted({c.concept for c in cards} | {m["concept"] for m in open_mis}):
        mine = [c for c in cards if c.concept == concept]
        reviewed = [c for c in mine if c.state.last_review is not None]
        recall = (
            sum(_SCHEDULER.get_card_retrievability(c.state, now) for c in reviewed) / len(reviewed)
            if reviewed else None
        )
        result.append(ConceptStatus(
            concept=concept,
            cards=len(mine),
            reviewed=len(reviewed),
            due=sum(1 for c in mine if not c.suspended and c.due <= now),
            recall=recall,
            lapses=sum(1 for r in log if r["concept"] == concept and r["rating"] == "again"),
            open_misconceptions=sum(1 for m in open_mis if m["concept"] == concept and m.get("status") == "open"),
        ))
    return result


def _update(path: Path, **changes) -> None:
    fm, body = read_frontmatter(path)
    fm.update(changes)
    write_frontmatter(path, fm, body)
