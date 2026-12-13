# Setting up Neumann on your work laptop

The work deployment runs the same `agent-core` as your personal one, with its own vault on company storage and your agent tool pointed at the company model router. Nothing flows from the work vault to anything personal.

## Before you start: three questions for your manager

1. Which data levels may go through the company router? Does that include internal code and Lark docs at your team's classification?
2. May you run an open-source agent tool (Codex CLI, or your team's internal harness) on your work laptop, pointed at the router? May you install this public repository's code there?
3. Where may the work vault live: local disk only, or an internal git host? Never a personal account or GitHub.

Until you have answers, keep using only the tools your team already uses.

## Setup

1. **Get the code.** It's a public repository with no company data: `git clone https://github.com/henryqingmo/Neumann.git`.
2. **Install it:**
   ```bash
   cd Neumann/agent-core && uv tool install --editable .
   ```
3. **Create the work vault** on approved storage:
   ```bash
   neumann init ~/neumann-work --deployment work
   ```
   This creates the stores, settings, git, the pre-commit hook and the work `AGENTS.md`, with its stricter data rules. Only ever push it to an internal git host.
4. **Point `neumann` at it** in `~/.config/neumann/config.toml`:
   ```toml
   vault = "/Users/<you>/neumann-work"
   human = "<your name>"
   ```
5. **Install the skills and the global instructions block** for every agent tool on the machine:
   ```bash
   neumann skills link
   neumann instructions install
   ```
6. **Point your agent tool at the company router.**
   - **Codex CLI:** add a model provider for the router in `~/.codex/config.toml`, using the base URL and key variable from the router's internal docs. Then set `model` to a router model, such as `gpt-6.2-sol`. The provider keys differ between Codex versions, so check `codex --help` and the Codex docs for the exact names.
   - **An internal harness:** it needs to read the global instructions file (`AGENTS.md`). If it also loads Agent Skills from `~/.agents/skills`, everything works as at home. If it doesn't, the global block tells the agent to read `~/.agents/skills/<name>/SKILL.md` itself.
   - **Hermes** can use an isolated work profile. Follow the [Hermes setup and handoff test](hermes-trial.md) before enabling background jobs.
   - **Personal accounts:** never point any tool at your personal Claude or OpenAI account while working on internal code.
7. **Register your team's repositories** in the work vault's `neumann.toml`, so `repo://` citations and freshness checks work:
   ```toml
   [repos]
   live-giveaway = "/Users/<you>/code/live-giveaway"
   ```
8. **Check everything** with `neumann doctor`. For standard linked installations every line should say `ok`. Separately verify any manually configured profile and external skill directories.
9. **Start the eval set.** As you learn your team's systems, add known-answer questions to `evals/questions.yaml` in the work vault. Run them every few weeks (see the README).

## What's different in a work vault

| Rule | Enforced by |
|---|---|
| Internal documents are cited by URL with a revision or last-modified date, never copied into `raw/` | lint: `work-raw-copy` (error), `work-url-unversioned` (warning) |
| No logs, metrics or user data anywhere in the vault | The work `AGENTS.md`. Nothing can detect this mechanically, so it's on the agent and on your review |
| Review wiki changes with `neumann promote` and `neumann verify` | Interactive prompts, lint and matching log checks catch accidental changes. Identity and access control depend on the host environment |
| Nothing leaves the work vault | The work `AGENTS.md`, and keeping the vault off personal storage |

## When the internship ends

The work vault stays with the company, or is deleted as your manager directs. What you keep is this repository, your personal vault and your study habits. The rules above are designed so that leaving the work vault behind costs you nothing else.


For multiple Engineers, use [shared experience](experience.md). Each worker
owns one active task at a time per assignment. Keep one Librarian for shared
drafts. Workflow effort fields are disabled by default in work vaults.
