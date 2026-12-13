"""`neumann doctor`: is this machine's Neumann setup complete and working?

Meant for a fresh install, for example on a work laptop: vault, git, hook, lint,
skills linked into every agent tool, and the global instructions block.
"""

from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

from neumann.instructions import MANAGED_BLOCK, default_instruction_files
from neumann.lint import lint_vault
from neumann.skills import default_skill_dirs
from neumann.vault import load_config
from neumann.vaultgit import is_repo


def run_checks(root: Path, home: Path, shared_skills: Path, today: date, *,
               instructions_file: Path | None = None,
               external_dirs: list[Path] | None = None) -> list[tuple[str, bool, str]]:
    results = []

    def check(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))

    config = load_config(root)
    check("vault", (root / "neumann.toml").is_file(), f"{root} ({config.deployment or 'deployment not set'})")
    check("git", is_repo(root), "vault is a git repository" if is_repo(root) else "run `git init` in the vault")

    hook = root / ".git" / "hooks" / "pre-commit"
    python = re.search(r'exec "([^"]+)"', hook.read_text()) if hook.is_file() else None
    hook_ok = bool(python) and Path(python.group(1)).exists() and hook.stat().st_mode & 0o111
    check("pre-commit hook", bool(hook_ok), "installed" if hook_ok else "run `neumann hooks install`")

    errors = [i for i in lint_vault(root, today) if i.severity == "error"]
    check("lint", not errors, "no errors" if not errors else f"{len(errors)} error(s): run `neumann lint`")

    skills = [d for src in (shared_skills, root / "skills") if src.is_dir()
              for d in src.iterdir() if (d / "SKILL.md").is_file()]
    if external_dirs is not None:
        expected = {shared_skills.resolve(), (root / "skills").resolve()}
        matches = {path.resolve() for path in external_dirs} == expected
        readable = all(path.is_dir() for path in expected) and all(
            os.access(skill / "SKILL.md", os.R_OK) for skill in skills
        )
        unique = len({skill.name for skill in skills}) == len(skills)
        ok = matches and readable and unique and bool(skills)
        detail = f"{len(skills)} skill(s) in supplied directories" if ok else (
            "check duplicate skill names" if not unique else "compare with `neumann skills paths`")
        check("external skills", ok, detail)
    else:
        targets = default_skill_dirs(home)
        missing = [f"{t}/{s.name}" for t in targets for s in skills
                   if not ((t / s.name).is_symlink() and (t / s.name).resolve() == s.resolve())]
        check("skills linked", bool(targets) and not missing,
              f"{len(skills)} skill(s) in {len(targets)} folder(s)" if targets and not missing
              else "run `neumann skills link`" + (f" (missing {missing[0]}…)" if missing else " (no skill folders found)"))

    files = [instructions_file] if instructions_file else default_instruction_files(home)
    without = [f for f in files if not (f.is_file() and MANAGED_BLOCK in f.read_text())]
    check("global instructions", bool(files) and not without,
          f"block current in {len(files)} file(s)" if files and not without else "run `neumann instructions install`")
    return results
