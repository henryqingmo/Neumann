"""The `neumann` command: what skills and hooks will call."""

import json
from pathlib import Path

from neumann.cli import main

PLANTED = Path(__file__).parent / "fixtures" / "planted"

QUESTION = (
    "---\ntype: question\ntitle: Open question\nsummary: Why?\nsources: []\n"
    "generated: {by: test, at: 2026-12-01}\n---\nWhy does it work?\n"
)
CONCEPT = (
    "---\ntype: concept\ntitle: A concept\nsummary: S.\n"
    "sources:\n  - id: web\n    resource: https://example.com\n"
    "generated: {by: test, at: 2026-12-01}\n---\nA claim.[^web] My guess.^[inferred]\n"
)


def make_vault(tmp_path: Path, **pages: str) -> Path:
    (tmp_path / "wiki").mkdir()
    for name, text in pages.items():
        (tmp_path / "wiki" / f"{name}.md").write_text(text)
    return tmp_path


def test_lint_fails_when_there_are_errors(capsys):
    assert main(["lint", str(PLANTED), "--json"]) == 1
    issues = json.loads(capsys.readouterr().out)
    assert len(issues) == 11
    triples = [(i["code"], i["severity"], i["page"]) for i in issues]
    assert ("wiki-cites-wiki", "error", "cites-wiki") in triples


def test_lint_passes_when_there_are_only_warnings(tmp_path, capsys):
    vault = make_vault(tmp_path, q=QUESTION)  # orphaned and unindexed: warnings only
    assert main(["lint", str(vault)]) == 0
    out = capsys.readouterr().out
    assert "orphan" in out and "0 errors, 2 warnings" in out


def test_read_shows_trust_and_inferred_count_before_the_page(tmp_path, capsys):
    vault = make_vault(tmp_path, c=CONCEPT)
    assert main(["read", str(vault), "c"]) == 0
    out = capsys.readouterr().out
    header, _, body = out.partition("A claim.")
    assert "trust: sourced" in header
    assert "inferred claims: 1" in header
    assert "My guess." in body


def test_read_unknown_page_fails(tmp_path, capsys):
    vault = make_vault(tmp_path, c=CONCEPT)
    assert main(["read", str(vault), "nope"]) == 1
    assert "nope" in capsys.readouterr().err


def test_status_lists_every_page_with_its_trust(tmp_path, capsys):
    vault = make_vault(tmp_path, c=CONCEPT, q=QUESTION)
    assert main(["status", str(vault)]) == 0
    rows = {line.split()[-1]: line.split()[0] for line in capsys.readouterr().out.strip().splitlines()[1:]}
    assert rows == {"c": "sourced", "q": "unsourced"}
