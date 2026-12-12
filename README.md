# Neumann

A personal engineering agent: one partner with three modes over four memory stores, running in any agent tool on any model.

- **Librarian:** keeps a Karpathy-style markdown wiki. Every claim cites raw evidence (a URL with its revision, a file in `raw/`, or code pinned to a commit).
- **Mentor:** quizzes you with spaced repetition (FSRS) and tracks what you actually remember, from graded answers only. A per-topic dial sets how much it does for you and how much it teaches you.
- **Engineer:** keeps task notes while it works. Only findings that would help on another task become wiki drafts, and it can propose skills from work that succeeded.

Agents can write drafts, task notes and review records. Review promotions and verifications yourself. These CLI actions require interactive confirmation. The vault hook checks lint and matching log entries. These guardrails catch mistakes, but a terminal does not authenticate the operator. Use separate permissions for untrusted tools.

## Upgrading existing vaults

- Existing records stay on disk. Page verification now covers a specific revision of the claims and evidence. Use `neumann verify <page>` after checking a legacy or changed page.
- Run `neumann learn stale` to list cards held out of quizzes. Check each against `neumann read <page>`. If the answer still holds, run `neumann learn revalidate <card>` yourself to retain its schedule. Otherwise suspend the old card and create a replacement. Grading now requires a nonempty `--response`.
- Promotion and verification refuse pending wiki edits or staged changes to the paths they need. Unrelated staged work stays separate. On ordinary write or commit failure the CLI restores affected files. Use one writer per vault. This recovery does not cover power loss or simultaneous edits.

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

By default, grading checks phrases with word boundaries and rejects simple direct negations. This is a lexical smoke test, so review reasoning and citations separately. For short facts use an exact match, which ignores capitalization and whitespace differences and accepts alternatives.

```yaml
- id: timeout
  question: What is the request timeout?
  match: exact
  expect: ["60 seconds|1 minute"]
```

Scores accumulate in `evals/results.md`. Search (qmd) isn't needed until the index passes about 150 pages.

## Development

```bash
cd agent-core && uv run pytest -q
```

A new skill is tested before it's written: first a run without it, to see what goes wrong, then the same scenarios with it, in two agent tools (currently Codex CLI and Claude Code).
