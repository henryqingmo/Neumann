# Neumann agent-core

The shared core of Neumann, a personal engineering agent with three modes (Librarian, Mentor, Engineer) over four stores (wiki, learner model, task context, skills). This repo holds what both deployments share: the wiki page schema, a deterministic lint, freshness checks and derived trust. Each deployment keeps its own vault: `vault-personal` for personal projects, and a separate work vault that never leaves company storage.

```bash
uv run neumann lint --vault ../vault-personal
```

See `AGENTS.md` for commands and layout, and `schema/page-schema.md` for the page contract.
