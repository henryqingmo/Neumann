"""CLI for sharing reports and comparing repeated work, without invoking a model."""

import json
import sys
from pathlib import Path

from neumann import experience
from neumann.errors import WorkflowError
from neumann.tasks import list_tasks


def register(sub, vault, limit):
    p = sub.add_parser("experience", parents=[vault], help="inspect reported engineering attempts")
    p.add_argument("action", choices=["history", "stats", "review"])
    p.add_argument("workflow", nargs="?", help="only this workflow, e.g. verify-canary")
    p.add_argument("--agent", help="only this agent")
    p.add_argument("--skill", help="only attempts using this skill")
    p.add_argument("--limit", type=limit, help="latest N matching reports (default 10, stats uses all)")
    p.add_argument("--json", action="store_true")


def read_report(source):
    try:
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
        report = json.loads(text)
    except (OSError, ValueError) as exc:
        raise WorkflowError("could not read experience report, supply a JSON file or - for stdin") from exc
    if not isinstance(report, dict):
        raise WorkflowError("expected an experience report object")
    return report


def _skills(row):
    return ", ".join(f"{k}@{v[:10]}" for k, v in row["skills"].items()) or "no skill recorded"


def run(args, root, today, confirm):
    rows = experience.history(list_tasks(root), args.workflow, args.skill, args.agent)
    if args.action == "stats":
        if args.limit is not None:
            raise WorkflowError("stats uses all matching attempts, omit --limit")
        rows = experience.stats(rows)
    else:
        if args.action == "review":
            rows = experience.review(rows)
        rows = rows[:args.limit or 10]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif not rows:
        print("No matching experience.")
    elif args.action == "stats":
        for row in rows:
            print(f"{row['workflow']} ({_skills(row)}) — {row['attempts']} attempts on {row['tasks']} tasks")
            print(f"  latest {row['latest']}")
            print(f"  {row['success']} successful, {row['failed']} failed, {row['blocked']} blocked")
            for key in experience.EFFORT:
                if row[key]["count"]:
                    print(f"  median {key} {row[key]['median']} (n={row[key]['count']})")
    else:
        print("Agent reports only. Recheck current sources and permissions before acting.")
        for row in rows:
            print(f"{row['finished']} {row['workflow']} / {row['agent']} / {row['outcome']} "
                  f"({_skills(row)}) — tasks/{row['task']}.md attempt {row['attempt']}")
            if prior := row.get("previous_success"):
                changed = "skill revision changed" if prior["revision_changed"] else "same recorded skills"
                print(f"  earlier success: tasks/{prior['task']}.md attempt {prior['attempt']} ({changed})")
            for key in experience.DETAILS + experience.EFFORT:
                if key in row:
                    print(f"  {key}: {row[key]}")
    return 0
