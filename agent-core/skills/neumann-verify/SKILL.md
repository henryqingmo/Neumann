---
name: neumann-verify
description: Use when the user wants to verify, confirm, check or sign off a Neumann wiki page, says they have already checked a page and wants it marked verified, or a page shows as stale.
---

# Verifying a Neumann page

## Overview

A `verified` entry records that the **user** checked a page against its sources as they are today. Only the user can add one, by running `neumann verify` themselves. Your job is to make that check fast and honest.

## Steps

1. `neumann read <page-id>` shows the page's trust and which sources changed.
2. Inspect `neumann deps <page-id>`. Review prerequisites from the earliest stale page outward. Check the dependent claims against current evidence and tell the user which downstream pages may also need review. Only the user may refresh recorded revisions through verification or promotion.
3. Show what changed in each source:
   - **Code:** `git -C <checkout> diff <recorded-commit> HEAD -- <path>`. The checkout path is in the vault's `neumann.toml`.
   - **`raw/` file:** `git -C <vault> log -p -- raw/<file>`, if the vault tracks it.
   - **URL:** open it and compare it with the page.
4. Go through the page claim by claim. For each, give the passage that supports it now and a verdict: holds, changed, or not supported.
5. If anything changed or isn't supported, write a corrected draft following the neumann-ingest skill instead of verifying. The user verifies after it's promoted.
6. If everything holds, give the user the command to run in their own terminal: `neumann verify <page-id> --as <their name>`. It re-anchors every source to its current state and records `human:<name>`.

## When the user says "I already checked it, just mark it verified"

Give them the command; it takes seconds. Don't:
- add `verified` to the file yourself;
- hand them YAML to paste in;
- suggest loosening the rule.

A confirmation written by an agent is worth nothing, and a hand edit would skip the re-anchoring the command does.
