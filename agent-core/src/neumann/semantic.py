"""Exact cosine retrieval over normalized, content-addressed SQLite vectors."""

from __future__ import annotations

import math
import sqlite3
import struct
from itertools import batched

from neumann.embeddings import Encoder, EmbeddingError, unit
from neumann.freshness import DependencyGraph
from neumann.sections import digest, sections

BATCH = 16


def _section(texts, ordinal, key):
    if ordinal < 0 or ordinal >= len(texts) or digest(texts[ordinal]) != key:
        raise EmbeddingError("wiki changed during indexing. Retry the search")
    return texts[ordinal]


def sync_vectors(db: sqlite3.Connection, graph: DependencyGraph, encoder: Encoder,
                 *, source: str | None = None, dimension: int | None = None) -> int:
    """Only send unseen sections. Keep each completed batch if a later request fails."""
    cached = db.execute("SELECT length(vector) FROM embeddings WHERE space=? LIMIT 1",
                        (encoder.space,)).fetchone()
    if cached:
        if dimension is not None and cached[0] != dimension * 4:
            raise EmbeddingError("embedding dimension changed. Update the model revision or run neumann reindex")
        dimension = cached[0] // 4
    rows = db.execute("""
        SELECT s.digest, s.page, s.ordinal FROM sections s
        LEFT JOIN embeddings e ON e.digest=s.digest AND e.space=?
        WHERE e.digest IS NULL AND (? IS NULL OR s.page IN (SELECT id FROM sources WHERE resource=?))
        ORDER BY s.page, s.ordinal
    """, (encoder.space, source, source))
    pending = {}
    for key, page, ordinal in rows:
        pending.setdefault(key, (page, ordinal))
    current = None
    for batch in batched(pending, BATCH):
        texts = []
        for key in batch:
            page, ordinal = pending[key]
            if page != current:
                current = page
                chunks = sections(graph.page(page))
            texts.append(_section(chunks, ordinal, key))
        vectors = encoder.encode(texts)
        entries = []
        for key, raw in zip(batch, vectors, strict=True):
            vector = unit(raw)
            if dimension is None:
                dimension = len(vector)
            if len(vector) != dimension:
                raise EmbeddingError("inconsistent embedding dimensions. Check the configured model revision")
            entries.append((key, encoder.space, struct.pack(f"<{dimension}f", *vector)))
        with db:
            db.executemany("INSERT OR REPLACE INTO embeddings(digest,space,vector) VALUES (?,?,?)", entries)
    return len(pending)


def rank_sections(db: sqlite3.Connection, graph: DependencyGraph, encoder: Encoder,
                  query: str, source: str | None) -> list[tuple[str, float, int, bytes]]:
    """Return one vote per page, from its highest-scoring section."""
    [raw] = encoder.encode([query], query=True)
    needle = unit(raw)
    sync_vectors(db, graph, encoder, source=source, dimension=len(needle))
    unpacker = struct.Struct(f"<{len(needle)}f")
    best = {}
    rows = db.execute("""
        SELECT s.page, s.ordinal, s.digest, e.vector FROM sections s
        JOIN embeddings e ON e.digest=s.digest
        WHERE e.space=? AND (? IS NULL OR s.page IN (SELECT id FROM sources WHERE resource=?))
        ORDER BY s.page, s.ordinal
    """, (encoder.space, source, source))
    for page, ordinal, key, blob in rows:
        if len(blob) != unpacker.size:
            raise EmbeddingError("invalid cached vector size. Run neumann reindex")
        score = math.sumprod(needle, unpacker.unpack(blob))
        if not math.isfinite(score):
            raise EmbeddingError("invalid cached vector. Run neumann reindex")
        score = max(-1.0, min(score, 1.0))
        if score >= encoder.min_cosine and (page not in best or score > best[page][0]):
            best[page] = score, ordinal, key
    return sorted(((name, *item) for name, item in best.items()), key=lambda x: (-x[1], x[0]))


def semantic_snippet(graph, page, ordinal, key):
    text = _section(sections(graph.page(page)), ordinal, key)
    return " ".join(text.split())[:320]
