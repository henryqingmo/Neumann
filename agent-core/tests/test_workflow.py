"""Draft review, promotion into wiki/, and human verification."""

import hashlib
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from neumann.freshness import check_freshness
from neumann.page import Actor, load_page
from neumann.trust import Trust, derive_trust
from neumann.vault import load_config
from neumann.workflow import WorkflowError, append_log, check_drafts, promote, upsert_index, verify

TODAY = date(2026, 12, 12)
INDEX = "# Index\n\n## Concepts\n\n- [[a]] — Old summary.\n- [[b]] — B.\n\n## Decisions\n\n- [[d]] — D.\n"


# --- index and log -------------------------------------------------------


def test_upsert_index_replaces_an_existing_line_in_place():
    assert upsert_index(INDEX, "a", "concept", "New summary.") == INDEX.replace("Old summary.", "New summary.")


def test_upsert_index_appends_to_the_section_for_its_type():
    assert upsert_index(INDEX, "c", "concept", "C.") == (
        "# Index\n\n## Concepts\n\n- [[a]] — Old summary.\n- [[b]] — B.\n- [[c]] — C.\n\n## Decisions\n\n- [[d]] — D.\n"
    )


def test_upsert_index_creates_a_missing_section_at_the_end():
    assert upsert_index(INDEX, "t", "term", "T.") == INDEX + "\n## Terms\n\n- [[t]] — T.\n"


def test_append_log_adds_a_lintable_heading():
    assert append_log("# Log\n", TODAY, "promote", "Title", "Detail.") == (
        "# Log\n\n## [2026-12-12] promote | Title\nDetail.\n"
    )


# --- a vault with drafts ------------------------------------------------


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def page_text(title: str, summary: str, sources: list[dict], body: str, **extra) -> str:
    fm = {
        "type": "concept",
        "title": title,
        "summary": summary,
        "sources": sources,
        "generated": {"by": "test-model", "at": date(2026, 12, 1)},
        **extra,
    }
    return f"---\n{yaml.safe_dump(fm, sort_keys=False)}---\n{body}"


class Vault:
    def __init__(self, root: Path, first_commit: str, head: str):
        self.root, self.first_commit, self.head = root, first_commit, head

    def snapshot(self) -> dict[str, str]:
        return {
            str(p.relative_to(self.root)): p.read_text()
            for folder in ("wiki", "drafts")
            for p in sorted((self.root / folder).rglob("*.md"))
        }


@pytest.fixture
def vault(tmp_path) -> Vault:
    code = tmp_path / "code"
    code.mkdir()
    git(code, "init", "-q")
    git(code, "config", "user.email", "t@example.com")
    git(code, "config", "user.name", "t")
    (code / "a.py").write_text("x = 1\n")
    git(code, "add", ".")
    git(code, "commit", "-qm", "one")
    first = git(code, "rev-parse", "HEAD")
    (code / "a.py").write_text("x = 2\n")
    git(code, "commit", "-qam", "two")
    head = git(code, "rev-parse", "HEAD")

    root = tmp_path / "vault"
    for folder in ("wiki", "drafts", "raw"):
        (root / folder).mkdir(parents=True)
    (root / "neumann.toml").write_text(
        'deployment = "personal"\n[repos]\ncode = "../code"\n[review_days]\ndefault = 180\nservice = 60\n'
    )
    (root / "raw" / "talk.md").write_text("v1\n")
    (root / "wiki" / "index.md").write_text("# Index\n\n## Concepts\n\n- [[existing]] — Old summary.\n")
    (root / "wiki" / "log.md").write_text("# Log\n")

    existing_sources = [
        {"id": "talk", "resource": "raw/talk.md", "sha256": hashlib.sha256(b"v1\n").hexdigest()},
        {"id": "impl", "resource": "repo://code/a.py#L1-L1", "commit": first},
    ]
    existing_body = "A claim.[^talk] Code says so.[^impl]\nSee [[new-page]].\n"
    (root / "wiki" / "existing.md").write_text(page_text("Existing", "Old summary.", existing_sources, existing_body))

    url = [{"id": "web", "resource": "https://example.com/doc"}]
    (root / "drafts" / "new-page.md").write_text(
        page_text("New page", "New page summary.", url, "Claim.[^web] See [[existing]] and [[other-draft]].\n")
    )
    (root / "drafts" / "other-draft.md").write_text(page_text("Other draft", "Other.", url, "Claim.[^web]\n"))
    (root / "drafts" / "existing.md").write_text(page_text("Existing", "New summary.", url, "Rewritten.[^web]\n"))
    (root / "drafts" / "broken.md").write_text(
        "---\ntype: concept\nsummary: No title.\nsources: []\ngenerated: {by: t, at: 2026-12-01}\n---\nHi\n"
    )
    return Vault(root, first, head)


def loaded(path: Path, root: Path):
    page, issues = load_page(path, root)
    assert page is not None, issues
    return page


# --- check ---------------------------------------------------------------


def test_check_says_whether_each_draft_is_new_or_an_update(vault):
    results = {r.id: r for r in check_drafts(vault.root, None, TODAY)}
    assert {i: r.kind for i, r in results.items()} == {
        "broken": "new",
        "existing": "update",
        "new-page": "new",
        "other-draft": "new",
    }


def test_check_reports_draft_errors_but_accepts_links_between_drafts(vault):
    results = {r.id: r for r in check_drafts(vault.root, None, TODAY)}
    assert "field-missing" in [i.code for i in results["broken"].issues]
    assert results["new-page"].issues == []


def test_check_flags_links_to_pages_nobody_has_written(vault):
    url = [{"id": "web", "resource": "https://example.com"}]
    (vault.root / "drafts" / "dangling.md").write_text(page_text("D", "D.", url, "x[^web] [[nowhere]]\n"))
    [result] = check_drafts(vault.root, ["dangling"], TODAY)
    assert [i.code for i in result.issues] == ["link-unresolved"]


# --- promote -------------------------------------------------------------


def test_promote_moves_a_new_draft_into_the_wiki_index_and_log(vault):
    result = promote(vault.root, "new-page", TODAY)

    assert result.kind == "new"
    assert not (vault.root / "drafts" / "new-page.md").exists()
    page = loaded(vault.root / "wiki" / "new-page.md", vault.root)
    assert page.summary == "New page summary."
    index = (vault.root / "wiki" / "index.md").read_text()
    assert index == "# Index\n\n## Concepts\n\n- [[existing]] — Old summary.\n- [[new-page]] — New page summary.\n"
    log = (vault.root / "wiki" / "log.md").read_text()
    assert "## [2026-12-12] promote | New page\n" in log and "[[new-page]]" in log


def test_promote_starts_the_review_clock_from_the_vaults_policy(vault):
    promote(vault.root, "new-page", TODAY)
    page = loaded(vault.root / "wiki" / "new-page.md", vault.root)
    assert page.stale_after == TODAY + timedelta(days=180)


def test_promote_keeps_a_review_date_the_draft_already_has(vault):
    url = [{"id": "web", "resource": "https://example.com"}]
    text = page_text("Dated", "D.", url, "x[^web]\n", stale_after=date(2027, 1, 1))
    (vault.root / "drafts" / "dated.md").write_text(text)
    promote(vault.root, "dated", TODAY)
    assert loaded(vault.root / "wiki" / "dated.md", vault.root).stale_after == date(2027, 1, 1)


def test_promote_an_update_replaces_the_page_and_its_index_line(vault):
    result = promote(vault.root, "existing", TODAY)

    assert result.kind == "update"
    assert "Rewritten." in (vault.root / "wiki" / "existing.md").read_text()
    index = (vault.root / "wiki" / "index.md").read_text()
    assert "- [[existing]] — New summary.\n" in index and "Old summary." not in index


@pytest.mark.parametrize("draft", ["broken", "no-such-draft"])
def test_promote_refuses_and_changes_nothing(vault, draft):
    before = vault.snapshot()
    with pytest.raises(WorkflowError):
        promote(vault.root, draft, TODAY)
    assert vault.snapshot() == before


# --- verify --------------------------------------------------------------


def test_verify_reanchors_changed_sources_and_records_the_human(vault):
    (vault.root / "raw" / "talk.md").write_text("v2\n")
    config = load_config(vault.root)
    path = vault.root / "wiki" / "existing.md"
    assert check_freshness(loaded(path, vault.root), config, TODAY) != []  # both sources moved

    verify(vault.root, "existing", "henry", TODAY)

    page = loaded(path, vault.root)
    assert check_freshness(page, config, TODAY) == []
    assert page.verified[-1] == Actor("human:henry", TODAY, page.revision)
    assert derive_trust(page, []) is Trust.CONFIRMED
    sources = {s.id: s for s in page.sources}
    assert sources["talk"].sha256 == hashlib.sha256(b"v2\n").hexdigest()
    assert sources["impl"].commit == vault.head
    assert "## [2026-12-12] verify | Existing\n" in (vault.root / "wiki" / "log.md").read_text()


def test_verify_keeps_the_body_byte_for_byte(vault):
    path = vault.root / "wiki" / "existing.md"
    body_before = path.read_text().split("\n---\n", 1)[1]
    verify(vault.root, "existing", "henry", TODAY)
    assert path.read_text().split("\n---\n", 1)[1] == body_before


def test_verify_resets_the_review_date_using_the_page_type(vault):
    url = [{"id": "web", "resource": "https://example.com"}]
    text = page_text("Svc", "S.", url, "x[^web]\n", type="service", stale_after=date(2026, 1, 1))
    (vault.root / "wiki" / "svc.md").write_text(text)

    verify(vault.root, "svc", "henry", TODAY)

    page = loaded(vault.root / "wiki" / "svc.md", vault.root)
    assert page.stale_after == TODAY + timedelta(days=60)
    assert page.sources[0].accessed == TODAY  # URLs can't be re-hashed; record when they were re-read


def test_verify_refuses_when_a_source_has_vanished(vault):
    (vault.root / "raw" / "talk.md").unlink()
    before = vault.snapshot()
    with pytest.raises(WorkflowError):
        verify(vault.root, "existing", "henry", TODAY)
    assert vault.snapshot() == before


@pytest.mark.parametrize("name", ["index", "log", "INDEX", "Log"])
def test_special_filenames_are_reserved(vault, name):
    (vault.root / f"drafts/{name}.md").write_bytes((vault.root / "drafts/new-page.md").read_bytes())
    before = vault.snapshot()
    [result] = check_drafts(vault.root, [name], TODAY)
    assert "reserved-id" in {i.code for i in result.errors}
    with pytest.raises(WorkflowError, match="reserved-id"):
        promote(vault.root, name, TODAY)
    assert vault.snapshot() == before


def test_work_checks_reject_raw_sources_before_writing(vault):
    (vault.root / "neumann.toml").write_text('deployment = "work"\n')
    (vault.root / "drafts/new-page.md").write_text(
        page_text("Test", "S.", [{"id": "raw", "resource": "raw/talk.md"}], "Claim.[^raw]\n")
    )
    before = vault.snapshot()
    with pytest.raises(WorkflowError, match="work-raw-copy"):
        promote(vault.root, "new-page", TODAY)
    assert vault.snapshot() == before


@pytest.mark.parametrize("edit", ["claim", "revision", "tags"])
def test_verified_page_update_rechecks_claims_and_evidence(vault, edit):
    root = vault.root
    promote(root, "new-page", TODAY)
    path = verify(root, "new-page", "henry", TODAY)
    old = loaded(path, root)
    text = path.read_text()
    if edit == "claim":
        text = text.replace("Claim.", "Changed.")
    elif edit == "revision":
        text = text.replace("  accessed:", "  revision: v2\n  accessed:")
    else:
        text = text.replace("verified:", "tags: [test]\nverified:")
    (root / "drafts/new-page.md").write_text(text)
    promote(root, "new-page", TODAY)
    updated = loaded(path, root)
    assert updated.verified == old.verified
    assert derive_trust(updated, []) == (Trust.CONFIRMED if edit == "tags" else Trust.SOURCED)
    verify(root, "new-page", "henry", TODAY)
    assert derive_trust(loaded(path, root), []) == Trust.CONFIRMED


def test_promotion_discards_verification_supplied_by_a_new_draft(vault):
    path = vault.root / "drafts/new-page.md"
    path.write_text(path.read_text().replace("title:", "verified: [{by: 'human:test', at: 2026-12-01}]\ntitle:"))
    page = loaded(promote(vault.root, "new-page", TODAY).path, vault.root)
    assert not page.verified
