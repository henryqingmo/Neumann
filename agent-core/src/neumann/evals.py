"""Known-answer evals: does an agent, using the wiki, get these questions right?

Harness-agnostic and model-free: `render_prompt` gives any agent the questions, the
agent writes its answers to a YAML file, and `grade` checks them by phrase or exact
matching. The expected answers never appear in the prompt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from neumann.errors import WorkflowError

RESULTS_HEADER = "# Eval results\n\n| Date | Run | Passed | Failed |\n|---|---|---|---|\n"


@dataclass
class Question:
    id: str
    question: str
    expect: list[str]  # all must appear in the answer; "a|b" accepts either
    match: str = "phrase"


@dataclass
class Result:
    id: str
    passed: bool
    missing: list[str]


def load_questions(root: Path) -> list[Question]:
    path = root / "evals" / "questions.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else []
    questions, seen = [], set()
    for entry in data or []:
        qid, text, expect = entry.get("id"), entry.get("question"), entry.get("expect")
        if not qid or not text or not isinstance(expect, list) or not expect:
            raise WorkflowError(f"eval question {entry!r} needs an id, a question and a non-empty expect list")
        mode = entry.get("match", "phrase")
        if mode not in ("phrase", "exact") or (mode == "exact" and len(expect) != 1):
            raise WorkflowError(f"question {qid} needs phrase matching or one exact answer with | alternatives")
        if any(not alt.strip() for item in expect for alt in str(item).split("|")):
            raise WorkflowError(f"question {qid} contains an empty alternative")
        qid = str(qid)
        if qid in seen:
            raise WorkflowError(f"eval question id `{qid}` is used twice")
        seen.add(qid)
        questions.append(Question(qid, str(text), [str(e) for e in expect], mode))
    return questions


def render_prompt(questions: list[Question], answers_path: Path) -> str:
    lines = [
        "Answer each question below from my Neumann wiki, following the neumann-query skill:",
        "read pages with `neumann read`, check the cited sources where the answer hinges on them,",
        "and say how far each page can be trusted where that matters. If the wiki doesn't cover",
        "a question, say so instead of answering from memory.",
        "",
        f"Write your answers to {answers_path} as YAML, one entry per question id:",
        "",
        "<question-id>: |",
        "  <your answer>",
        "",
        "Questions:",
    ]
    for q in questions:
        hint = " (give only the exact answer, with units if applicable)" if q.match == "exact" else ""
        lines.append(f"- {q.id}: {q.question}{hint}")
    return "\n".join(lines) + "\n"


def _matches(answer: str, expected: str, mode: str) -> bool:
    """A lexical smoke test. Use exact for facts with a short, unambiguous answer."""
    term = " ".join(expected.casefold().split())
    if mode == "exact":
        return answer == term
    # Avoid embedding a number in a larger number or accepting a direct denial.
    pattern = rf"(?<!\w)(?<!\d\.){re.escape(term)}(?!\w)(?!\.\d)"
    for match in re.finditer(pattern, answer):
        prefix = answer[:match.start()]
        if not re.search(r"\b(?:not|never|no|isn't|isn’t|wasn't|wasn’t)\s+(?:exactly\s+)?$", prefix):
            return True
    return False


def grade(questions: list[Question], answers: dict) -> list[Result]:
    results = []
    for q in questions:
        value = answers.get(q.id)
        answer = " ".join(str(value).casefold().split()) if value is not None else ""
        missing = [e for e in q.expect if not any(_matches(answer, alt, q.match) for alt in e.split("|"))]
        results.append(Result(q.id, not missing, missing))
    return results


def record(root: Path, label: str, results: list[Result], today: date) -> Path:
    path = root / "evals" / "results.md"
    text = path.read_text(encoding="utf-8") if path.exists() else RESULTS_HEADER
    passed = sum(r.passed for r in results)
    failed = ", ".join(r.id for r in results if not r.passed) or "none"
    path.write_text(text + f"| {today.isoformat()} | {label} | {passed}/{len(results)} | {failed} |\n", encoding="utf-8")
    return path
