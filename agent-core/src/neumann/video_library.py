"""Personal viewing notes. Keep derived text out of wiki trust and learner grades."""
from collections import defaultdict
from contextlib import closing
from datetime import date
import hashlib
import html
import json
from pathlib import Path
import re
import sqlite3

from neumann.errors import WorkflowError
from neumann.index import SEPARATOR, tokenize
from neumann.page import read_frontmatter
from neumann.retrieval import _expression
from neumann.vault import load_config, page_files, slugify
from neumann.video import Evidence, _clock, import_video


def _plain(value):
    # Provider strings are text, including any links, citations or HTML they contain.
    return re.sub(r"([\\\[\]*\x60_#])", r"\\\1", html.escape(" ".join(value.split()), quote=False))


def render(data, evidence):
    lines = [f"# {_plain(data['title'])}", "", "> Generated study notes. Verify against the recording.",
             "", _plain(data["summary"]), "", "## Timeline", ""]
    for moment in data["moments"]:
        start = moment["start"]
        label = f"{_clock(start)}–{_clock(moment['end'])}"
        if evidence.url:
            label = f"[{label}]({evidence.link(start)})"
        lines.extend([f"### {label} · {_plain(moment['topic'])}", "", _plain(moment["claim"]), ""])
        if moment.get("visual"):
            lines.extend([_plain(moment["visual"]), ""])
        for ref in moment.get("sources", []):
            page = next(p for p in evidence.manifest["documents"] if p["id"] == ref)
            lines.extend([f"Source · {_plain(page['source'])} · page {page['page']} · "
                          f"{_plain(data['snapshot'])}/{_plain(page['file'])}", ""])
        if "image" in moment:
            lines.extend([f"![Frame]({moment['image']})", ""])
    for key, title in [("concepts", "Concepts"), ("prerequisites", "Prerequisites"), ("questions", "Practice")]:
        if data.get(key):
            lines.extend([f"## {title}", "", *(f"- {_plain(s)}" for s in data[key]), ""])
    lines.append(f"Evidence · {data['provider']} · {_plain(data['snapshot'])}")
    return "\n".join(lines) + "\n"


def _check_personal(root):
    if load_config(root).deployment != "personal":
        raise WorkflowError("only personal vaults have a video note library")


def read_note(root, folder):
    _check_personal(root)
    base = root / "notes/videos"
    if folder.parent.parent != base or folder.resolve() != folder or any(p.is_symlink() for p in folder.rglob("*")):
        raise WorkflowError("invalid note path")
    if not (folder / "note.md").is_file():
        raise WorkflowError("incomplete video note")
    data = json.loads((folder / "analysis.json").read_text(encoding="utf-8"))
    snapshot = root / data["snapshot"]
    if (snapshot.parent.name != folder.parent.name or not folder.name.startswith(snapshot.name + "-")
            or snapshot.parent.parent != root / "raw/videos"):
        raise WorkflowError("note does not match its video snapshot")
    evidence = Evidence.open(load_config(root), snapshot, {})
    if evidence.provider != data["provider"]:
        raise WorkflowError("changed video provider")
    return data, evidence


def job_note(root, job_id):
    _check_personal(root)
    db_path = root / ".git/neumann/video-queue/queue.sqlite3"
    if not db_path.is_file() or db_path.resolve() != db_path:
        raise WorkflowError("no local video queue")
    with closing(sqlite3.connect(db_path)) as db:
        row = db.execute("SELECT * FROM jobs WHERE id=? AND status='completed'", (job_id,))
        record = dict(zip([col[0] for col in row.description], row.fetchone() or ()))
    if not record.get("note_directory"):
        raise WorkflowError("no completed note for this job. Check video show or use video analyze on ready material")
    folder = Path(record["note_directory"])
    data, evidence = read_note(root, folder)
    if evidence.folder != Path(record["directory"]):
        raise WorkflowError("job does not match note")
    return folder, data, evidence


def _entries(data, evidence):
    yield "note", 0, " ".join([data["summary"], *data["concepts"], *data["prerequisites"], *data["questions"]])
    for m in data["moments"]:
        yield "chapter", m["start"], " ".join([m["topic"], m["claim"], m.get("visual", "")])
    if "transcript.txt" in evidence.files:
        from neumann.video_evidence import cues
        for start, _, text in cues((evidence.folder / "transcript.txt").read_text(encoding="utf-8")):
            yield "transcript", start, text
    for page in evidence.manifest.get("documents", []):
        if page["text"]:
            yield "document:" + page["id"], page.get("seconds"), page["source"] + " " + page["text"]
    for frame in evidence.data.get("frames", []):
        if frame.get("ocr"):
            yield frame["kind"], frame["seconds"], frame["ocr"]


def _database(root):
    path = root / ".git/neumann/video-index.sqlite3"
    if path.resolve() != path or not (root / ".git").is_dir():
        raise WorkflowError("expected a local video index")
    path.parent.mkdir(exist_ok=True)
    return path


def _stamp(root, folder):
    """Watch both halves of the note. Recheck hashes when any source file changes."""
    snapshot = root / "raw/videos" / folder.parent.name / folder.name.partition("-")[0]
    stamp = hashlib.sha256()
    for directory in (folder, snapshot):
        if directory.resolve() != directory or not directory.is_dir():
            raise WorkflowError("invalid video directory")
        for item in sorted(directory.rglob("*")):
            if item.is_symlink():
                raise WorkflowError("invalid video path")
            stat = item.stat()
            stamp.update(str((item.name, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)).encode())
    return stamp.hexdigest()


def index_library(root, *, required=None):
    """Incrementally index published notes and their transcript cues, even after queue cleanup."""
    _check_personal(root)
    base = root / "notes/videos"
    if base.resolve() != base:
        raise WorkflowError("invalid video notes directory")
    with closing(sqlite3.connect(_database(root), timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS versions(path TEXT PRIMARY KEY, stamp TEXT)")
        db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS clips USING fts5(
                   path UNINDEXED, kind UNINDEXED, seconds UNINDEXED, url UNINDEXED, title, body)""")
        old = dict(db.execute("SELECT path,stamp FROM versions"))
        for file in base.glob("*/*/analysis.json"):
            name = file.parent.relative_to(root).as_posix()
            try:
                stamp = _stamp(root, file.parent)
                if old.get(name) == stamp:
                    old.pop(name)
                    continue
                data, evidence = read_note(root, file.parent)
                rows = [(name, kind, seconds, evidence.link(seconds) if seconds is not None else None, tokenize(data["title"]), tokenize(text))
                        for kind, seconds, text in _entries(data, evidence)]
            except (WorkflowError, OSError, ValueError, KeyError, TypeError):
                # Drop stale hits without blocking searches in unrelated recordings.
                if file.parent == required:
                    raise
                continue
            old.pop(name, None)
            db.execute("DELETE FROM clips WHERE path=?", (name,))
            db.executemany("INSERT INTO clips VALUES(?,?,?,?,?,?)", rows)
            db.execute("INSERT OR REPLACE INTO versions VALUES(?,?)", (name, stamp))
        for name in old:
            db.execute("DELETE FROM versions WHERE path=?", (name,))
            db.execute("DELETE FROM clips WHERE path=?", (name,))


def search_notes(root, query, limit=10, job_id=None):
    folder = job_note(root, job_id)[0] if job_id is not None else None
    name = folder.relative_to(root).as_posix() if folder else None
    index_library(root, required=folder)
    with closing(sqlite3.connect(_database(root))) as db:
        rows = db.execute("""SELECT path,kind,seconds,url,title,snippet(clips,5,'','',' … ',60)
            FROM clips WHERE clips MATCH ? AND (? IS NULL OR path=?)
            ORDER BY rank, path, seconds LIMIT ?""", (_expression(query), name, name, limit))
        return [{"note": path + "/note.md", "kind": kind, "seconds": t, "url": url,
                 "title": title.replace(SEPARATOR, ""), "text": text.replace(SEPARATOR, "")}
                for path, kind, t, url, title, text in rows]


def suggest(root, job_id, today: date, write=False):
    """Propose only timestamp-bound concepts. Reuse unambiguous existing titles."""
    folder, data, evidence = job_note(root, job_id)
    titles = defaultdict(list)
    occupied = set()
    for path in page_files(root):
        fm, _ = read_frontmatter(path)
        occupied.add(path.stem)
        if fm.get("type") == "concept":
            titles[str(fm.get("title", "")).strip().casefold()].append(path.stem)
    key = hashlib.sha256(folder.parent.name.encode()).hexdigest()[:12]
    source = "lecture-" + key
    plan = {"id": source, "title": _plain(data["title"]), "summary": _plain(data["summary"]),
            "by": "video-model", "concepts": []}
    topics = {}
    for moment in data["moments"]:
        title = _plain(moment["topic"])
        if not title:
            raise WorkflowError("empty topic in note")
        matches = titles[title.casefold()]
        if len(matches) > 1:
            raise WorkflowError("ambiguous topic, supply a reviewed import plan")
        name = matches[0] if matches else slugify(title)
        if not matches and (name in occupied or name in ("untitled", "log", "index", source)):
            name = "topic-" + hashlib.sha256(title.casefold().encode()).hexdigest()[:12]
        topic = topics.setdefault(name, {"id": name, "title": title, "summary": _plain(moment["claim"]),
                                         "moments": []})
        if topic["title"].casefold() != title.casefold():
            raise WorkflowError("ambiguous topic ID, supply a reviewed import plan")
        row = {k: moment[k] for k in ("start", "end", "evidence", "sources") if k in moment}
        row["claim"] = _plain(moment["claim"])
        if row not in topic["moments"]:
            topic["moments"].append(row)
    if not topics:
        raise WorkflowError("note has no cited moments")
    plan["concepts"] = list(topics.values())
    # These are practice suggestions. Never create cards or record recall.
    for question in data["questions"]:
        targets = [c for c in topics.values() if c["title"].casefold() in question.casefold()]
        if len(topics) == 1:
            targets = plan["concepts"]
        if len(targets) == 1:
            targets[0].setdefault("questions", []).append(_plain(question))
    for concept in plan["concepts"]:
        links = [titles[p.strip().casefold()][0] for p in data["prerequisites"]
                 if len(titles[p.strip().casefold()]) == 1 and titles[p.strip().casefold()][0] != concept["id"]]
        if links:
            concept["links"] = sorted(set(links))
    return import_video(root, evidence.folder, plan, today, write=write)
