"""Freshness: is the evidence behind a page still what it was when the page was written?

Runs on every read (`neumann read`) and in lint. Purely local: git and file hashes,
no network and no model. URL sources can't be checked offline, so they rely on
the page's `stale_after` date.
"""

from __future__ import annotations

import hashlib
import subprocess
from collections import defaultdict, deque
from graphlib import CycleError, TopologicalSorter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from neumann.errors import WorkflowError
from neumann.page import Page, Source, load_page
from neumann.vault import VaultConfig, page_files


@dataclass(frozen=True)
class Signal:
    kind: str
    source_id: str | None
    message: str


def check_freshness(page: Page, config: VaultConfig, today: date, *,
                    graph: DependencyGraph | None = None, refresh: bool = False) -> list[Signal]:
    signals = _local_signals(page, config, today)
    if page.depends_on:
        graph = graph or DependencyGraph(config, today)
        try:
            graph.pins(page, refresh=refresh)
        except WorkflowError as exc:
            signals.append(Signal("dependency-stale", None, str(exc)))
    return signals


def _local_signals(page: Page, config: VaultConfig, today: date) -> list[Signal]:
    signals: list[Signal] = []
    if page.stale_after is not None and today >= page.stale_after:
        signals.append(Signal("expired", None, f"stale_after {page.stale_after} has passed"))
    for source in page.sources:
        if source.kind == "raw":
            signals.extend(_check_raw(source, config.root))
        elif source.kind == "repo":
            signals.extend(_check_repo(source, config.repos))
    return signals


def _check_raw(source: Source, root: Path) -> list[Signal]:
    path = root / source.path
    if not path.is_file():
        return [Signal("source-missing", source.id, f"{source.path} no longer exists")]
    if source.sha256 and hashlib.sha256(path.read_bytes()).hexdigest() != source.sha256.lower():
        return [Signal("source-changed", source.id, f"{source.path} changed since the page cited it")]
    return []


def _check_repo(source: Source, repos: dict[str, Path]) -> list[Signal]:
    checkout = repos.get(source.repo)
    if checkout is None:
        return [Signal("repo-unknown", source.id, f"repo `{source.repo}` is not listed in neumann.toml")]
    if not (checkout / ".git").exists():
        return [Signal("source-missing", source.id, f"no git checkout at {checkout}")]
    if not _git_ok(checkout, "cat-file", "-e", f"{source.commit}^{{commit}}"):
        return [Signal("source-missing", source.id, f"commit {source.commit} is not in {source.repo}")]
    if not _git_ok(checkout, "cat-file", "-e", f"{source.commit}:{source.path}"):
        return [Signal("source-missing", source.id, f"{source.path} did not exist at {source.commit}")]
    if not _git_ok(checkout, "diff", "--quiet", source.commit, "HEAD", "--", source.path):
        return [Signal("source-changed", source.id, f"{source.repo}/{source.path} changed since {source.commit}")]
    return []


def _git_ok(checkout: Path, *args: str) -> bool:
    result = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True)
    return result.returncode == 0


class DependencyGraph:
    """One command's view of the vault. Only follow explicit knowledge dependencies."""

    def __init__(self, config: VaultConfig, today: date):
        self.config = config
        self.today = today
        self.paths = defaultdict(list)
        for path in page_files(config.root):
            self.paths[path.stem].append(path)
        self._pages = {}
        self._signals = {}

    def page(self, name: str) -> Page:
        if len(self.paths.get(name, [])) != 1:
            raise WorkflowError(f"{name}: missing or ambiguous wiki page")
        if name not in self._pages:
            page, issues = load_page(self.paths[name][0], self.config.root)
            if page is None or any(i.severity == "error" for i in issues):
                raise WorkflowError(f"{name}: invalid wiki page")
            self._pages[name] = page
        return self._pages[name]

    def pins(self, page: Page, *, refresh: bool = False) -> dict[str, str]:
        """Validate the reachable graph. Only the page being approved may refresh its pins."""
        if not page.depends_on:
            return {}
        pages = {page.id: page}
        pending = deque([page])
        while pending:
            owner = pending.popleft()
            for name in owner.depends_on:
                if name not in pages:
                    try:
                        pages[name] = self.page(name)
                    except WorkflowError as exc:
                        raise WorkflowError(f"{owner.id} depends on {exc}") from exc
                    pending.append(pages[name])
        try:
            order = TopologicalSorter({key: p.depends_on for key, p in pages.items()}).static_order()
            for key in order:
                node = pages[key]
                if key != page.id:
                    if node.status != "stable" or node.superseded_by or not node.sources:
                        raise WorkflowError(f"{key}: dependency is retired, a draft or unsourced")
                    if key not in self._signals:
                        self._signals[key] = _local_signals(node, self.config, self.today)
                    if self._signals[key]:
                        raise WorkflowError(f"{key}: {self._signals[key][0].message}")
                if key != page.id or not refresh:
                    for dep in node.depends_on:
                        if node.dependency_revisions.get(dep) != pages[dep].revision:
                            raise WorkflowError(f"{key} needs review: dependency {dep} changed or has no recorded revision")
        except CycleError as exc:
            raise WorkflowError("dependency cycle: " + " -> ".join(exc.args[1])) from exc
        return {name: pages[name].revision for name in page.depends_on}

    def affected(self, name: str) -> dict[str, int]:
        """Shortest downstream distance, including references to a missing prerequisite."""
        reverse = defaultdict(set)
        for key in self.paths:
            try:
                page = self.page(key)
            except WorkflowError:
                continue  # malformed or ambiguous pages are reported by lint
            for parent in page.depends_on:
                reverse[parent].add(key)
        if name not in self.paths and name not in reverse:
            raise WorkflowError(f"unknown wiki page: {name}")
        distances = {name: 0}
        queue = deque([name])
        while queue:
            key = queue.popleft()
            for child in sorted(reverse[key]):
                if child not in distances:
                    distances[child] = distances[key] + 1
                    queue.append(child)
        del distances[name]
        return distances
