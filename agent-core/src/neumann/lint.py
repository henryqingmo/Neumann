"""Deterministic vault lint: no model calls, so it can run anywhere, including on work data.

Per-page rules come from page.load_page. This module adds the rules that need the
whole vault: duplicate ids, links, the index, the log and supersession.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from pathlib import Path

from neumann.freshness import DependencyGraph, check_freshness
from neumann.page import Issue, Page, extract_links, load_page
from neumann.vault import VaultConfig, load_config, page_files
from neumann.vaultgit import is_repo, uncommitted_wiki

SEVERITY = {
    "id-duplicate": "error",
    "superseded-missing": "error",
    "link-unresolved": "warning",
    "orphan": "warning",
    "not-in-index": "warning",
    "log-format": "warning",
    "wiki-uncommitted": "error",
    "work-raw-copy": "error",
    "work-url-unversioned": "warning",
    # Freshness signals, see freshness.py
    "stale-expired": "warning",
    "source-changed": "warning",
    "source-missing": "error",
    "repo-unknown": "warning",
    "dependency-stale": "warning",
}
_SIGNAL_CODES = {"expired": "stale-expired"}  # other signal kinds keep their name

LOG_OPERATIONS = ("ingest", "query", "promote", "verify", "supersede", "lint")
_LOG_HEADING = re.compile(rf"^## \[\d{{4}}-\d{{2}}-\d{{2}}\] ({'|'.join(LOG_OPERATIONS)}) \| \S.*$")


def freshness_issues(page: Page, config: VaultConfig, today: date, *,
                     graph: DependencyGraph | None = None, draft: bool = False) -> list[Issue]:
    return [
        Issue(code, "error" if draft and code == "dependency-stale" else SEVERITY[code], page.id, signal.message)
        for signal in check_freshness(page, config, today, graph=graph, refresh=draft)
        for code in [_SIGNAL_CODES.get(signal.kind, signal.kind)]
    ]


def unresolved_link_issue(page: Page, known: set[str]) -> Issue | None:
    unresolved = sorted((page.links | page.relation_targets) - known)
    if not unresolved:
        return None
    targets = ", ".join(f"[[{t}]]" for t in unresolved)
    return Issue("link-unresolved", SEVERITY["link-unresolved"], page.id, f"links to pages not written yet: {targets}")


def lint_vault(root: Path, today: date, check_git: bool = True) -> list[Issue]:
    config = load_config(root)
    graph = DependencyGraph(config, today)
    issues: list[Issue] = []

    def issue(code: str, page: str, message: str) -> None:
        issues.append(Issue(code, SEVERITY[code], page, message))

    files_by_id: dict[str, list[Path]] = defaultdict(list)
    pages: dict[str, Page] = {}
    for path in page_files(root):
        files_by_id[path.stem].append(path)
        page, page_issues = load_page(path, root)
        issues.extend(page_issues)
        if page is not None:
            pages.setdefault(page.id, page)

    for page_id, paths in files_by_id.items():
        if len(paths) > 1:
            where = ", ".join(str(p.relative_to(root)) for p in paths)
            issue("id-duplicate", page_id, f"{len(paths)} pages share this filename ({where}); links are ambiguous")

    known = set(files_by_id) | {name.removesuffix(".md") for name in ("index.md", "log.md")}
    inbound: dict[str, set[str]] = defaultdict(set)
    for page in pages.values():
        for target in (page.links | page.relation_targets | set(page.depends_on)) - {page.id}:
            inbound[target].add(page.id)
        if (unresolved := unresolved_link_issue(page, known)) is not None:
            issues.append(unresolved)
        if page.superseded_by and page.superseded_by not in files_by_id:
            issue("superseded-missing", page.id, f"superseded_by `{page.superseded_by}` is not a page")
        issues.extend(freshness_issues(page, config, today, graph=graph))

    index = root / "wiki" / "index.md"
    indexed = extract_links(index.read_text(encoding="utf-8")) if index.exists() else set()
    for page_id in sorted(pages):
        if not inbound[page_id]:
            issue("orphan", page_id, "no other page links here")
        if page_id not in indexed:
            issue("not-in-index", page_id, "missing from wiki/index.md")

    log = root / "wiki" / "log.md"
    if log.exists():
        bad = [
            line
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.startswith("## ") and not _LOG_HEADING.match(line)
        ]
        if bad:
            issue("log-format", "log", f"headings must be `## [YYYY-MM-DD] op | title`; bad: {bad}")

    if config.deployment == "work":
        issues.extend(work_issues(root, pages.values()))

    if check_git and is_repo(root):
        for path in uncommitted_wiki(root):
            issue(
                "wiki-uncommitted",
                Path(path).stem,
                f"{path} was changed outside `neumann promote`/`verify` (uncommitted). "
                "Put the change in drafts/ instead, or restore it with `git checkout -- " + path + "`",
            )

    return sorted(issues, key=lambda i: (i.page, i.code))


def work_issues(root: Path, pages) -> list[Issue]:
    """A work vault cites internal documents by pointer, never by copy, and wants a version on each."""
    found = []
    for page in pages:
        copies = [s.id for s in page.sources if s.kind == "raw"]
        if copies:
            found.append(Issue("work-raw-copy", SEVERITY["work-raw-copy"], page.id,
                               f"sources {copies} are copies in raw/; a work vault cites internal documents by URL "
                               "with a revision, or code by repo:// at a commit"))
        unversioned = [s.id for s in page.sources if s.kind == "url" and not (s.revision or s.last_modified)]
        if unversioned:
            found.append(Issue("work-url-unversioned", SEVERITY["work-url-unversioned"], page.id,
                               f"URL sources {unversioned} have no revision or last_modified, so a change can't be detected"))
    stray = [p.relative_to(root) for p in (root / "raw").rglob("*") if p.is_file() and p.name != ".gitkeep"] if (root / "raw").is_dir() else []
    if stray:
        found.append(Issue("work-raw-copy", SEVERITY["work-raw-copy"], "raw",
                           f"{len(stray)} file(s) in raw/ ({', '.join(map(str, stray[:3]))}{'…' if len(stray) > 3 else ''}); "
                           "internal documents must not be copied into a work vault"))
    return found
