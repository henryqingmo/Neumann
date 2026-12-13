# Video queue and personal study notes

From `agent-core` run `uv sync --frozen` and prefix the examples with `uv run`.
Use an initialized Git vault. If your default vault is elsewhere, add
`--vault ~/my-vault` after the action. Install FFmpeg and ffprobe, plus
yt-dlp for links. Multimodal notes use FFmpeg's drawtext filter.
A sidecar such as `lecture.srt` or `lecture.vtt` avoids speech recognition.
Otherwise the first personal run may download faster-whisper and model weights.

## Choose what to prepare

```bash
neumann video add ./lecture.mp4
neumann video add --notes --mode text ./lecture.mp4
neumann video add --notes --file watchlist.txt
neumann video add --notes --mode multimodal "https://www.bilibili.com/video/BV1xx411c7mD?p=2"
neumann video list
neumann video show 3 --json
neumann video events --follow
```

Each batch returns job IDs. A watchlist contains one source per line, with
file paths relative to the list. Use local files, YouTube links or canonical
Bilibili `/video/BV…` or `/video/av…` links. Keep `?p=` for a specific part.
Expand short links first. Use a local file for private or signed content.

| Request | Input for one complete analysis |
| --- | --- |
| Plain `add` | Prepare evidence for the agent. The job stops at `ready`. |
| `--notes --mode text` | Use the full timed transcript. With usable remote subtitles and duration, skip the media transfer. Otherwise prefer audio and transcribe as needed. |
| `--notes` or `--notes --mode multimodal` | Use the full available transcript and timestamped 2×2 image grids. Sample across the recording and at scene changes, filtering similar frames. |
| `--notes --public --mode gemini` | Send the canonical YouTube URL to Gemini. Use its analysis directly. If unavailable, fall back to local multimodal preparation. |

Only use `--public` for confirmed public YouTube links with permission to
send them to Gemini. Use a dedicated unbilled project and set
`NEUMANN_GEMINI_FREE_KEY` as described in [setup](../README.md).
Work vaults accept approved local files with offline tools only. Review the
temporary evidence and run `neumann video remove ID` to clean it up.
Automatic notes, question answering and the video library require a personal vault.

## Configure a local model

No local model is required to prepare evidence. When a local job reaches
`ready`, you can inspect the snapshot or run `neumann video analyze 3` after
setup. This reuses the evidence already collected, including its frame limit.
For new evidence use `add --refresh` with the desired mode.

Start an OpenAI-compatible chat server on this machine. Select a model that
returns JSON and accepts images for multimodal jobs. Add the following to
`~/.config/neumann/config.toml` (or `$XDG_CONFIG_HOME/neumann/config.toml`).
Set the vault to your personal vault path and match the model and limits
to the running server. The CLI sends no authentication headers.

```toml
[video_runner]
deployment = "personal"
vault = "~/my-vault"
endpoint = "http://127.0.0.1:11434/v1/chat/completions"
model = "your-local-model"
context_tokens = 32768
output_tokens = 4096
image_tokens = 2048
max_images = 12
timeout = 300
```

The runner uses one context per video. Chapters are output labels for navigation.
It reserves output space and 512 tokens of overhead, estimates text conservatively
by UTF-8 byte length, then spends the remaining budget on grids. `image_tokens`
is the allowance per grid. If the transcript or minimum image input cannot fit,
the job fails with a reason. Increase the server and client context limits and
run `neumann video retry 3`, or request text mode for a new job. Neumann never
truncates the transcript or generates separate chapter summaries. Configure
the server to reject overlong requests as well.

Optional extraction and concurrency settings go in the vault's `neumann.toml`.

```toml
[video]
fetch_workers = 2
local_workers = 1
gemini_workers = 1
notes_workers = 2
frame_interval = 6
whisper_model = "small"
device = "cpu"
# language = "zh"
# max_keyframes = 48
```

Each worker count accepts 1–8. `frame_interval` accepts 1–600 seconds.
`max_keyframes` accepts 1–60 and defaults to 48 in multimodal mode and 12
for plain preparation. Device options are `cpu`, `cuda` and `auto`.
On upgrade, let old workers finish before starting this version. The queue
adds columns on first use and keeps existing job IDs and priorities.

## Monitor and recover

Workers detach, share a per-vault SQLite queue and exit when idle. For enhanced
remote jobs, the download worker hands completed media to a local worker.
A notes worker picks up verified snapshots. `show ID --json` reports the current
stage, provider, fallback and available byte counts, speed and ETA for the
active stream. `events --after 12 --json` returns notifications after sequence
12. Add `--follow` to keep reading. Ctrl+C stops the listener.

- `pause` holds new work and lets active attempts finish. `resume` also
  recovers interrupted jobs after a reboot. `prioritize ID` moves waiting work up.
- `retry ID` restarts the failed stage. Transfers have up to three attempts
  with backoff. yt-dlp can continue compatible partial downloads if the source
  supports it. A server ignoring byte ranges can cause a fresh transfer.
  The standalone preparation helper uses temporary storage.
- Transfers and transcript or analysis checkpoints live in per-job folders
  under `.git/neumann/`. Successful and removed jobs release them. Adding work
  or resuming prunes these files for jobs that failed over seven days ago.
  Personal snapshots in `raw/videos/` and published notes survive queue removal.

## Read, ask and review

```bash
neumann video notes 3
neumann video chapters 3
neumann video search "backpressure"
neumann video ask "How does backpressure work?" --job 3
neumann video ingest 3
```

A `completed` job has a Markdown note, structured analysis and any illustrations
under `notes/videos/`. A local SQLite FTS5 index covers summaries, chapters and
transcript cues from published notes. `ask` retrieves matching evidence and
uses the local runner for a cited answer when configured. Without it, inspect
the matches with your agent. Follow-up questions are separate from note generation.

Review proposed concepts, links and practice questions against the recording,
including any generated visual descriptions. Use `neumann video ingest 3 --write`
only after reviewing the preview. To edit the proposed coverage, supply your own
[reviewed plan](../skills/neumann-video/references/import.md) through
`neumann video <snapshot> --plan <file>`. Run `neumann check <id>` in the returned
review order. Only the user promotes drafts or grades recall.
