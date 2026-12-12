"""Vaults under git: creating a vault, committing approved changes, spotting direct wiki edits.

promote and verify commit what they change, so in a healthy vault wiki/ is always
clean. Anything uncommitted under wiki/ was written by something other than them.
"""

from __future__ import annotations

import subprocess
from datetime import date
from pathlib import Path

from neumann.errors import GitError, WorkflowError

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"
STORES = ("raw", "wiki", "learner", "tasks", "drafts", "skills", "evals")

NEUMANN_TOML = """\
# Vault settings read by `neumann`.
deployment = "{deployment}"

# Git checkouts that repo://<name>/... sources refer to, relative to this file.
[repos]

# Days a page stays fresh after `neumann promote` or `neumann verify`, by page type.
[review_days]
default = 180
service = 60
tool = 90
procedure = 90
concept = 365
term = 365

# How much the agent does for you per topic: do | explain | guide. `neumann dial` changes it.
[dial]
default = "explain"
debugging = "guide"

# Drafts waiting for review. `neumann check` fails above this, so agents stop adding more.
[inbox]
max_drafts = 15
"""


def is_repo(root: Path) -> bool:
    return (root / ".git").exists()


def run_git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise GitError((result.stdout + result.stderr).strip())
    return result.stdout


def _tracked(root: Path, path: str) -> bool:
    return subprocess.run(
        ["git", "-C", str(root), "ls-files", "--error-unmatch", "--", path], capture_output=True
    ).returncode == 0


def commit_paths(root: Path, paths: list[str], message: str) -> None:
    present = [p for p in dict.fromkeys(paths) if (root / p).exists() or _tracked(root, p)]
    run_git(root, "add", "-A", "--", *present)
    run_git(root, "commit", "-q", "-m", message)


def uncommitted_wiki(root: Path) -> list[str]:
    out = run_git(root, "status", "--porcelain", "--untracked-files=all", "--", "wiki")
    return [line[3:].split(" -> ")[-1] for line in out.splitlines() if line.strip()]


def staged_changes(root: Path, folder: str) -> list[tuple[str, str]]:
    out = run_git(root, "diff", "--cached", "--name-status", "--", folder)
    return [(parts[0], parts[-1]) for line in out.splitlines() if (parts := line.split("\t"))]


def added_lines(root: Path, path: str) -> list[str]:
    out = run_git(root, "diff", "--cached", "-U0", "--", path)
    return [line[1:] for line in out.splitlines() if line.startswith("+") and not line.startswith("+++")]


def init_vault(path: Path, deployment: str, today: date) -> Path:
    """Create a vault: the seven stores, settings, agent instructions, git and the pre-commit hook."""
    from neumann.hooks import install_hook  # hooks imports lint, which imports this module

    if deployment not in ("personal", "work"):
        raise WorkflowError("deployment is `personal` or `work`")
    if path.exists() and any(path.iterdir()):
        raise WorkflowError(f"{path} already has files; a vault needs an empty folder")
    for store in STORES:
        (path / store).mkdir(parents=True, exist_ok=True)
        if store != "wiki":
            (path / store / ".gitkeep").write_text("")
    (path / "wiki" / "index.md").write_text("# Index\n")
    (path / "wiki" / "log.md").write_text("# Log\n")
    (path / "evals" / "questions.yaml").write_text(
        "# Known-answer questions about this vault. Each: id, question, expect (strings the answer\n"
        "# must contain; `a|b` accepts either). Run with `neumann eval questions` / `neumann eval grade`.\n[]\n"
    )
    (path / "neumann.toml").write_text(NEUMANN_TOML.format(deployment=deployment))
    (path / "AGENTS.md").write_text((TEMPLATES / f"AGENTS.{deployment}.md").read_text())
    (path / "CLAUDE.md").write_text("@AGENTS.md\n")
    (path / ".gitignore").write_text(".obsidian/workspace*.json\n.obsidian/cache\n.DS_Store\n")

    run_git(path, "init", "-q")
    install_hook(path)
    commit_paths(path, ["."], f"Create {deployment} vault ({today.isoformat()})")
    return path
