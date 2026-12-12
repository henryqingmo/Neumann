"""The vault's git pre-commit hook: wiki pages change only through promote and verify.

It works under any agent tool, because it lives in the vault rather than in a harness.
A person can still bypass it with `git commit --no-verify`; agents are told never to.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from neumann.lint import lint_vault
from neumann.vaultgit import added_lines, staged_changes

HOOK = """\
#!/bin/sh
# Installed by `neumann hooks install`: wiki pages change only through
# `neumann promote` and `neumann verify`, and the vault must lint without errors.
exec "{python}" -m neumann hook pre-commit --vault "$(git rev-parse --show-toplevel)"
"""


def install_hook(root: Path) -> Path:
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(HOOK.format(python=sys.executable))
    hook.chmod(0o755)
    return hook


def pre_commit_problems(root: Path, today: date) -> list[str]:
    problems = [
        f"lint {i.code} on {i.page}: {i.message}"
        for i in lint_vault(root, today, check_git=False)
        if i.severity == "error"
    ]
    log_additions = "\n".join(added_lines(root, "wiki/log.md"))
    for _status, path in staged_changes(root, "wiki"):
        if path in ("wiki/index.md", "wiki/log.md"):
            continue
        if f"[[{Path(path).stem}]]" not in log_additions:
            problems.append(
                f"{path} changed without a matching wiki/log.md entry. Wiki pages change only "
                "through `neumann promote` (drafts) or `neumann verify`."
            )
    return problems
