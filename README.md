# Neumann

A personal engineering agent: one partner with three modes over four memory stores, running in any agent tool on any model.

- **Librarian:** keeps a Karpathy-style markdown wiki. Every claim cites raw evidence (a URL with its revision, a file in `raw/`, or code pinned to a commit).
- **Mentor:** quizzes you with spaced repetition (FSRS) and tracks what you actually remember, from graded answers only. A per-topic dial sets how much it does for you and how much it teaches you.
- **Engineer:** keeps task notes while it works. Only findings that would help on another task become wiki drafts, and it can propose skills from work that succeeded.

Agents can write drafts, task notes and review records. Review promotions and verifications yourself. These CLI actions require interactive confirmation. The vault hook checks lint and matching log entries. These guardrails catch mistakes, but a terminal does not authenticate the operator. Use separate permissions for untrusted tools.

## A first engineering task

Start with one agent tool that can read files and run `neumann`. Use one writer per task and one for shared drafts and approvals. Keep work and personal vaults separate and follow the [work setup guide](agent-core/docs/work-setup.md) before using internal data. Pass task IDs and page IDs between sessions so a new session can recover the evidence.

Try a read-only rehearsal first. Ask “Plan the deployment of checkout build B42 to staging. Show me the checks and where each comes from. Leave the environment unchanged.”

1. **Librarian.** Find the cited runbook with `neumann read <page>`. Check the current source and flag missing facts. If the wiki is empty, draft a short procedure from an approved source and review it before promotion.
2. **Engineer.** Keep the plan and evidence in a task note. Follow the [deployment checklist](agent-core/skills/neumann-task/references/deployment.md). If you later request a rollout, the approved release pipeline handles execution. The agent needs separate access to check live state. Neumann provides guidance and record keeping.
3. **Mentor.** In a fresh session, use `neumann learn gaps --task <id>` and `neumann learn due`. For example, ask “What evidence shows B42 is actually serving?” Wait for an answer and agreement on the rating before recording a card review.
4. **Reuse.** Send a correction or transferable finding back to the Librarian as a draft. If a procedure worked and will recur, review the proposed skill in the same vault before running `neumann skills promote <name>` and `neumann skills link`.

## Find a service, its callers and its release procedure

Use the exact terms you know, including RPC names, tags and Chinese phrases.
For example, if a wiki page for `checkout` mentions `ReserveStock`, start there.

```bash
neumann search "ReserveStock" --related 3
neumann related checkout --relation calls --direction in --depth 2
neumann related checkout --relation deployed_via --direction out
neumann read staging-rollout
```

Add relationships to a draft's YAML. For example, a `checkout` page that
calls `inventory` and ships through `staging-rollout` can include this mapping.

```yaml
relations:
  calls: [inventory]
  deployed_via: [staging-rollout]
```

Cite the claims in the body, then check and promote the draft as usual. The
reverse lookup on `inventory` will now find `checkout`. Existing `[[links]]`,
`depends_on` and `superseded_by` are also searchable. See the
[relationship rules](agent-core/schema/page-schema.md#engineering-relationships).

- `search` matches any of the supplied terms. Exact page IDs and titles come first, then weighted BM25 matches on IDs, titles, tags, summaries and bodies. `--limit` caps direct hits. `--related N` appends up to N distinct one-hop neighbors.
- `related` follows incoming and outgoing edges by default, up to three hops with `--depth`. It shows one shortest path per distinct page. Arrows always describe the stored relationship, even when looking up callers.
- Both commands support `--json`. By default they check freshness on each read and return only sourced or confirmed pages. `--all` also includes stale, retired and unsourced pages for review. Open the primary source for consequential decisions.
- Before ingesting a revised document, run `neumann search --source "https://example.org/runbook" --all` to find pages citing that exact resource. Compare their claims and revisions, then update the relevant drafts. URL changes require a live check by the agent.

Search needs Python with SQLite FTS5. Each query checks wiki file hashes and refreshes changed entries locally. The disposable cache contains wiki text and stays in the vault's Git directory. Vaults without a local Git directory use memory. Keep work caches on approved storage. Only published wiki pages are indexed. Drafts, task notes, learner records and raw files stay out. Use `neumann reindex` to rebuild. Plain search makes no network or model calls.

## Optional semantic search

If a note says “避免重复扣款” and you ask “charged twice”, add a multilingual
embedding model to search by meaning as well as literal terms. For a personal
vault with [Ollama](https://ollama.com/library/qwen3-embedding) running locally,
pull the model with `ollama pull qwen3-embedding:0.6b`. Add this table to
your user configuration at `~/.config/neumann/config.toml`, substituting
the path shown by `neumann status --brief`.

```toml
[embeddings]
vault = "~/my-vault"
deployment = "personal"
endpoint = "http://127.0.0.1:11434/api/embed"
model = "qwen3-embedding:0.6b"
```

```bash
neumann embed                               # optional initial indexing
neumann search "charged twice" --hybrid --related 3
neumann search "charged twice" --hybrid --json
```

Both `embed` and `--hybrid` send missing or changed wiki sections to the
configured endpoint. Hybrid search also sends the query. Plain search remains
offline. A provider failure produces a warning on stderr and leaves keyword and
graph retrieval available. Read the [setup and data flow guide](agent-core/docs/semantic-search.md)
before using a work vault or a remote provider.

## Learn from a video

After `neumann skills link`, try “Watch this YouTube lecture and add it to my
Neumann library. Cite the diagrams by timestamp.” The
[video skill](agent-core/skills/neumann-video/SKILL.md) prepares the material,
then the agent searches for existing coverage and prepares a
[lecture plan](agent-core/skills/neumann-video/references/import.md).
`neumann video <snapshot> --plan <file>` previews a timestamped source page,
concept updates, prerequisites, links to engineering pages and practice questions.
Add `--write` to create the drafts. Review them in the returned `review_order`.
Only you can promote them. Summary requests stop before drafting.

A demonstrated procedure can also become a skill draft after a completed
engineering task records a matching validation. No skills are installed or
learner grades recorded by the import.

Extraction defaults to local. For a confirmed public YouTube link in a
personal vault, explicitly allow Gemini with `--public` before `--` and
set `NEUMANN_GEMINI_FREE_KEY`
in the agent's environment to a key from a **dedicated, unbilled** Google
AI Studio project. The skill can't check billing status. A key from a paid
project can incur charges. It ignores general Google and Gemini key variables.
The [Gemini video API](https://ai.google.dev/gemini-api/docs/video-understanding)
receives the canonical YouTube URL and a fixed study prompt. A successful
response saves just `metadata.json` and `analysis.json` with timestamped notes.
The video remains the source. Check details against the linked moments.

Without that key, on quota or provider errors, or for a local video or
another supported HTTPS link, the helper extracts captions and scene frames
for the current agent to interpret. This needs FFmpeg and ffprobe, plus
an up-to-date yt-dlp for links. If the recording has audio but no usable
captions, it runs faster-whisper on CPU. The first such run may download
Python dependencies via uv and the Whisper small model. A matching
`lecture.srt` or `lecture.vtt` alongside `lecture.mp4` avoids transcription.
Local extraction still uses the agent's usual model for interpretation.

Optional personal settings in `neumann.toml` apply to the skill only.

```toml
[video]
strategy = "remote-first"  # requires --public, "local" always skips Gemini
max_keyframes = 12         # 1 to 60
language = "en"            # optional caption language for local extraction
```

To inspect the preparation step alone, run this from the checkout with Python
3.12 or later. It prints JSON identifying the snapshot, provider and any fallback.

```bash
python3 agent-core/skills/neumann-video/scripts/video.py --vault ~/my-vault -- ./lecture.mp4
```

Personal snapshots live under `raw/videos/<id>/<timestamp>/`. The helper reuses
matching snapshots after checking file hashes. Pass `--refresh` before `--` to
keep a new snapshot or `--local` to inspect original evidence. An unlisted
YouTube link looks like a public one. Local extraction of a link still uses
yt-dlp to download the video. Use a file for private or signed media.
Other HTTPS URLs are omitted from the snapshot, since access tokens can occur
in the path or query. Work vaults only accept
approved local files with offline dependencies. The agent removes temporary
media under `.git/neumann-video/` after review and cites a versioned work URL.
If running the helper manually, remove the reported work directory after use.

### Queue videos for later

Ask your agent to “queue these lectures”, “show me what's ready” or “summarize
video 3”. You can also add files, YouTube and Bilibili links directly. Each add returns
job IDs right away, even while other videos are processing.

For Bilibili captions that require login, run `neumann video login bilibili`
with the [video extra](agent-core/docs/video-pipeline.md#sign-in-to-bilibili).
On Linux or WSLg this opens Bilibili's official page in a dedicated Chrome
profile when needed. Use `neumann video login bilibili --status` to verify access.

```bash
neumann video add ./lecture.mp4 "./second lecture.mp4"
neumann video add --file watchlist.txt
neumann video add --public "https://www.youtube.com/watch?v=VIDEO_ID"
neumann video list
neumann video show 3 --json
```

Put one source per line in a UTF-8 watchlist. Blank lines and lines starting
with `#` are ignored. Relative paths start in the watchlist's directory.
Keep files available until processing finishes. Use a local file for private,
signed or other unsupported media to keep potential access tokens out of the queue.

Local extraction is the default. Use `--public` only for a batch of confirmed
public YouTube links you permit Gemini to analyze. Download, local media, Gemini and
notes workers can run concurrently. If Gemini is unavailable, the same job
joins the local queue. Workers detach from the terminal and exit when idle.
Matching active jobs share an ID. Completed personal snapshots are checked
and reused unless you pass `--refresh`.

| Command | Effect |
| --- | --- |
| `neumann video list` | See running stages, waiting jobs, ready results and failures. |
| `neumann video show 3` | Find the prepared directory, actual provider and any fallback. |
| `neumann video prioritize 3` | Put a waiting job first for its worker. |
| `neumann video pause` | Finish active attempts and hold new jobs. |
| `neumann video resume` | Unpause or restart unfinished work after a reboot or interruption. |
| `neumann video retry 3` | Retry from the failed stage using any retained checkpoints. |
| `neumann video remove 3` | Remove a non-running job. Personal snapshots and original files stay intact. |

Every queue command supports `--json`. Queue state lives under
`.git/neumann/video-queue/` in the initialized vault and stays on this machine.
After a restart, run `resume` or add another batch to restart the workers.
Queued downloads keep partial files for yt-dlp to resume when the source
supports it. Use `neumann video events --follow` for completion and failure alerts.

For a personal study library, use `neumann video add --notes ./lecture.mp4`.
The default personal workflow discovers timed speech first. At
`awaiting_planning` your agent can inspect previews or documents and choose
how much media to acquire. At `awaiting_understanding` it reads the complete
context and submits the study note. Both roles can use configured local models.
Install the `video` extra for adaptive frame processing and slide export.
Analysis uses one context for the whole video. For a **completed** job,
`neumann video notes 3` shows a searchable article organized by idea.
`neumann video chapters 3` lists timed passages, and `neumann video notes 3 --json`
includes the supporting evidence and practice questions. See the
[video pipeline guide](agent-core/docs/video-pipeline.md) for local model
setup, text mode, download recovery, Q&A and draft review.

**Ready** means the evidence is available for review. Ask for a summary or
import when you want one. The queue never writes drafts. Work vaults accept
approved local files only, run offline and hold temporary evidence under
`.git/neumann-video/` until review. Run `remove` for that work job after
review to delete its temporary folder.

## Personalize the Mentor

Try “Help me debug this. Give me one hint and let me predict the result.”
The Mentor loads the dial and teaching profile, selects up to two examples,
and checks relevant learner and wiki evidence. Quiz prompts stay blind.
The built-in profile and 30 examples work in existing vaults.

```sh
neumann mentor init
neumann mentor context debugging --query "stale cache" --mode guide
neumann mentor review
```

Explicit feedback from several sessions can suggest a style change. Only
you approve a lasting change. See the [Mentor guide](agent-core/docs/mentor.md)
for private example packs, optional semantic matching and tutor evaluations.

## Share experience between Engineers

A Hermes worker and an interactive coding session can hand off one task
without exchanging chat transcripts. Start with the [worked example](agent-core/docs/experience.md)
or [configure a dedicated Hermes profile](agent-core/docs/hermes-trial.md).

```bash
neumann experience history verify-canary
neumann task start "Check staging canary" --agent hermes-ops --workflow verify-canary
neumann task list
# At the end of the attempt, provide the structured report described in the example.
neumann task finish <task-id> --experience report.json
neumann experience review verify-canary
neumann experience stats verify-canary
```

Reports stay in task Markdown. Review failures and extra steps across agents,
compare outcomes by skill revision and propose a draft from a successful
attempt. Only a human can approve publication. Existing untracked tasks
continue to work.

## From engineering tasks to study suggestions

Link relevant topics in task notes with `[[checkout]]`. Under **Open questions** or **Learning gaps**, use one bullet per question and mark resolved items with `- [x]`. For example, a task investigating duplicate orders might ask when `[[retry-policy]]` permits another attempt.

```bash
neumann task list
neumann task finish <task-id>          # or add --blocked
neumann learn gaps                     # across tasks, including existing notes
neumann learn gaps --task <task-id> --json
```

Finishing a task sets its status and shows study suggestions. The read-only report links to the task lines and learner records behind each suggestion. It uses unresolved questions, open misconceptions and each current card's latest `again` or `hard` rating. Reports also flag direct topics from two or more tasks without current graded practice. That means practice coverage is unknown. Only a real graded answer changes recall.

## Wiki dependencies

If checkout behaviour depends on retry limits, put `depends_on: [retry-policy]` in the checkout draft's YAML. Keep citing primary evidence. Use ordinary `[[links]]` for other related topics. Promote prerequisites first. Existing links keep their original meaning.

```bash
neumann deps retry-policy       # direct prerequisites and downstream impact
neumann read checkout           # see why the page needs review
neumann learn stale             # check cards held out of practice
```

A changed policy puts checkout and its downstream dependents on hold. Recheck the upstream evidence first, then verify or correct each affected page in order. The CLI records prerequisite revisions on approval. The Mentor can also use the dependency chain to identify which prerequisite to revisit after a task. See the [page schema](agent-core/schema/page-schema.md) for details.

## Upgrading existing vaults

- After updating the deployment guidance, run `neumann skills link`, `neumann instructions install` and `neumann doctor`. The check covers local setup. Test your agent's routing and its access to approved tools separately.

- Existing records stay on disk. Page verification now covers a specific revision of the claims and evidence. Use `neumann verify <page>` after checking a legacy or changed page.
- Run `neumann learn stale` to list cards held out of quizzes. Check each against `neumann read <page>`. If the answer still holds, run `neumann learn revalidate <card>` yourself to retain its schedule. Otherwise suspend the old card and create a replacement. Grading now requires a nonempty `--response`.
- Promotion and verification refuse pending wiki edits or staged changes to the paths they need. Unrelated staged work stays separate. On ordinary write or commit failure the CLI restores affected files. Keep one writer for these Git operations. Recovery does not cover power loss or simultaneous edits. The task CLI coordinates local claims and finishes separately.

## Layout

| Path | What |
|---|---|
| `agent-core/` | The `neumann` CLI, the page schema, lint, freshness, derived trust, learner model, evals, and the skills. See [`agent-core/AGENTS.md`](agent-core/AGENTS.md) |
| `agent-core/skills/` | Portable Agent Skills including `neumann-video`, `-ingest`, `-query`, `-review`, `-verify`, `-task`, `-propose-skill`, `-quiz`, `-teach` |
| `agent-core/docs/` | [Work laptop setup](agent-core/docs/work-setup.md) and the [Hermes trial plan](agent-core/docs/hermes-trial.md) |
| `vault-*/` | Vaults (wiki, learner, tasks, drafts, skills, evals). Each is its own git repo and is never part of this one |

## Setup

```bash
cd agent-core && uv tool install --editable .
neumann init ~/my-vault --deployment personal  # or: work
# set vault = "..." and human = "..." in ~/.config/neumann/config.toml
neumann skills link            # into ~/.agents/skills and ~/.claude/skills
neumann instructions install   # 3-line block in each tool's global instructions
neumann doctor                 # every line should say ok
```

After pulling a change that adds a dependency, run `uv tool install --editable . --force` again.

## Measuring it

`evals/questions.yaml` in each vault holds known-answer questions. To score a tool:
1. Paste the output of `neumann eval questions answers.yaml` into it.
2. Run `neumann eval grade answers.yaml --label <tool> --record`.

By default, grading checks phrases with word boundaries and rejects simple direct negations. This is a lexical smoke test, so review reasoning and citations separately. For short facts use an exact match, which ignores capitalization and whitespace differences and accepts alternatives.

```yaml
- id: timeout
  question: What is the request timeout?
  match: exact
  expect: ["60 seconds|1 minute"]
```

Scores accumulate in `evals/results.md`. Record questions where the correct page exists but keyword and relationship search miss it. Use those cases to evaluate whether semantic search would improve retrieval.

## Development

```bash
cd agent-core && uv run pytest -q
```

A new skill is tested before it's written: first a run without it, to see what goes wrong, then the same scenarios with it, in two agent tools (currently Codex CLI and Claude Code).
