"""Vault-wide lint over tests/fixtures/planted: every planted violation, and nothing else."""

from datetime import date
from pathlib import Path

from neumann.lint import lint_vault

PLANTED = Path(__file__).parent / "fixtures" / "planted"
TODAY = date(2026, 12, 12)


def test_planted_vault_reports_exactly_the_planted_violations():
    found = {(i.code, i.page, i.severity) for i in lint_vault(PLANTED, TODAY)}

    assert found == {
        ("frontmatter-missing", "missing-frontmatter", "error"),
        ("wiki-cites-wiki", "cites-wiki", "error"),
        ("citation-unknown", "unknown-citation", "error"),
        ("source-unused", "unused-source", "warning"),
        ("no-sources", "missing-sources", "error"),
        ("link-unresolved", "broken-link", "warning"),
        ("orphan", "orphaned", "warning"),
        ("not-in-index", "unindexed", "warning"),
        ("superseded-missing", "superseded-dangling", "error"),
        ("id-duplicate", "dup", "error"),
        ("log-format", "log", "warning"),
        ("dependency-stale", "missing-dependency", "warning"),
        ("relation-invalid", "bad-relation", "error"),
    }


def test_each_violation_is_reported_once():
    issues = lint_vault(PLANTED, TODAY)
    keys = [(i.code, i.page) for i in issues]
    assert len(keys) == len(set(keys))


def test_vault_without_index_or_log_lints_cleanly_apart_from_the_index(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "solo.md").write_text(
        "---\ntype: question\ntitle: Solo\nsummary: An open question.\nsources: []\n"
        "generated: {by: test, at: 2026-12-01}\n---\nWhy?\n"
    )
    found = {(i.code, i.page) for i in lint_vault(tmp_path, TODAY)}
    # A lone page has no inbound links, and there is no index to list it.
    assert found == {("orphan", "solo"), ("not-in-index", "solo")}
