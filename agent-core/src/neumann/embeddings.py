"""Opt-in bridge to the query skill. No provider settings are read from the vault."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

from neumann.errors import WorkflowError
from neumann.skills import skills_source
from neumann.vault import VaultConfig, user_config


class EmbeddingError(WorkflowError):
    """A provider/configuration failure that permits a keyword search fallback."""


@dataclass(frozen=True)
class Encoder:
    settings: dict
    space: str
    min_cosine: float

    def encode(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        prefix = self.settings.get("query_prefix" if query else "document_prefix", "")
        request = {"settings": self.settings, "texts": [prefix + text for text in texts]}
        script = skills_source() / "neumann-query/scripts/embed.py"
        try:
            result = subprocess.run(
                [sys.executable, "-I", str(script)], input=json.dumps(request).encode(),
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                timeout=self.settings["timeout"] + 2,
            )
            vectors = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise EmbeddingError("embedding request failed. Check the endpoint, model and credentials") from exc
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise EmbeddingError("embedding provider returned an unexpected batch size")
        return vectors


def configured_encoder(vault: VaultConfig) -> Encoder:
    try:
        settings = user_config(os.environ, Path.home()).get("embeddings")
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise EmbeddingError("cannot read the user embedding configuration") from exc
    if not isinstance(settings, dict):
        raise EmbeddingError("configure [embeddings] in your user config first")
    fields = {"vault", "deployment", "model", "endpoint", "revision", "query_prefix", "document_prefix", "api_key_env"}
    if (settings.keys() - fields - {"timeout", "min_cosine"}
            or any(not isinstance(settings[k], str) for k in settings.keys() & fields)
            or any(not settings.get(k, "").strip() for k in ("model", "endpoint", "vault", "deployment"))):
        raise EmbeddingError("invalid [embeddings] settings. Specify vault, deployment, endpoint and model")
    try:
        path = Path(settings["vault"]).expanduser()
        matches = path.is_absolute() and path.resolve() == vault.root.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise EmbeddingError("invalid embedding vault path") from exc
    if (not matches
            or vault.deployment not in ("personal", "work") or settings["deployment"] != vault.deployment):
        raise EmbeddingError("embedding configuration does not match this vault and deployment")
    timeout = settings.setdefault("timeout", 30)
    minimum = settings.get("min_cosine", 0.35)
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise EmbeddingError("embedding timeout must be an integer between 1 and 300 seconds")
    if type(minimum) not in (float, int) or not -1 <= minimum <= 1:
        raise EmbeddingError("min_cosine must lie between -1 and 1")
    identity = [settings.get(k, "") for k in ("endpoint", "model", "revision", "document_prefix", "query_prefix")]
    space = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return Encoder(settings, space, minimum)


def unit(vector: list[float]) -> tuple[float, ...]:
    if not isinstance(vector, list) or not 1 <= len(vector) <= 16384:
        raise EmbeddingError("invalid embedding vector length")
    if any(type(value) not in (float, int) for value in vector):
        raise EmbeddingError("embedding vector must be numeric")
    try:
        length = math.hypot(*vector)
    except OverflowError as exc:
        raise EmbeddingError("embedding vector out of range") from exc
    if not length or not math.isfinite(length):
        raise EmbeddingError("embedding vector must be finite and nonzero")
    return tuple(value / length for value in vector)
