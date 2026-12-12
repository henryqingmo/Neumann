"""Freshness: is the evidence behind a page still what it was when the page was written?

Runs on every read (`neumann read`) and in lint. Purely local: git and file hashes,
no network and no model. URL sources can't be checked offline, so they rely on
the page's `stale_after` date.
"""

from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from neumann.page import Page, Source
from neumann.vault import VaultConfig


@dataclass(frozen=True)
class Signal:
    kind: str  # "expired" | "source-changed" | "source-missing" | "repo-unknown"
    source_id: str | None
    message: str


def check_freshness(page: Page, config: VaultConfig, today: date) -> list[Signal]:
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
