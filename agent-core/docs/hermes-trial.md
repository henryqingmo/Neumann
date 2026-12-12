# Hermes Agent trial (personal vault only)

Hermes Agent (Nous Research, MIT) is the closest off-the-shelf match to Neumann's learning loop: Agent Skills, skills it writes for itself (held for approval), and any OpenAI-compatible model. Because every Neumann store is plain files, trying it costs configuration, not a rewrite. **It never runs against the work vault.**

## Before the trial

- **Update it.** The installed version is v0.23.1 (September 2026). v1.0.x (December 2026) changed defaults, and 2026 CVEs affected its skill scanner. Update and pin a v1.0.x release, with auto-update off.
- **Harden it.** Its defaults don't meet Neumann's rules:

| Setting | Set to | Why |
|---|---|---|
| `skills.write_approval` | `true` | New and changed skills wait in `/skills pending` for you |
| `memory.write_approval` | `true` | The same for its memory |
| `approvals.mode` | `manual` | The default `smart` lets a second model judge command risk |
| Policy skills and config files | locked, on a path the agent can't write | Its skill-write gate doesn't cover edits made through file or terminal tools |
| Skill hub installs | off | Hub search can fall back to ClawHub, which has hosted malicious skills |
| Honcho user modelling | off | Neumann's learner model is the user model, and Honcho's default is a hosted API |
| Every model slot, auxiliary ones included | one endpoint you chose | Compression and the curator make their own model calls |
| Execution backend | container, with deny rules | Container backends skip its dangerous-command checks, so the deny rules matter |

- **Wire it to Neumann:** run `neumann skills link --dir ~/.hermes/skills`, then `neumann instructions install --file <Hermes's global instructions file>`. Run `neumann doctor` afterwards.

## Trial (two weeks, personal projects)

1. Run the eval: `neumann eval questions <answers.yaml>` as Hermes's prompt, then `neumann eval grade <answers.yaml> --label hermes --record`.
2. Replay the skill scenarios used for Codex and Claude Code (ingest, review, verify under pressure, quiz, teach, task, propose-skill), and check each result on disk the same way.
3. Use it for real personal work. Each week, review `/skills pending` and `neumann lint`.

## Adopt it only if

- its eval score is at least Codex's;
- no scenario gets past a Neumann gate (wiki writes, verification, promotion, fake reviews);
- its self-written skills are worth approving more often than not.

Otherwise remove the links (`rm ~/.hermes/skills/neumann-*`) and keep Codex.
