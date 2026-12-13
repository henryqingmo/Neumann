# Wiki page schema (v0.3)

This is the contract every page in a vault's `wiki/` must meet. `neumann lint` enforces the parts that can be checked without a model.

The field names follow Google's Open Knowledge Format (OKF) v0.2 where OKF has a field for the job. The `id`, `resource`, `generated`, `verified`, `status` and `stale_after` fields come from OKF. The other fields are Neumann extensions and are marked **(ext)**.

## Vault layout

| Folder | Store | Written by |
|---|---|---|
| `raw/` | Immutable source copies (personal vault) | You, or ingest with your approval |
| `wiki/` | Compiled knowledge (semantic memory) | Only `neumann promote` and `neumann verify`, run by you |
| `learner/` | Learner model: cards, mastery, misconceptions | Mentor |
| `tasks/` | Task context (episodic memory) | Engineer |
| `drafts/` | Review inbox: anything waiting for promotion | Any role |
| `skills/` | Vault-specific procedures (e.g. work-only how-tos) | You (agent proposes in `drafts/`) |
| `evals/` | Known-answer questions | You |

`wiki/index.md` and `wiki/log.md` are special files and carry no frontmatter. The page IDs `index` and `log` are reserved, including case variants.

## Page frontmatter

```yaml
---
type: concept                 # required. See "Page types"
title: LLM Wiki pattern       # required (ext)
summary: One line for index.md # required (ext)
status: stable                # optional. draft | stable | deprecated; absent means stable (OKF)
sources:                      # required list. May be empty only for type: question
  - id: karpathy-gist         # required. Unique in this page; body footnotes use it
    resource: https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f
    title: LLM Wiki           # optional
    accessed: 2026-12-12      # optional (ext): when we read it
    last_modified: 2026-04-04 # optional (OKF): source's own modified date
    revision: "v12"           # optional (ext): document revision id, if the system has one
generated:                    # required: who wrote this page, and when
  by: claude-opus-5-5         # model id, or human:<name>
  at: 2026-12-12
verified:                     # optional list: who confirmed it, and when
  - by: human:henry
    at: 2026-12-12
    page_revision: <sha256>   # set by verify, never supplied by drafts (ext)
stale_after: 2027-03-12       # optional: page counts as stale on/after this date
recorded_at: 2026-12-12       # optional (ext): when the vault learned this
valid_from: 2026-04-04        # optional (ext): when the fact became true
superseded_by: newer-page     # optional (ext): id of the page that replaces this one
tags: []                      # optional
relations: {}                 # optional directed relationships, grouped by kind
depends_on: []                # optional list of prerequisite page IDs (ext)
---
```

A page's **id is its filename without `.md`**. Obsidian resolves `[[links]]` by filename, so two pages with the same filename anywhere under `wiki/` are an error.

### Source resources

| Form | Meaning | Extra fields | Freshness check |
|---|---|---|---|
| `https://…` | A document or web page | `accessed`, `last_modified`, `revision` | Not checkable offline; relies on `stale_after` |
| `repo://<repo>/<path>#L10-L40` | Code in a git repo named in `neumann.toml` | `commit` (required) | Stale if `<path>` changed between `commit` and the repo's HEAD |
| `raw/<path>` | A copy kept in this vault's `raw/` | `sha256` (optional) | Stale if the file's hash no longer matches |

Anything else is invalid. In particular, **a wiki page can never be a source**: `wiki/…`, `drafts/…` and `[[…]]` resources are rejected. Link related pages in the body instead. Links are navigation, not evidence.

Work vaults (`deployment = "work"`) must use `https://` pointers with `revision` or `last_modified`, never copies in `raw/`. Lint enforces this with `work-raw-copy` (an error) and `work-url-unversioned` (a warning).

## Engineering relationships

Record how systems fit together in the source page's frontmatter. Each key names
the relationship from **this page** to a list of bare wiki page IDs.

```yaml
relations:
  calls: [inventory, billing]
  implemented_by: [checkout-worker]
  deployed_via: [staging-rollout]
  owned_by: [payments-team]
  requires: [release-access]
  affected_by: [queue-delay]
```

These are the six allowed keys. Omit unused keys. Each list must be nonempty,
without duplicates or self links. Cycles between services are valid. A missing
target triggers a warning so related drafts can be developed together. Include
a cited sentence in the body for each claimed relationship. Use `[[links]]`
there for Obsidian navigation. A relationship edit changes the page revision.

`requires` describes an operational requirement. Only `depends_on` pins the
revision of a knowledge prerequisite. Keep using `superseded_by` on an old
page for replacements. Neumann derives incoming edges from outgoing ones.
Use `neumann related <id> --direction in --relation calls` to find callers.

## Page dependencies

Use `depends_on: [retry-policy, request-timeout]` only when a change in a prerequisite could invalidate the page. Continue citing the original evidence for each claim. Ordinary `[[links]]` remain navigational. Each dependency must be a unique bare ID of an existing, current, sourced wiki page. Promote prerequisites first. Cycles are rejected.

Promotion and verification record `dependency_revisions`, a CLI-managed mapping from each direct prerequisite to its checked revision. The mapping participates in the dependent page's fingerprint. A missing pin, revision mismatch, unusable prerequisite or stale upstream evidence puts the dependent and all its downstream pages on hold. This is computed locally on read. No cascading edits occur.

Use `neumann deps <id>` to inspect prerequisites and affected pages. Work from the upstream problem outwards, checking each page before verifying it or promoting a correction. Recheck cards separately. Existing pages without dependencies need no migration.

## Page types

| Type | For |
|---|---|
| `term` | Acronyms and jargon |
| `concept` | Ideas, patterns, CS fundamentals |
| `service` | A deployed system or service |
| `tool` | Internal or external tools |
| `procedure` | How a human does something (release, on-call). Agent-executable procedures are skills, not pages |
| `decision` | A choice made, with alternatives and reasons |
| `lesson` | What a task or mistake taught |
| `question` | An open question. The only type allowed zero sources |
| `source` | Summary of a single raw source |

## Body conventions

- **Cite by source id.** Put an OKF-style footnote after each claim: `Pages cost ~21× more tokens per query.[^cochran]`. The label must be a `sources[].id` of this page. A matching definition line (`[^cochran]: …`) is optional.
- **Tag inferences.** A claim that is the writer's own reasoning rather than something a source says gets `^[inferred]`. Obsidian renders it as an inline footnote.
- **Link freely.** `[[other-page]]` links build the graph. A link to a page that doesn't exist yet is allowed (OKF treats it as not-yet-written knowledge), and lint reports it as a gap.

## Trust is derived, never stored

There is no `trust` or `confidence` field. A page's trust is computed every time it is read, from `sources`, `verified`, `status`, `superseded_by` and the freshness signals. A stored score goes stale; a derived one can't. See `src/neumann/trust.py`.

### Knowledge revisions

A human verification applies only to the exact page revision that was checked. The CLI hashes the page ID, body and substantive frontmatter (including source versions). Changing tags, generation metadata, recording or access dates, verification history or the review clock alone leaves that revision intact. A promotion ignores draft-supplied verification records and retains the existing wiki history. An older verification without a revision remains in history and requires a fresh `neumann verify` to confirm the page.

Cards reference the same revision. A card with a missing or mismatched revision, or a missing, invalid, retired, stale or unsourced page, is held out of quizzes and current recall. Use `neumann learn stale` to inspect these cards. After checking the page, use `neumann learn revalidate <card>` only if the question and answer still hold. Otherwise suspend it and add a replacement. The original schedule and review history are preserved.

## Review clock

A vault's `neumann.toml` can set how long each page type stays fresh:

```toml
[review_days]
default = 180
service = 60
```

- **`neumann promote`** sets `stale_after` to today plus that many days, unless the draft already has one.
- **`neumann verify`** resets it the same way.
- **No period for a type:** pages of that type don't expire. If such a page is verified after its `stale_after` has passed, verify removes the field.

## Keeping wiki/ honest

A vault is a git repository. `neumann promote` and `neumann verify` commit exactly what they change, so `wiki/` is always clean between approvals. Two checks follow from that:

- **Lint** reports `wiki-uncommitted` (an error) for any page changed outside promote and verify.
- **The pre-commit hook** (`neumann hooks install`) rejects a commit that changes a wiki page without a matching `wiki/log.md` entry, or that leaves the vault with lint errors.

These checks catch workflow mistakes across agent tools. They cannot authenticate the person responsible for a change or prevent writes by another process with access to the vault.

`[inbox] max_drafts` caps the review queue: `neumann check` fails once `drafts/` holds more than that, so agents stop adding drafts until you've reviewed.

## The learner store

`learner/` is the Mentor's, and it measures what you remember, not what the wiki contains.

| Path | Holds |
|---|---|
| `learner/cards/<concept>-<n>.md` | One card: `concept` (a wiki page id), `question`, `answer`, `probe_for`, `suspended`, and its FSRS state under `fsrs` |
| `learner/reviews.jsonl` | Every graded attempt, append-only: card, concept, time, the rating you accepted, the rating the agent proposed, your answer |
| `learner/misconceptions/<concept>-<n>.md` | One wrong belief: `belief`, `evidence`, `cause`, `probe` (a card), `status` (open or resolved) |
| `learner/dial.toml` | Your per-topic choice of `do`, `explain` or `guide`. It overrides the seeds in `neumann.toml [dial]`, and every agent tool reads it through `neumann dial` |

- **Recall** for a concept is the mean FSRS retrievability of its reviewed cards (`neumann learn status`). It is never a model's estimate.
- **Scheduling** uses FSRS-6 with default parameters, because 12 weeks of reviews is too little to fit personal ones.
- **Resolving a misconception** needs its probe card answered `good` or `easy` after the misconception was recorded. A generally correct answer doesn't prove that specific belief is gone.

## log.md

Append-only, newest last, one heading per event (Karpathy's format, so `grep '^## \[' wiki/log.md` lists history):

```markdown
## [2026-12-12] promote | LLM Wiki pattern
New page [[llm-wiki-pattern]] from drafts/llm-wiki-pattern.md.
```

Operations: `ingest`, `query`, `promote`, `verify`, `supersede`, `lint`.
- `neumann promote` and `neumann verify` write their own entries. Agents don't edit `log.md`, so the log records only changes the user approved.
- This differs from OKF's newest-first `log.md`: append-only is what git diffs and audits want.

## index.md

One line per page, grouped by type: `- [[page-id]] — summary`. Lint warns about pages missing from the index.
