"""neumann: the Neumann vault command. Any agent tool's skills call it; you run promote and verify yourself.

The vault is --vault, else $NEUMANN_VAULT, else the vault you're inside, else `vault`
in ~/.config/neumann/config.toml.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path

import yaml

from neumann.freshness import check_freshness
from neumann.lint import lint_vault
from neumann.page import load_page
from neumann.skills import default_skill_dirs, link_skills, skills_source
from neumann.trust import derive_trust
from neumann.vault import VaultNotFound, find_page_file, load_config, page_files, resolve_vault, user_config
from neumann.workflow import WorkflowError, check_drafts, cite, promote, verify

SCHEMA = Path(__file__).resolve().parents[2] / "schema" / "page-schema.md"

Confirm = Callable[[str], "bool | None"]


def main(argv: list[str] | None = None, *, confirm: Confirm | None = None) -> int:
    parser = argparse.ArgumentParser(prog="neumann", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    vault = argparse.ArgumentParser(add_help=False)
    vault.add_argument("--vault", help="vault folder (default: see above)")

    p = sub.add_parser("lint", parents=[vault], help="check every wiki page; exit 1 on any error")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("read", parents=[vault], help="print a wiki page after its trust and freshness")
    p.add_argument("page", help="page id (filename without .md)")
    sub.add_parser("status", parents=[vault], help="the vault, and the trust of every page")
    p = sub.add_parser("check", parents=[vault], help="validate drafts as they would be once promoted")
    p.add_argument("drafts", nargs="*", help="draft ids (default: all)")
    p = sub.add_parser("promote", parents=[vault], help="YOU approve a draft into wiki/ (asks at a terminal)")
    p.add_argument("draft")
    p = sub.add_parser("verify", parents=[vault], help="YOU confirm a page against its sources (asks at a terminal)")
    p.add_argument("page")
    p.add_argument("--as", dest="human", help="your name, recorded as human:<name> (default: `human` in config)")
    p = sub.add_parser("cite", parents=[vault], help="print a sources: entry for a URL, raw/ file or repo:// code")
    p.add_argument("resource")
    p.add_argument("--id", help="source id (default: derived from the resource)")
    sub.add_parser("schema", help="print the wiki page schema")
    p = sub.add_parser("skills", help="install agent-core skills into agent tools")
    p.add_argument("action", choices=["link"])
    p.add_argument("--dir", action="append", type=Path, help="skill folder to link into (default: those that exist)")

    args = parser.parse_args(argv)
    if args.command == "schema":
        print(SCHEMA.read_text(encoding="utf-8"), end="")
        return 0
    if args.command == "skills":
        return _skills(args)

    try:
        root = resolve_vault(args.vault, env=os.environ, cwd=Path.cwd(), home=Path.home()).resolve()
    except VaultNotFound as exc:
        print(f"neumann: {exc}", file=sys.stderr)
        return 2
    handler = {
        "lint": _lint,
        "read": _read,
        "status": _status,
        "check": _check,
        "promote": _promote,
        "verify": _verify,
        "cite": _cite,
    }[args.command]
    try:
        return handler(args, root, date.today(), confirm or _ask_human)
    except WorkflowError as exc:
        print(f"neumann: {exc}", file=sys.stderr)
        return 1


def _ask_human(prompt: str) -> bool | None:
    """None when no person is at a terminal: piped or agent-run input can't approve anything."""
    if not sys.stdin.isatty():
        return None
    return input(f"{prompt} [y/N] ").strip().lower() in {"y", "yes"}


def _needs_terminal(command: str) -> int:
    print(
        f"neumann: this records your own decision, so run it yourself in a terminal:\n  {command}",
        file=sys.stderr,
    )
    return 2


def _lint(args, root: Path, today: date, confirm) -> int:
    issues = lint_vault(root, today)
    errors = sum(i.severity == "error" for i in issues)
    if args.json:
        print(json.dumps([i.__dict__ for i in issues], indent=2))
    else:
        for i in issues:
            print(f"{i.severity:7}  {i.code:19}  {i.page}: {i.message}")
        print(f"{len(page_files(root))} pages: {errors} errors, {len(issues) - errors} warnings")
    return 1 if errors else 0


def _read(args, root: Path, today: date, confirm) -> int:
    path = find_page_file(root, args.page)
    if path is None:
        print(f"no single page `{args.page}` under {root / 'wiki'}", file=sys.stderr)
        return 1
    page, issues = load_page(path, root)
    if page is None:
        for i in issues:
            print(f"{i.severity}: {i.code}: {i.message}", file=sys.stderr)
        return 1
    signals = check_freshness(page, load_config(root), today)
    print(f"trust: {derive_trust(page, signals)} | inferred claims: {page.inferred_count}")
    for s in signals:
        print(f"  {s.kind}{f' ({s.source_id})' if s.source_id else ''}: {s.message}")
    for i in issues:
        print(f"  {i.severity}: {i.code}: {i.message}")
    print("-" * 60)
    print(path.read_text(encoding="utf-8"), end="")
    return 0


def _status(args, root: Path, today: date, confirm) -> int:
    config = load_config(root)
    print(f"vault: {root} ({config.deployment or 'deployment not set'})")
    rows = []
    for path in page_files(root):
        page, _ = load_page(path, root)
        if page is None:
            rows.append(("invalid", "-", "-", path.stem))
            continue
        signals = check_freshness(page, config, today)
        rows.append((str(derive_trust(page, signals)), str(page.inferred_count), str(len(signals)), page.id))
    print(f"{'trust':10} {'inferred':>8} {'signals':>7}  page")
    for trust, inferred, signals, page_id in sorted(rows):
        print(f"{trust:10} {inferred:>8} {signals:>7}  {page_id}")
    return 0


def _check(args, root: Path, today: date, confirm) -> int:
    results = check_drafts(root, args.drafts or None, today)
    if not results:
        print("no drafts")
    for r in results:
        title = r.page.title if r.page else "(unreadable)"
        print(f"{r.id}  [{r.kind}]  {title}  {'OK' if not r.errors else f'{len(r.errors)} error(s)'}")
        for i in r.issues:
            print(f"  {i.severity:7}  {i.code:19}  {i.message}")
    return 1 if any(r.errors for r in results) else 0


def _promote(args, root: Path, today: date, confirm) -> int:
    [r] = check_drafts(root, [args.draft], today)
    if r.errors or r.page is None:
        for i in r.errors:
            print(f"error: {i.code}: {i.message}", file=sys.stderr)
        return 1
    print(f"{r.id} [{r.kind}]: {r.page.title}")
    print(f"  {len(r.page.sources)} source(s), {r.page.inferred_count} inferred claim(s)")
    for i in r.issues:
        print(f"  {i.severity}: {i.code}: {i.message}")
    current = find_page_file(root, r.id)
    if current is not None:
        diff = difflib.unified_diff(
            current.read_text().splitlines(), r.path.read_text().splitlines(), "wiki", "draft", lineterm=""
        )
        print("\n".join(diff))
    decision = confirm(f"Promote drafts/{r.id}.md into the wiki?")
    if decision is None:
        return _needs_terminal(f"neumann promote {r.id}")
    if not decision:
        print("Not promoted.")
        return 1
    result = promote(root, r.id, today)
    print(f"Promoted to {result.path.relative_to(root)} ({result.kind}); index and log updated.")
    return 0


def _verify(args, root: Path, today: date, confirm) -> int:
    human = args.human or user_config(os.environ, Path.home()).get("human")
    if not human:
        print("neumann: pass --as <your name>, or set `human = \"...\"` in ~/.config/neumann/config.toml", file=sys.stderr)
        return 2
    path = find_page_file(root, args.page)
    if path is None:
        print(f"no single page `{args.page}` under {root / 'wiki'}", file=sys.stderr)
        return 1
    page, _ = load_page(path, root)
    signals = check_freshness(page, load_config(root), today) if page else []
    print(f"{args.page}: {page.title if page else '(unreadable)'}")
    for s in signals:
        print(f"  {s.kind}{f' ({s.source_id})' if s.source_id else ''}: {s.message}")
    decision = confirm(f"Have you checked every claim in {args.page} against its sources as they are now?")
    if decision is None:
        return _needs_terminal(f"neumann verify {args.page} --as {human}")
    if not decision:
        print("Not verified.")
        return 1
    verify(root, args.page, human, today)
    print(f"Recorded human:{human} on {args.page}; sources re-anchored, review date reset, log updated.")
    return 0


def _cite(args, root: Path, today: date, confirm) -> int:
    print(yaml.safe_dump([cite(root, args.resource, args.id, today)], sort_keys=False), end="")
    return 0


def _skills(args) -> int:
    targets = args.dir or default_skill_dirs(Path.home())
    if not targets:
        print("neumann: no skill folders found; pass --dir", file=sys.stderr)
        return 2
    for name, target, status in link_skills(skills_source(), targets):
        print(f"{name:20} {target}  {status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
