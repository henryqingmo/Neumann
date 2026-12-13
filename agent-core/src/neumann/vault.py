"""Vault layout, vault settings (neumann.toml) and user settings (~/.config/neumann/config.toml)."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

SPECIAL_FILES = ("index.md", "log.md")  # live at the wiki root and carry no frontmatter


class VaultNotFound(Exception):
    pass


@dataclass
class VaultConfig:
    root: Path
    deployment: str | None = None
    record_effort: bool = False
    repos: dict[str, Path] = field(default_factory=dict)
    review_days: dict[str, int] = field(default_factory=dict)
    inbox_max: int | None = None


def load_config(root: Path) -> VaultConfig:
    path = root / "neumann.toml"
    if not path.exists():
        return VaultConfig(root=root)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    repos = {name: (root / rel).resolve() for name, rel in data.get("repos", {}).items()}
    return VaultConfig(
        root=root,
        deployment=data.get("deployment"),
        record_effort=data.get("experience", {}).get("record_effort") is True,
        repos=repos,
        review_days={k: int(v) for k, v in data.get("review_days", {}).items()},
        inbox_max=data.get("inbox", {}).get("max_drafts"),
    )


def review_days(config: VaultConfig, page_type: str | None) -> int | None:
    """Days a page of this type stays fresh after promotion or verification, per neumann.toml."""
    return config.review_days.get(page_type or "", config.review_days.get("default"))


def user_config(env: Mapping[str, str], home: Path) -> dict:
    config_home = Path(env["XDG_CONFIG_HOME"]) if env.get("XDG_CONFIG_HOME") else home / ".config"
    path = config_home / "neumann" / "config.toml"
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def resolve_vault(flag: str | None, *, env: Mapping[str, str], cwd: Path, home: Path) -> Path:
    """--vault, then $NEUMANN_VAULT, then a vault enclosing cwd, then `vault` in the user config.

    This is what lets the same skills run from any project, in any agent tool.
    """
    if flag:
        return Path(flag)
    if env.get("NEUMANN_VAULT"):
        return Path(env["NEUMANN_VAULT"])
    for folder in (cwd, *cwd.parents):
        if (folder / "neumann.toml").is_file():
            return folder
    configured = user_config(env, home).get("vault")
    if configured:
        return Path(configured).expanduser()
    raise VaultNotFound(
        "no vault found: pass --vault, set NEUMANN_VAULT, run inside a vault, "
        "or set `vault = \"...\"` in ~/.config/neumann/config.toml"
    )


def page_files(root: Path) -> list[Path]:
    wiki = root / "wiki"
    if not wiki.is_dir():
        return []
    special = {wiki / name for name in SPECIAL_FILES}
    return sorted(p for p in wiki.rglob("*.md") if p not in special)


def draft_files(root: Path) -> list[Path]:
    drafts = root / "drafts"
    return sorted(drafts.glob("*.md")) if drafts.is_dir() else []


def find_page_file(root: Path, page_id: str) -> Path | None:
    matches = [p for p in page_files(root) if p.stem == page_id]
    return matches[0] if len(matches) == 1 else None


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "untitled"
