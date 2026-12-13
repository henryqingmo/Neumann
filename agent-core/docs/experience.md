# Shared engineering experience

Use a single work vault on approved storage. Give each Engineer a unique,
non-personal label and a separate code worktree. Assign interactive coding to
a coding session, recurring checks to a persistent worker and shared drafts to
one Librarian. They can all use the same CLI. The Mentor reads questions from
task notes. An engineering outcome never grades the learner.

## Try a handoff

Run this example in a disposable vault. The reports describe a fictional
read-only check. Substitute actual observations when doing real work.

```sh
note=$(neumann task start "Check staging canary" --agent hermes-ops --workflow verify-canary)
id=$(basename "$note" .md)
neumann task finish "$id" --experience - <<'JSON'
{
  "agent": "hermes-ops", "attempt": 1, "outcome": "blocked",
  "attempted": "Check the serving build",
  "failed": "Target selection was ambiguous",
  "evidence": "The release request listed two staging regions"
}
JSON
```

After the owner clarifies the target, a different session using the same
vault retrieves the evidence, claims the task and reports its own attempt.
Use the ID from `neumann task list` if you switched shells.

```sh
neumann experience history verify-canary --limit 3
neumann task claim "$id" --agent codex-api --workflow verify-canary
neumann task finish "$id" --experience - <<'JSON'
{
  "agent": "codex-api", "attempt": 2, "outcome": "success",
  "attempted": "Verify the selected target",
  "worked": "Compared the serving revision with the requested build",
  "evidence": "The target revision matched the release record",
  "improvement": "Require an explicit region before starting"
}
JSON
neumann experience stats verify-canary
neumann experience review verify-canary --json
```

Expect **one task, two attempts, one success and one blocker**. Another
attempt requires an explicit claim after a failure or blocker. For a new
assignment start a new task. If the owner stops mid-attempt, first reconcile
the real state with the owner. Resume the original session or have an
authorized operator record a blocker under that attempt before reassignment.
A claim grants no operational permissions.

## What gets recorded

The `experience` mapping in `tasks/<id>.md` holds the workflow, current owner,
attempt number and chronological reports. Each report includes a UTC finish
time and SHA-256 fingerprints for the skill folders declared at start or
claim with repeatable `--skill <name>`. Choose the published skills you
actually use. A fingerprint identifies the starting files. It cannot prove
the agent read them. Record unexpected steps in the report. Keep findings
and primary source pointers in the Markdown body.

Supply `--experience -` on stdin or a file path containing a single JSON object.

| Fields | Rules |
|---|---|
| `agent`, `attempt` | Match the active claim shown in `task list`. Agent, skill and workflow names are lowercase hyphenated slugs up to 80 characters. |
| `outcome` | `success`, `failed` or `blocked` |
| `attempted`, `evidence` | Always required. Summarize the goal and actual check. |
| `worked`, `failed` | Success requires `worked`. Other outcomes require `failed`. Both can appear on a single report. |
| `extra_steps`, `improvement` | Optional observations for review |
| `interventions`, `duration_minutes` | Optional whole numbers. Omit unknown values. Count human corrections or assistance separately from mandatory approvals. |

Text fields accept a single printable line up to 500 characters. On work
deployments omit effort by default. If permitted, an operator can enable
these two workflow measurements in the work vault's `neumann.toml` with
`[experience]` and `record_effort = true`. Keep production metrics, logs,
sensitive links, raw documents and user data out of every report. The CLI
checks structure. Review the text yourself.

## Reviewing improvements

- `neumann experience history [workflow]` lists the latest 10 matching attempts.
- `neumann experience review [workflow]` selects blocked or failed attempts
  and successes with complications or improvement suggestions. Recheck the
  original evidence before acting. For failures, the report points to an
  earlier success in the same workflow with the same skill names, if found,
  and flags changes in revision. Investigate any differences in the targets
  before attributing the failure to the procedure. Review is read-only.
- `neumann experience stats [workflow]` groups all matches by workflow and
  exact skill set and revisions. It shows outcomes, distinct tasks and
  medians with sample counts. Compare similar assignments. A smaller median
  with more failures or missing measurements need not be an improvement.
- All three accept `--agent`, `--skill` and `--json`. Use `--limit 1` through
  `--limit 100` on history and review. Skill filtering matches a whole name.

For a repeatable, verified success the Librarian can stage a complete portable
SKILL.md with the task reference. For the example above run the following.

```sh
neumann skills propose verify-staging --task "$id" --attempt 2 --file - <<'MD'
---
name: verify-staging
description: Use when checking a staging canary.
---
# Verify a staging canary

Confirm the region, target and immutable build. Check the current runbook.
Compare the actual serving revision with the requested build. Stop and report
missing evidence or ambiguous targets. This procedure is read-only.
MD
neumann skills check verify-staging
```

Review the draft, its supporting files and the evidence yourself. Only you
run `neumann skills promote verify-staging` and, where needed,
`neumann skills link`. Use `--skill verify-staging` on the next attempt.
Updating a published vault skill requires a success with its current revision.
The proposal copies supporting files and replaces the draft's SKILL.md.
Check for concurrent changes again before promotion. Existing manual drafts
still work. Neither a report nor passing the syntax check verifies a skill.

## Compatibility and concurrency

Existing untracked notes need no migration. Use `task claim` on an open
or blocked note to start tracking, or keep the original start and finish
commands. Tracked attempts require reports. Each CLI change locks the local
tasks directory (a lock file on Windows) and replaces one note atomically.
This coordinates cooperating CLI processes sharing the same local filesystem.
Agent labels are self-reported. Direct edits, separate clones and distributed
workers require external coordination. Keep one editor per note and one
writer for shared drafts, promotions and vault Git operations. An always-on
service must use that same vault owner or provide a separate queue.
