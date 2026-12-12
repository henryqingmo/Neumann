"""Freshness signals: is the evidence behind a page still what it was when the page was written?"""

import hashlib
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml

from neumann.freshness import check_freshness
from neumann.lint import lint_vault
from neumann.page import load_page
from neumann.vault import load_config

TODAY = date(2026, 12, 12)
RAW_TEXT = b"talk transcript v1\n"
WRONG_SHA = "0" * 64  # a hash RAW_TEXT does not have


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return out.stdout.strip()


@pytest.fixture
def vault(tmp_path):
    """A vault next to a git repo `code` with two commits: a.py changes, b.py does not."""
    code = tmp_path / "code"
    code.mkdir()
    git(code, "init", "-q")
    git(code, "config", "user.email", "test@example.com")
    git(code, "config", "user.name", "test")
    (code / "a.py").write_text("x = 1\n")
    (code / "b.py").write_text("y = 1\n")
    git(code, "add", ".")
    git(code, "commit", "-qm", "first")
    first = git(code, "rev-parse", "HEAD")
    (code / "a.py").write_text("x = 2\n")
    git(code, "commit", "-qam", "second")

    root = tmp_path / "vault"
    (root / "wiki").mkdir(parents=True)
    (root / "raw").mkdir()
    (root / "raw" / "talk.md").write_bytes(RAW_TEXT)
    (root / "neumann.toml").write_text('[repos]\ncode = "../code"\n')
    return root, first


def signals_for(root: Path, sources: list[dict], **extra) -> list[tuple[str, str | None]]:
    fm = {
        "type": "concept",
        "title": "T",
        "summary": "S",
        "sources": sources,
        "generated": {"by": "test", "at": date(2026, 12, 1)},
        **extra,
    }
    body = "".join(f"Claim.[^{s['id']}]\n" for s in sources)
    path = root / "wiki" / "p.md"
    path.write_text(f"---\n{yaml.safe_dump(fm)}---\n{body}")
    page, issues = load_page(path, root)
    assert issues == []
    return [(s.kind, s.source_id) for s in check_freshness(page, load_config(root), TODAY)]


URL = {"id": "web", "resource": "https://example.com/doc"}


@pytest.mark.parametrize(
    "stale_after, expected",
    [
        (date(2026, 12, 11), [("expired", None)]),
        (date(2026, 12, 12), [("expired", None)]),  # stale when today >= stale_after
        (date(2026, 12, 13), []),
    ],
)
def test_stale_after_date(vault, stale_after, expected):
    root, _ = vault
    assert signals_for(root, [URL], stale_after=stale_after) == expected


def test_url_sources_cannot_be_checked_offline_so_produce_no_signal(vault):
    root, _ = vault
    assert signals_for(root, [URL]) == []


def test_raw_source_with_matching_hash_is_fresh(vault):
    root, _ = vault
    sha = hashlib.sha256(RAW_TEXT).hexdigest()
    assert signals_for(root, [{"id": "talk", "resource": "raw/talk.md", "sha256": sha}]) == []


def test_raw_source_whose_hash_changed(vault):
    root, _ = vault
    assert signals_for(root, [{"id": "talk", "resource": "raw/talk.md", "sha256": WRONG_SHA}]) == [
        ("source-changed", "talk")
    ]


def test_raw_source_without_recorded_hash_only_needs_to_exist(vault):
    root, _ = vault
    assert signals_for(root, [{"id": "talk", "resource": "raw/talk.md"}]) == []


def test_raw_source_that_was_deleted(vault):
    root, _ = vault
    assert signals_for(root, [{"id": "gone", "resource": "raw/gone.md"}]) == [("source-missing", "gone")]


def test_code_changed_since_recorded_commit(vault):
    root, first = vault
    src = {"id": "impl", "resource": "repo://code/a.py#L1-L1", "commit": first}
    assert signals_for(root, [src]) == [("source-changed", "impl")]


def test_code_unchanged_since_recorded_commit(vault):
    root, first = vault
    src = {"id": "impl", "resource": "repo://code/b.py", "commit": first[:7]}  # short SHAs work
    assert signals_for(root, [src]) == []


@pytest.mark.parametrize(
    "resource, commit",
    [
        ("repo://code/a.py", "0000000000000000000000000000000000000000"),  # commit not in repo
        ("repo://code/never.py", None),  # path did not exist at that commit
    ],
)
def test_code_evidence_that_cannot_be_found(vault, resource, commit):
    root, first = vault
    src = {"id": "impl", "resource": resource, "commit": commit or first}
    assert signals_for(root, [src]) == [("source-missing", "impl")]


def test_repo_not_listed_in_neumann_toml(vault):
    root, first = vault
    src = {"id": "impl", "resource": "repo://elsewhere/a.py", "commit": first}
    assert signals_for(root, [src]) == [("repo-unknown", "impl")]


def test_lint_reports_freshness_signals_with_severities(vault):
    root, first = vault
    signals_for(
        root,
        [
            {"id": "impl", "resource": "repo://code/a.py", "commit": first},
            {"id": "gone", "resource": "raw/gone.md"},
        ],
        stale_after=date(2026, 1, 1),
    )
    found = {(i.code, i.severity) for i in lint_vault(root, TODAY) if i.page == "p"}
    assert {
        ("stale-expired", "warning"),
        ("source-changed", "warning"),
        ("source-missing", "error"),
    } <= found
