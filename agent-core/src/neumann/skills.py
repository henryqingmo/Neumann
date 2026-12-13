"""Install agent-core/skills into the skill folders that agent tools read.

`~/.agents/skills` is the cross-tool folder (OpenCode, Codex CLI, Gemini CLI, Copilot);
`~/.claude/skills` is Claude Code's. Skills are symlinked, so editing them in agent-core
updates every tool at once.
"""

from __future__ import annotations

import re
import shutil
from datetime import date
from pathlib import Path

import yaml

from neumann.errors import WorkflowError
from neumann.instructions import default_instruction_files

PORTABLE_KEYS = {"name", "description"}  # the subset every agent tool reads


def skills_source() -> Path:
    return Path(__file__).resolve().parents[2] / "skills"


def default_skill_dirs(home: Path) -> list[Path]:
    """Include installed tools on first use, before their skills folders exist."""
    shared = home / ".agents/skills"
    claude = home / ".claude/skills"
    targets = []
    if shared.is_dir() or any(f.parent != claude.parent for f in default_instruction_files(home)):
        targets.append(shared)
    if claude.parent.is_dir():
        targets.append(claude)
    return targets


def link_skills(sources: Path | list[Path], targets: list[Path]) -> list[tuple[str, Path, str]]:
    """Symlink every skill in `sources` (agent-core's shared skills, a vault's own) into each target."""
    report = []
    folders = [sources] if isinstance(sources, Path) else sources
    skills = sorted(
        (d for src in folders if src.is_dir() for d in src.iterdir() if d.is_dir() and (d / "SKILL.md").is_file()),
        key=lambda d: d.name,
    )
    for skill in skills:
        for target in targets:
            target.mkdir(parents=True, exist_ok=True)
            dest = target / skill.name
            if dest.is_symlink() and dest.resolve() == skill.resolve():
                status = "already linked"
            elif dest.exists() or dest.is_symlink():
                status = "skipped: something else is there"
            else:
                dest.symlink_to(skill.resolve(), target_is_directory=True)
                status = "linked"
            report.append((skill.name, target, status))
    return report


def check_skill(folder: Path) -> list[str]:
    """Problems that would stop a skill working the same in every agent tool."""
    path = folder / "SKILL.md"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    match = re.match(r"\A---[ \t]*\n(.*?)^---[ \t]*$", text, re.DOTALL | re.MULTILINE)
    if not match:
        return [f"{path} has no --- frontmatter block"]
    try:
        fm = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        return [f"frontmatter is not valid YAML: {exc}"]
    if not isinstance(fm, dict) or not all(isinstance(key, str) for key in fm):
        return ["skill frontmatter must be a mapping with text keys"]
    problems = []
    name, description = fm.get("name"), fm.get("description")
    if name != folder.name:
        problems.append(f"name `{name}` must match the folder name `{folder.name}`")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name or ""):
        problems.append("name must be lowercase letters, digits and single hyphens")
    if not isinstance(description, str) or not description.strip():
        problems.append("description is missing: say when to use the skill")
    elif len(description) > 1024:
        problems.append(f"description is {len(description)} characters; the limit is 1024")
    extra = sorted(set(fm) - PORTABLE_KEYS)
    if extra:
        problems.append(f"non-portable frontmatter keys {extra}: keep to name and description")
    return problems


def promote_skill(root: Path, name: str, today: date) -> Path:
    """Move an approved skill draft into the vault's skills/ (and commit it, if the vault is a repo)."""
    from neumann.vaultgit import vault_change

    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
        raise WorkflowError("invalid skill name")

    draft = root / "drafts" / "skills" / name
    if not (draft / "SKILL.md").is_file():
        raise WorkflowError(f"no skill draft at drafts/skills/{name}/SKILL.md")
    problems = check_skill(draft)
    if problems:
        raise WorkflowError(f"drafts/skills/{name} isn't ready: " + "; ".join(problems))
    target = root / "skills" / name
    with vault_change(root, [target, draft], f"skill: {name} ({today.isoformat()})"):
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(draft), str(target))
    return target
