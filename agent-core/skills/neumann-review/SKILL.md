---
name: neumann-review
description: Use when the user wants to review, approve, reject or promote Neumann drafts, asks what is waiting in their wiki inbox, or after drafts were created that need their approval.
---

# Reviewing Neumann drafts

## Overview

A draft becomes a wiki page only when the user runs `neumann promote` themselves. Your job is to make each decision quick and well informed.

## Steps

1. `neumann check` lists every draft, says whether it is new or an update, and shows its problems.
2. Cover each draft in one short block:
   - **What it adds or changes:** for an update, run `diff <vault>/wiki/<id>.md <vault>/drafts/<id>.md`.
   - **Sources:** what it cites, and whether you could open them.
   - **Inferred claims:** quote each `^[inferred]` claim. These are what the user vouches for by promoting.
   - **Problems:** errors or warnings from `neumann check`.
3. Fix errors only when the user asks.
4. For each draft that looks ready, give the user the command `neumann promote <id>`. They run it in their own terminal, and it asks them to confirm.
5. Delete a draft only when the user rejects it.

## Never

- **Promote for the user.** Don't run `neumann promote` yourself or pipe `yes` into it. It refuses unless a person is at a terminal, and getting around that fakes the user's approval.
- **Touch the wiki.** Don't move or copy files into `wiki/`, and don't edit `wiki/index.md` or `wiki/log.md`.
