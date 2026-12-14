"""neumann: the Neumann vault command. Any agent tool's skills call it; you run promote and verify yourself.

The vault is --vault, else $NEUMANN_VAULT, else the vault you're inside, else `vault`
in ~/.config/neumann/config.toml.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from neumann.embeddings import EmbeddingError
from neumann.freshness import DependencyGraph, check_freshness
from neumann.gaps import Gap, learning_gaps
from neumann.lint import lint_vault
from neumann.page import load_page
from neumann.retrieval import EDGE_KINDS, embed_sections, rebuild_index, related_pages, search
from neumann.skills import check_skill, default_skill_dirs, link_skills, promote_skill, skills_source
from neumann.trust import derive_trust
from neumann.vault import (
    VaultNotFound,
    draft_files,
    find_page_file,
    load_config,
    page_files,
    resolve_vault,
    user_config,
)
from neumann import dial, experience, experience_cli, learner, mentor_cli
from neumann.doctor import run_checks
from neumann.evals import grade, load_questions, record, render_prompt
from neumann.instructions import default_instruction_files, install_instructions
from neumann.hooks import install_hook, pre_commit_problems
from neumann.tasks import claim_task, finish_task, list_tasks, start_task
from neumann.vaultgit import init_vault
from neumann.workflow import WorkflowError, check_drafts, cite, dependency_pins, promote, verify

SCHEMA = Path(__file__).resolve().parents[2] / "schema" / "page-schema.md"

Confirm = Callable[[str], "bool | None"]


def _limit(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 100:
        raise argparse.ArgumentTypeError("expected 1 to 100")
    return number


def _video_commands(sub, vault):
    video = sub.add_parser("video", parents=[vault], help="queue videos or import reviewed lecture notes",
                           epilog="Existing syntax: neumann video <snapshot> --plan <file|-> [--write]")
    commands = video.add_subparsers(dest="action", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--vault", default=argparse.SUPPRESS, help="vault folder")
    p = commands.add_parser("import", parents=[common], help="preview or write reviewed lecture drafts")
    p.add_argument("bundle", type=Path, help="snapshot directory returned by the video skill")
    p.add_argument("--plan", required=True, help="reviewed JSON plan file, or - for stdin")
    p.add_argument("--write", action="store_true", help="create drafts after validation (default: preview)")

    p = commands.add_parser("login", parents=[common], help="sign in to Bilibili in a dedicated Chrome window (Linux/WSLg)")
    p.add_argument("site", choices=["bilibili"])
    p.add_argument("--status", action="store_true", help="verify sign-in without opening a window")
    p.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)  # Former opt-in, now the default.
    p = commands.add_parser("logout", parents=[common], help="disconnect Neumann and keep the Chrome profile")
    p.add_argument("site", choices=["bilibili"])

    common.add_argument("--json", action="store_true", help="machine-readable queue status")
    for name, help_text in (("add", "queue videos and start background processing"),
                            ("inspect", "discover evidence and wait for an agent plan")):
        p = commands.add_parser(name, parents=[common], help=help_text)
        p.add_argument("sources", nargs="*", help="local files, YouTube or Bilibili links")
        p.add_argument("--file", help="watchlist with one source per line")
        p.add_argument("--refresh", action="store_true", help="prepare new snapshots even when cached")
        p.add_argument("--notes", action="store_true", help="generate one personal note with a single context")
        p.add_argument("--strategy", choices=("auto", "talk", "slides", "screencast", "whiteboard", "visual", "hybrid"))
        p.add_argument("--planner", choices=("agent", "configured"))
        p.add_argument("--understanding", choices=("agent", "configured"))
        p.add_argument("--no-video", action="store_true", help="forbid video probes and video downloads")
        p.add_argument("--resource", action="append", default=[], help="attach a local PDF or text resource")
        p.add_argument("--allow-resources", action="store_true", help="allow discovered PDF and GitHub requests")
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--local", action="store_true", help="local extraction only (default)")
        mode.add_argument("--public", action="store_true", help="allow Gemini for confirmed public YouTube links")
        p.add_argument("--mode", choices=("text", "multimodal", "gemini"), help="explicit fixed preparation mode")
    for name, help_text in (
        ("plan", "read discovery materials or submit an acquisition plan"),
        ("probe", "request bounded samples or an attached document"),
        ("evidence", "read the aligned evidence timeline"),
        ("context", "read the complete context for an interactive agent"),
        ("complete", "submit the agent's structured analysis for validation"),
        ("slides", "show the extracted slide deck and timestamps"),
        ("export", "locate the verified PDF deck"),
    ):
        p = commands.add_parser(name, parents=[common], help=help_text)
        p.add_argument("id", type=int)
        if name in ("plan", "probe", "complete"):
            p.add_argument("--submit", required=name != "plan", help="JSON file or - for standard input")
        if name == "export":
            p.add_argument("--format", choices=("pdf",), default="pdf")
    p = commands.add_parser("events", parents=[common], help="completion and failure notifications")
    p.add_argument("--after", type=int, default=0)
    p.add_argument("--follow", action="store_true", help="stream new notifications until interrupted")
    for name, help_text in (
        ("notes", "read a completed video note"),
        ("chapters", "show the timeline of a completed note"),
        ("ingest", "preview or write drafts from a completed note"),
    ):
        p = commands.add_parser(name, parents=[common], help=help_text)
        p.add_argument("id", type=int)
        if name == "ingest":
            p.add_argument("--write", action="store_true", help="write reviewed drafts, never promote")
    for name in ("search", "ask"):
        p = commands.add_parser(name, parents=[common], help="find timestamped evidence for a question")
        p.add_argument("query")
        p.add_argument("--job", type=int)
        p.add_argument("--limit", type=_limit, default=8)
    commands.add_parser("list", parents=[common], help="show queue order, processing stages and results")
    commands.add_parser("pause", parents=[common], help="finish active attempts and stop taking new jobs")
    commands.add_parser("resume", parents=[common], help="unpause and restart any interrupted work")
    for name, help_text in (
        ("analyze", "generate notes for prepared personal evidence"),
        ("show", "show a job and its snapshot directory"),
        ("retry", "queue a failed job again"),
        ("prioritize", "move a waiting job to the front"),
        ("remove", "remove a non-running job and clean up any temporary work evidence"),
    ):
        commands.add_parser(name, parents=[common], help=help_text).add_argument("id", type=int)


def main(argv: list[str] | None = None, *, confirm: Confirm | None = None) -> int:
    parser = argparse.ArgumentParser(prog="neumann", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    vault = argparse.ArgumentParser(add_help=False)
    vault.add_argument("--vault", help="vault folder (default: see above)")

    p = sub.add_parser("lint", parents=[vault], help="check every wiki page; exit 1 on any error")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("read", parents=[vault], help="print a wiki page after its trust and freshness")
    p.add_argument("page", help="page id (filename without .md)")
    retrieval = argparse.ArgumentParser(parents=[vault], add_help=False)
    retrieval.add_argument("--all", action="store_true", help="include stale, retired and unsourced pages")
    retrieval.add_argument("--json", action="store_true", help="machine-readable results with paths")
    p = sub.add_parser("search", parents=[retrieval], help="search published wiki text or a source pointer")
    p.add_argument("query", nargs="?", help="literal search terms")
    p.add_argument("--hybrid", action="store_true",
                   help="send the query and changed wiki sections to the configured encoder and fuse results")
    p.add_argument("--source", help="exact source resource, such as a document URL")
    p.add_argument("--limit", type=_limit, default=8, help="maximum direct hits (default 8)")
    p.add_argument("--related", type=_limit, default=0, metavar="N", help="append up to N one-hop neighbors")
    p = sub.add_parser("related", parents=[retrieval], help="follow links and typed relationships in the wiki")
    p.add_argument("page")
    p.add_argument("--direction", choices=["in", "out", "both"], default="both")
    p.add_argument("--relation", choices=sorted(EDGE_KINDS))
    p.add_argument("--depth", type=int, choices=[1, 2, 3], default=1)
    p.add_argument("--limit", type=_limit, default=20, help="maximum distinct neighbors (default 20)")
    sub.add_parser("reindex", parents=[vault], help="rebuild the local wiki search index from Markdown")
    sub.add_parser("embed", parents=[vault], help="send missing wiki sections to the configured encoder")
    p = sub.add_parser("deps", parents=[vault], help="show prerequisites and all pages affected by a change")
    p.add_argument("page")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("status", parents=[vault], help="the vault, and the trust of every page")
    p.add_argument("--brief", action="store_true", help="only print the vault path and deployment")
    _video_commands(sub, vault)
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
    p = sub.add_parser("skills", parents=[vault], help="link skills into agent tools; check and promote skill drafts")
    p.add_argument("action", choices=["link", "check", "promote", "paths", "propose"])
    p.add_argument("name", nargs="?", help="skill draft name (check, promote)")
    p.add_argument("--task", help="source task ID for propose")
    p.add_argument("--attempt", type=int, help="successful attempt number for propose")
    p.add_argument("--file", help="complete proposed SKILL.md (file or - for stdin)")
    p.add_argument("--dir", action="append", type=Path, help="skill folder to link into (default: installed tools)")
    p = sub.add_parser("instructions", help="add Neumann's short block to each agent tool's global instructions")
    p.add_argument("action", choices=["install"])
    p.add_argument("--file", action="append", type=Path, help="instructions file (default: those of installed tools)")
    p = sub.add_parser("doctor", parents=[vault], help="check this machine's Neumann setup end to end")
    p.add_argument("--instructions-file", type=Path, help="check this profile's managed instruction block")
    p.add_argument("--external-dir", action="append", type=Path,
                   help="check an external skill path instead of conventional links, repeat for both paths")
    p = sub.add_parser("init", help="create a vault: stores, settings, agent instructions, git and its hook")
    p.add_argument("path", type=Path)
    p.add_argument("--deployment", choices=["personal", "work"], default="personal")
    p = sub.add_parser("hooks", parents=[vault], help="install the vault's git pre-commit hook")
    p.add_argument("action", choices=["install"])
    p = sub.add_parser("hook", parents=[vault], help="run a vault hook (git calls this)")
    p.add_argument("name", choices=["pre-commit"])
    p = sub.add_parser("task", parents=[vault], help="task notes: the Engineer's working memory")
    p.add_argument("action", choices=["start", "claim", "list", "finish"])
    p.add_argument("title", nargs="?", help="title for start, task ID for claim or finish")
    p.add_argument("--blocked", action="store_true", help="finish with an unresolved blocker")
    p.add_argument("--agent", help="owner slug for a tracked start or claim")
    p.add_argument("--workflow", help="comparable task family for a tracked start or claim")
    p.add_argument("--skill", action="append", default=[], help="published skill to pin at start or claim, repeatable")
    p.add_argument("--experience", help="finish with a structured JSON report (file or - for stdin)")
    experience_cli.register(sub, vault, _limit)
    p = sub.add_parser("learn", help="the learner model: cards, graded reviews, misconceptions")
    learn = p.add_subparsers(dest="learn_cmd", required=True)
    q = learn.add_parser("add", parents=[vault], help="add a card for a wiki concept")
    q.add_argument("--concept", required=True, help="wiki page id")
    q.add_argument("--question", required=True)
    q.add_argument("--answer", required=True)
    q.add_argument("--probe-for", help="misconception id this card tests")
    q = learn.add_parser("due", parents=[vault], help="cards due now (questions only)")
    q.add_argument("--limit", type=int, default=10)
    learn.add_parser("stale", parents=[vault], help="cards waiting for a knowledge check")
    q = learn.add_parser("revalidate", parents=[vault], help="YOU checked this card against its current page")
    q.add_argument("card")
    q = learn.add_parser("show", parents=[vault], help="a card, with its answer")
    q.add_argument("card")
    q = learn.add_parser("review", parents=[vault], help="record a graded attempt the user accepted")
    q.add_argument("card")
    q.add_argument("rating", choices=["again", "hard", "good", "easy"])
    q.add_argument("--proposed", choices=["again", "hard", "good", "easy"], help="the rating the agent proposed")
    q.add_argument("--response", help="what the user answered")
    q = learn.add_parser("misconception", parents=[vault], help="record a specific wrong belief")
    q.add_argument("concept")
    q.add_argument("--belief", required=True, help="the wrong belief, in the user's terms")
    q.add_argument("--evidence", required=True, help="what showed it (quote the answer)")
    q.add_argument("--cause", default="", help="suspected missing prerequisite")
    q = learn.add_parser("resolve", parents=[vault], help="close a misconception once its probe is answered right")
    q.add_argument("misconception")
    q = learn.add_parser("suspend", parents=[vault], help="stop showing a bad card")
    q.add_argument("card")
    q = learn.add_parser("gaps", parents=[vault], help="suggest study topics from task notes and recall evidence")
    q.add_argument("--task", help="limit to one task ID from task list")
    q.add_argument("--json", action="store_true")
    learn.add_parser("status", parents=[vault], help="recall per concept, from graded reviews")
    mentor_cli.register(sub, vault)
    p = sub.add_parser("dial", parents=[vault], help="per-topic do / explain / guide setting")
    p.add_argument("topic", nargs="?", help="a wiki page id or a short topic such as debugging")
    p.add_argument("setting", nargs="?", choices=["do", "explain", "guide"])
    p = sub.add_parser("eval", parents=[vault], help="known-answer questions about the vault")
    p.add_argument("action", choices=["questions", "grade"])
    p.add_argument("answers", type=Path, help="the answers YAML file an agent writes")
    p.add_argument("--label", help="run name in evals/results.md, e.g. codex or claude")
    p.add_argument("--record", action="store_true", help="append the score to evals/results.md")

    # Keep the original reviewed import syntax alongside the queue subcommands.
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["video"]:
        _, rest = vault.parse_known_args(argv[1:])
        options = rest[:rest.index("--")] if "--" in rest else rest
        if rest[:1] != ["import"] and any(a.partition("=")[0] == "--plan" for a in options):
            argv = ["video", "import", *argv[1:]]
    args = parser.parse_args(argv)
    if args.command == "schema":
        print(SCHEMA.read_text(encoding="utf-8"), end="")
        return 0
    if args.command == "skills" and args.action != "propose" and any(
        value is not None for value in (args.task, args.attempt, args.file)
    ):
        parser.error("--task, --attempt and --file belong to skills propose")
    if args.command == "skills" and args.action == "link":
        return _skills(args)
    if args.command == "init":
        return _init(args)
    if args.command == "instructions":
        for path, status in install_instructions(args.file or default_instruction_files(Path.home())):
            print(f"{status:9} {path}")
        return 0
    if args.command == "video" and args.action in ("login", "logout"):
        return _video_auth(args)

    try:
        root = resolve_vault(args.vault, env=os.environ, cwd=Path.cwd(), home=Path.home()).resolve()
    except VaultNotFound as exc:
        print(f"neumann: {exc}", file=sys.stderr)
        return 2
    handler = {
        "lint": _lint,
        "read": _read,
        "search": _retrieve,
        "related": _retrieve,
        "reindex": _retrieve,
        "embed": _retrieve,
        "status": _status,
        "deps": _deps,
        "video": _video,
        "check": _check,
        "promote": _promote,
        "verify": _verify,
        "cite": _cite,
        "hooks": _hooks,
        "hook": _hook,
        "task": _task,
        "experience": experience_cli.run,
        "eval": _eval,
        "learn": _learn,
        "dial": _dial,
        "mentor": mentor_cli.run,
        "skills": _skill_drafts,
        "doctor": _doctor,
    }[args.command]
    try:
        return handler(args, root, date.today(), confirm or _ask_human)
    except WorkflowError as exc:
        print(f"neumann: {exc}", file=sys.stderr)
        return 1


def _ask_human(prompt: str) -> bool | None:
    """Require interactive input. A terminal alone cannot authenticate the operator."""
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


def _retrieve(args, root: Path, today: date, confirm) -> int:
    if args.command == "embed":
        print(f"{embed_sections(root, today)} new section embedding(s)")
        return 0
    if args.command == "reindex":
        print(f"{rebuild_index(root, today)} page(s) indexed")
        return 0
    if args.command == "search":
        options = dict(source=args.source, limit=args.limit, related=args.related, include_all=args.all)
        try:
            hits = search(root, today, args.query, hybrid=args.hybrid, **options)
        except EmbeddingError as exc:
            print(f"neumann: {exc}. Using keyword search only.", file=sys.stderr)
            hits = search(root, today, args.query, **options)
    else:
        hits = related_pages(root, today, args.page, direction=args.direction, relation=args.relation,
                             depth=args.depth, limit=args.limit, include_all=args.all)
    if args.json:
        print(json.dumps([{k: v for k, v in asdict(hit).items() if v is not None} for hit in hits],
                         ensure_ascii=False))
        return 0
    if not hits:
        print("No matching pages." if args.all else "No current, sourced matches. Try --all to inspect other pages.")
    for hit in hits:
        print(f"{hit.id} [{hit.type}, {hit.trust.value}] {hit.title}")
        if hit.semantic_rank:
            print(f"  semantic rank {hit.semantic_rank}, cosine {hit.cosine:.3f}"
                  + (f", keyword rank {hit.keyword_rank}" if hit.keyword_rank else ""))
        for edge in hit.path:
            print(f"  {edge.source} --{edge.kind}--> {edge.target}")
        print(f"  {hit.summary}")
        if hit.snippet and hit.snippet not in (hit.id, hit.title, hit.summary):
            print(f"  {hit.snippet}")
    return 0


def _deps(args, root: Path, today: date, confirm) -> int:
    graph = DependencyGraph(load_config(root), today)
    affected = graph.affected(args.page)
    page = graph.page(args.page) if args.page in graph.paths else None
    required = page.depends_on if page else []
    if args.json:
        print(json.dumps({"page": args.page, "exists": page is not None, "depends_on": required, "affected": affected}))
    else:
        print(f"{args.page}{'' if page else ' (missing)'} depends on: {', '.join(required) or 'none'}")
        print(f"{len(affected)} downstream page(s)")
        for key, depth in affected.items():
            print(f"  {key}  ({depth} hop{'s' if depth != 1 else ''})")
    return 0


def _status(args, root: Path, today: date, confirm) -> int:
    config = load_config(root)
    print(f"vault: {root} ({config.deployment or 'deployment not set'})")
    if args.brief:
        return 0
    graph = DependencyGraph(config, today)
    rows = []
    for path in page_files(root):
        page, _ = load_page(path, root)
        if page is None:
            rows.append(("invalid", "-", "-", path.stem))
            continue
        signals = check_freshness(page, config, today, graph=graph)
        rows.append((str(derive_trust(page, signals)), str(page.inferred_count), str(len(signals)), page.id))
    print(f"{'trust':10} {'inferred':>8} {'signals':>7}  page")
    for trust, inferred, signals, page_id in sorted(rows):
        print(f"{trust:10} {inferred:>8} {signals:>7}  {page_id}")
    return 0


def _video_auth(args) -> int:
    # Login belongs to the user and works before vault setup. Respect offline vaults.
    try:
        root = resolve_vault(args.vault, env=os.environ, cwd=Path.cwd(), home=Path.home())
        if load_config(root.resolve()).deployment != "personal":
            print("neumann: video login requires a personal deployment", file=sys.stderr)
            return 1
    except VaultNotFound:
        pass
    except (ValueError, OSError):
        print("neumann: cannot read vault settings", file=sys.stderr)
        return 1
    script = skills_source() / "neumann-video" / "scripts" / "bilibili_auth.py"
    action = "status" if args.action == "login" and args.status else args.action
    try:
        return subprocess.run([sys.executable, str(script), action]).returncode
    except KeyboardInterrupt:
        return 130
    except OSError:
        print("neumann: cannot launch the video skill", file=sys.stderr)
        return 1


def _video(args, root: Path, today: date, confirm) -> int:
    if args.action in ("notes", "chapters", "search", "ingest"):
        from neumann.video_library import job_note, search_notes, suggest
        try:
            if args.action == "ingest":
                result = suggest(root, args.id, today, args.write)
            elif args.action == "chapters":
                _, data, evidence = job_note(root, args.id)
                result = [{"topic": m["topic"], "start": m["start"], "end": m["end"],
                           "url": evidence.link(m["start"])} for m in data["moments"]]
                if not args.json:
                    for chapter in result:
                        print(f"{chapter['start']}s–{chapter['end']}s  {chapter['topic']}  {chapter['url'] or ''}")
                    return 0
            elif args.action == "notes":
                folder, data, _ = job_note(root, args.id)
                if not args.json:
                    print((folder / "note.md").read_text(encoding="utf-8"))
                    return 0
                result = {"path": str(folder / "note.md"), "analysis": data}
            else:
                result = search_notes(root, args.query, args.limit, args.job)
                if not args.json:
                    if not result:
                        print("No matching video evidence.")
                    for item in result:
                        stamp = f"{item['seconds']}s" if item["seconds"] is not None else ""
                        print(f"{item['title']}  {item['kind']}  {stamp}  {item['url'] or item['note']}")
                        print(f"  {item['text']}")
                    return 0
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
            raise WorkflowError(f"cannot read video library: {exc}") from exc
    if args.action != "import":
        # Keep media and provider execution in the portable video skill.
        name = "video_notes.py" if args.action == "ask" else "video_queue.py"
        script = skills_source() / "neumann-video" / "scripts" / name
        try:
            if getattr(args, "submit", None):
                try:
                    raw = sys.stdin.read() if args.submit == "-" else Path(args.submit).read_text(encoding="utf-8")
                    args.submit = json.loads(raw)
                    if not isinstance(args.submit, dict) or not args.submit:
                        raise ValueError
                except (ValueError, OSError):
                    raise WorkflowError("expected a non-empty JSON object for --submit") from None
            if args.action == "events" and args.follow:
                return subprocess.run([sys.executable, str(script), str(root)],
                                      input=json.dumps(vars(args)), encoding="utf-8").returncode
            result = subprocess.run([sys.executable, str(script), str(root)],
                                    input=json.dumps(vars(args)), capture_output=True, encoding="utf-8")
        except KeyboardInterrupt:
            return 130
        except OSError as exc:
            raise WorkflowError(f"cannot launch the video skill: {exc}") from exc
        if result.returncode:
            raise WorkflowError(result.stderr.strip() or "video queue failed")
        print(result.stdout, end="")
        return 0

    from neumann.video import import_video

    try:
        raw = sys.stdin.read() if args.plan == "-" else Path(args.plan).read_text(encoding="utf-8")
        result = import_video(root, args.bundle, json.loads(raw), today, write=args.write)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise WorkflowError(f"cannot import video: {exc}") from exc
    except (KeyError, TypeError, AttributeError) as exc:
        raise WorkflowError("invalid video plan or snapshot structure") from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _check(args, root: Path, today: date, confirm) -> int:
    count, limit = len(draft_files(root)), load_config(root).inbox_max
    print(f"inbox: {count} drafts" + (f" (limit {limit})" if limit is not None else ""))
    over = limit is not None and count > limit
    if over:
        print("neumann: the inbox is over its limit. Review drafts before adding more.", file=sys.stderr)
    results = check_drafts(root, args.drafts or None, today)
    if not results:
        print("no drafts")
    for r in results:
        title = r.page.title if r.page else "(unreadable)"
        print(f"{r.id}  [{r.kind}]  {title}  {'OK' if not r.errors else f'{len(r.errors)} error(s)'}")
        for i in r.issues:
            print(f"  {i.severity:7}  {i.code:19}  {i.message}")
    return 1 if over or any(r.errors for r in results) else 0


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
    reviewed = r.path.read_bytes()
    current = find_page_file(root, r.id)
    if current is not None:
        diff = difflib.unified_diff(
            current.read_text().splitlines(), reviewed.decode("utf-8").splitlines(), "wiki", "draft", lineterm=""
        )
        print("\n".join(diff))
    else:
        print(reviewed.decode("utf-8"))
    pins = dependency_pins(root, r.page, today)
    if pins:
        print("Check these prerequisites before approval: " + ", ".join(pins))
    decision = confirm(f"Promote drafts/{r.id}.md into the wiki?")
    if decision is None:
        return _needs_terminal(f"neumann promote {r.id}")
    if not decision:
        print("Not promoted.")
        return 1
    if not r.path.is_file() or r.path.read_bytes() != reviewed:
        raise WorkflowError("draft changed while awaiting approval; review it again")
    result = promote(root, r.id, today, expected_pins=pins)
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
    reviewed = path.read_bytes()
    page, _ = load_page(path, root)
    signals = check_freshness(page, load_config(root), today) if page else []
    print(f"{args.page}: {page.title if page else '(unreadable)'}")
    for s in signals:
        print(f"  {s.kind}{f' ({s.source_id})' if s.source_id else ''}: {s.message}")
    pins = dependency_pins(root, page, today) if page else {}
    if pins:
        print("Check these prerequisites before approval: " + ", ".join(pins))
    decision = confirm(f"Have you checked every claim in {args.page} against its sources as they are now?")
    if decision is None:
        return _needs_terminal(f"neumann verify {args.page} --as {human}")
    if not decision:
        print("Not verified.")
        return 1
    if not path.is_file() or path.read_bytes() != reviewed:
        raise WorkflowError("page changed while awaiting approval; review it again")
    verify(root, args.page, human, today, expected_pins=pins)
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
    sources = [skills_source()]
    try:
        sources.append(resolve_vault(args.vault, env=os.environ, cwd=Path.cwd(), home=Path.home()).resolve() / "skills")
    except VaultNotFound:
        pass  # no vault configured: link the shared skills only
    for name, target, status in link_skills(sources, targets):
        print(f"{name:20} {target}  {status}")
    return 0


def _init(args) -> int:
    try:
        root = init_vault(args.path.resolve(), args.deployment, date.today())
    except WorkflowError as exc:
        print(f"neumann: {exc}", file=sys.stderr)
        return 1
    print(f"Created a {args.deployment} vault at {root}, committed, with its pre-commit hook.")
    print('Next: set `vault = "..."` in ~/.config/neumann/config.toml (or $NEUMANN_VAULT), then `neumann skills link`.')
    return 0


def _hooks(args, root: Path, today: date, confirm) -> int:
    print(f"Installed {install_hook(root)}")
    return 0


def _hook(args, root: Path, today: date, confirm) -> int:
    problems = pre_commit_problems(root, today)
    for problem in problems:
        print(f"neumann pre-commit: {problem}", file=sys.stderr)
    return 1 if problems else 0


def _task(args, root: Path, today: date, confirm) -> int:
    tracking = args.agent is not None or args.workflow is not None or args.skill
    if tracking and args.action not in ("start", "claim"):
        raise WorkflowError("--agent, --workflow and --skill belong to task start or claim")
    if args.action == "finish":
        if not args.title:
            raise WorkflowError("task finish needs an ID from task list")
        if args.experience is not None and args.blocked:
            raise WorkflowError("set outcome in the experience report instead of using --blocked")
        report = experience_cli.read_report(args.experience) if args.experience is not None else None
        status = finish_task(root, args.title, "blocked" if args.blocked else "done", report=report)
        print(f"{args.title}: {status}")
        # Saving a report shifts the line numbers of evidence in the task body.
        try:
            _print_gaps(learning_gaps(root, datetime.now(timezone.utc), args.title))
        except (WorkflowError, ValueError, OSError, yaml.YAMLError) as exc:
            print(f"Task saved. Study suggestions unavailable: {exc}", file=sys.stderr)
        return 0
    if args.blocked or args.experience is not None:
        raise WorkflowError("--blocked and --experience belong to task finish")
    if args.action == "claim":
        if not args.title:
            raise WorkflowError("task claim needs an ID from task list")
        attempt = claim_task(root, args.title, args.agent, args.workflow, args.skill)
        print(f"{args.title}: {args.agent} attempt {attempt}")
        return 0
    if args.action == "start":
        if not args.title:
            print("neumann: `task start` needs a title", file=sys.stderr)
            return 2
        print(start_task(root, args.title, today, agent=args.agent, workflow=args.workflow, skills=args.skill))
        return 0
    for t in list_tasks(root):
        suffix = ""
        if t.experience:
            suffix = f"  [{t.experience['workflow']}]"
            if current := t.experience.get("current"):
                suffix += f" {current['agent']} attempt {current['attempt']}"
        print(f"{t.status:6} {t.id}  {t.title}{suffix}")
    return 0


def _eval(args, root: Path, today: date, confirm) -> int:
    questions = load_questions(root)
    if args.action == "questions":
        print(render_prompt(questions, args.answers.resolve()), end="")
        return 0
    answers = yaml.safe_load(args.answers.read_text(encoding="utf-8")) or {}
    results = grade(questions, answers)
    for r in results:
        print(f"{'PASS' if r.passed else 'FAIL'}  {r.id}" + ("" if r.passed else f"   missing: {', '.join(r.missing)}"))
    print(f"{sum(r.passed for r in results)}/{len(results)} passed")
    if args.record:
        print(f"Recorded in {record(root, args.label or args.answers.stem, results, today).relative_to(root)}")
    return 0


def _print_gaps(gaps: list[Gap]) -> None:
    print(f"{len(gaps)} study suggestion(s)")
    for gap in gaps:
        print(f"{gap.concept or '(unlinked)'}: {', '.join(gap.reasons)}")
        print(f"  Next: {gap.action}")
        print(f"  Evidence: {', '.join(gap.evidence)}")


def _learn(args, root: Path, today: date, confirm) -> int:
    now = datetime.now(timezone.utc)
    cmd = args.learn_cmd
    if cmd == "add":
        print(learner.add_card(root, args.concept, args.question, args.answer, now, probe_for=args.probe_for))
    elif cmd == "gaps":
        gaps = learning_gaps(root, now, args.task)
        if args.json:
            print(json.dumps([vars(gap) for gap in gaps]))
        else:
            _print_gaps(gaps)
    elif cmd == "due":
        due = learner.due_cards(root, now)
        for card in due[: args.limit]:
            print(f"{card.id}  [{card.concept}]  {card.question}")
        print(f"{len(due)} due" if due else "nothing due")
    elif cmd == "stale":
        stale = learner.stale_cards(root, now)
        for card in stale:
            print(f"{card.id}  [{card.concept}]  {card.question}")
        print(f"{len(stale)} need review")
    elif cmd == "revalidate":
        card = learner.load_card(root, args.card)
        revision = learner.require_revision(root, card.concept, now)
        print(f"{card.id} [{card.concept}]\nQ: {card.question}\nA: {card.answer}")
        decision = confirm(f"Have you checked this question and answer against {card.concept} as it is now?")
        if decision is None:
            return _needs_terminal(f"neumann learn revalidate {card.id}")
        if not decision:
            return 1
        learner.revalidate(root, card, revision, datetime.now(timezone.utc))
        print(f"{card.id}: revalidated")
    elif cmd == "show":
        card = learner.load_card(root, args.card)
        learner.require_current(root, card, now)
        print(f"{card.id} [{card.concept}]{' (suspended)' if card.suspended else ''}")
        print(f"Q: {card.question}\nA: {card.answer}\ndue: {card.due.isoformat()}")
        if card.probe_for:
            print(f"probes misconception: {card.probe_for}")
    elif cmd == "review":
        card = learner.review(root, args.card, args.rating, now, proposed=args.proposed, response=args.response)
        print(f"{card.id}: recorded {args.rating}; next due {card.due.isoformat(timespec='minutes')}")
    elif cmd == "misconception":
        print(learner.add_misconception(root, args.concept, args.belief, args.evidence, args.cause, now))
    elif cmd == "resolve":
        learner.resolve_misconception(root, args.misconception, now)
        print(f"{args.misconception}: resolved")
    elif cmd == "suspend":
        learner.suspend(root, args.card)
        print(f"{args.card}: suspended")
    else:
        print(f"{'concept':28} {'cards':>5} {'reviewed':>8} {'due':>4} {'stale':>5} {'recall':>7} {'lapses':>6} {'open':>4}")
        for s in learner.concept_status(root, now):
            recall = f"{s.recall:.0%}" if s.recall is not None else "-"
            print(f"{s.concept:28} {s.cards:>5} {s.reviewed:>8} {s.due:>4} {s.stale:>5} {recall:>7} {s.lapses:>6} {s.open_misconceptions:>4}")
    return 0


def _skill_drafts(args, root: Path, today: date, confirm) -> int:
    if args.action == "propose":
        if not all((args.name, args.task, args.attempt, args.file)):
            raise WorkflowError("skills propose needs a name, --task, --attempt and --file")
        try:
            text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise WorkflowError("could not read proposed SKILL.md") from exc
        draft = experience.propose(root, list_tasks(root), args.name, args.task, args.attempt, text)
        print(f"Draft for human review: {draft.relative_to(root)}/SKILL.md")
        return 0
    if args.action == "paths":
        print(json.dumps([str(skills_source()), str(root / "skills")]))
        return 0
    drafts = root / "drafts" / "skills"
    if args.action == "check":
        names = [args.name] if args.name else sorted(d.name for d in drafts.iterdir() if d.is_dir()) if drafts.is_dir() else []
        bad = 0
        for name in names:
            problems = check_skill(drafts / name)
            bad += bool(problems)
            print(f"{name}: {'OK' if not problems else '; '.join(problems)}")
        print("no skill drafts" if not names else f"{len(names) - bad}/{len(names)} ready")
        return 1 if bad else 0
    if not args.name:
        print("neumann: `skills promote` needs a skill name", file=sys.stderr)
        return 2
    problems = check_skill(drafts / args.name)
    if problems:
        print(f"neumann: {args.name} isn't ready: " + "; ".join(problems), file=sys.stderr)
        return 1
    print((drafts / args.name / "SKILL.md").read_text(encoding="utf-8"))
    decision = confirm(f"Promote drafts/skills/{args.name} into this vault's skills?")
    if decision is None:
        return _needs_terminal(f"neumann skills promote {args.name}")
    if not decision:
        print("Not promoted.")
        return 1
    print(f"Promoted to {promote_skill(root, args.name, today).relative_to(root)}. Run `neumann skills link` to install it.")
    return 0


def _doctor(args, root: Path, today: date, confirm) -> int:
    results = run_checks(root, Path.home(), skills_source(), today,
                         instructions_file=args.instructions_file, external_dirs=args.external_dir)
    for name, ok, detail in results:
        print(f"{'ok  ' if ok else 'FAIL'}  {name:20} {detail}")
    return 0 if all(ok for _, ok, _ in results) else 1


def _dial(args, root: Path, today: date, confirm) -> int:
    if args.topic is None:
        for topic, setting in dial.list_dial(root).items():
            print(f"{topic}: {setting}")
    elif args.setting is None:
        print(f"{args.topic}: {dial.get_dial(root, args.topic)}")
    else:
        dial.set_dial(root, args.topic, args.setting)
        print(f"{args.topic}: {args.setting}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
