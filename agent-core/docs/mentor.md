# Personalizing the Mentor

The Mentor follows the per-topic dial, loads a short teaching profile and chooses at most two examples. It uses current wiki evidence for facts. The examples show how much help to give. A task completion, a helpful explanation and a successful recall attempt are three different signals.

## Start in an existing vault

Run these commands from your vault or supply `--vault /path/to/vault` after the action. Existing vaults get the built-in profile and 30 original examples immediately. To customize the profile, materialize the Markdown files once.

```sh
neumann mentor init
neumann mentor context debugging --query "stale cache after invalidation"
neumann mentor context deployment --mode guide --query "traffic on new revision"
```

Edit `learner/profile/personality.md`, `learning-preferences.md` and `goals.md` in the vault. Initialization preserves existing files. Each profile section has a 3,000-character limit.

For example, ask your agent “Help me debug stale reads. Give me just one hint.” With the guide setting the Mentor can have you pause a reader after its database read, then reason about the order of a concurrent write, invalidation and cache refill. It should stop at that point and wait for you.

| Mode | Context returned |
|---|---|
| `do` | The topic and mode, with no exercises or profile lookup |
| `guide` | Profile, approved preferences, matching hints and learning evidence |
| `explain` | Profile, approved preferences, matching explanations and learning evidence |
| `quiz` | Profile only, so the first recall prompt stays blind |

`--mode` applies to one request. Use `neumann dial debugging guide` for a persistent change. Pass `--task <task-id>` for up to three current gap suggestions. The JSON also includes related wiki IDs and trust, learner status and current misconception beliefs for relevant concepts. Read pages with `neumann read`. Treat unknown recall as unknown. Neither context nor teaching feedback records a graded answer.

## Personal examples

Keep private material in a personal vault. Import only curated examples, without raw conversations, credentials or work data. Check where your personal vault syncs before adding anything sensitive.

```sh
neumann mentor init --personal /path/to/teaching-pack.yaml
```

The pack format is plain YAML. Each example has a short search cue, a learner prompt and a suggested response.

```yaml
profile: |
  Give me one concrete case before showing a general equation.
examples:
  - id: queue-hint
    mode: guide
    strategy: prediction
    cue: queues overload throughput
    prompt: Why does the queue keep growing?
    reply: If ten jobs arrive each second and eight complete, how many are left after five seconds?
```

The importer writes `learner/profile/personal.md` and individual `learner/examples/personal-<id>.md` files. Personal packs are rejected in a work deployment and personal examples are excluded from work contexts. Reimporting adds missing files only. Edit a local file directly to refine it. Keep the `personal` marker and filename prefix. Each curated pair is an illustrative example, never a record of learner performance.

A local example is a Markdown file with `mode`, `strategy`, `cue` and `prompt` in YAML frontmatter, and the reply as the body. Use a lowercase hyphenated filename. The mode must be `guide` or `explain`. A matching filename replaces a built-in example with the same ID for this vault. Limit cues to 160 characters, prompts to 500 and replies to 1,000.

## Matching and data flow

Local matching weighs distinctive terms in the cue and prompt. The Mentor only considers examples in the active mode. Examples, teaching feedback and profile files stay out of the wiki search index.

For optional semantic example matching, configure the [vault-specific encoder](semantic-search.md) and explicitly allow this additional use of the provider. Then add `--hybrid` to `mentor context`. The worker receives the short query (or topic when omitted) and eligible example **cues**, including personal cues. Keep those strings safe for that provider. The Mentor does not send the profile, example prompts or replies, task notes, learner records or wiki text to this encoder. The agent itself still sees the returned context. Use an approved agent for the vault.

Cue vectors are cached by content hash and encoder identity inside the vault's local Git directory, in `neumann-mentor.sqlite3`. Without a local Git directory they live in memory for one call. This includes linked Git worktrees, whose Git data may live outside the vault. Hybrid calls there encode the cues again. The cache is disposable. If embedding fails, context returns a warning and local results. Wiki matching in this command stays local.

## Feedback and approval

Only record feedback the learner actually gave. If the learner says a prediction question helped, record the strategy that was used. Reuse the same opaque session ID throughout that interaction.

```sh
neumann mentor feedback debugging prediction helped --mode guide --session lesson-01
neumann mentor review
```

Supported strategies are `hint`, `prediction`, `counterexample`, `trace`, `intuition`, `direct` and `prioritize`. Each session can vote once per topic, mode and strategy. Outcomes are `helped` or `missed`. The append-only log at `learner/reflections/teaching-feedback.jsonl` stores these events and approval decisions without transcripts.

In the last five votes since a decision, three or more votes in one direction with a lead of at least two produce a proposal. This threshold is a starting heuristic. Proposals have no effect until the user approves one in a terminal.

```sh
neumann mentor adopt debugging prediction --mode guide
neumann mentor adopt debugging prediction --mode guide --reset
```

The first command applies a pending change. Run the second only to undo an active preference. A preferred strategy gets a 50% boost for relevant examples. An avoided strategy is excluded. Decisions start a fresh observation window and stay scoped to that topic and mode. The next explicit request can override the teaching style.

## Evaluate the tutor

Run `neumann mentor eval` and give the prompts to a fresh tutor session. Save its proposed replies as a YAML mapping of IDs to strings, then run `neumann mentor eval --answers replies.yaml`. This checks seven cases for relevant phrases, brevity, question count and obvious answer leaks. A failed check exits nonzero. This is a lightweight regression test. Review the actual replies for correctness and usefulness. The evaluation never writes learner data.
