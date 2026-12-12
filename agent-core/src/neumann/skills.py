"""Install agent-core/skills into the skill folders that agent tools read.

`~/.agents/skills` is the cross-tool folder (OpenCode, Codex CLI, Gemini CLI, Copilot);
`~/.claude/skills` is Claude Code's. Skills are symlinked, so editing them in agent-core
updates every tool at once.
"""

from __future__ import annotations

from pathlib import Path

CANDIDATE_DIRS = (".agents/skills", ".claude/skills")


def skills_source() -> Path:
    return Path(__file__).resolve().parents[2] / "skills"


def default_skill_dirs(home: Path) -> list[Path]:
    return [home / rel for rel in CANDIDATE_DIRS if (home / rel).is_dir()]


def link_skills(source: Path, targets: list[Path]) -> list[tuple[str, Path, str]]:
    report = []
    skills = sorted(d for d in source.iterdir() if d.is_dir() and (d / "SKILL.md").is_file())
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
