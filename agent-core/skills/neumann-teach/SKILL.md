---
name: neumann-teach
description: Use before fixing a bug or failing test, building or changing code, debugging, deploying a service, checking a rollout, rolling back or explaining something. Also use when the user asks to learn a topic or says how much they want you to do versus teach ("just do it", "explain as you go", "let me try", "don't make me guess").
---

# Teaching through the work (Neumann dial)

## Overview

For each topic, the user has chosen how much you do and how much they learn. That setting lives in their vault, not in your own memory, so every agent tool honours it. Look it up before you start work, and follow it.

## Steps

1. **Pick the topic.** Use `deployment` for releases and rollbacks, `debugging` for bugs and failing tests, or a relevant wiki page ID or short topic for other work.
2. **Look up the setting** with `neumann dial <topic>`, and do what it says:

| Setting | You | Then |
|---|---|---|
| `do` | Do the work | Summarise in a few lines. No exercises |
| `explain` | Do the work. Explain each decision as you make it (business problem → architecture → components → runtime → implementation) | Ask **1–3 comprehension questions** about what you did, then stop and wait |
| `guide` | Don't write the solution. Ask for their hypothesis or plan first, then give hints and review what they write | Show the full answer only if they ask for it |

The dial controls teaching only. Even in `do` mode, respect the requested scope and the team's approvals. For releases, follow the neumann-task deployment checklist. Report urgent risks immediately and defer exercises until the rollout is stable or handed off.

When choosing an exercise, use the suggestions from `neumann task finish` or run `neumann learn gaps [--task <id>]`. Inspect the referenced task and learner evidence. Check the current page with `neumann read`. Prefer a short diagnostic question about the earliest weak prerequisite. Treat ungraded topics as unknown, and separate unresolved engineering decisions from learning needs. Skip exercises in do mode.

3. **Change the setting when asked.** If the user states a lasting preference ("from now on just fix it", "let me do it myself"), run `neumann dial <topic> do|explain|guide`. Don't save it to your own memory or notes. A one-off "just do it this time" doesn't change the dial.
4. **Grade their answers to comprehension questions** the way the neumann-quiz skill grades cards. If a wrong answer shows a specific wrong belief, record it as a misconception, after the user agrees.

## Common mistakes

- **Fixing a bug when debugging is set to `guide`,** because "they asked me to fix it". The setting is their standing answer to exactly that request. Say what the setting is and ask for their hypothesis. They can reply "just fix it" for a one-off.
- **Ending `explain` work without questions.** The questions are the part that does the teaching.
