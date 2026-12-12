---
name: neumann-task
description: Use when starting, resuming or finishing a non-trivial engineering task (a bug fix, feature, investigation or code change) and the user has a Neumann vault, or when the user asks to keep task notes or capture what a task taught them.
---

# Keeping a Neumann task note

## Overview

The task note in `tasks/` is the Engineer's working memory: everything about this task goes there. Only findings that would help on a **different** task become wiki drafts. Most tasks produce zero or one.

## Steps

1. **Start or resume.** Run `neumann task list`. Reuse an open note for this task, or create one with `neumann task start "<short title>"`, which prints its path.
2. **As you work,** fill in the note's sections:
   - **Goal:** one or two sentences.
   - **Findings:** one bullet each, with its evidence. Evidence is code at a commit (`neumann cite repo://<repo>/<path>#L10-L20`), the command you ran and what it printed, or a document URL.
   - **Decisions** and **open questions.** Link the actual wiki IDs used in the work, e.g. `[[retry-policy]]`. Put unresolved questions in separate bullets. Mark resolved ones with `- [x]`.
   - **Learning gaps:** when the user identifies uncertainty or an answer reveals a specific difficulty, record a short, factual observation and the relevant `[[page-id]]` in an unchecked bullet. Avoid diagnosing someone from a failed build or unfamiliar code alone. Never copy logs, metrics or user data into work notes.
3. **Finish.** Fill in **Worth keeping** and record any blocker. Run `neumann task finish <task-id>` (add `--blocked` for a blocker). It updates the note and identifies possible learning gaps. In explain or guide mode, use the best supported suggestion to choose a follow-up question. In do mode, skip exercises. Never turn a suggestion into a review, misconception or grade automatically.
4. **Promote only what transfers.** For each item in Worth keeping, ask: would this help on a different task, in a different file? If yes, write a draft page following the neumann-ingest skill:
   - usually a `lesson`, `concept` or `procedure` page;
   - cite the code in place with `repo://` at a commit that contains it.
5. **Check and hand back.** Run `neumann check`. Then tell the user where the task note is and what drafts you made, if any. They approve drafts with `neumann promote <id>`.

## Keep out of the wiki

| Belongs in the task note | Not a wiki draft |
|---|---|
| This bug, this commit, this diff | A `source` page summarising a commit or diff |
| Commands you ran and their output | Copies of diffs or test output in `raw/` |
| Dead ends and the order you tried things | A page that only makes sense for this task |

## Common mistakes

- **Unsupported findings.** Writing a finding with no evidence. If you can't point to code, a command or a document, it goes under Open questions.
- **A full inbox.** Drafting when `neumann check` says the inbox is over its limit. Stop, and ask the user to review first.
- **Logs and user data.** In a work vault, never put logs, metrics or user data in the note, not even excerpts.
