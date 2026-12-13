"""Work-vault rules and `neumann doctor`."""

from datetime import date
from pathlib import Path

import yaml

from neumann.doctor import run_checks
from neumann.cli import main
from neumann.instructions import BLOCK_END, BLOCK_START, install_instructions
from neumann.lint import lint_vault
from neumann.skills import link_skills
from neumann.vaultgit import init_vault

TODAY = date(2026, 12, 12)


def add_page(vault: Path, page_id: str, sources: list[dict]) -> None:
    fm = {"type": "service", "title": page_id, "summary": "S.", "sources": sources, "generated": {"by": "t", "at": TODAY}}
    body = "".join(f"Claim.[^{s['id']}]\n" for s in sources) + "[[other]]\n"
    (vault / "wiki" / f"{page_id}.md").write_text(f"---\n{yaml.safe_dump(fm)}---\n{body}")


def codes(vault: Path) -> set[tuple[str, str]]:
    return {(i.code, i.page) for i in lint_vault(vault, TODAY, check_git=False)}


def test_a_work_vault_rejects_copies_of_internal_documents(tmp_path):
    vault = init_vault(tmp_path / "w", "work", TODAY)
    (vault / "raw" / "design-doc.md").write_text("copied internal doc")
    add_page(vault, "svc", [{"id": "doc", "resource": "raw/design-doc.md"}])
    assert ("work-raw-copy", "svc") in codes(vault)


def test_a_work_vault_wants_a_revision_on_internal_urls(tmp_path):
    vault = init_vault(tmp_path / "w", "work", TODAY)
    add_page(vault, "svc", [
        {"id": "doc", "resource": "https://docs.internal/design"},
        {"id": "rfc", "resource": "https://docs.internal/rfc", "revision": "v7"},
    ])
    found = [i for i in lint_vault(vault, TODAY, check_git=False) if i.code == "work-url-unversioned"]
    assert [(i.page, i.severity) for i in found] == [("svc", "warning")]
    assert "doc" in found[0].message and "rfc" not in found[0].message


def test_a_personal_vault_allows_both(tmp_path):
    vault = init_vault(tmp_path / "p", "personal", TODAY)
    (vault / "raw" / "talk.md").write_text("public talk")
    add_page(vault, "svc", [{"id": "t", "resource": "raw/talk.md"}, {"id": "u", "resource": "https://example.com"}])
    assert not {c for c, _ in codes(vault)} & {"work-raw-copy", "work-url-unversioned"}


def test_doctor_passes_a_complete_setup(tmp_path):
    vault = init_vault(tmp_path / "v", "personal", TODAY)
    home = tmp_path / "home"
    shared = tmp_path / "shared"
    (shared / "neumann-query").mkdir(parents=True)
    (shared / "neumann-query" / "SKILL.md").write_text("---\nname: neumann-query\ndescription: Use when x.\n---\n")
    (home / ".agents" / "skills").mkdir(parents=True)
    (home / ".codex").mkdir()
    link_skills([shared], [home / ".agents" / "skills"])
    install_instructions([home / ".codex" / "AGENTS.md"])
    results = run_checks(vault, home, shared, TODAY)
    assert [(name, ok) for name, ok, _ in results if not ok] == []


def test_doctor_names_what_is_missing(tmp_path):
    vault = init_vault(tmp_path / "v", "personal", TODAY)
    (vault / ".git" / "hooks" / "pre-commit").unlink()
    home = tmp_path / "home"
    (home / ".agents" / "skills").mkdir(parents=True)
    (home / ".codex").mkdir()
    shared = tmp_path / "shared"
    (shared / "neumann-query").mkdir(parents=True)
    (shared / "neumann-query" / "SKILL.md").write_text("---\nname: neumann-query\ndescription: Use when x.\n---\n")
    failing = {name for name, ok, _ in run_checks(vault, home, shared, TODAY) if not ok}
    assert failing == {"pre-commit hook", "skills linked", "global instructions"}


def test_the_global_block_points_tools_without_skill_support_at_the_skill_files(tmp_path):
    target = tmp_path / "AGENTS.md"
    install_instructions([target])
    assert "~/.agents/skills" in target.read_text()


def test_fresh_tools_can_find_the_deployment_checklist(tmp_path, monkeypatch):
    vault = init_vault(tmp_path / "vault", "work", TODAY)
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".claude").mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    assert main(["skills", "link", "--vault", str(vault)]) == 0
    assert main(["instructions", "install"]) == 0
    assert main(["doctor", "--vault", str(vault)]) == 0
    for folder in (".agents", ".claude"):
        task = home / folder / "skills" / "neumann-task"
        assert "references/deployment.md" in (task / "SKILL.md").read_text()
        assert (task / "references/deployment.md").is_file()


def test_doctor_flags_outdated_instructions_until_reinstalled(tmp_path):
    vault = init_vault(tmp_path / "vault", "work", TODAY)
    target = tmp_path / ".codex" / "AGENTS.md"
    target.parent.mkdir()
    target.write_text(f"{BLOCK_START}\nold wording\n{BLOCK_END}\n")

    def current():
        results = run_checks(vault, tmp_path, tmp_path / "shared", TODAY)
        return next(ok for name, ok, _ in results if name == "global instructions")

    assert not current()
    install_instructions([target])
    assert "deployments" in target.read_text() and current()


def test_check_explicit_profile_without_global_links(tmp_path, monkeypatch, capsys):
    from neumann.skills import skills_source

    vault = init_vault(tmp_path / "vault", "work", TODAY)
    profile = tmp_path / "operator"
    profile.mkdir()
    monkeypatch.setattr(Path, "home", lambda: profile)
    instructions = profile / "SOUL.md"
    install_instructions([instructions])
    args = ["doctor", "--vault", str(vault), "--instructions-file", str(instructions),
            "--external-dir", str(skills_source()), "--external-dir", str(vault / "skills")]
    assert main(args) == 0
    assert "external skills" in capsys.readouterr().out
    assert main(args[:-2]) == 1
    assert main(args + ["--external-dir", str(vault / "drafts")]) == 1
    conflict = vault / "skills" / "neumann-task"
    conflict.mkdir()
    (conflict / "SKILL.md").write_text("conflicting procedure")
    assert main(args) == 1
    assert "duplicate skill names" in capsys.readouterr().out
    assert list(profile.iterdir()) == [instructions]
