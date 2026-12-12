"""Only explicit prerequisites affect trust. No propagation writes or automatic approvals."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from neumann.cli import main
from neumann.errors import WorkflowError
from neumann.freshness import check_freshness
from neumann.learner import add_card, due_cards, stale_cards
from neumann.lint import lint_vault
from neumann.page import load_page, write_frontmatter
from neumann.trust import Trust, derive_trust
from neumann.vault import load_config
from neumann.vaultgit import init_vault
from neumann.workflow import check_drafts, promote, verify

TODAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, tzinfo=UTC)


def draft(root, name, requires=None, body="Fact.[^s]", **fields):
    fm = dict(type="concept", title=name, summary="Test", generated=dict(by="test", at=TODAY),
              sources=[dict(id="s", resource="https://example.org")])
    if requires is not None:
        fm["depends_on"] = requires
    write_frontmatter(root / "drafts" / f"{name}.md", fm | fields, body + "\n")


def trust(root, name):
    page, issues = load_page(root / "wiki" / f"{name}.md", root)
    assert not issues
    return derive_trust(page, check_freshness(page, load_config(root), TODAY))


@pytest.fixture
def vault(tmp_path):
    for folder in ("wiki", "drafts"):
        (tmp_path / folder).mkdir()
    return tmp_path


def test_chain_updates_in_order_and_old_cards_stay_held(tmp_path, capsys):
    root = init_vault(tmp_path / "v", "personal", TODAY)
    for name, requires in [("timeout", []), ("retry", ["timeout"]), ("checkout", ["retry"])]:
        draft(root, name, requires)
        promote(root, name, TODAY)
        verify(root, name, "test", TODAY)
        assert trust(root, name) is Trust.CONFIRMED
    card = add_card(root, "checkout", "Limit?", "30s", NOW)
    draft(root, "related", body="Related to [[timeout]].[^s]")
    promote(root, "related", TODAY)
    downstream = root / "wiki/checkout.md"
    before = downstream.read_bytes()
    draft(root, "timeout", [], "New timeout.[^s]")
    promote(root, "timeout", TODAY)
    assert downstream.read_bytes() == before
    assert trust(root, "related") is Trust.SOURCED
    assert trust(root, "checkout") is trust(root, "retry") is Trust.STALE
    assert {i.page for i in lint_vault(root, TODAY) if i.code == "dependency-stale"} == {"checkout", "retry"}
    assert not due_cards(root, NOW)
    assert main(["deps", "timeout", "--vault", str(root), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["affected"] == {"retry": 1, "checkout": 2}
    with pytest.raises(WorkflowError, match="retry needs review"):
        verify(root, "checkout", "test", TODAY)
    verify(root, "retry", "test", TODAY)
    assert trust(root, "checkout") is Trust.STALE
    verify(root, "checkout", "test", TODAY)
    assert trust(root, "checkout") is Trust.CONFIRMED
    assert [c.id for c in stale_cards(root, NOW)] == [card]


@pytest.mark.parametrize("requires", ["other", ["a", "a"], ["child"], ["../bad"], ["index"], [None], ["absent"]])
def test_bad_dependency_is_rejected_before_promotion(vault, requires):
    draft(vault, "child", requires)
    assert check_drafts(vault, ["child"], TODAY)[0].errors
    with pytest.raises(WorkflowError):
        promote(vault, "child", TODAY)
    assert not list((vault / "wiki").iterdir())


def test_cycle_via_update_cannot_enter_wiki(vault):
    for name, deps in [("a", []), ("b", ["a"]), ("c", ["b"])]:
        draft(vault, name, deps)
        promote(vault, name, TODAY)
    draft(vault, "a", ["c"])
    with pytest.raises(WorkflowError, match="dependency cycle"):
        promote(vault, "a", TODAY)
    (vault / "drafts/a.md").replace(vault / "wiki/a.md")
    assert trust(vault, "b") is Trust.STALE
    with pytest.raises(WorkflowError, match="dependency cycle"):
        verify(vault, "c", "test", TODAY)


@pytest.mark.parametrize("cause", ["missing", "expired", "retired", "invalid", "ambiguous", "unpinned"])
def test_unusable_dependency_blocks_learning(vault, cause):
    draft(vault, "a")
    a = promote(vault, "a", TODAY).path
    draft(vault, "b", ["a"])
    promote(vault, "b", TODAY)
    if cause == "missing":
        a.unlink()
    elif cause == "invalid":
        a.write_text("broken")
    elif cause == "ambiguous":
        (a.parent / "other").mkdir()
        (a.parent / "other/a.md").write_bytes(a.read_bytes())
    elif cause == "unpinned":
        draft(vault, "b", ["a"])
        (vault / "drafts/b.md").replace(vault / "wiki/b.md")
    else:
        kwargs = dict(status="deprecated") if cause == "retired" else dict(stale_after=TODAY - timedelta(days=1))
        draft(vault, "a", **kwargs)
        promote(vault, "a", TODAY)
    assert trust(vault, "b") is Trust.STALE
    with pytest.raises(WorkflowError):
        add_card(vault, "b", "q", "a", NOW)


def test_changed_dependency_while_user_reviews_is_rejected(vault):
    draft(vault, "a")
    a = promote(vault, "a", TODAY).path
    draft(vault, "b", ["a"])

    def confirm(_):
        a.write_text(a.read_text() + "Changed.[^s]\n")
        return True

    assert main(["promote", "b", "--vault", str(vault)], confirm=confirm) == 1
    assert (vault / "drafts/b.md").exists()


def test_changed_raw_evidence_propagates_even_before_the_page_is_edited(vault):
    import hashlib

    (vault / "raw").mkdir()
    source = vault / "raw/doc.md"
    source.write_text("v1")
    draft(vault, "a", sources=[dict(id="s", resource="raw/doc.md", sha256=hashlib.sha256(b"v1").hexdigest())])
    promote(vault, "a", TODAY)
    for name, deps in [("b", ["a"]), ("c", ["a"]), ("d", ["b", "c"])]:
        draft(vault, name, deps)
        promote(vault, name, TODAY)
    source.write_text("v2")
    assert all(trust(vault, name) is Trust.STALE for name in "abcd")
    with pytest.raises(WorkflowError, match="raw/doc.md"):
        verify(vault, "d", "test", TODAY)
    verify(vault, "a", "test", TODAY)
    verify(vault, "b", "test", TODAY)
    assert trust(vault, "d") is Trust.STALE
    verify(vault, "c", "test", TODAY)
    verify(vault, "d", "test", TODAY)
    assert trust(vault, "d") is Trust.CONFIRMED
