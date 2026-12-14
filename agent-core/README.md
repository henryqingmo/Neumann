# Neumann agent-core

The shared core of Neumann, a personal engineering agent with three modes (Librarian, Mentor, Engineer) over four stores (wiki, learner model, task context, skills). This repo holds what both deployments share: the wiki page schema, a deterministic lint, freshness checks and derived trust. Each deployment keeps its own vault: `vault-personal` for personal projects, and a separate work vault that never leaves company storage.

```bash
uv run neumann lint --vault ../vault-personal
```

See `AGENTS.md` for commands and layout, and `schema/page-schema.md` for the page contract.

See the [video pipeline guide](docs/video-pipeline.md) for the queue, resumable downloads, study notes and draft review.

## Optional Gemini key for personal YouTube videos

Save `NEUMANN_GEMINI_FREE_KEY=your-key` once in `agent-core/.env` using a dedicated
unbilled project. Keep the file private with `chmod 600 .env`. Git ignores it.
For a confirmed public YouTube link, pass `--public` to allow Gemini. The linked
video skill reads this file from any directory. A nonempty exported key takes
precedence. Work vaults and local extraction skip the lookup.
