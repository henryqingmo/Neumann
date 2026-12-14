# agent-core

Shared code for Neumann, used by both the personal and the work deployment. It holds code, skills and schema only, never vault data. Releases flow personal → work, never back.

## Commands

- Tests: `uv run pytest -q`
- Install for every agent tool: `uv tool install --editable .`, then `neumann skills link` (symlinks `skills/` into `~/.agents/skills` and `~/.claude/skills`).
- **After pulling a change that adds a dependency, reinstall:** `uv tool install --editable . --force`. Until then the global `neumann`, and with it every vault's pre-commit hook, fails to import.
- Learner model (any agent, for the user's own answers):
  - `neumann learn due`, `show <card>`, `add --concept … --question … --answer … [--probe-for <misconception>]`;
  - `stale` lists held cards. Only the user runs `neumann learn revalidate <card>` after checking the answer against the current page.
  - `review <card> <rating> --proposed … --response …`;
  - `misconception <concept> --belief … --evidence …`, `resolve <id>`, `suspend <card>`, `status`.
- Global instructions: `neumann instructions install` adds a three-line block to `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md` and the other tools' files. It is what makes a plain "fix this" reach the dial and task skills.
- Mentor context and explicit style feedback are separate from graded recall. Run `neumann mentor context <topic> [--query <terms>] [--task <id>]` before teaching and `--mode quiz` for blind recall. Only the user runs `neumann mentor adopt`. See `docs/mentor.md`.
- The dial: `neumann dial [topic] [do|explain|guide]`. Seeds come from `neumann.toml [dial]`; the user's own choices go in `learner/dial.toml`.
- Any agent may run:
  - `neumann status --brief`, `search "<terms>" [--related 3]`, `search --source "<resource>" --all`, `related <page> [--direction in|out|both] [--relation calls]`, `reindex`. Search and related support `--json`.
  - When the user has configured an approved provider for this vault, `neumann embed` and `neumann search "<terms>" --hybrid` delegate embedding to the query skill. See `docs/semantic-search.md`.
  - `neumann video add [--public] <sources…>` or `add --file <watchlist>` queues preparation through the video skill. Use `list`, `show <id>`, `pause`, `resume`, `prioritize <id>`, `retry <id>` or `remove <id>` to manage it. Local by default. Only use `--public` for confirmed public YouTube links the user permits sending to Gemini.
  - For personal study notes use `neumann video add --notes` or `analyze <ready-id>`. Follow `skills/neumann-video/references/inspection.md` for the agent planning and understanding states. Read `notes` and `chapters`, then preview `ingest <id>`. Check evidence before writing drafts. See `docs/video-pipeline.md`.
  - `neumann video <snapshot> --plan <file|-> [--write]` previews or creates lecture drafts. The video skill prepares evidence and the agent supplies reviewed notes.
  - `neumann status`, `lint [--json]`, `read <page>`, `check [drafts…]`, `cite <url | raw/file | repo://…>`, `schema`;
  - `task start "<title>"`, `task list` and `task finish <id> [--blocked]` (includes study suggestions)
  - For shared experience use `task start` or `task claim` with `--agent`, `--workflow` and optional repeated `--skill`. Close with `task finish <id> --experience -`. See `docs/experience.md` for `experience history|stats|review` and `skills propose`.
  - `learn gaps [--task <id>] [--json]` and `deps <page> [--json]`;
  - `eval questions <answers.yaml>` and `eval grade <answers.yaml> --label <run> --record`.
- Check a machine's setup: `neumann doctor` (vault, git, hook, lint, skills linked, global block). Work laptop setup: `docs/work-setup.md`. Hermes trial plan: `docs/hermes-trial.md`.
- New vault: `neumann init <path> --deployment personal|work`. It creates the stores, settings, `AGENTS.md`, git and the pre-commit hook. `neumann hooks install` adds the hook to an existing vault.
- Skill drafts: agents write `drafts/skills/<name>/SKILL.md` and run `neumann skills check`. Only the user runs `neumann skills promote <name>`; `neumann skills link` then installs the vault's own skills alongside the shared ones.
- Only the user runs `neumann promote <draft>` and `neumann verify <page>`. They ask for confirmation at a terminal and refuse otherwise.
- Which vault: `--vault`, else `$NEUMANN_VAULT`, else the vault you're inside, else `vault` in `~/.config/neumann/config.toml`.

## Layout

- `schema/page-schema.md`: the page contract. Change the schema there first, then the code.
- `src/neumann/`:
  - `page.py`: per-page rules.
  - `lint.py`: vault-wide rules.
  - `freshness.py`: git, hash and transitive dependency checks. Only `depends_on` declares prerequisites.
  - `index.py` and `retrieval.py`: disposable SQLite FTS5 and relationship indexes. Recheck trust on every retrieval. Bump the cache version when the indexed representation changes.
  - `sections.py`, `embeddings.py` and `semantic.py`: Markdown splitting, the opt-in query skill bridge and cosine search. Keep all provider HTTP code in `skills/neumann-query/scripts/embed.py`.
  - `trust.py`: derived trust.
  - `workflow.py`: check, promote, verify, cite.
  - `vault.py`: layout, settings, finding the vault.
  - `skills.py`: linking skills into agent tools.
  - `vaultgit.py`: `neumann init`, commits for promote and verify, and the uncommitted-wiki check.
  - `hooks.py`: the vault pre-commit hook.
  - `tasks.py`, `experience.py` and `experience_cli.py` handle task notes, atomic claims, attempt reports and cross-agent comparisons.
  - `gaps.py`: read-only study suggestions from task references, prerequisites and learner evidence.
  - `evals.py`: known-answer evals.
  - `learner.py`: FSRS cards, the review log, misconceptions, recall per concept.
  - `mentor.py`, `mentor_examples.py` and `mentor_cli.py`: teaching context, personal example packs, preference review and tutor evaluations.
  - `dial.py`: the per-topic do / explain / guide setting.
  - `instructions.py`: the always-loaded block in each tool's global instructions file.
  - `doctor.py`: the setup checks behind `neumann doctor`.
  - `cli.py`.
- `templates/`: the `AGENTS.md` a new personal or work vault starts with.
- `tests/fixtures/planted/`: one planted violation per lint rule. A new rule gets a planted page and a line in `tests/test_lint.py`.
- `skills/` contains the Librarian skills (`neumann-video`, `neumann-ingest`, `neumann-query`, `neumann-review`, `neumann-verify`), the Engineer's `neumann-task` and `neumann-propose-skill`, and the Mentor's `neumann-quiz` and `neumann-teach`. There's deliberately no request-tracing skill. In a baseline, an agent with the ingest and task skills already traced a two-service request hop by hop, with every hop cited at its commit. They use the portable Agent Skills format with `name`, `description` and a markdown body, with no vendor-only fields. Test each in two agent tools (currently Codex CLI and Claude Code) before relying on it.

## Hard constraints

- **Any model, any harness.** Neumann must run under any open-source agent tool (OpenCode, Codex CLI, Hermes, Gemini CLI) as well as Claude Code, on whatever model that tool is pointed at. It may rely only on what all of them share:
  - `AGENTS.md` for instructions (`CLAUDE.md` just imports it);
  - Agent Skills in the portable subset (`name`, `description`, markdown body, `scripts/`, `references/`, `assets/`);
  - MCP servers;
  - the `neumann` CLI and plain files.
  No harness-specific hooks, output styles, subagent types or memory features. Rules are enforced by the CLI and by git hooks in each vault.
- agent-core makes no model calls itself. Anything that needs a model is a skill, run by whatever model the harness uses.
- Lint, freshness and trust make no network calls. They must run on work data.
- Nothing here may contain company code, docs or data.

## Optional: code navigation for large repos

For big monorepos, a language-server MCP server such as [Serena](https://github.com/oraios/serena) gives agents symbol-level "find definition" and "find references", which is faster and more precise than grep. It works with any MCP-capable tool, but registering it changes each tool's global config, so it's opt-in. Follow its README. Neumann's skills don't depend on it.
