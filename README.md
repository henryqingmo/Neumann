# Neumann

A personal engineering agent: one partner with three modes over four memory stores.

- **Librarian**: keeps a Karpathy-style markdown wiki with per-claim sources.
- **Mentor**: teaches from that wiki and tracks what you actually know, with spaced repetition.
- **Engineer**: does the coding work and writes reusable findings back.

Every wiki claim cites raw evidence (a URL, a file in `raw/`, or code pinned to a commit). Trust is computed whenever a page is read, from who confirmed it and whether its evidence has changed since.

## Layout

| Path | What |
|---|---|
| `agent-core/` | Shared code: page schema, deterministic lint, freshness checks, derived trust, the `neumann` CLI. See [`agent-core/AGENTS.md`](agent-core/AGENTS.md). |
| `vault-*/` | Vaults (wiki, learner model, task context, drafts, skills, evals). Each vault is its own git repo and is not part of this one. |

## Quick start

```bash
cd agent-core
uv run pytest -q
uv run neumann lint --vault path/to/vault
```

The page contract is in [`agent-core/schema/page-schema.md`](agent-core/schema/page-schema.md).
