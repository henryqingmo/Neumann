"""A three-line block in each agent tool's global instructions file.

Skills load on demand, by matching their description against the request. A plain
"fix this test" never mentions Neumann, so a tool may not load neumann-teach or
neumann-task. This always-loaded block tells every tool that the vault exists and when
to reach for those skills. It is kept short: always-loaded context costs tokens on
every request.
"""

from __future__ import annotations

import re
from pathlib import Path

BLOCK_START = "<!-- neumann:start (managed by `neumann instructions install`; edits here are overwritten) -->"
BLOCK_END = "<!-- neumann:end -->"
BODY = """\
## Neumann
I keep a Neumann vault (`neumann status` shows where). Before engineering work or explanations, follow neumann-teach and load `neumann mentor context <topic>` (includes `neumann dial <topic>`). Follow neumann-task for non-trivial assignments, including deployments and rollbacks. Check shared experience before starting and report each attempt in the task note. If your tool doesn't load skills itself, use `neumann skills paths` to locate <name>/SKILL.md or read `~/.agents/skills/<name>/SKILL.md`.
Never edit the vault's `wiki/` directly: new knowledge goes to `drafts/`, and only I promote or verify."""
MANAGED_BLOCK = f"{BLOCK_START}\n{BODY}\n{BLOCK_END}"

# Global instruction files, by tool. A file is a target when its tool's folder exists.
CANDIDATES = (
    ".claude/CLAUDE.md",  # Claude Code
    ".codex/AGENTS.md",  # Codex CLI
    ".config/opencode/AGENTS.md",  # OpenCode
    ".gemini/GEMINI.md",  # Gemini CLI
)


def default_instruction_files(home: Path) -> list[Path]:
    return [home / rel for rel in CANDIDATES if (home / rel).parent.is_dir()]


def install_instructions(targets: list[Path]) -> list[tuple[Path, str]]:
    pattern = re.compile(re.escape(BLOCK_START.split(" (")[0]) + r".*?" + re.escape(BLOCK_END), re.DOTALL)
    report = []
    for target in targets:
        text = target.read_text(encoding="utf-8") if target.exists() else ""
        if pattern.search(text):
            new = pattern.sub(lambda _: MANAGED_BLOCK, text, count=1)
            status = "unchanged" if new == text else "updated"
        else:
            new = (text.rstrip("\n") + "\n\n" if text.strip() else "") + MANAGED_BLOCK + "\n"
            status = "added"
        if new != text:
            target.write_text(new, encoding="utf-8")
        report.append((target, status))
    return report
