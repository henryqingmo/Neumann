"""Disposable, vault-local full-text and relationship index. Markdown owns all data."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from neumann.errors import GitError, WorkflowError
from neumann.freshness import DependencyGraph
from neumann.page import Page
from neumann.sections import digest as section_digest, sections
from neumann.vaultgit import is_repo, uncommitted_wiki

VERSION = 2

# FTS5 unicode61 treats a continuous run of Han characters as a single word.
# Separate the characters in the index and query them as a phrase, so a short
# Chinese term can also match inside a sentence. The original Markdown stays intact.
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
SEPARATOR = "\u200b"


def tokenize(text: str) -> str:
    return _HAN.sub(lambda m: SEPARATOR + m[0] + SEPARATOR, text)


def _edges(page: Page):
    for kind, targets in page.relations.items():
        for target in targets:
            yield kind, target
    for target in page.depends_on:
        yield "depends_on", target
    if page.superseded_by:
        yield "superseded_by", page.superseded_by
    for target in page.links - {page.id}:
        yield "links", target


def _reset(db: sqlite3.Connection) -> None:
    # Keep DDL in the same transaction as indexing, including on a failed rebuild.
    for table in ("docs", "pages", "edges", "sources", "sections", "embeddings"):
        db.execute(f"DROP TABLE IF EXISTS {table}")
    db.execute("CREATE TABLE pages (rowid INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, digest BLOB NOT NULL)")
    db.execute("CREATE VIRTUAL TABLE docs USING fts5(page_id, title, tags, summary, body)")
    db.execute("CREATE TABLE edges (src TEXT, kind TEXT, dst TEXT, PRIMARY KEY(src,kind,dst))")
    db.execute("CREATE INDEX inbound ON edges(dst)")
    db.execute("CREATE TABLE sources (id TEXT, resource TEXT, PRIMARY KEY(id,resource))")
    db.execute("CREATE INDEX by_resource ON sources(resource)")
    db.execute("CREATE TABLE sections (page TEXT, ordinal INTEGER, digest BLOB, PRIMARY KEY(page,ordinal))")
    db.execute("CREATE INDEX by_digest ON sections(digest)")
    db.execute("CREATE TABLE embeddings (digest BLOB PRIMARY KEY, space TEXT NOT NULL, vector BLOB NOT NULL)")
    db.execute(f"PRAGMA user_version={VERSION}")


def _sync(db: sqlite3.Connection, graph: DependencyGraph) -> None:
    db.execute("BEGIN IMMEDIATE")
    if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
        _reset(db)
    old = {name: (rowid, digest) for name, rowid, digest in db.execute("SELECT id,rowid,digest FROM pages")}

    def remove(name):
        db.execute("DELETE FROM docs WHERE rowid=?", (old[name][0],))
        db.execute("DELETE FROM pages WHERE id=?", (name,))
        db.execute("DELETE FROM edges WHERE src=?", (name,))
        db.execute("DELETE FROM sources WHERE id=?", (name,))
        db.execute("DELETE FROM sections WHERE page=?", (name,))

    deleted = old.keys() - graph.paths.keys()
    changed = bool(deleted)
    for name in deleted:
        remove(name)
    for name, paths in graph.paths.items():
        if len(paths) != 1:
            raise WorkflowError(f"{name}: ambiguous wiki page, run `neumann lint`")
        path = paths[0]
        if path.is_symlink() or not path.is_file():
            raise WorkflowError(f"{name}: expected a regular wiki file")
        digest = hashlib.sha256(path.read_bytes()).digest()
        if name in old:
            if old[name][1] == digest:
                continue
            remove(name)
        changed = True
        page = graph.page(name)
        if page.status == "draft":
            continue
        rowid = db.execute("INSERT INTO pages(id,digest) VALUES (?,?)", (name, digest)).lastrowid
        fields = (page.id, page.title, " ".join(page.tags), page.summary, page.body)
        db.execute("INSERT INTO docs(rowid,page_id,title,tags,summary,body) VALUES (?,?,?,?,?,?)",
                   (rowid, *map(tokenize, fields)))
        db.executemany("INSERT INTO edges VALUES (?,?,?)", ((name, k, t) for k, t in _edges(page)))
        db.executemany("INSERT INTO sources VALUES (?,?)", ((name, r) for r in {s.resource for s in page.sources}))
        if page.sources and not page.superseded_by and page.status == "stable":
            db.executemany("INSERT INTO sections VALUES (?,?,?)",
                           ((name, i, section_digest(text)) for i, text in enumerate(sections(page))))
    # Preserve vectors across section moves, re-verifications and unrelated edits.
    if changed:
        db.execute("DELETE FROM embeddings WHERE digest NOT IN (SELECT digest FROM sections)")
    db.commit()


def _location(root: Path) -> Path | str:
    # Never place a second copy of work content in a global or tracked folder.
    if (root / "wiki").is_symlink() or not (root / "wiki").is_dir():
        raise WorkflowError("expected a wiki directory inside the vault")
    if is_repo(root) and uncommitted_wiki(root):
        raise WorkflowError("uncommitted wiki edits, run `neumann lint` before searching")
    git = root / ".git"
    if not git.is_dir() or git.is_symlink():
        return ":memory:"
    folder = git / "neumann"
    path = folder / "search.sqlite3"
    if folder.is_symlink() or path.is_symlink():
        raise WorkflowError("expected a local index inside the vault")
    folder.mkdir(mode=0o700, exist_ok=True)
    return path


@contextmanager
def open_index(graph: DependencyGraph, *, rebuild: bool = False):
    try:
        location = _location(graph.config.root)
        with ExitStack() as stack:
            # Build beside the old file so even a corrupt cache can be replaced.
            target = location
            if rebuild and isinstance(location, Path):
                folder = stack.enter_context(TemporaryDirectory(dir=location.parent))
                target = Path(folder) / location.name
            with closing(sqlite3.connect(target)) as db:
                db.execute("PRAGMA temp_store=MEMORY")
                _sync(db, graph)
                yield db
            if target != location:
                target.replace(location)
    except sqlite3.OperationalError as exc:
        if "no such module: fts5" in str(exc):
            raise WorkflowError("search needs a Python build with SQLite FTS5 enabled") from exc
        raise WorkflowError(f"cannot use the search index: {exc}") from exc
    except sqlite3.DatabaseError as exc:
        raise WorkflowError(f"search index error: {exc}. Run `neumann reindex` to rebuild it") from exc
    except (OSError, GitError) as exc:
        raise WorkflowError(f"cannot use the search index: {exc}") from exc
