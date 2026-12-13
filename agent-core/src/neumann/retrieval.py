"""Rank wiki pages, then follow explicit edges while checking live trust at every hop."""

from __future__ import annotations

import re
import sqlite3
from collections import deque
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from neumann.embeddings import configured_encoder
from neumann.errors import WorkflowError
from neumann.freshness import DependencyGraph, check_freshness
from neumann.index import SEPARATOR, open_index, tokenize
from neumann.page import RELATIONS
from neumann.semantic import rank_sections, semantic_snippet, sync_vectors
from neumann.trust import Trust, derive_trust
from neumann.vault import load_config

EDGE_KINDS = RELATIONS | {"links", "depends_on", "superseded_by"}


@dataclass(frozen=True)
class Edge:
    source: str
    kind: str
    target: str


@dataclass
class Hit:
    id: str
    title: str
    type: str
    summary: str
    trust: Trust
    snippet: str = ""
    path: list[Edge] = field(default_factory=list)
    keyword_rank: int | None = None
    semantic_rank: int | None = None
    cosine: float | None = None


def _expression(query: str) -> str:
    # Each search term is a literal phrase. Keep identifiers like get_room and
    # dotted names together, and never interpret user text as FTS operators.
    words = re.findall(r"[^\W_]+(?:[-._/][^\W_]+)*", query)
    if not words or len(words) > 64 or len(query) > 1024:
        raise WorkflowError("use 1–64 search terms and at most 1024 characters")
    return " OR ".join(f'"{tokenize(word)}"' for word in dict.fromkeys(words))


def _candidates(db: sqlite3.Connection, query: str | None, source: str | None):
    if query is None:
        if not source:
            raise WorkflowError("provide search terms or --source <resource>")
        return db.execute("SELECT id, '' FROM sources WHERE resource=? ORDER BY id", (source,))
    return db.execute(
        """
        SELECT p.id, snippet(docs, -1, '', '', ' … ', 24)
        FROM docs JOIN pages p ON p.rowid = docs.rowid
        WHERE docs MATCH :terms
          AND (:src IS NULL OR p.id IN (SELECT id FROM sources WHERE resource=:src))
        ORDER BY (docs.page_id = :exact COLLATE NOCASE) DESC,
                 (docs.title = :exact COLLATE NOCASE) DESC,
                 bm25(docs, 12, 8, 5, 3, 1), p.id
        """,
        {"terms": _expression(query), "exact": tokenize(query.strip()), "src": source},
    )


def _hit(graph: DependencyGraph, name: str, include_all: bool) -> Hit | None:
    page = graph.page(name)
    signals = check_freshness(page, graph.config, graph.today, graph=graph)
    trust = derive_trust(page, signals)
    if not include_all and trust not in (Trust.CONFIRMED, Trust.SOURCED):
        return None
    return Hit(name, page.title, page.type, page.summary, trust)


def _neighbors(db, name, direction, relation):
    # SQL identifiers come only from these fixed pairs. The path always shows
    # the original edge direction, including when traversing backwards.
    for side, origin, dest in (("out", "src", "dst"), ("in", "dst", "src")):
        if direction not in (side, "both"):
            continue
        rows = db.execute(f"""
            SELECT src, kind, dst, {dest} FROM edges JOIN pages ON pages.id={dest}
            WHERE {origin}=? AND (? IS NULL OR kind=?)
            ORDER BY kind='links', kind, {dest}
        """, (name, relation, relation))
        for src, kind, dst, neighbor in rows:
            yield Edge(src, kind, dst), neighbor


def _walk(db, graph, seeds, *, include_all, limit, depth=1, direction="both", relation=None):
    """Breadth first. Keep one shortest path per page, even with cycles and multiple seeds."""
    seen = {hit.id for hit in seeds}
    queue = deque(seeds)
    found = []
    while queue and len(found) < limit:
        parent = queue.popleft()
        if len(parent.path) >= depth:
            continue
        for edge, neighbor in _neighbors(db, parent.id, direction, relation):
            if neighbor in seen:
                continue
            seen.add(neighbor)
            hit = _hit(graph, neighbor, include_all)
            if hit is None:
                continue
            hit.path = [*parent.path, edge]
            found.append(hit)
            if len(found) == limit:
                break
            queue.append(hit)
    return found


def _hybrid(db, graph, query, source, limit, include_all):
    # Validate the query before sending any text. Finish the keyword cursor
    # before the embedding pass writes new batches to the same database.
    keywords = list(_candidates(db, query, source))
    semantic = rank_sections(db, graph, configured_encoder(graph.config), query, source)
    eligible = {}
    window = max(50, limit)
    for is_vector, rows in ((False, keywords), (True, semantic)):
        rank = 0
        for name, *details in rows:
            if name not in eligible:
                eligible[name] = _hit(graph, name, include_all)
            hit = eligible[name]
            if hit is None:
                continue
            rank += 1
            if is_vector:
                score, ordinal, key = details
                hit.semantic_rank, hit.cosine = rank, score
                hit.snippet = semantic_snippet(graph, name, ordinal, key)
            else:
                hit.keyword_rank = rank
                hit.snippet = " ".join(details[0].replace(SEPARATOR, "").split())[:320]
            if rank == window:
                break

    exact = query.strip().casefold()

    def order(hit):
        # Reciprocal rank fusion, with exact names protected for identifier lookup.
        score = sum(1 / (60 + rank) for rank in (hit.keyword_rank, hit.semantic_rank) if rank)
        return (hit.id.casefold() != exact, hit.title.casefold() != exact, -score,
                hit.keyword_rank or window + 1, hit.id)

    return sorted((hit for hit in eligible.values() if hit), key=order)[:limit]


def search(root: Path, today: date, query: str | None, *, source: str | None = None,
           limit: int = 8, related: int = 0, include_all: bool = False, hybrid: bool = False) -> list[Hit]:
    graph = DependencyGraph(load_config(root), today)
    with open_index(graph) as db:
        if hybrid and query is not None:
            hits = _hybrid(db, graph, query, source, limit, include_all)
            return hits + _walk(db, graph, hits, include_all=include_all, limit=related)
        hits = []
        for name, snippet in _candidates(db, query, source):
            hit = _hit(graph, name, include_all)
            if hit is not None:
                hit.snippet = " ".join(snippet.replace(SEPARATOR, "").split())[:320]
                hits.append(hit)
                if len(hits) == limit:
                    break
        return hits + _walk(db, graph, hits, include_all=include_all, limit=related)


def embed_sections(root: Path, today: date) -> int:
    graph = DependencyGraph(load_config(root), today)
    with open_index(graph) as db:
        return sync_vectors(db, graph, configured_encoder(graph.config))


def related_pages(root: Path, today: date, page: str, *, direction: str = "both",
                  relation: str | None = None, depth: int = 1, limit: int = 20,
                  include_all: bool = False) -> list[Hit]:
    graph = DependencyGraph(load_config(root), today)
    with open_index(graph) as db:
        if not db.execute("SELECT 1 FROM pages WHERE id=?", (page,)).fetchone():
            raise WorkflowError(f"unknown published page: {page}")
        seed = _hit(graph, page, include_all)
        if seed is None:
            raise WorkflowError(f"{page} is stale, retired or unsourced. Inspect it with `neumann read` or use --all")
        return _walk(db, graph, [seed], direction=direction, relation=relation,
                     depth=depth, limit=limit, include_all=include_all)


def rebuild_index(root: Path, today: date) -> int:
    graph = DependencyGraph(load_config(root), today)
    with open_index(graph, rebuild=True) as db:
        return db.execute("SELECT count(*) FROM pages").fetchone()[0]
