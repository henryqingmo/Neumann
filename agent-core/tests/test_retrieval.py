"""The Markdown remains authoritative, including on a warm SQLite index."""

import json
from datetime import date, timedelta

import pytest

from neumann.cli import main
from neumann.errors import WorkflowError
from neumann.lint import lint_vault
from neumann.page import write_frontmatter
from neumann.retrieval import rebuild_index, related_pages, search
from neumann.vaultgit import init_vault, run_git
from neumann.workflow import check_drafts, promote, verify

TODAY = date(2026, 12, 13)


@pytest.fixture
def vault(tmp_path):
    for folder in ("wiki", "drafts"):
        (tmp_path / folder).mkdir()
    return tmp_path


def draft(root, name, body="Some fact.[^s]", **fields):
    fm = dict(type="service", title=name.title(), summary="A page.", generated=dict(by="test", at=TODAY),
              sources=[dict(id="s", resource=f"https://example.org/{name}", revision="v1")])
    write_frontmatter(root / f"drafts/{name}.md", fm | fields, body + "\n")


def add(root, name, *args, **kwargs):
    draft(root, name, *args, **kwargs)
    return promote(root, name, TODAY).path


def ids(hits):
    return [hit.id for hit in hits]


@pytest.mark.parametrize("bad", [
    None, ["calls"], {"uses": ["a"]}, {"calls": "a"}, {"requires": []}, {"owned_by": ["index"]},
    {"calls": ["a", "a"]}, {"calls": [1]}, {"calls": ["self"]}, {"calls": ["[[a]]"]},
    {"deployed_via": ["../a"]}, {"affected_by": ["a.md"]}, {"implemented_by": [" a"]},
])
def test_invalid_relationships_stop_promotion(vault, bad):
    draft(vault, "self", relations=bad)
    assert {i.code for i in check_drafts(vault, None, TODAY)[0].errors} == {"relation-invalid"}
    with pytest.raises(WorkflowError, match="relation-invalid"):
        promote(vault, "self", TODAY)


def test_relationships_handle_drafts_and_do_not_pin_target_content(vault):
    draft(vault, "checkout", relations={"calls": ["billing"]})
    assert "link-unresolved" in {i.code for i in check_drafts(vault, None, TODAY)[0].issues}
    draft(vault, "billing", relations={"calls": ["checkout"]})
    assert not any(i.issues for i in check_drafts(vault, None, TODAY))
    for name in ("checkout", "billing"):
        promote(vault, name, TODAY)
    assert not lint_vault(vault, TODAY)
    verify(vault, "checkout", "j", TODAY)
    add(vault, "billing", "Revised.[^s]")
    assert search(vault, TODAY, "checkout")[0].trust == "confirmed"
    add(vault, "checkout", relations={"requires": ["billing"]})
    assert search(vault, TODAY, "checkout")[0].trust == "sourced"


def test_rank_exact_id_before_prose_and_keep_identifier_queries_literal(vault):
    add(vault, "a", "checkout-api checkout-api checkout-api. GetRoomInfo and retry_limit.[^s]")
    add(vault, "checkout-api", title="Storefront", tags=["staging"])
    assert ids(search(vault, TODAY, "CHECKOUT-api")) == ["checkout-api", "a"]
    assert ids(search(vault, TODAY, "staging")) == ["checkout-api"]
    assert ids(search(vault, TODAY, "getroominfo")) == ["a"]
    assert ids(search(vault, TODAY, 'retry_limit" ) OR *')) == ["a"]
    assert ids(search(vault, TODAY, "checkout", limit=1)) == ["checkout-api"]
    with pytest.raises(WorkflowError, match="search terms"):
        search(vault, TODAY, '"()#:*')


def test_chinese_phrase_inside_a_sentence_without_spaces(vault):
    add(vault, "build", "上线前请检查构建版本号。[^s]")
    add(vault, "other", "先构建再验证版本。[^s]")
    [hit] = search(vault, TODAY, "构建版本")
    assert hit.id == "build" and "构建版本" in hit.snippet


def test_graph_returns_directed_shortest_paths_even_in_cycles(vault):
    add(vault, "billing", relations={"calls": ["store"]})
    add(vault, "checkout", "Uses [[billing]].[^s]", relations={"calls": ["billing"]})
    add(vault, "store", relations={"calls": ["checkout"]})
    add(vault, "extra", relations={"requires": ["billing"]})
    results = related_pages(vault, TODAY, "billing", direction="in", relation="calls", depth=3)
    assert ids(results) == ["checkout", "store"]
    assert [(e.source, e.kind, e.target) for e in results[1].path] == [
        ("checkout", "calls", "billing"), ("store", "calls", "checkout")]
    assert ids(related_pages(vault, TODAY, "checkout", direction="out")) == ["billing"]
    assert ids(related_pages(vault, TODAY, "billing", direction="in", relation="links")) == ["checkout"]
    with pytest.raises(WorkflowError, match="unknown"):
        related_pages(vault, TODAY, "missing")


def test_search_preserves_direct_hits_and_deduplicates_related_pages(vault):
    add(vault, "a", "UniqueTerm.[^s]", relations={"calls": ["b", "c"]})
    add(vault, "b", "UniqueTerm.[^s]", relations={"calls": ["a", "c"]})
    add(vault, "c")
    add(vault, "d", relations={"calls": ["b"]})
    hits = search(vault, TODAY, "UniqueTerm", related=1)
    assert ids(hits) == ["a", "b", "c"]
    assert not hits[0].path and not hits[1].path
    assert hits[2].path[0].source == "a"


def test_recheck_dependency_trust_and_do_not_cross_stale_bridges(vault):
    add(vault, "start", relations={"calls": ["bridge"]})
    add(vault, "prereq")
    add(vault, "bridge", depends_on=["prereq"], relations={"calls": ["end"]})
    add(vault, "end")
    assert ids(related_pages(vault, TODAY, "bridge", relation="depends_on")) == ["prereq"]
    add(vault, "prereq", "Updated.[^s]")
    assert not related_pages(vault, TODAY, "start", depth=2)
    assert not search(vault, TODAY, "bridge")
    assert search(vault, TODAY, "bridge", include_all=True)[0].trust == "stale"
    with pytest.raises(WorkflowError, match="--all"):
        related_pages(vault, TODAY, "bridge")


def test_published_only_and_look_up_shared_source(vault):
    sources = [{"id": "s", "resource": "https://example.org/doc", "revision": "7"}]
    add(vault, "stable", sources=sources)
    add(vault, "old", sources=sources, superseded_by="stable")
    add(vault, "unknown", "Unanswered?", type="question", sources=[])
    draft(vault, "inbox", "PrivateTerm.[^s]")
    draft(vault, "hidden", "PrivateTerm.[^s]", status="draft")
    (vault / "drafts/hidden.md").rename(vault / "wiki/hidden.md")
    for folder in ("tasks", "learner", "raw", "skills"):
        (vault / folder).mkdir()
        (vault / folder / "private.md").write_text("PrivateTerm")
    assert not search(vault, TODAY, "PrivateTerm", include_all=True)
    assert not search(vault, TODAY, "Unanswered")
    assert search(vault, TODAY, "Unanswered", include_all=True)[0].trust == "unsourced"
    assert ids(search(vault, TODAY, None, source="https://example.org/doc")) == ["stable"]
    assert ids(search(vault, TODAY, None, source="https://example.org/doc", include_all=True)) == ["old", "stable"]
    assert not search(vault, TODAY, "stable", source="https://example.org/missing")
    assert ids(related_pages(vault, TODAY, "stable", relation="superseded_by", include_all=True)) == ["old"]


def test_incremental_cache_reconciles_content_edges_deletion_and_expiry(tmp_path):
    root = init_vault(tmp_path / "v", "work", TODAY)
    target = add(root, "target", stale_after=TODAY + timedelta(days=1))
    add(root, "order", "FirstTerm.[^s]", relations={"calls": ["target"]})
    assert ids(search(root, TODAY, "FirstTerm", related=2)) == ["order", "target"]
    cache = root / ".git/neumann/search.sqlite3"
    assert cache.is_file()
    assert not run_git(root, "status", "--porcelain")
    assert not search(root, TODAY + timedelta(days=1), "target")
    add(root, "order", "NewTerm.[^s]")
    assert not search(root, TODAY, "FirstTerm")
    assert not related_pages(root, TODAY, "target")
    assert ids(search(root, TODAY, "NewTerm")) == ["order"]
    target.unlink()
    with pytest.raises(WorkflowError, match="uncommitted wiki"):
        search(root, TODAY, "target")
    with (root / "wiki/log.md").open("a") as log:
        log.write("\n## [2026-12-13] supersede | Remove target\nRemoved [[target]].\n")
    run_git(root, "commit", "-qm", "Remove target", "--", "wiki/target.md", "wiki/log.md")
    assert not search(root, TODAY, "target")
    cache.unlink()
    assert ids(search(root, TODAY, "NewTerm")) == ["order"]
    assert rebuild_index(root, TODAY) == 1


def test_cli_discovery_and_error_handling(vault, capsys):
    add(vault, "a", relations={"deployed_via": ["b"]})
    add(vault, "b", summary="Releases")
    args = ["--vault", str(vault)]
    assert main(["status", "--brief", *args]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1
    assert main(["search", "a", "--related", "1", "--json", *args]) == 0
    first, second = json.loads(capsys.readouterr().out)
    assert first["id"] == "a" and first["trust"] == "sourced"
    assert second["path"] == [{"source": "a", "kind": "deployed_via", "target": "b"}]
    assert main(["related", "b", "--direction", "in", *args]) == 0
    assert "a --deployed_via--> b" in capsys.readouterr().out
    assert main(["reindex", *args]) == 0
    assert "2 page(s)" in capsys.readouterr().out
    assert main(["search", *args]) == 1
    assert "--source" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["related", "a", "--depth", "9", *args])


def test_corrupt_index_can_be_rebuilt_without_touching_wiki(tmp_path):
    root = init_vault(tmp_path / "v", "personal", TODAY)
    page = add(root, "alpha")
    before = page.read_bytes()
    assert rebuild_index(root, TODAY) == 1
    (root / ".git/neumann/search.sqlite3").write_bytes(b"invalid" * 100)
    with pytest.raises(WorkflowError, match="reindex"):
        search(root, TODAY, "alpha")
    assert rebuild_index(root, TODAY) == 1
    assert ids(search(root, TODAY, "alpha")) == ["alpha"]
    assert page.read_bytes() == before
    assert not run_git(root, "status", "--porcelain")


def test_cached_hit_loses_trust_when_its_evidence_disappears(tmp_path):
    root = init_vault(tmp_path / "v", "personal", TODAY)
    evidence = root / "raw/doc.md"
    evidence.write_text("Sample source")
    add(root, "alpha", sources=[{"id": "s", "resource": "raw/doc.md"}])
    assert ids(search(root, TODAY, "alpha")) == ["alpha"]
    evidence.unlink()
    assert not search(root, TODAY, "alpha")
    assert search(root, TODAY, "alpha", include_all=True)[0].trust == "stale"


def test_index_refuses_ambiguous_ids_and_external_files(vault):
    page = add(vault, "item")
    nested = vault / "wiki/sub"
    nested.mkdir()
    duplicate = nested / "item.md"
    duplicate.write_bytes(page.read_bytes())
    with pytest.raises(WorkflowError, match="ambiguous"):
        rebuild_index(vault, TODAY)
    duplicate.unlink()
    draft(vault, "hidden")
    (nested / "private.md").symlink_to(vault / "drafts/hidden.md")
    with pytest.raises(WorkflowError, match="regular wiki file"):
        search(vault, TODAY, "private")
