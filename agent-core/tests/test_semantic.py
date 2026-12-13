"""A loopback test double exercises the real skill worker and SQLite path.

Vectors are deliberately deterministic. These tests measure retrieval behavior,
not the multilingual quality of any particular model.
"""

import json
import os
import sqlite3
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from neumann.cli import main
from neumann.embeddings import EmbeddingError, unit
from neumann.page import Page, write_frontmatter
from neumann.retrieval import embed_sections, rebuild_index, search
from neumann.sections import MAX_CHARS, sections
from neumann.vaultgit import init_vault, run_git
from neumann.workflow import promote, verify

TODAY = date(2026, 12, 13)


def vector(text):
    if "重复扣款" in text or "charged twice" in text:
        return [4, 0, 0]
    if "dedupe" in text:
        return [6, 8, 0]
    return [0, 0, 3]


@pytest.fixture
def service():
    state = SimpleNamespace(requests=[], error=None, embed=vector)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.requests.append((self.path, request, self.headers.get("Authorization")))
            if state.error:
                self.send_response(state.error)
                self.send_header("Location", state.base + "/rejected")
                self.end_headers()
                return
            values = [state.embed(s) for s in request["input"]]
            if self.path == "/api/embed":
                body = {"embeddings": values}
            else:
                rows = [{"embedding": v, "index": i} for i, v in enumerate(values)]
                body = {"data": rows[::-1]}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        state.base = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def vault(tmp_path, service, monkeypatch):
    root = init_vault(tmp_path / "vault", "work", TODAY)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    service.config = tmp_path / "neumann/config.toml"
    service.config.parent.mkdir()
    service.config.write_text(
        f'[embeddings]\nvault = {json.dumps(str(root))}\ndeployment = "work"\n'
        f'endpoint = "{service.base}/api/embed"\nmodel = "fixture"\nmin_cosine = 0.5\n'
    )
    return root


def add(root, name, body, **fields):
    fm = dict(type="concept", title=name, summary="Test page", generated=dict(by="fixture", at=TODAY),
              sources=[dict(id="s", resource=f"https://example.org/{name}", revision="r1")])
    write_frontmatter(root / f"drafts/{name}.md", fm | fields, body + "[^s]\n")
    promote(root, name, TODAY)


def direct(root, text="charged twice", **kwargs):
    return search(root, TODAY, text, hybrid=True, **kwargs)


def test_mentor_hybrid_limits_provider_payload_and_reuses_cache(vault, service, capsys):
    add(vault, "payments", "Private wiki claim.")
    folder = vault / "learner/examples"
    folder.mkdir()
    write_frontmatter(folder / "dedupe.md", {
        "cue": "重复扣款", "prompt": "Private prompt", "strategy": "hint", "mode": "guide",
    }, "Private answer")
    args = ["mentor", "context", "debugging", "--query", "charged twice", "--vault", str(vault)]
    assert main(args) == 0
    assert not service.requests
    capsys.readouterr()
    assert main([*args, "--hybrid"]) == 0
    assert json.loads(capsys.readouterr().out)["examples"][0]["id"] == "dedupe"
    assert "Private" not in str(service.requests)
    service.requests.clear()
    assert main([*args, "--hybrid"]) == 0
    assert [r["input"] for _, r, _ in service.requests] == [["charged twice"]]


def test_cross_language_search_then_graph_with_no_implicit_calls(vault, service, capsys):
    add(vault, "policy", "## Payments\n避免重复扣款。", relations={"requires": ["tokens"]})
    add(vault, "tokens", "Stable request identifier.")
    assert not search(vault, TODAY, "charged twice")
    assert not service.requests
    assert main(["search", "charged twice", "--hybrid", "--json", "--related", "1", "--vault", str(vault)]) == 0
    policy, neighbor = json.loads(capsys.readouterr().out)
    assert policy["id"] == "policy" and policy["cosine"] == pytest.approx(1)
    assert policy["semantic_rank"] == 1 and "keyword_rank" not in policy
    assert "Payments" in policy["snippet"] and "重复扣款" in policy["snippet"]
    assert neighbor["id"] == "tokens" and neighbor["path"][0]["kind"] == "requires"
    assert all(request["truncate"] is False for _, request, _ in service.requests)
    service.requests.clear()
    assert [h.id for h in direct(vault)] == ["policy"]
    assert [r["input"] for _, r, _ in service.requests] == [["charged twice"]]


def test_cache_reuses_unchanged_sections_and_removes_obsolete_vectors(vault, service):
    add(vault, "p", "## A\n重复扣款\n## B\nOther.")
    assert embed_sections(vault, TODAY) == 3
    service.requests.clear()
    verify(vault, "p", "tester", TODAY)
    assert embed_sections(vault, TODAY) == 0
    assert not service.requests
    add(vault, "p", "## A\nChanged\n## B\nOther.")
    assert embed_sections(vault, TODAY) == 1
    assert service.requests[0][1]["input"] == ["p\nA\nChanged"]
    assert not direct(vault)
    with sqlite3.connect(vault / ".git/neumann/search.sqlite3") as db:
        assert db.execute("SELECT count(*), min(length(vector)) FROM embeddings").fetchone() == (3, 12)
    db.close()
    assert not run_git(vault, "status", "--porcelain")
    assert rebuild_index(vault, TODAY) == 1
    assert embed_sections(vault, TODAY) == 3


def test_scope_and_source_filter_do_not_embed_unrelated_data(vault, service):
    add(vault, "a", "重复扣款")
    add(vault, "other", "secret-other")
    add(vault, "retired", "secret-retired", status="deprecated")
    for folder in ("tasks", "drafts", "learner", "skills"):
        (vault / folder / "private.md").write_text("secret-private")
    url = "https://example.org/a"
    assert search(vault, TODAY, None, source=url, hybrid=True)
    assert not service.requests
    assert [h.id for h in direct(vault, source=url)] == ["a"]
    assert "secret-" not in str(service.requests)
    assert "https://example.org" not in str(service.requests)
    assert not direct(vault, source="https://example.org/other")


def test_rank_fusion_single_vote_exact_id_and_live_trust(vault, service):
    add(vault, "a", "charged")
    add(vault, "b", "## One\n重复扣款\n## Two\n重复扣款")
    add(vault, "c", "charged dedupe")
    results = direct(vault)
    assert results[0].id == "c"  # present in both rankings
    assert results[0].cosine == pytest.approx(0.6)
    assert results[0].keyword_rank and results[0].semantic_rank == 2
    assert sorted(hit.id for hit in results) == ["a", "b", "c"]
    add(vault, "charged", "Other.")
    assert direct(vault, "charged")[0].id == "charged"
    add(vault, "temporary", "重复扣款", stale_after=TODAY + timedelta(days=1))
    assert "temporary" in {hit.id for hit in direct(vault)}
    later = TODAY + timedelta(days=2)
    assert "temporary" not in {h.id for h in search(vault, later, "charged twice", hybrid=True)}
    assert any(h.trust == "stale" for h in search(vault, later, "charged twice", hybrid=True, include_all=True))


def test_compatible_endpoint_preserves_order_and_binds_model_revision(vault, service, monkeypatch):
    monkeypatch.setenv("TEST_EMBED_TOKEN", "sample")
    service.config.write_text(service.config.read_text().replace("/api/embed", "/v1/embeddings")
                              + 'api_key_env = "TEST_EMBED_TOKEN"\nquery_prefix = "q: "\ndocument_prefix = "d: "\n')
    add(vault, "a", "Different")
    add(vault, "b", "重复扣款")
    assert [h.id for h in direct(vault)] == ["b"]
    query, batch = service.requests
    assert query[1]["input"] == ["q: charged twice"]
    assert batch[1]["encoding_format"] == "float"
    assert all(s.startswith("d: ") for s in batch[1]["input"])
    assert batch[2] == "Bearer sample"
    assert embed_sections(vault, TODAY) == 0
    service.config.write_text(service.config.read_text() + 'revision = "r2"\n')
    assert embed_sections(vault, TODAY) == 2


@pytest.mark.parametrize("failure", [307, 503, "wrong-dimension", "zero"])
def test_provider_failure_falls_back_without_leaking_content(vault, service, capsys, failure):
    add(vault, "policy", "charged twice.")
    if isinstance(failure, int):
        service.error = failure
    elif failure == "wrong-dimension":
        service.embed = lambda s: [1, 0] if s == "charged" else [1, 2, 3]
    else:
        service.embed = lambda s: [0, 0]
    assert main(["search", "charged", "--hybrid", "--json", "--vault", str(vault)]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)[0]["id"] == "policy"
    assert "keyword search only" in err and "charged" not in err
    assert all(path == "/api/embed" for path, _, _ in service.requests)


def test_missing_or_mismatched_configuration_makes_no_requests(vault, service, capsys):
    add(vault, "p", "charged")
    settings = service.config.read_text()
    for value in ("", settings.replace('= "work"', '= "personal"'), settings.replace(str(vault), str(vault.parent))):
        service.config.write_text(value)
        assert main(["embed", "--vault", str(vault)]) == 1
        assert main(["search", "charged", "--hybrid", "--vault", str(vault)]) == 0
        out, err = capsys.readouterr()
        assert "p [" in out and "keyword search only" in err
    assert not service.requests


@pytest.mark.parametrize("bad", [[], [True], ["1"], [0.0], [1, float("nan")], [float("inf")]])
def test_reject_invalid_vectors(bad):
    with pytest.raises(EmbeddingError):
        unit(bad)


def test_sections_handle_fenced_headings_nested_context_and_long_text(tmp_path):
    page = Page("example", tmp_path, title="Example", summary="Summary",
                body="## Topic\n### Child\n```py\n# Comment\n```\n" + "文" * 3500)
    intro, *parts = sections(page)
    assert intro == "Example\nSummary"
    assert all(p.startswith("Example\nTopic / Child\n") and len(p) <= MAX_CHARS for p in parts)
    assert len(parts) > 2 and "# Comment" in parts[0]


def test_failure_mid_sync_keeps_completed_batches_and_resumes(vault, service):
    body = "\n".join(f"## Item {i}\nDetail {i}" for i in range(18))
    add(vault, "long", body)
    service.embed = lambda s: [0, 0, 0] if "Detail 17" in s else vector(s)
    with pytest.raises(EmbeddingError):
        embed_sections(vault, TODAY)
    service.embed = vector
    assert embed_sections(vault, TODAY) == 3
    assert embed_sections(vault, TODAY) == 0


def test_same_model_name_new_dimension_needs_a_revision(vault, service):
    add(vault, "policy", "重复扣款")
    assert embed_sections(vault, TODAY) == 1
    service.embed = lambda s: [1, 0]
    with pytest.raises(EmbeddingError, match="dimension changed"):
        direct(vault)
    service.config.write_text(service.config.read_text() + 'revision = "new"\n')
    assert direct(vault)[0].id == "policy"


@pytest.mark.skipif(not os.getenv("NEUMANN_TEST_OLLAMA_MODEL"), reason="requires an opt-in local embedding model")
def test_live_multilingual_ollama(tmp_path, monkeypatch):
    """Live quality check using only synthetic pages and the local Ollama endpoint."""
    root = init_vault(tmp_path / "live", "personal", TODAY)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config = tmp_path / "neumann/config.toml"
    config.parent.mkdir()
    config.write_text(
        f'[embeddings]\nvault = {json.dumps(str(root))}\ndeployment = "personal"\n'
        f'model = {json.dumps(os.environ["NEUMANN_TEST_OLLAMA_MODEL"])}\n'
        'endpoint = "http://127.0.0.1:11434/api/embed"\nmin_cosine = -1\ntimeout = 120\n'
    )
    for name, text in [
        ("a", "支付请求发生超时后，重试时使用相同的幂等键，避免重复扣款。"),
        ("b", "发布新版本后，先确认实际运行的构建版本，再检查服务是否健康。"),
        ("c", "数据库表的联合索引可以提高检索效率，减少全表扫描。"),
        ("d", "缓存过期时，通过互斥锁避免大量请求同时访问数据库。"),
    ]:
        add(root, name, text, summary=text)
    for query, expected in [("charged twice", "a"), ("verify the deployed build", "b")]:
        assert not search(root, TODAY, query)
        best = direct(root, query, limit=1)[0]
        assert (best.id, best.semantic_rank) == (expected, 1)
