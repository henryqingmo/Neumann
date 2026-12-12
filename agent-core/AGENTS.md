# agent-core

Shared code for Neumann, used by both the personal and the work deployment. It holds code, skills and schema only, never vault data. Releases flow personal → work, never back.

## Commands

- Tests: `uv run pytest -q`
- Lint a vault: `uv run neumann lint <vault>` (exit 1 on errors; `--json` for tools)
- Read a page with trust and freshness: `uv run neumann read <vault> <page-id>`
- Trust of every page: `uv run neumann status <vault>`

## Layout

- `schema/page-schema.md`: the page contract. Change the schema there first, then the code.
- `src/neumann/`: `page.py` (per-page rules), `lint.py` (vault-wide rules), `freshness.py` (git and hash checks), `trust.py` (derived trust), `cli.py`.
- `tests/fixtures/planted/`: one planted violation per lint rule. A new rule gets a planted page and a line in `tests/test_lint.py`.
- `skills/`: portable Agent Skills (`name`, `description`, markdown body, optional `scripts/`, `references/`, `assets/`). No vendor-only fields.

## Hard constraints

- Lint, freshness and trust make no network or model calls. They must run on work data.
- Nothing here may contain company code, docs or data.
