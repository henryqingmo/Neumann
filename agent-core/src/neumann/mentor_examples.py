"""Teaching examples are style demonstrations. They never enter the wiki index."""

from __future__ import annotations

import math
import re
import sqlite3
import struct
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from neumann.embeddings import EmbeddingError, configured_encoder, unit
from neumann.errors import WorkflowError
from neumann.index import tokenize
from neumann.page import read_frontmatter
from neumann.sections import digest
from neumann.semantic import BATCH
from neumann.vault import load_config

DEFAULTS = Path(__file__).resolve().parent / "mentor_defaults"
PROFILES = ("personality", "learning-preferences", "goals")
STRATEGIES = ("hint", "prediction", "counterexample", "trace", "intuition", "direct", "prioritize")
MODES = ("guide", "explain")


@dataclass(frozen=True)
class Example:
    id: str
    mode: str
    strategy: str
    cue: str
    prompt: str
    reply: str

    def __post_init__(self):
        if (not isinstance(self.id, str) or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", self.id)
                or len(self.id) > 80 or self.mode not in MODES or self.strategy not in STRATEGIES):
            raise WorkflowError("invalid example ID, mode or teaching strategy")
        for value, limit in ((self.cue, 160), (self.prompt, 500), (self.reply, 1000)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise WorkflowError(f"missing or oversized text in example {self.id}")


def _examples(rows):
    if not isinstance(rows, list) or not rows:
        raise WorkflowError("expected a nonempty examples list")
    try:
        result = [Example(**row) for row in rows]
    except TypeError as exc:
        raise WorkflowError("each example needs id, mode, strategy, cue, prompt and reply") from exc
    if len({e.id for e in result}) != len(result):
        raise WorkflowError("duplicate example ID")
    return result


def local(root: Path, name: str) -> Path:
    path = root / "learner" / name
    if path.resolve() != path or path.is_symlink():
        raise WorkflowError("mentor files must stay inside this vault without symlinks")
    return path


def _profile_text(path):
    text = path.read_text(encoding="utf-8").strip()
    if not text or len(text) > 3000:
        raise WorkflowError(f"{path.name} must contain 1–3000 characters")
    return text


def profile(root, personal):
    result = {}
    for name in PROFILES:
        path = local(root, f"profile/{name}.md")
        result[name] = _profile_text(path if path.exists() else DEFAULTS / path.name)
    if personal:
        extra = local(root, "profile/personal.md")
        if extra.exists():
            result["personal"] = _profile_text(extra)
    return result


def initialize(root: Path, pack: Path | None = None):
    """Seed absent Markdown files. Re-running never replaces learner edits."""
    deployment = load_config(root).deployment
    if deployment not in ("personal", "work"):
        raise WorkflowError("expected a personal or work vault")
    pending = {local(root, f"profile/{key}.md"): (None, _profile_text(DEFAULTS / f"{key}.md"))
               for key in PROFILES}
    if pack:
        if deployment != "personal":
            raise WorkflowError("personal packs require a personal vault")
        data = yaml.safe_load(pack.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data) != {"profile", "examples"}:
            raise WorkflowError("expected a curated pack with profile and examples")
        text = data["profile"]
        if not isinstance(text, str) or not text.strip() or len(text) > 3000:
            raise WorkflowError("personal profile must contain 1–3000 characters")
        pending[local(root, "profile/personal.md")] = None, text.strip()
        for example in _examples(data["examples"]):
            if len(example.id) > 71:
                raise WorkflowError("personal example IDs must fit 71 characters")
            fm = {"mode": example.mode, "strategy": example.strategy, "cue": example.cue,
                  "prompt": example.prompt, "personal": True}
            pending[local(root, f"examples/personal-{example.id}.md")] = fm, example.reply.strip()
    folder = local(root, "examples")
    folder.mkdir(parents=True, exist_ok=True)
    created, kept = [], []
    for path, (fm, body) in pending.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Publish complete files without replacing a concurrent edit.
            with TemporaryDirectory(dir=path.parent) as tmp:
                stage = Path(tmp) / "record"
                with stage.open("w", encoding="utf-8") as out:
                    if fm:
                        out.write("---\n" + yaml.safe_dump(fm, sort_keys=False, allow_unicode=True) + "---\n")
                    out.write(body + "\n")
                path.hardlink_to(stage)
        except FileExistsError:
            kept.append(path.name)
        else:
            created.append(path.name)
    return {"created": created, "kept": kept}


def examples(root: Path, personal: bool):
    defaults = _examples(yaml.safe_load((DEFAULTS / "examples.yaml").read_text(encoding="utf-8")))
    bank = {e.id: e for e in defaults}
    for path in sorted(local(root, "examples").glob("*.md")):
        if not personal and path.name.startswith("personal-"):
            continue
        fm, reply = read_frontmatter(local(root, f"examples/{path.name}"))
        if not isinstance(fm, dict):
            raise WorkflowError(f"invalid example header in {path.name}")
        if not personal and fm.get("personal"):
            continue
        bank[path.stem] = Example(path.stem, fm.get("mode"), fm.get("strategy"), fm.get("cue"),
                                  fm.get("prompt"), reply.strip())
    return list(bank.values())


def _cache(root):
    git = root / ".git"
    if not git.is_dir() or git.is_symlink():
        return ":memory:"
    path = git / "neumann-mentor.sqlite3"
    if path.is_symlink():
        raise EmbeddingError("expected a local mentor cache")
    return path


def _similarities(config, query, items):
    """Only the query and short retrieval cues may reach the opt-in encoder."""
    encoder = configured_encoder(config)
    needle = unit(encoder.encode([query], query=True)[0])
    vector = struct.Struct(f"<{len(needle)}f")
    cues = {digest(e.cue): e.cue for e in items}
    scores = {}
    with closing(sqlite3.connect(_cache(config.root))) as db:
        db.execute("CREATE TABLE IF NOT EXISTS cues(space TEXT, hash BLOB, vector BLOB, PRIMARY KEY(space, hash))")
        cached = dict(db.execute("SELECT hash, vector FROM cues WHERE space=?", (encoder.space,)))
        for batch in batched([key for key in cues if key not in cached], BATCH):
            raw = encoder.encode([cues[key] for key in batch])
            with db:
                for key, values in zip(batch, raw, strict=True):
                    normalized = unit(values)
                    if len(normalized) != len(needle):
                        raise EmbeddingError("inconsistent mentor embedding dimensions")
                    cached[key] = vector.pack(*normalized)
                    db.execute("INSERT OR REPLACE INTO cues VALUES (?, ?, ?)", (encoder.space, key, cached[key]))
        for key in cues:
            blob = cached[key]
            if not isinstance(blob, bytes) or len(blob) != vector.size:
                raise EmbeddingError("invalid mentor cache or changed embedding dimension")
            score = math.sumprod(needle, vector.unpack(blob))
            if not math.isfinite(score):
                raise EmbeddingError("invalid cached mentor vector")
            if score >= encoder.min_cosine:
                scores[key] = score
    return scores


_STOP = set("a an and are at be can do does for from how i in is it me my of on or so that the this to what why with".split())


def _terms(text):
    return set(re.findall(r"\w+", tokenize(text.casefold()))) - _STOP


def select(config, mode, query, preferences, hybrid=False):
    items = [e for e in examples(config.root, config.deployment == "personal")
             if e.mode == mode and preferences.get(e.strategy) != "avoid"]
    if not items:
        return [], None
    semantic, warning = {}, None
    if hybrid:
        try:
            semantic = _similarities(config, query, items)
        except (EmbeddingError, sqlite3.Error, OSError) as exc:
            warning = f"using local example matching only ({exc})"
    terms = _terms(query)
    counts = Counter(t for e in items for t in _terms(e.cue + " " + e.prompt))
    weights = {t: 1 + math.log((len(items) + 1) / (counts[t] + 1)) for t in terms}
    ranked = []
    for e in items:
        cue, prompt = _terms(e.cue), _terms(e.prompt)
        overlap = terms & (cue | prompt)
        cosine = max(0, semantic.get(digest(e.cue), 0))
        # One word such as "latency" is weak evidence for a multi-term query.
        if not cosine and len(terms) >= 3 and len(overlap) < 2:
            continue
        score = sum(weights[t] * (2 if t in cue else 1) for t in sorted(overlap)) + 6 * cosine
        if score > 0:
            if preferences.get(e.strategy) == "prefer":
                score *= 1.5
            ranked.append((score, e))
    ranked.sort(key=lambda pair: (-pair[0], pair[1].id))
    # A lone shared word should not crowd a much better match.
    return [e for score, e in ranked[:2] if score >= ranked[0][0] * 0.5], warning
