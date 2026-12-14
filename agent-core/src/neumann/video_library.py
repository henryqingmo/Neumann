"""Personal viewing notes. Keep derived text out of wiki trust and learner grades."""
from contextlib import closing
import html
import json
from pathlib import Path
import re
import sqlite3

from neumann.errors import WorkflowError
from neumann.vault import load_config
from neumann.video import Evidence, _clock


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
