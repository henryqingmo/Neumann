"""Vaults under git: creating a vault, committing approved changes, spotting direct wiki edits.

promote and verify commit what they change, so in a healthy vault wiki/ is always
clean. Anything uncommitted under wiki/ was written by something other than them.
"""

from __future__ import annotations

import shutil
import subprocess
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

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
        ["git", "-C", str(root), "--literal-pathspecs", "ls-files", "--error-unmatch", "--", path], capture_output=True
    ).returncode == 0


def commit_paths(root: Path, paths: list[str], message: str) -> None:
    present = [p for p in dict.fromkeys(paths) if (root / p).exists() or _tracked(root, p)]
    if not present:
        raise GitError("no paths to commit")
    # A path-limited commit leaves other staged hunks alone. Avoid overwriting
    # an existing partial stage of a file this operation itself needs to stage.
    literal = "--literal-pathspecs"
    if run_git(root, literal, "diff", "--cached", "--name-only", "--", *present):
        raise GitError("an affected path already has staged changes; commit or unstage it first")
    try:
        run_git(root, literal, "add", "-A", "--", *present)
        run_git(root, literal, "commit", "--only", "-q", "-m", message, "--", *present)
    except GitError:
        run_git(root, literal, "reset", "-q", "--", *present)
        raise


@contextmanager
def vault_change(root: Path, files: list[Path], message: str, *, evidence: tuple[str, ...] = ()):
    """Restore just the affected files on a failed write or commit. Evidence is read-only."""
    try:
        if is_repo(root) and uncommitted_wiki(root):
            raise WorkflowError("uncommitted wiki edits; review them before promoting or verifying")
        for path in files:
            if path.is_symlink() or path.resolve() != root.resolve() / path.relative_to(root):
                raise WorkflowError(f"expected an ordinary vault path: {path}")
        with TemporaryDirectory(dir=root, prefix=".neumann-") as folder:
            backups = {}
            for i, path in enumerate(files):
                if path.exists():
                    backup = Path(folder) / str(i)
                    if path.is_dir():
                        shutil.copytree(path, backup, symlinks=True)
                    else:
                        shutil.copy2(path, backup)
                    backups[path] = backup
            try:
                yield
                if is_repo(root):
                    paths = [str(p.relative_to(root)) for p in files]
                    commit_paths(root, [*paths, *evidence], message)
            except BaseException:
                for path in files:
                    if path.is_dir():
                        shutil.rmtree(path)
                    if path in backups:
                        backups[path].replace(path)
                    else:
                        path.unlink(missing_ok=True)
                raise
    except (GitError, OSError) as exc:
        raise WorkflowError(f"could not complete {message}: {exc}") from exc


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
    run_git(path, "add", "-A", "--", ".")
    run_git(path, "commit", "-q", "-m", f"Create {deployment} vault ({today.isoformat()})")
    return path
