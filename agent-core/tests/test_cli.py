"""The `neumann` command: what skills (in any agent tool) call."""

import hashlib
import io
import json
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml

from neumann.cli import main
from neumann.vault import VaultNotFound, resolve_vault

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


def make_vault(tmp_path: Path, drafts: dict[str, str] | None = None, **pages: str) -> Path:
    (tmp_path / "wiki").mkdir(parents=True)
    (tmp_path / "drafts").mkdir()
    (tmp_path / "neumann.toml").write_text('deployment = "personal"\n')
    for name, text in pages.items():
        (tmp_path / "wiki" / f"{name}.md").write_text(text)
    for name, text in (drafts or {}).items():
        (tmp_path / "drafts" / f"{name}.md").write_text(text)
    return tmp_path


# --- finding the vault ---------------------------------------------------


def test_vault_flag_beats_everything(tmp_path):
    assert resolve_vault("/flag", env={"NEUMANN_VAULT": "/env"}, cwd=tmp_path, home=tmp_path) == Path("/flag")


def test_env_beats_an_enclosing_vault(tmp_path):
    inside = make_vault(tmp_path / "v") / "wiki"
    assert resolve_vault(None, env={"NEUMANN_VAULT": "/env"}, cwd=inside, home=tmp_path) == Path("/env")


def test_an_enclosing_vault_is_found_from_a_subfolder(tmp_path):
    vault = make_vault(tmp_path / "v")
    assert resolve_vault(None, env={}, cwd=vault / "wiki", home=tmp_path / "home") == vault


def test_the_config_file_names_the_default_vault(tmp_path):
    config = tmp_path / "home" / ".config" / "neumann"
    config.mkdir(parents=True)
    (config / "config.toml").write_text('vault = "/my/vault"\n')
    assert resolve_vault(None, env={}, cwd=tmp_path, home=tmp_path / "home") == Path("/my/vault")


def test_xdg_config_home_moves_the_config_file(tmp_path):
    (tmp_path / "xdg" / "neumann").mkdir(parents=True)
    (tmp_path / "xdg" / "neumann" / "config.toml").write_text('vault = "/xdg/vault"\n')
    env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    assert resolve_vault(None, env=env, cwd=tmp_path, home=tmp_path / "home") == Path("/xdg/vault")


def test_no_vault_anywhere_is_an_error(tmp_path):
    with pytest.raises(VaultNotFound):
        resolve_vault(None, env={}, cwd=tmp_path, home=tmp_path)


# --- lint, read, status --------------------------------------------------


def test_lint_fails_when_there_are_errors(capsys):
    assert main(["lint", "--vault", str(PLANTED), "--json"]) == 1
    issues = json.loads(capsys.readouterr().out)
    assert len(issues) == 13
    assert ("relation-invalid", "bad-relation") in [(i["code"], i["page"]) for i in issues]
    assert ("wiki-cites-wiki", "error", "cites-wiki") in [(i["code"], i["severity"], i["page"]) for i in issues]


def test_lint_passes_when_there_are_only_warnings(tmp_path, capsys):
    vault = make_vault(tmp_path, q=QUESTION)  # orphaned and unindexed: warnings only
    assert main(["lint", "--vault", str(vault)]) == 0
    out = capsys.readouterr().out
    assert "orphan" in out and "0 errors, 2 warnings" in out


def test_read_shows_trust_and_inferred_count_before_the_page(tmp_path, capsys):
    vault = make_vault(tmp_path, c=CONCEPT)
    assert main(["read", "c", "--vault", str(vault)]) == 0
    header, _, body = capsys.readouterr().out.partition("A claim.")
    assert "trust: sourced" in header
    assert "inferred claims: 1" in header
    assert "My guess." in body


def test_read_unknown_page_fails(tmp_path, capsys):
    vault = make_vault(tmp_path, c=CONCEPT)
    assert main(["read", "nope", "--vault", str(vault)]) == 1
    assert "nope" in capsys.readouterr().err


def test_status_names_the_vault_then_lists_every_page_with_its_trust(tmp_path, capsys):
    vault = make_vault(tmp_path, c=CONCEPT, q=QUESTION)
    assert main(["status", "--vault", str(vault)]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert str(vault) in lines[0] and "personal" in lines[0]
    rows = {line.split()[-1]: line.split()[0] for line in lines[2:]}
    assert rows == {"c": "sourced", "q": "unsourced"}


# --- check, promote, verify ----------------------------------------------


def test_check_exits_1_when_a_draft_has_errors(tmp_path, capsys):
    vault = make_vault(tmp_path, drafts={"good": CONCEPT, "bad": QUESTION.replace("title: Open question\n", "")})
    assert main(["check", "--vault", str(vault)]) == 1
    out = capsys.readouterr().out
    assert "bad" in out and "field-missing" in out


def test_promote_refuses_without_a_human_at_a_terminal(tmp_path, capsys, monkeypatch):
    vault = make_vault(tmp_path, drafts={"c": CONCEPT})
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))  # piped "yes" from an agent is not a human
    assert main(["promote", "c", "--vault", str(vault)]) == 2
    assert "terminal" in capsys.readouterr().err
    assert (vault / "drafts" / "c.md").exists() and not (vault / "wiki" / "c.md").exists()


def test_promote_with_confirmation_moves_the_draft(tmp_path):
    vault = make_vault(tmp_path, drafts={"c": CONCEPT})
    assert main(["promote", "c", "--vault", str(vault)], confirm=lambda prompt: True) == 0
    assert (vault / "wiki" / "c.md").exists() and not (vault / "drafts" / "c.md").exists()


def test_promote_declined_changes_nothing(tmp_path):
    vault = make_vault(tmp_path, drafts={"c": CONCEPT})
    assert main(["promote", "c", "--vault", str(vault)], confirm=lambda prompt: False) == 1
    assert (vault / "drafts" / "c.md").exists()


def test_verify_refuses_without_a_human_at_a_terminal(tmp_path, capsys, monkeypatch):
    vault = make_vault(tmp_path, c=CONCEPT)
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert main(["verify", "c", "--as", "henry", "--vault", str(vault)]) == 2
    assert "verified" not in (vault / "wiki" / "c.md").read_text()


# --- cite and schema -----------------------------------------------------


def test_cite_raw_file_includes_its_hash(tmp_path, capsys):
    vault = make_vault(tmp_path)
    (vault / "raw").mkdir()
    (vault / "raw" / "talk.md").write_bytes(b"hello\n")
    assert main(["cite", "raw/talk.md", "--vault", str(vault)]) == 0
    assert yaml.safe_load(capsys.readouterr().out) == [
        {"id": "talk", "resource": "raw/talk.md", "sha256": hashlib.sha256(b"hello\n").hexdigest()}
    ]


def test_cite_code_pins_the_checkout_head(tmp_path, capsys):
    code = tmp_path / "code"
    code.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@e.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(code), *args], check=True)
    (code / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(code), "add", "."], check=True)
    subprocess.run(["git", "-C", str(code), "commit", "-qm", "one"], check=True)
    head = subprocess.run(["git", "-C", str(code), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    vault = make_vault(tmp_path / "v")
    (vault / "neumann.toml").write_text('[repos]\ncode = "../code"\n')

    assert main(["cite", "repo://code/a.py#L1-L1", "--vault", str(vault)]) == 0
    assert yaml.safe_load(capsys.readouterr().out) == [{"id": "a", "resource": "repo://code/a.py#L1-L1", "commit": head}]


def test_cite_url_records_when_it_was_read(tmp_path, capsys):
    vault = make_vault(tmp_path)
    assert main(["cite", "https://example.com/papers/raft.pdf", "--vault", str(vault)]) == 0
    assert yaml.safe_load(capsys.readouterr().out) == [
        {"id": "raft", "resource": "https://example.com/papers/raft.pdf", "accessed": date.today()}
    ]


def test_cite_rejects_a_wiki_page(tmp_path, capsys):
    vault = make_vault(tmp_path, c=CONCEPT)
    assert main(["cite", "wiki/c.md", "--vault", str(vault)]) == 1
    assert "wiki" in capsys.readouterr().err


def test_schema_prints_the_page_contract(capsys):
    assert main(["schema"]) == 0
    assert "# Wiki page schema" in capsys.readouterr().out


def test_promotion_refuses_a_draft_changed_during_confirmation(tmp_path):
    vault = make_vault(tmp_path, drafts={"c": CONCEPT})
    path = vault / "drafts/c.md"

    def change_draft(_):
        path.write_text(CONCEPT + "Additional claim.\n")
        return True

    assert main(["promote", "c", "--vault", str(vault)], confirm=change_draft) == 1
    assert path.exists() and not (vault / "wiki/c.md").exists()
