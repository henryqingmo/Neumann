"""Known-answer evals: does an agent, using the wiki, get these questions right?

Harness-agnostic and model-free: `render_prompt` gives any agent the questions, the
agent writes its answers to a YAML file, and `grade` checks them by plain substring
matching. The expected answers never appear in the prompt.
"""

from __future__ import annotations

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
        if qid in seen:
            raise WorkflowError(f"eval question id `{qid}` is used twice")
        seen.add(qid)
        questions.append(Question(str(qid), str(text), [str(e) for e in expect]))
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
    lines += [f"- {q.id}: {q.question}" for q in questions]
    return "\n".join(lines) + "\n"


def grade(questions: list[Question], answers: dict) -> list[Result]:
    results = []
    for q in questions:
        answer = str(answers.get(q.id) or "").lower()
        missing = [e for e in q.expect if not any(alt.strip().lower() in answer for alt in e.split("|"))]
        results.append(Result(q.id, not missing, missing))
    return results


def record(root: Path, label: str, results: list[Result], today: date) -> Path:
    path = root / "evals" / "results.md"
    text = path.read_text(encoding="utf-8") if path.exists() else RESULTS_HEADER
    passed = sum(r.passed for r in results)
    failed = ", ".join(r.id for r in results if not r.passed) or "none"
    path.write_text(text + f"| {today.isoformat()} | {label} | {passed}/{len(results)} | {failed} |\n", encoding="utf-8")
    return path
