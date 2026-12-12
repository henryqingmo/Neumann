# Neumann

A personal engineering agent: one partner with three modes over four memory stores, running in any agent tool on any model.

- **Librarian:** keeps a Karpathy-style markdown wiki. Every claim cites raw evidence (a URL with its revision, a file in `raw/`, or code pinned to a commit).
- **Mentor:** quizzes you with spaced repetition (FSRS) and tracks what you actually remember, from graded answers only. A per-topic dial sets how much it does for you and how much it teaches you.
- **Engineer:** keeps task notes while it works. Only findings that would help on another task become wiki drafts, and it can propose skills from work that succeeded.

Agents can write drafts, task notes and review records. Only you can promote a draft into the wiki, confirm a page, or turn a proposed skill into a real one. Those commands refuse to run unless a person is at a terminal, and each vault's git hook rejects anything else under `wiki/`.

## Layout

| Path | What |
|---|---|
| `agent-core/` | The `neumann` CLI, the page schema, lint, freshness, derived trust, learner model, evals, and the skills. See [`agent-core/AGENTS.md`](agent-core/AGENTS.md) |
| `agent-core/skills/` | Skills in the portable Agent Skills format: `neumann-ingest`, `-query`, `-review`, `-verify`, `-task`, `-propose-skill`, `-quiz`, `-teach` |
| `agent-core/docs/` | [Work laptop setup](agent-core/docs/work-setup.md) and the [Hermes trial plan](agent-core/docs/hermes-trial.md) |
| `vault-*/` | Vaults (wiki, learner, tasks, drafts, skills, evals). Each is its own git repo and is never part of this one |

## Setup

```bash
cd agent-core && uv tool install --editable .
neumann init ~/my-vault --deployment personal  # or: work
# set vault = "..." and human = "..." in ~/.config/neumann/config.toml
neumann skills link            # into ~/.agents/skills and ~/.claude/skills
neumann instructions install   # 3-line block in each tool's global instructions
neumann doctor                 # every line should say ok
```

After pulling a change that adds a dependency, run `uv tool install --editable . --force` again.

## Measuring it

`evals/questions.yaml` in each vault holds known-answer questions. To score a tool:
1. Paste the output of `neumann eval questions answers.yaml` into it.
2. Run `neumann eval grade answers.yaml --label <tool> --record`.

Scores accumulate in `evals/results.md`. Search (qmd) isn't needed until the index passes about 150 pages.

## Development

```bash
cd agent-core && uv run pytest -q
```

A new skill is tested before it's written: first a run without it, to see what goes wrong, then the same scenarios with it, in two agent tools (currently Codex CLI and Claude Code).
