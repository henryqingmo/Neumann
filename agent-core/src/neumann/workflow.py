"""Moving knowledge between stores: draft check, promotion into wiki/, human verification, citations.

promote and verify record a human decision. The CLI only calls them after a person
confirms at a terminal; skills never call them.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse

from neumann.errors import WorkflowError
from neumann.freshness import DependencyGraph
from neumann.lint import freshness_issues, unresolved_link_issue, work_issues
from neumann.page import Issue, Page, load_page, page_revision, read_frontmatter, write_frontmatter
from neumann.vault import SPECIAL_FILES, draft_files, find_page_file, load_config, review_days, slugify
from neumann.vaultgit import vault_change

TYPE_HEADINGS = {
    "term": "Terms",
    "concept": "Concepts",
    "service": "Services",
    "tool": "Tools",
    "procedure": "Procedures",
    "decision": "Decisions",
    "lesson": "Lessons",
    "question": "Questions",
    "source": "Sources",
}
_HUMAN_NAME = re.compile(r"\A[A-Za-z0-9._-]+\Z")




# --- index.md and log.md -------------------------------------------------


def upsert_index(text: str, page_id: str, page_type: str | None, summary: str) -> str:
    """Add or refresh `- [[id]] — summary` under the heading for the page's type."""
    entry = f"- [[{page_id}]] — {summary}"
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"- [[{page_id}]]"):
            lines[i] = entry
            return "\n".join(lines) + "\n"

    heading = f"## {TYPE_HEADINGS.get(page_type or '', 'Other')}"
    if heading not in lines:
        return text.rstrip("\n") + f"\n\n{heading}\n\n{entry}\n"
    start = lines.index(heading) + 1
    end = next((j for j in range(start, len(lines)) if lines[j].startswith("## ")), len(lines))
    last_item = max((j for j in range(start, end) if lines[j].startswith("- ")), default=start)
    lines.insert(last_item + 1, entry)
    return "\n".join(lines) + "\n"


def append_log(text: str, today: date, op: str, title: str, detail: str) -> str:
    return text.rstrip("\n") + f"\n\n## [{today.isoformat()}] {op} | {title}\n{detail}\n"


def _update_special(root: Path, name: str, header: str, change) -> None:
    path = root / "wiki" / name
    text = path.read_text(encoding="utf-8") if path.exists() else f"{header}\n"
    path.write_text(change(text), encoding="utf-8")


# --- check ---------------------------------------------------------------


@dataclass
class DraftResult:
    id: str
    path: Path
    kind: str  # "new" | "update"
    page: Page | None
    issues: list[Issue]

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "error"]


def check_drafts(root: Path, ids: list[str] | None, today: date) -> list[DraftResult]:
    """Validate drafts as they would be once promoted. Links may point at wiki pages or other drafts."""
    config = load_config(root)
    drafts = {p.stem: p for p in draft_files(root)}
    missing = [i for i in ids or [] if i not in drafts]
    if missing:
        raise WorkflowError(f"no draft named {', '.join(missing)} in {root / 'drafts'}")
    graph = DependencyGraph(config, today)
    wiki_ids = set(graph.paths)
    known = wiki_ids | set(drafts) | {"index", "log"}

    results = []
    for draft_id in sorted(ids or drafts):
        path = drafts[draft_id]
        page, issues = load_page(path, root)
        if path.name.casefold() in SPECIAL_FILES:
            issues.append(Issue("reserved-id", "error", draft_id, "index and log are reserved wiki files"))
        if page is not None:
            if config.deployment == "work":
                issues.extend(work_issues(root, [page]))
            issues += freshness_issues(page, config, today, graph=graph, draft=True)
            if (unresolved := unresolved_link_issue(page, known)) is not None:
                issues.append(unresolved)
        kind = "update" if draft_id in wiki_ids else "new"
        results.append(DraftResult(draft_id, path, kind, page, issues))
    return results


# --- promote -------------------------------------------------------------


@dataclass
class Promotion:
    id: str
    kind: str
    path: Path


def dependency_pins(root: Path, page: Page, today: date) -> dict[str, str]:
    if not page.depends_on:
        return {}
    return DependencyGraph(load_config(root), today).pins(page, refresh=True)


def _pin_dependencies(root: Path, page: Page, today: date, fm: dict, expected: dict | None) -> None:
    pins = dependency_pins(root, page, today)
    if expected is not None and pins != expected:
        raise WorkflowError("dependencies changed during confirmation; review again")
    fm.pop("dependency_revisions", None)
    if pins:
        fm["dependency_revisions"] = pins


def promote(root: Path, draft_id: str, today: date, *, expected_pins: dict | None = None) -> Promotion:
    """Move an approved draft into wiki/, start its review clock, and record it in index and log."""
    [result] = check_drafts(root, [draft_id], today)
    if result.page is None or result.errors:
        problems = "; ".join(f"{i.code}: {i.message}" for i in result.errors)
        raise WorkflowError(f"drafts/{draft_id}.md has errors, fix them first: {problems}")

    page = result.page
    fm, body = read_frontmatter(result.path)
    _pin_dependencies(root, page, today, fm, expected_pins)
    days = review_days(load_config(root), page.type)
    if "stale_after" not in fm and days is not None:
        fm["stale_after"] = today + timedelta(days=days)

    target = find_page_file(root, draft_id) or root / "wiki" / f"{draft_id}.md"
    # Only the wiki owns verification history. A revision match determines applicability.
    fm.pop("verified", None)
    if result.kind == "update" and target.exists():
        previous, _ = read_frontmatter(target)
        if previous.get("verified"):
            fm["verified"] = previous["verified"]
    files = [target, root / "wiki/index.md", root / "wiki/log.md", result.path]
    raw = tuple(s.path for s in page.sources if s.kind == "raw")
    with vault_change(root, files, f"promote: {draft_id}", evidence=raw):
        write_frontmatter(target, fm, body)
        result.path.unlink()

        _update_special(root, "index.md", "# Index", lambda t: upsert_index(t, draft_id, page.type, page.summary or ""))
        verb = "New page" if result.kind == "new" else "Updated"
        detail = f"{verb} [[{draft_id}]] from drafts/{draft_id}.md."
        _update_special(root, "log.md", "# Log", lambda t: append_log(t, today, "promote", page.title or draft_id, detail))
    return Promotion(draft_id, result.kind, target)


# --- verify --------------------------------------------------------------


def verify(root: Path, page_id: str, human: str, today: date, *, expected_pins: dict | None = None) -> Path:
    """Record that `human` checked the page against its sources as they are today.

    Re-anchors every source to its current state (hash, commit, access date) so the
    staleness that prompted the check clears, and restarts the page's review clock.
    """
    if not _HUMAN_NAME.match(human):
        raise WorkflowError(f"`{human}` is not a valid name (letters, digits, . _ -)")
    path = find_page_file(root, page_id)
    if path is None:
        raise WorkflowError(f"no single wiki page named `{page_id}`")
    page, issues = load_page(path, root)
    errors = [i for i in issues if i.severity == "error"]
    if page is None or errors:
        raise WorkflowError(f"{page_id} has errors, fix them before verifying: {[i.code for i in errors]}")

    config = load_config(root)
    fm, body = read_frontmatter(path)
    _pin_dependencies(root, page, today, fm, expected_pins)
    entries = {str(e["id"]): e for e in fm.get("sources", [])}
    for source in page.sources:
        entry = entries[source.id]
        if source.kind == "raw":
            file = root / source.path
            if not file.is_file():
                raise WorkflowError(f"source `{source.id}` ({source.path}) is gone; there is nothing to check against")
            entry["sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
        elif source.kind == "repo":
            entry["commit"] = _head_commit(config.repos.get(source.repo), source.id, source.repo, source.path)
        elif source.kind == "url":
            entry["accessed"] = today

    verification = {"by": f"human:{human}", "at": today, "page_revision": page_revision(page_id, fm, body)}
    fm["verified"] = [*(fm.get("verified") or []), verification]
    days = review_days(config, page.type)
    if days is not None:
        fm["stale_after"] = today + timedelta(days=days)
    elif page.stale_after is not None and page.stale_after <= today:
        del fm["stale_after"]  # no review policy for this type, so the confirmation doesn't expire

    with vault_change(root, [path, root / "wiki/log.md"], f"verify: {page_id}"):
        write_frontmatter(path, fm, body)
        detail = f"human:{human} checked [[{page_id}]] against its {len(page.sources)} source(s) as they are today."
        _update_special(root, "log.md", "# Log", lambda t: append_log(t, today, "verify", page.title or page_id, detail))
    return path


def _head_commit(checkout: Path | None, source_id: str, repo: str, path: str) -> str:
    if checkout is None or not (checkout / ".git").exists():
        raise WorkflowError(f"source `{source_id}`: repo `{repo}` has no checkout listed in neumann.toml")
    if _git(checkout, "cat-file", "-e", f"HEAD:{path}") is None:
        raise WorkflowError(f"source `{source_id}`: {path} does not exist at HEAD of {repo}")
    return _git(checkout, "rev-parse", "HEAD")


def _git(checkout: Path, *args: str) -> str | None:
    result = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


# --- cite ----------------------------------------------------------------


def cite(root: Path, resource: str, source_id: str | None, today: date) -> dict:
    """A ready-to-paste `sources:` entry, with the hash or commit filled in from the live source."""
    local = resource.removeprefix("./")
    if "[[" in resource or local.startswith(("wiki/", "drafts/")):
        raise WorkflowError("wiki pages and drafts can't be sources; cite the raw evidence they came from")
    if resource.startswith(("https://", "http://")):
        parsed = urlparse(resource)
        last = Path(parsed.path.rstrip("/")).stem or parsed.netloc
        return {"id": source_id or slugify(last), "resource": resource, "accessed": today}
    if resource.startswith("repo://"):
        m = re.match(r"\Arepo://([^/#]+)/([^#]+)", resource)
        if not m:
            raise WorkflowError("code sources look like repo://<repo>/<path>#L10-L40")
        repo, path = m.group(1), m.group(2)
        sid = source_id or slugify(Path(path).stem)
        commit = _head_commit(load_config(root).repos.get(repo), sid, repo, path)
        return {"id": sid, "resource": resource, "commit": commit}
    if local.startswith("raw/") and ".." not in Path(local).parts:
        file = root / local
        if not file.is_file():
            raise WorkflowError(f"{local} does not exist; save the source there first")
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        return {"id": source_id or slugify(file.stem), "resource": local, "sha256": digest}
    raise WorkflowError("sources are https:// URLs, repo://<repo>/<path> code, or raw/<file> copies")

