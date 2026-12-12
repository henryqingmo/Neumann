---
name: neumann-query
description: Use when the user asks what their Neumann wiki, vault, notes or knowledge base says about a topic, asks a question their wiki may already answer, or asks how far to trust something in it.
---

# Answering from the Neumann wiki

## Overview

The wiki is a map, not an oracle. Find pages through the index, read them with their trust level, then check the specifics in the raw sources they cite.

## Steps

1. `neumann status` prints the vault path and every page's trust.
2. Read `<vault>/wiki/index.md` and pick the pages that matter.
3. Read each page with `neumann read <page-id>`, not by opening the file. It prints the page's trust (`confirmed`, `sourced`, `stale`, `retired` or `unsourced`) and why a page is stale.
4. For numbers, quotes or anything your answer hinges on, open the cited source:
   - a `raw/` file;
   - code at `repo://`, whose checkout path is in `neumann.toml`;
   - the URL.
5. For a `retired` page, follow its `superseded_by` instead.

## Answer shape

1. **Answer:** in plain words.
2. **Where it comes from:** each page used, with its trust level, and which of its claims are `^[inferred]`.
3. **Caveats:**
   - stale or unconfirmed pages;
   - claims you couldn't check against their source;
   - anywhere the source and the page disagree.
4. **Gaps:** what the wiki doesn't cover. Offer to ingest a source for it with the neumann-ingest skill. Don't fill the gap from memory as if the wiki said it.

If a page is wrong, offer a corrected draft and never edit `wiki/` directly. If your answer is a useful synthesis, offer to file it as a draft too, citing the raw sources, not the wiki pages.
