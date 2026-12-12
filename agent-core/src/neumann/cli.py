"""`neumann` command line: lint a vault, read a page with its trust, list page status."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from neumann.freshness import check_freshness
from neumann.lint import lint_vault
from neumann.page import load_page
from neumann.trust import derive_trust
from neumann.vault import find_page_file, load_config, page_files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="neumann", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("lint", help="check every wiki page; exits 1 if any error")
    p.add_argument("vault", nargs="?", default=".")
    p.add_argument("--json", action="store_true", help="machine-readable output")

    p = sub.add_parser("read", help="print a page after its trust and freshness")
    p.add_argument("vault")
    p.add_argument("page", help="page id (filename without .md)")

    p = sub.add_parser("status", help="trust of every page")
    p.add_argument("vault", nargs="?", default=".")

    args = parser.parse_args(argv)
    root = Path(args.vault).resolve()
    today = date.today()
    return {"lint": _lint, "read": _read, "status": _status}[args.command](args, root, today)


def _lint(args, root: Path, today: date) -> int:
    issues = lint_vault(root, today)
    errors = sum(i.severity == "error" for i in issues)
    if args.json:
        print(json.dumps([i.__dict__ for i in issues], indent=2))
    else:
        for i in issues:
            print(f"{i.severity:7}  {i.code:19}  {i.page}: {i.message}")
        print(f"{len(page_files(root))} pages: {errors} errors, {len(issues) - errors} warnings")
    return 1 if errors else 0


def _read(args, root: Path, today: date) -> int:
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


def _status(args, root: Path, today: date) -> int:
    config = load_config(root)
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


if __name__ == "__main__":
    sys.exit(main())
