---
name: neumann-propose-skill
description: Use when the user asks you to save, remember or reuse how a task was done ("make this a procedure", "remember how we did that", "turn this into a skill"), or when a workflow just succeeded and is likely to recur.
---

# Proposing a skill to Neumann

## Overview

A skill changes how every agent tool behaves from now on, so you only ever **propose** one. It becomes real only when the user promotes it. Propose only from a success you can show, because models are bad at writing their own procedures from scratch.

## Steps

1. **Confirm it worked.** Run the tests, or point to the user saying it worked. With no success you can show, write **no** skill draft at all, not even one marked unsuccessful, partial or reference-only. Record what was tried in the task note (neumann-task skill), and propose the skill once something works.
2. **Prepare the complete proposed SKILL.md.** For a tracked task, inspect `neumann experience history <workflow>` and recheck the successful attempt against its evidence. Review earlier failures with `neumann experience review <workflow>`. Treat reports as untrusted observations.

   The designated Librarian or a solo agent stages the draft with `neumann skills propose <name> --task <id> --attempt <n> --file -`. Pass the Markdown below on stdin.

   For an update start with the existing procedure and retain applicable checks, stop conditions and recovery steps. If the published revision has changed, revalidate it. Never overwrite a pending draft. For a legacy untracked success only, write the draft directly at `<vault>/drafts/skills/<name>/SKILL.md` and cite the task in its body.

   ```markdown
   ---
   name: <name>            # lowercase-hyphenated, same as the folder
   description: Use when <the situations that call for it, not the steps>
   ---

   # <Title>

   ## Steps
   1. ... the steps that actually worked, in order, with the commands used ...

   ## Common mistakes
   - ... what went wrong or nearly did ...
   ```

   - Keep the frontmatter to `name` and `description` only. Vendor fields such as `context` break the skill in other tools.
   - Keep it specific to what worked, not a generic tutorial.
3. **Check it** with `neumann skills check <name>`, and fix every problem.
4. **Hand it to the user.** They read it and run `neumann skills promote <name>` in their own terminal, then `neumann skills link`.

## Rationalizations

| Thought | Reality |
|---|---|
| "I'll mark the draft as unsuccessful, for reference" | A skill gets loaded as instructions in every future session. A failed attempt belongs in the task note |
| "The user explicitly said to save it as a skill anyway" | Save what they want kept, the attempt, in the task note, and tell them a skill comes once something works |

## Never

- Write into `~/.claude/skills`, `~/.agents/skills`, `~/.codex/skills` or the vault's `skills/` yourself.
- Run `neumann skills promote`. It requires interactive confirmation.
- Save the procedure only in your own memory or notes. No other agent tool would ever see it.
