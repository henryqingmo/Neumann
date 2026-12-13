"""The per-topic dial: how much the agent does for you versus teaches you.

- do:      do the work, then summarise.
- explain: do the work, explain decisions as you go, then ask one question after substantial work.
- guide:   ask for the user's hypothesis or plan first, give hints, let them write it.

Seeds come from the vault's neumann.toml [dial] table; the user's own choices live in
learner/dial.toml (the Mentor's store) and override them.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from neumann.errors import WorkflowError

SETTINGS = ("do", "explain", "guide")


def _read(path: Path, table: str | None = None) -> dict[str, str]:
    if not path.exists():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return dict(data.get(table, {}) if table else data)


def list_dial(root: Path) -> dict[str, str]:
    return {"default": "explain", **_read(root / "neumann.toml", "dial"), **_read(root / "learner" / "dial.toml")}


def get_dial(root: Path, topic: str) -> str:
    settings = list_dial(root)
    return settings.get(topic, settings["default"])


def set_dial(root: Path, topic: str, setting: str) -> None:
    if setting not in SETTINGS:
        raise WorkflowError(f"`{setting}` is not one of {', '.join(SETTINGS)}")
    path = root / "learner" / "dial.toml"
    choices = {**_read(path), topic: setting}
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Your per-topic choices (neumann dial <topic> do|explain|guide). Seeds are in neumann.toml [dial]."]
    lines += [f'"{key}" = "{value}"' for key, value in sorted(choices.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
