"""Derived trust, with the precedence decided on 2026-12-12:
retired > stale > confirmed > sourced > unsourced; only human:<name> verifiers confirm;
a source that couldn't be checked (repo-unknown) counts as stale."""

from datetime import date
from pathlib import Path

import pytest
import yaml

from neumann.freshness import Signal
from neumann.page import load_page
from neumann.trust import Trust, derive_trust


def page_with(tmp_path: Path, **changes):
    fm = {
        "type": "concept",
        "title": "T",
        "summary": "S",
        "sources": [{"id": "web", "resource": "https://example.com"}],
        "generated": {"by": "claude-opus-5-5", "at": date(2026, 12, 1)},
        **changes,
    }
    body = "Claim.[^web]\n" if fm["sources"] else "Why?\n"
    (tmp_path / "wiki").mkdir(exist_ok=True)
    path = tmp_path / "wiki" / "p.md"
    path.write_text(f"---\n{yaml.safe_dump(fm)}---\n{body}")
    page, issues = load_page(path, tmp_path)
    assert issues == []
    return page


def test_cited_but_unconfirmed_page_is_sourced(tmp_path):
    assert derive_trust(page_with(tmp_path), []) is Trust.SOURCED


def test_open_question_without_sources_is_unsourced(tmp_path):
    assert derive_trust(page_with(tmp_path, type="question", sources=[]), []) is Trust.UNSOURCED


def test_page_a_human_verified_is_confirmed(tmp_path):
    revision = page_with(tmp_path).revision
    page = page_with(tmp_path, verified=[{"by": "human:henry", "at": date(2026, 12, 2), "page_revision": revision}])
    assert derive_trust(page, []) is Trust.CONFIRMED


def test_legacy_verification_needs_a_fresh_check(tmp_path):
    page = page_with(tmp_path, verified=[{"by": "human:henry", "at": date(2026, 12, 2)}])
    assert derive_trust(page, []) is Trust.SOURCED


STALE_KINDS = ["expired", "source-changed", "source-missing", "repo-unknown"]
HUMAN = [{"by": "human:henry", "at": date(2026, 12, 2)}]


@pytest.mark.parametrize("kind", STALE_KINDS)
def test_unconfirmed_page_with_a_staleness_signal_is_stale(tmp_path, kind):
    assert derive_trust(page_with(tmp_path), [Signal(kind, None, "")]) is Trust.STALE


@pytest.mark.parametrize("kind", STALE_KINDS)
def test_human_confirmation_does_not_survive_a_staleness_signal(tmp_path, kind):
    # Rule 1: the confirmation covered the evidence as it was; once it moves, the page is stale.
    revision = page_with(tmp_path).revision
    page = page_with(tmp_path, verified=[dict(HUMAN[0], page_revision=revision)])
    assert derive_trust(page, [Signal(kind, "web", "")]) is Trust.STALE


def test_machine_verifier_does_not_confirm(tmp_path):
    # Rule 2: only a human:<name> verifier makes a page confirmed.
    page = page_with(tmp_path, verified=[{"by": "process:lint", "at": date(2026, 12, 2)}])
    assert derive_trust(page, []) is Trust.SOURCED


@pytest.mark.parametrize(
    "changes",
    [
        {"superseded_by": "newer-page"},
        {"status": "deprecated"},
        {"superseded_by": "newer-page", "verified": HUMAN},
    ],
)
def test_retired_beats_stale_and_confirmed(tmp_path, changes):
    # Rule 3: a replaced or deprecated page is retired, even if its evidence also moved.
    page = page_with(tmp_path, **changes)
    assert derive_trust(page, [Signal("expired", None, "")]) is Trust.RETIRED
    assert derive_trust(page, []) is Trust.RETIRED
