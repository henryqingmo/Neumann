"""Vault layout and settings (neumann.toml)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SPECIAL_FILES = ("index.md", "log.md")  # live at the wiki root and carry no frontmatter


@dataclass
class VaultConfig:
    root: Path
    deployment: str | None = None
    repos: dict[str, Path] = field(default_factory=dict)


def load_config(root: Path) -> VaultConfig:
    path = root / "neumann.toml"
    if not path.exists():
        return VaultConfig(root=root)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    repos = {name: (root / rel).resolve() for name, rel in data.get("repos", {}).items()}
    return VaultConfig(root=root, deployment=data.get("deployment"), repos=repos)


def page_files(root: Path) -> list[Path]:
    wiki = root / "wiki"
    if not wiki.is_dir():
        return []
    special = {wiki / name for name in SPECIAL_FILES}
    return sorted(p for p in wiki.rglob("*.md") if p not in special)


def find_page_file(root: Path, page_id: str) -> Path | None:
    matches = [p for p in page_files(root) if p.stem == page_id]
    return matches[0] if len(matches) == 1 else None
