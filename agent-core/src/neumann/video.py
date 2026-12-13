"""Turn reviewed lecture notes into ordinary Neumann drafts, without a model or network."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from neumann.errors import WorkflowError
from neumann.freshness import DependencyGraph, check_freshness
from neumann.lint import work_issues
from neumann.page import read_frontmatter, write_frontmatter
from neumann.skills import check_skill, skills_source
from neumann.tasks import list_tasks
from neumann.vault import draft_files, load_config
from neumann.workflow import cite
from neumann.video_evidence import within


def _text(value, field):
    if not isinstance(value, str) or len(value.splitlines()) != 1 or not value.strip():
        raise WorkflowError(f"expected one line of text for {field}")
    return value.strip()


def _id(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value)
            or value in ("index", "log")):
        raise WorkflowError("use lowercase hyphenated IDs, excluding index and log")
    return value


def _fields(obj, allowed):
    if not isinstance(obj, dict):
        raise WorkflowError("expected a JSON object in the video plan")
    unknown = set(obj) - set(allowed.split())
    if unknown:
        raise WorkflowError("unknown video plan fields: " + ", ".join(sorted(unknown)))


def _items(obj, key, *, required=False):
    value = obj.get(key, [])
    if not isinstance(value, list) or (required and not value):
        raise WorkflowError(f"expected {'a non-empty ' if required else 'a '}list for {key}")
    return value


def _seconds(value):
    if type(value) not in (int, float) or not 0 <= value < 1e9:
        raise WorkflowError("invalid video timestamp")
    return value


def _clock(seconds):
    minutes, rest = divmod(round(seconds * 1000), 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{minutes:02d}:{secs:02d}" + (f".{millis:03d}" if millis else "")


def _read(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise WorkflowError(f"expected a JSON object in {path.name}")
    return value


def _caption_times(path):
    """The extractor emits either FFmpeg SRT cues or Whisper time ranges."""
    def seconds(hours, minutes, secs):
        return int(hours) * 3600 + int(minutes) * 60 + float(secs.replace(",", "."))

    cue = r"(\d+):(\d{2}):(\d{2}[.,]\d+)"
    for line in path.read_text(encoding="utf-8").splitlines():
        if match := re.match(fr"{cue} --> {cue}", line):
            yield seconds(*match.groups()[:3]), seconds(*match.groups()[3:])
        elif match := re.match(r"\[([\d.]+)s – ([\d.]+)s\]", line):
            yield float(match[1]), float(match[2])


@dataclass
class Evidence:
    folder: Path
    provider: str
    data: dict
    files: dict
    url: str | None = None
    revision: str | None = None
    captions: tuple[tuple[float, float], ...] = ()

    manifest: dict = field(default_factory=dict)

    @classmethod
    def open(cls, config, folder, plan):
        folder = folder.absolute()
        work = config.deployment == "work"
        base = config.root / (".git/neumann-video" if work else "raw/videos")
        if (config.deployment not in ("personal", "work") or folder != folder.resolve()
                or (folder.parent if work else folder.parent.parent) != base
                or not re.fullmatch(r"\d{8}T\d{12}Z", folder.name)):
            raise WorkflowError("expected a video snapshot from this vault")
        paths = list(folder.rglob("*"))
        if any(p.is_symlink() for p in paths):
            raise WorkflowError("symlinks are not allowed in video snapshots")
        meta = _read(folder / "metadata.json")
        key = meta.get("id", "")
        youtube = re.fullmatch(r"youtube-([A-Za-z0-9_-]{11})", key)
        bili = re.fullmatch(r"bilibili-(BV[A-Za-z0-9]{10}|av[0-9]+)-([1-9][0-9]{0,4})", key)
        if (meta.get("format") != 2 or (not work and key != folder.parent.name)
                or not (youtube or bili or re.fullmatch(r"(?:url|file)-[a-f0-9]{64}", key))):
            raise WorkflowError("unexpected snapshot ID or format, prepare the video again")
        provider = meta.get("provider")
        if (provider not in ("local", "gemini") or (provider == "gemini" and not youtube)
                or (work and (provider != "local" or not key.startswith("file-")))):
            raise WorkflowError("invalid video provider for this vault")
        files = {}
        for path in paths:
            if path == folder / "metadata.json" or path.is_dir():
                continue
            name = path.relative_to(folder).as_posix()
            allowed = r"analysis\.json|timeline\.json|transcript\.txt|frames/\d{3}\.jpg"
            if not work and provider == "local" and meta.get("options", {}).get("mode") == "adaptive":
                allowed += r"|evidence\.json|slides\.pdf|documents/d\d+(?:\.pdf|\.txt|-\d+\.jpg)"
            if not path.is_file() or not re.fullmatch(allowed, name):
                raise WorkflowError("unexpected snapshot file")
            with path.open("rb") as stream:
                files[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        primary = "analysis.json" if provider == "gemini" else "timeline.json"
        if files != meta.get("files") or primary not in files:
            raise WorkflowError("incomplete or changed snapshot, prepare the video again")
        evidence = cls(folder, provider, _read(folder / primary), files)
        if meta.get("options", {}).get("mode") == "adaptive":
            if "evidence.json" not in files:
                raise WorkflowError("missing adaptive video evidence")
            evidence.manifest = _read(folder / "evidence.json")
            for page in evidence.manifest["documents"]:
                if (page["file"] not in files or not page["file"].startswith("documents/")
                        or "image" in page and (page["image"] not in files or not page["image"].endswith(".jpg"))):
                    raise WorkflowError("document is missing from the snapshot")
        if "transcript.txt" in files:
            evidence.captions = tuple(_caption_times(folder / "transcript.txt"))
        if work:
            url = _text(plan.get("url"), "work URL")
            parsed = urlsplit(url)
            if (not url.startswith("https://") or not parsed.hostname or parsed.username is not None
                    or parsed.query or parsed.fragment or re.search(r"[\s\\<>]", url)):
                raise WorkflowError("supply a stable HTTPS work URL without credentials, query or fragment")
            evidence.url = url
            evidence.revision = _text(plan.get("revision"), "work revision")
        elif youtube:
            evidence.url = f"https://www.youtube.com/watch?v={youtube[1]}"
        elif bili:
            suffix = "" if bili[2] == "1" else f"?p={bili[2]}"
            evidence.url = f"https://www.bilibili.com/video/{bili[1]}{suffix}"
        return evidence

    def link(self, seconds):
        if not self.url or self.revision:
            return self.url
        sep = "&" if "?" in self.url else "?"
        unit = "s" if "youtube.com/" in self.url else ""
        return f"{self.url}{sep}t={int(seconds)}{unit}"

    def moment(self, root, row):
        """Bind a claim to a real interval and the primary evidence it can cite."""
        _fields(row, "start end claim evidence sources")
        start, end = _seconds(row.get("start")), _seconds(row.get("end"))
        if start > end:
            raise WorkflowError("reversed video timestamps")
        label = f"{_clock(start)}–{_clock(end)}"
        claim = _text(row.get("claim"), "claim")
        if self.provider == "gemini":
            if "evidence" in row:
                raise WorkflowError("Gemini moments cannot cite a local file")
            if not any(_seconds(m["start"]) <= start <= end <= _seconds(m["end"])
                       for m in _items(self.data, "moments", required=True)):
                raise WorkflowError("timestamp outside the reported video moments")
            claim = f"Model-reported: {claim}"
        else:
            if end > _seconds(self.data.get("duration_seconds")):
                raise WorkflowError("timestamp outside the recording")
            name = row.get("evidence", "transcript.txt")
            if name == "transcript.txt":
                if self.data.get("caption_source") == "faster-whisper":
                    claim = f"(Automatic transcription) {claim}"
                valid = self.data.get("transcript") == name and any(
                    a <= end and start <= b for a, b in self.captions
                )
            else:
                valid = re.fullmatch(r"frames/\d{3}\.jpg", name) and any(
                    f["file"] == name and within(f, start, end)
                    for f in _items(self.data, "frames")
                )
            if not valid or name not in self.files:
                raise WorkflowError("expected the transcript or a frame within the cited interval")
        if self.url:
            if self.revision is None:
                label = f"[{label}]({self.link(start)})"
            resource = self.url
        else:
            resource = (self.folder / name).relative_to(root).as_posix()
        return start, resource, f"{label} {claim}"


def _page(graph, spec, kind, by):
    name = _id(spec.get("id"))
    if name in graph.paths:
        old = graph.page(name)
        if old.type != kind or old.status != "stable" or old.superseded_by:
            raise WorkflowError(f"{name} is not an active {kind} page")
        path = graph.config.root / old.path
        if path.resolve() != path:
            raise WorkflowError(f"cannot update a symlinked page {name}")
        fm, body = read_frontmatter(path)
        fm.pop("verified", None)
        fm.pop("dependency_revisions", None)
    else:
        title = _text(spec.get("title"), "title")
        fm = {"type": kind, "title": title, "summary": _text(spec.get("summary"), "summary"), "sources": []}
        body = f"# {title}\n"
    fm["generated"] = {"by": by, "at": graph.today}
    return fm, body


def _append_evidence(graph, evidence, source, fm, body, rows):
    marker = f"<!-- lecture {source} {evidence.folder.name} -->"
    if marker in body:
        raise WorkflowError("this snapshot has already been imported")
    refs = {}
    used = {str(s["id"]) for s in fm["sources"]}
    lines = []
    for _, resource, line in sorted(rows, key=lambda r: r[0]):
        if resource not in refs:
            number = len(refs) + 1
            while f"video-{source}-{number}" in used:
                number += 1
            sid = f"video-{source}-{number}"
            entry = cite(graph.config.root, resource, sid, graph.today)
            if evidence.revision:
                entry["revision"] = evidence.revision
            if "sha256" in entry:
                relative = (graph.config.root / resource).relative_to(evidence.folder).as_posix()
                if entry["sha256"] != evidence.files[relative]:
                    raise WorkflowError("snapshot changed during import")
            fm["sources"].append(entry)
            used.add(sid)
            refs[resource] = sid
        lines.append(f"- {line}[^{refs[resource]}]")
    heading = "Timeline" if fm["type"] == "source" else f"From [[{source}]]"
    return body.rstrip() + f"\n\n{marker}\n## {heading}\n\n" + "\n".join(lines) + "\n"


def _procedure(stage, root, proposal, concept, demo):
    """A video alone cannot establish that a procedure worked in this vault."""
    name = _id(proposal.get("name"))
    if (skills_source() / name).exists() or (root / "skills" / name).exists():
        raise WorkflowError(f"skill {name} already exists")
    task_id = _text(proposal.get("task"), "task ID")
    task = next((t for t in list_tasks(root) if t.id == task_id), None)
    if not task or task.status != "done" or task.path.resolve() != task.path:
        raise WorkflowError("a procedure requires a completed task")
    fm, body = read_frontmatter(task.path)
    validation = _text(proposal.get("validation"), "validation")
    findings = re.search(r"^## Findings[ \t]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    if (fm.get("type") != "task" or not findings or not validation.startswith(f"Validated [[{concept}]] ")
            or f"- {validation}" not in findings[1].splitlines()):
        raise WorkflowError(f"quote a 'Validated [[{concept}]] ...' bullet from the task's Findings")
    steps = [_text(step, "step") for step in _items(proposal, "steps", required=True)]
    folder = stage / "skills" / name
    if folder.exists():
        raise WorkflowError(f"duplicate skill name {name}")
    folder.mkdir(parents=True)
    description = _text(proposal.get("description"), "description")
    text = f"# {name}\n\n## Steps\n\n" + "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1))
    text += f"\n\n## Evidence\n\n- Demonstration in [[{concept}]] at {_clock(demo)}.\n- Task {task.id} — {validation}\n"
    write_frontmatter(folder / "SKILL.md", {"name": name, "description": description}, text)
    if issues := check_skill(folder):
        raise WorkflowError(", ".join(issues))
    return name


def _render(stage, graph, plan, evidence):
    root = graph.config.root
    source = _id(plan.get("id"))
    by = _text(plan.get("by"), "by")
    source_fm, source_body = _page(graph, plan, "source", by)
    timeline, skills, dependencies = [], [], {source: source_fm.get("depends_on", [])}
    for concept in _items(plan, "concepts", required=True):
        _fields(concept, "id title summary depends_on moments links questions procedure")
        name = _id(concept.get("id"))
        if name in dependencies:
            raise WorkflowError(f"duplicate page ID {name}")
        fm, body = _page(graph, concept, "concept", by)
        deps = [_id(dep) for dep in _items(concept, "depends_on")]
        dependencies[name] = list(dict.fromkeys(fm.get("depends_on", []) + deps))
        if dependencies[name]:
            fm["depends_on"] = dependencies[name]
        moments = []
        for m in _items(concept, "moments", required=True):
            primary = evidence.moment(root, m)
            moments.append(primary)
            for ref in _items(m, "sources"):
                page = next((p for p in evidence.manifest.get("documents", []) if p["id"] == ref), None)
                if page is None or not re.fullmatch(r"d[0-9]+:p[0-9]+", str(ref)):
                    raise WorkflowError("expected a page in the selected video documents")
                path = (evidence.folder / page["file"]).relative_to(root).as_posix()
                moments.append((primary[0], path, f"{_clock(primary[0])} Supporting material {ref}"))
        body = _append_evidence(graph, evidence, source, fm, body, moments)
        timeline.extend((start, resource, f"[[{name}]] {line}") for start, resource, line in moments)
        links = [_id(link) for link in _items(concept, "links")]
        for link in links:
            target = graph.page(link)
            if (link == name or target.status != "stable" or target.superseded_by or not target.sources
                    or check_freshness(target, graph.config, graph.today, graph=graph)):
                raise WorkflowError(f"review linked page {link} first")
        if links:
            body += "\nSee also " + ", ".join(f"[[{link}]]" for link in links) + ".\n"
        questions = [_text(q, "practice question") for q in _items(concept, "questions")]
        if questions:
            body += "\n## Practice\n\n" + "".join(f"- {q}\n" for q in questions)
        write_frontmatter(stage / f"{name}.md", fm, body)
        if "procedure" in concept:
            proposal = concept["procedure"]
            _fields(proposal, "demo name description task validation steps")
            demo = _seconds(proposal.get("demo"))
            if not any(m["start"] <= demo <= m["end"] for m in concept["moments"]):
                raise WorkflowError("procedure demo must be within a cited moment")
            skills.append(_procedure(stage, root, proposal, name, demo))

    body = _append_evidence(graph, evidence, source, source_fm, source_body, timeline)
    write_frontmatter(stage / f"{source}.md", source_fm, body)
    try:
        order = TopologicalSorter({k: [d for d in v if d in dependencies] for k, v in dependencies.items()})
        return list(order.static_order()), skills
    except CycleError as exc:
        raise WorkflowError("dependency cycle: " + " -> ".join(exc.args[1])) from exc


def _validate_batch(stage, config, today, order):
    # Project the proposed graph in memory. The real promotion still checks
    # each prerequisite against the live wiki and records its actual revision.
    graph = DependencyGraph(config, today)
    for name in order:
        graph.paths[name] = [stage / f"{name}.md"]
    for name in order:
        page = graph.page(name)
        page.dependency_revisions = graph.pins(page, refresh=True)
        if signals := check_freshness(page, config, today, graph=graph):
            raise WorkflowError(f"{name}: {signals[0].message}")
    if config.deployment == "work":
        if issues := work_issues(config.root, [graph.page(name) for name in order]):
            raise WorkflowError(issues[0].message)


def _publish(stage, drafts, write):
    files = [p.relative_to(stage) for p in stage.rglob("*") if p.is_file()]
    for file in files:
        dest = drafts / file
        if (dest.resolve() != dest or dest.exists() or dest.is_symlink()
                or (file.name == "SKILL.md" and dest.parent.exists())):
            raise WorkflowError(f"refusing to overwrite or follow a symlink at drafts/{file}")
    if not write:
        return
    created, folders = [], []
    try:
        drafts.mkdir(exist_ok=True)
        for file in files:
            dest = drafts / file
            if file.name == "SKILL.md":
                dest.parent.mkdir(parents=True)
                folders.append(dest.parent)
            # Staging and drafts share a filesystem. Link only complete files,
            # failing if another agent created a draft after the preview.
            dest.hardlink_to(stage / file)
            created.append(dest)
    except OSError:
        for dest in created:
            dest.unlink(missing_ok=True)
        for folder in folders:
            folder.rmdir()
        raise


def import_video(root: Path, folder: Path, plan: dict, today: date, *, write: bool = False) -> dict:
    config = load_config(root)
    allowed = "id title summary by concepts"
    _fields(plan, allowed + (" url revision" if config.deployment == "work" else ""))
    evidence = Evidence.open(config, folder, plan)
    graph = DependencyGraph(config, today)
    with TemporaryDirectory(dir=root, prefix=".video-review-") as tmp:
        stage = Path(tmp)
        order, skills = _render(stage, graph, plan, evidence)
        if config.inbox_max is not None and len(draft_files(root)) + len(order) > config.inbox_max:
            raise WorkflowError("this import would exceed the draft inbox limit")
        _validate_batch(stage, config, today, order)
        _publish(stage, root / "drafts", write)
        return {
            "written": write, "provider": evidence.provider, "review_order": order,
            "updates": [name for name in order if name in graph.paths], "skill_drafts": skills,
            "drafts": {p.relative_to(stage).as_posix(): p.read_text(encoding="utf-8")
                       for p in sorted(stage.rglob("*.md"))} if not write else {},
        }
