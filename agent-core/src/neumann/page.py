"""Load one wiki page and check it against schema/page-schema.md.

Only per-page rules live here. Rules that need the whole vault (duplicate ids,
links, index, freshness) live in lint.py and freshness.py.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import yaml

PAGE_TYPES = {"term", "concept", "service", "tool", "procedure", "decision", "lesson", "question", "source"}
LIFECYCLE = {"draft", "stable", "deprecated"}
REQUIRED = ("type", "title", "summary", "generated", "sources")
NO_SOURCES_ALLOWED = {"question"}
RELATIONS = {"calls", "implemented_by", "deployed_via", "owned_by", "requires", "affected_by"}

SEVERITY = {
    "frontmatter-missing": "error",
    "frontmatter-invalid": "error",
    "field-missing": "error",
    "field-invalid": "error",
    "relation-invalid": "error",
    "no-sources": "error",
    "source-invalid": "error",
    "wiki-cites-wiki": "error",
    "citation-unknown": "error",
    "source-unused": "warning",
}

_FRONTMATTER = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*\n?", re.DOTALL | re.MULTILINE)
_FENCED = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.DOTALL | re.MULTILINE)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_FOOTNOTE = re.compile(r"\[\^([^\]\s]+)\]")
_INFERRED = re.compile(r"\^\[inferred\]")
_WIKILINK = re.compile(r"\[\[([^\]]+)\]\]")
_REPO = re.compile(r"\Arepo://([^/#]+)/([^#]+)(?:#.*)?\Z")


@dataclass(frozen=True)
class Issue:
    code: str
    severity: str
    page: str
    message: str


@dataclass(frozen=True)
class Actor:
    by: str
    at: date
    page_revision: str | None = None


@dataclass(frozen=True)
class Source:
    id: str
    resource: str
    kind: str  # "url" | "repo" | "raw" | "invalid"
    title: str | None = None
    accessed: date | None = None
    last_modified: date | None = None
    revision: str | None = None
    commit: str | None = None
    sha256: str | None = None
    repo: str | None = None  # repo:// only
    path: str | None = None  # repo:// path inside the repo, or raw/ path inside the vault


@dataclass
class Page:
    id: str
    path: Path
    type: str | None = None
    title: str | None = None
    summary: str | None = None
    status: str = "stable"
    sources: list[Source] = field(default_factory=list)
    generated: Actor | None = None
    verified: list[Actor] = field(default_factory=list)
    stale_after: date | None = None
    recorded_at: date | None = None
    valid_from: date | None = None
    superseded_by: str | None = None
    tags: list[str] = field(default_factory=list)
    relations: dict[str, list[str]] = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)
    dependency_revisions: dict[str, str] = field(default_factory=dict)
    revision: str = ""
    body: str = ""
    citations: set[str] = field(default_factory=set)
    links: set[str] = field(default_factory=set)
    inferred_count: int = 0

    @property
    def relation_targets(self) -> set[str]:
        return {name for names in self.relations.values() for name in names}


def _bare_ids(value) -> bool:
    return isinstance(value, list) and all(
        isinstance(d, str) and d.strip() and d == d.strip() and not d.endswith(".md")
        and not any(ch in d for ch in "[]|#/\\") and d.casefold() not in ("index", "log")
        for d in value
    )


def page_revision(page_id: str, fm: dict, body: str) -> str:
    """Fingerprint the claims and evidence independently of the review lifecycle."""
    ignored = {"verified", "stale_after", "generated", "recorded_at", "tags"}
    content = {k: v for k, v in fm.items() if k not in ignored}
    if isinstance(content.get("sources"), list):
        content["sources"] = [
            {k: v for k, v in source.items() if k != "accessed"} if isinstance(source, dict) else source
            for source in content["sources"]
        ]
    canonical = yaml.safe_dump([page_id, content, body], sort_keys=True, allow_unicode=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_page(path: Path, vault_root: Path) -> tuple[Page | None, list[Issue]]:
    """Parse a page. Returns (None, issues) only when there is no usable frontmatter."""
    page_id = path.stem
    issues: list[Issue] = []

    def issue(code: str, message: str) -> None:
        issues.append(Issue(code, SEVERITY[code], page_id, message))

    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER.match(text)
    if not match:
        issue("frontmatter-missing", "page has no --- frontmatter block")
        return None, issues
    try:
        fm = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        issue("frontmatter-invalid", f"frontmatter is not valid YAML: {exc.problem or exc}")
        return None, issues
    if not isinstance(fm, dict):
        issue("frontmatter-invalid", "frontmatter must be a mapping")
        return None, issues

    page = Page(id=page_id, path=path.relative_to(vault_root), body=text[match.end():])

    page.revision = page_revision(page_id, fm, page.body)
    for name in REQUIRED:
        if name not in fm:
            issue("field-missing", f"required field `{name}` is missing")

    page.type = fm.get("type")
    if "type" in fm and (not isinstance(page.type, str) or page.type not in PAGE_TYPES):
        issue("field-invalid", f"type `{page.type}` is not one of {sorted(PAGE_TYPES)}")

    for name in ("title", "summary"):
        value = fm.get(name)
        if name in fm and not (isinstance(value, str) and value.strip()):
            issue("field-invalid", f"`{name}` must be a non-empty string")
        setattr(page, name, value if isinstance(value, str) else None)

    status = fm.get("status", "stable")
    if not isinstance(status, str) or status not in LIFECYCLE:
        issue("field-invalid", f"status `{status}` is not one of {sorted(LIFECYCLE)}")
    else:
        page.status = status

    if "generated" in fm:
        page.generated = _actor(fm["generated"])
        if page.generated is None:
            issue("field-invalid", "`generated` must be a mapping with `by` and a date `at`")

    if "verified" in fm:
        raw = fm["verified"]
        actors = [_actor(v) for v in raw] if isinstance(raw, list) else [None]
        if None in actors:
            issue("field-invalid", "`verified` must be a list of mappings with `by` and a date `at`")
        page.verified = [a for a in actors if a is not None]

    for name in ("stale_after", "recorded_at", "valid_from"):
        if name in fm:
            value = _as_date(fm[name])
            if value is None:
                issue("field-invalid", f"`{name}` must be a date (YYYY-MM-DD)")
            setattr(page, name, value)

    if fm.get("superseded_by") is not None:
        target = fm["superseded_by"]
        if not isinstance(target, str) or re.search(r"[\[\]|#/]", target) or target.endswith(".md"):
            issue("field-invalid", "`superseded_by` must be a bare page id, not a link or path")
        else:
            page.superseded_by = target

    relations = fm.get("relations", {})
    if not isinstance(relations, dict):
        issue("relation-invalid", "`relations` must map relationship names to lists of page IDs")
    else:
        for kind, names in relations.items():
            if kind not in RELATIONS:
                issue("relation-invalid", f"unknown relationship `{kind}`, choose from {sorted(RELATIONS)}")
            elif not names or not _bare_ids(names) or len(set(names)) != len(names) or page_id in names:
                issue("relation-invalid", f"`{kind}` needs unique bare page IDs, excluding this page")
            else:
                page.relations[kind] = names

    dependencies = fm.get("depends_on", [])
    if not _bare_ids(dependencies):
        issue("field-invalid", "`depends_on` must be a list of bare wiki page IDs")
    elif len(set(dependencies)) != len(dependencies) or page_id in dependencies:
        issue("field-invalid", "duplicate or self dependency in `depends_on`")
    else:
        page.depends_on = dependencies

    pins = fm.get("dependency_revisions", {})
    if isinstance(pins, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in pins.items()):
        page.dependency_revisions = pins
    else:
        issue("field-invalid", "`dependency_revisions` must map page IDs to revisions")

    tags = fm.get("tags", [])
    if not (isinstance(tags, list) and all(isinstance(t, str) for t in tags)):
        issue("field-invalid", "`tags` must be a list of strings")
    else:
        page.tags = tags

    if "sources" in fm:
        raw_sources = fm["sources"]
        if not isinstance(raw_sources, list):
            issue("field-invalid", "`sources` must be a list")
            raw_sources = []
        page.sources = _parse_sources(raw_sources, issue)
        if not raw_sources and page.type not in NO_SOURCES_ALLOWED:
            issue("no-sources", f"a `{page.type}` page needs at least one source")

    _parse_body(page)
    source_ids = {s.id for s in page.sources}
    for label in sorted(page.citations - source_ids):
        issue("citation-unknown", f"[^{label}] does not name a source of this page")
    for source in page.sources:
        if source.id not in page.citations:
            issue("source-unused", f"source `{source.id}` is never cited in the body")

    return page, issues


def read_frontmatter(path: Path) -> tuple[dict, str]:
    """Raw frontmatter mapping and the untouched body, for commands that rewrite a page."""
    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER.match(text)
    if not match:
        raise ValueError(f"{path} has no frontmatter")
    return yaml.safe_load(match.group(1)) or {}, text[match.end():]


def write_frontmatter(path: Path, fm: dict, body: str) -> None:
    """Rewrite only the frontmatter; the body is written back byte for byte."""
    dumped = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True, width=10_000)
    path.write_text(f"---\n{dumped}---\n{body}", encoding="utf-8")


def _parse_sources(raw_sources: list, issue) -> list[Source]:
    sources: list[Source] = []
    seen: set[str] = set()
    for entry in raw_sources:
        if not isinstance(entry, dict) or not entry.get("id") or not entry.get("resource"):
            issue("source-invalid", f"source {entry!r} needs both `id` and `resource`")
            continue
        sid, resource = str(entry["id"]), str(entry["resource"]).strip()
        if sid in seen:
            issue("source-invalid", f"source id `{sid}` is used twice")
            continue
        seen.add(sid)

        kind, repo, path = _classify(resource)
        if kind == "wiki":
            issue("wiki-cites-wiki", f"source `{sid}` points at a wiki page ({resource}); cite raw evidence instead")
            kind = "invalid"
        elif kind == "invalid":
            issue("source-invalid", f"source `{sid}` has an unrecognised resource: {resource}")
        elif kind == "repo" and not entry.get("commit"):
            issue("source-invalid", f"code source `{sid}` needs the `commit` it was read at")
            kind = "invalid"

        sources.append(
            Source(
                id=sid,
                resource=resource,
                kind=kind,
                title=entry.get("title"),
                accessed=_as_date(entry.get("accessed")),
                last_modified=_as_date(entry.get("last_modified")),
                revision=_opt_str(entry.get("revision")),
                commit=_opt_str(entry.get("commit")),
                sha256=_opt_str(entry.get("sha256")),
                repo=repo,
                path=path,
            )
        )
    return sources


def _classify(resource: str) -> tuple[str, str | None, str | None]:
    if "[[" in resource:
        return "wiki", None, None
    local = resource.removeprefix("./")
    if local.startswith(("wiki/", "drafts/")):
        return "wiki", None, None
    if resource.startswith(("https://", "http://")):
        return "url", None, None
    if resource.startswith("repo://"):
        m = _REPO.match(resource)
        return ("repo", m.group(1), m.group(2)) if m else ("invalid", None, None)
    if local.startswith("raw/") and len(local) > len("raw/") and ".." not in Path(local).parts:
        return "raw", None, local
    return "invalid", None, None


def _parse_body(page: Page) -> None:
    prose = _strip_code(page.body)
    page.citations = set(_FOOTNOTE.findall(prose))
    page.inferred_count = len(_INFERRED.findall(prose))
    page.links = extract_links(prose)


def _strip_code(text: str) -> str:
    return _INLINE_CODE.sub("", _FENCED.sub("", text))


def extract_links(text: str) -> set[str]:
    """Page ids that `[[wikilinks]]` in markdown point at, ignoring code and attachments."""
    links = set()
    for target in _WIKILINK.findall(_strip_code(text)):
        name = target.split("|", 1)[0].split("#", 1)[0].strip()
        name = name.rsplit("/", 1)[-1]
        if name.endswith(".md"):
            name = name[: -len(".md")]
        elif "." in name:
            continue  # an attachment embed such as ![[diagram.png]], not a page
        if name:
            links.add(name)
    return links


def _actor(value) -> Actor | None:
    if not isinstance(value, dict):
        return None
    by, at = value.get("by"), _as_date(value.get("at"))
    if not (isinstance(by, str) and by.strip()) or at is None:
        return None
    return Actor(by=by.strip(), at=at, page_revision=value.get("page_revision"))


def _as_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            return None
    return None


def _opt_str(value) -> str | None:
    return None if value is None else str(value)
