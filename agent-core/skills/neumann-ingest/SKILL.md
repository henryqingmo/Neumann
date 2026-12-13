---
name: neumann-ingest
description: Use when the user shares a document, URL, paper, notes, transcript or code location and wants it added to their Neumann wiki, vault or knowledge base ("add this to my wiki", "ingest this", "remember this source"), or when a Neumann wiki page needs correcting from a source.
---

# Ingesting a source into Neumann

## Overview

Neumann's wiki changes only with the user's approval. Ingesting means keeping the evidence, then writing **drafts** that cite it. You never write to `wiki/` and never promote.

For a video link or video file, start with `neumann-video` and use step 4 below for its coverage search. Use the reviewed `neumann video` plan to prepare the lecture drafts in steps 5–6. For an existing transcript, follow all steps here.

## Steps

1. Check the deployment and path with `neumann status --brief` before writing anything.
2. `neumann schema` prints the page contract. Read it once per session.
3. Keep the evidence:
   - **Personal vault:** save the source text to `<vault>/raw/<topic>/<name>.md`. For a URL, put the URL and today's date at the top of the readable text. Never edit a `raw/` file afterwards.
   - **Work vault:** don't copy internal documents. Cite the URL, with its revision or last-modified date.
   - **Code:** cite it in place as `repo://<repo>/<path>#L10-L40`, using a repo listed in the vault's `neumann.toml`.
4. Look for existing coverage with `neumann search --source "<exact resource>" --all --json` and `neumann search "<key terms>" --all`. Check pending drafts as well. Compare the source revision and claims with each relevant page. Skip unchanged coverage and update matching pages under their existing IDs. Use `neumann cite <url | raw/file | repo://...>` for source entries, adding the document revision or last-modified date for work URLs.
5. Write drafts as `<vault>/drafts/<page-id>.md`:
   - one `type: source` page summarising the source;
   - a new page, or an update, for each concept, term, service or decision it teaches. To update a wiki page, copy `wiki/<id>.md` to `drafts/<id>.md` and edit the copy.
   - Include `depends_on: [page-id]` only where changes to a prerequisite could invalidate the claims. Cite the original sources separately. Leave `dependency_revisions` to the CLI. Use ordinary links for navigation. Before revising a page, inspect `neumann deps <id>` to identify downstream impact.
   - For an evidenced operational relationship, add e.g. `relations: {calls: [inventory], deployed_via: [staging-rollout]}` on the originating page. Cite each relationship in the body. Inspect `neumann related <id> --all` before revising a relationship. Incoming links are derived.
6. `neumann check` validates the drafts. Missing prerequisites must be promoted by the user first, and stale prerequisites need review upstream. Fix every error; warnings about pages nobody has written yet are fine. If it says the inbox is over its limit, stop adding drafts and ask the user to review the waiting ones first.
7. Tell the user which drafts exist. They approve each one with `neumann promote <id>` in their own terminal, or you can walk them through them with the neumann-review skill.

## Page rules

The full detail is in `neumann schema`.

| Do | Instead of |
|---|---|
| End every claim with `[^source-id]` | Citing a wiki page or draft as a source. Link those with `[[id]]` |
| Tag your own reasoning `^[inferred]` | Presenting inference as something the source says |
| Set `generated: {by: <your model id>, at: <today>}` | Adding `verified`. Only the user confirms, via `neumann verify` |
| Leave `status` out | Writing `status: draft`, which marks lifecycle, not "unreviewed". The `drafts/` folder already says that |
| Leave `wiki/index.md` and `wiki/log.md` alone | Logging the ingest. `neumann promote` writes the log entry |
| Keep the source's qualifiers and units | Filling gaps from memory without `^[inferred]` |

## Common mistakes

- **Promoting.** Don't offer to promote, and don't move files into `wiki/` yourself. Promotion is the user's decision, and `neumann promote` requires interactive confirmation.
- **Citing what you didn't read.** Only cite sources you actually read in this session.
