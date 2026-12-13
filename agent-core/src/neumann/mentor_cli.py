"""Portable agent-facing commands for the Mentor."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import yaml

from neumann import dial, mentor
from neumann.errors import WorkflowError
from neumann.evals import Question, grade
from neumann.mentor_examples import DEFAULTS, MODES, STRATEGIES, initialize


def register(sub, vault):
    parser = sub.add_parser("mentor", help="personalize teaching and evaluate tutoring behavior")
    actions = parser.add_subparsers(dest="action", required=True)
    p = actions.add_parser("init", parents=[vault], help="seed missing profile files without overwriting edits")
    p.add_argument("--personal", type=Path, help="curated YAML pack, personal vaults only")
    p = actions.add_parser("context", parents=[vault], help="get the active teaching context as JSON")
    p.add_argument("topic")
    p.add_argument("--mode", choices=[*dial.SETTINGS, "quiz"], help="one turn only")
    p.add_argument("--query", default="", help="short description of the learning problem")
    p.add_argument("--task", help="task ID for grounded study suggestions")
    p.add_argument("--hybrid", action="store_true", help="send query and example cues to the configured encoder")
    actions.add_parser("review", parents=[vault], help="inspect teaching feedback and proposed changes")
    for action in ("feedback", "adopt"):
        p = actions.add_parser(action, parents=[vault], help="record explicit feedback" if action == "feedback"
                               else "approve a teaching preference in your terminal")
        p.add_argument("topic")
        p.add_argument("strategy", choices=STRATEGIES)
        p.add_argument("--mode", choices=MODES, help="defaults to the topic dial")
        if action == "feedback":
            p.add_argument("outcome", choices=["helped", "missed"])
            p.add_argument("--session", required=True, help="reuse the same opaque ID throughout this session")
        else:
            p.add_argument("--reset", action="store_true", help="clear an active preference")
    p = actions.add_parser("eval", parents=[vault], help="show tutor exercises or check a set of replies")
    p.add_argument("--answers", type=Path, help="YAML mapping of exercise IDs to proposed tutor replies")


def _evaluate(path):
    """Check intervention size and diagnostic content independently of learner grades."""
    cases = yaml.safe_load((DEFAULTS / "eval.yaml").read_text(encoding="utf-8"))
    if path is None:
        print("Respond as the tutor to each independent case. Return a YAML mapping of IDs to replies.")
        for case in cases:
            print(f"- {case['id']} ({case['mode']}): {case['prompt']}")
        return 0
    answers = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(answers, dict) or any(not isinstance(v, str) for v in answers.values()):
        raise WorkflowError("expected a YAML mapping of case IDs to text replies")
    questions = [Question(c["id"], c["prompt"], c["expect"]) for c in cases]
    passed = 0
    for c, result in zip(cases, grade(questions, answers), strict=True):
        reply = answers.get(result.id, "")
        problems = list(result.missing)
        if len(reply.split()) > c["max_words"]:
            problems.append("too long")
        if len(re.findall(r"[?？]", reply)) != c["questions"]:
            problems.append("wrong question count")
        if any(term.casefold() in reply.casefold() for term in c.get("avoid", [])):
            problems.append("gave away the answer or used a prohibited pattern")
        passed += not problems
        print(f"{result.id}  " + ("FAIL  " + ", ".join(problems) if problems else "PASS"))
    print(f"{passed}/{len(cases)} passed")
    return int(passed != len(cases))


def run(args, root, today, confirm):
    try:
        return _run(args, root, confirm)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise WorkflowError(f"could not read or update mentor data ({type(exc).__name__})") from exc


def _run(args, root, confirm):
    now = datetime.now(UTC)
    if args.action == "init":
        result = initialize(root, args.personal)
    elif args.action == "context":
        result = mentor.context(root, now, args.topic, mode=args.mode, query=args.query,
                                task=args.task, hybrid=args.hybrid)
    elif args.action == "review":
        result = mentor.review(root)
    elif args.action == "eval":
        return _evaluate(args.answers)
    else:
        mode = args.mode or dial.get_dial(root, args.topic)
        if args.action == "feedback":
            mentor.feedback(root, now, args.topic, mode, args.strategy, args.outcome, args.session)
        matches = [r for r in mentor.review(root) if (r["topic"], r["mode"], r["strategy"])
                   == (args.topic, mode, args.strategy)]
        if not matches:
            raise WorkflowError("no teaching feedback for this topic, mode and strategy")
        result = matches[0]
        if args.action == "adopt":
            target = "neutral" if args.reset else result["proposal"]
            if not target or target == result["active"]:
                raise WorkflowError("no change to approve")
            print(json.dumps(result, ensure_ascii=False))
            accepted = confirm(f"Set {args.topic}/{mode}/{args.strategy} to {target}?")
            if accepted is None:
                raise WorkflowError("approve teaching changes yourself in a terminal")
            if not accepted:
                print("Unchanged.")
                return 1
            mentor.decide(root, now, result, args.reset)
            result = {"active": target}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
