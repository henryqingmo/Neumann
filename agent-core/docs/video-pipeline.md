# Video queue and personal study notes

From `agent-core` run `uv sync --frozen --extra video` and prefix the examples
with `uv run --extra video`, or use `.venv/bin/neumann`. The optional video
extra installs Pillow for preview tiles, adaptive frame comparison and PDF
export, and yt-dlp for links and Bilibili login checks. For a global editable
install use `uv tool install --editable ".[video]" --force` and keep the
`yt-dlp` command on your PATH.
Use an initialized Git vault. If your default vault is elsewhere, add
`--vault ~/my-vault` after the action. Install FFmpeg and ffprobe.
Multimodal notes use FFmpeg's drawtext filter.
A sidecar such as `lecture.srt` or `lecture.vtt` avoids speech recognition.
Otherwise the first personal run may download faster-whisper and model weights.

## Sign in to Bilibili

Some videos only list captions for signed-in viewers. On Linux, install
Google Chrome and use a graphical session. On Windows, install Chrome
**inside WSL 2** and run the command in a WSLg terminal. The Chrome window
appears on the Windows desktop. The Windows browser profile stays separate.

```bash
neumann video login bilibili
neumann video login bilibili --status
neumann video add --mode text --refresh "https://www.bilibili.com/video/BV1PcyAzLEoD/"
```

The first command checks the dedicated profile. If needed it opens Bilibili's
official login page in a Chrome window. Scan the code shown **in Chrome**
with the Bilibili app, confirm, then close the window. Neumann waits up to
three minutes for Bilibili to confirm the session through yt-dlp. Ctrl-C
stops waiting. Run the command again to finish connecting after a timeout.

- The profile lives in `~/.local/share/neumann/bilibili-chrome/Default`.
  Keep this profile dedicated to Bilibili. Only canonical Bilibili video
  links use it. Neumann stores the browser selection under
  `$XDG_STATE_HOME/neumann/bilibili` (default `~/.local/state/neumann/bilibili`).
  Chrome manages the login cookies. Existing `--browser` users keep their selection.
- `--status` verifies the session online without opening a window. A signed-in
  profile can be reused without a desktop. If a session expires, run the
  login command again and retry the affected job. Workers never open windows.
- `neumann video logout bilibili` disconnects Neumann. It keeps the Chrome
  profile and its website login intact. Reconnecting can reuse that session.
- Login works before vault setup and is shared across the user's personal
  vaults. Work vaults stay offline. Use `--refresh` for an older anonymous
  snapshot. Chinese caption requests include `ai-zh`. Text mode skips the
  media download when captions and duration are available.
- Direct and queued Bilibili media downloads ask yt-dlp for HTTP ranges of
  up to 10 MiB from the first request. Queued retries keep the same limit
  when resuming a partial audio or video file.

## YouTube captions

Neumann lists the available tracks first. It tries original subtitles,
then automatic captions in the spoken language, then other available
subtitles. Machine translations come last. By default only English and
Chinese translations are considered. Setting `video.language` restricts
selection to that language and its regional variants.

Neumann reuses the listing in memory and requests one track at a time.
A rate limit, timeout or empty file on one track leaves the others
available. The first track with usable
timed text wins. Text and adaptive jobs only need audio for speech
recognition if no usable track remains. If YouTube asks for sign-in
verification, the job reports the access problem so you can retry later.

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
| `--notes` | Discover speech and resources, inspect as needed and acquire selected evidence. The active agent handles both model roles by default. |
| `--notes --mode multimodal` | Use the full available transcript and timestamped 2×2 image grids. Sample across the recording and at scene changes, filtering similar frames. |
| `--notes --public --mode gemini` | Send the canonical YouTube URL to Gemini. Use its analysis directly. If unavailable, fall back to local multimodal preparation. |

Only use `--public` for confirmed public YouTube links with permission to
send them to Gemini. Use a dedicated unbilled project and set
`NEUMANN_GEMINI_FREE_KEY` as described in [setup](../README.md).
Work vaults accept approved local files with offline tools only. Review the
temporary evidence and run `neumann video remove ID` to clean it up.
Automatic notes, question answering and the video library require a personal vault.

## Adaptive acquisition

```bash
neumann video add --notes ./lecture.mp4
neumann video add --notes --no-video ./interview.mp4
neumann video add --notes --resource slides.pdf ./lecture.mp4
neumann video add --strategy slides ./talk.mp4
neumann video inspect ./lecture.mp4
neumann video plan 3 --json
neumann video evidence 3
neumann video slides 3
neumann video export 3 --format pdf
```

Use `--notes` for adaptive personal notes, or `--strategy auto` for adaptive
preparation only. A preset such as `--strategy talk` or `--strategy slides`
skips planning. Talk uses the transcript and explicit attachments. The slides preset prefers an attached PDF.
Other visual presets acquire a video-only stream when available and fall
back to combined media if necessary. Fixed `--mode` and `--public` requests continue
to use their original paths. A plain `add` still prepares local evidence.
`inspect` always pauses for an interactive decision before visual acquisition.
Discovery can download audio and run speech recognition if captions are missing.
`--no-video` prohibits video acquisition and visual probes, including mixed
audio/video fallback. Direct public Gemini is a separate opt-in path.

| Job status | Next action |
| --- | --- |
| `awaiting_planning` | The active agent reads `plan ID`, can request `probe ID --submit -` and then uses `plan ID --submit -`. |
| `ready` | The requested evidence is available. Use `analyze ID` to make notes. |
| `awaiting_understanding` | The active agent reads `context ID` and submits a single full recording analysis via `complete ID --submit -`. |
| `completed` | Open `notes ID` or `chapters ID`. |

Each submission accepts a file or stdin. See [agent instructions and sample
JSON](../skills/neumann-video/references/inspection.md). The queue persists
these waits across restarts. `plan ID` shows the discovery packet while waiting,
then the accepted decision. `evidence ID` returns the verified timeline, resource
pages, probe history and transfer counters. `export` returns the existing
verified deck path. Use `--refresh` for a different decision on a cached source.

The planner and note writer read all caption text with shared time ranges.
Each line pairs an elapsed time range with its text, for example
`[28.4-43.12] The queue serves requests in order.` Wrapped lines are joined
within each passage. English words and unpunctuated Chinese phrases keep
spaces between them. Neumann looks for sentence endings, pauses and
changes in topic near 15 seconds. It prefers 10–20 seconds per passage, keeps
individual cues intact and starts a new passage after two seconds of silence.
The boundaries are estimates, especially in captions without punctuation.
These labels only affect model input. Search, frame alignment and citation
checks still use the original cue times in `transcript.txt`. If parsing is
incomplete, the model receives the original transcript.

The agent can check a storyboard, probe individual times, or sample a short
window. Remote frame probes need a seekable HTTPS MP4 from a supported platform
CDN. A temporary loopback relay meters byte ranges and refuses whole-file
responses. For Bilibili, it splits each seek into requests of at most
512 KiB, capped by the remaining inspection budget. Stream URLs stay in
memory. Probe failures appear in `history`.
Timing and byte counts are for inspected media and documents, excluding
metadata, transcript and full media downloads. Frame limits count probes
separately from the chosen final timestamps. Previously fetched HD frames
are reused.

Use `--resource` repeatedly to attach local PDF or text files. A batch shares
its attachments. By default links found in the description are listed only.
`--allow-resources` lets the agent retrieve discovered public HTTPS PDFs,
arXiv papers and GitHub README or blob text. Direct links only. Redirects,
credentials, query strings and private addresses are refused. No document code
is run. GitHub support reads individual files and does not clone repositories.

Install Poppler (`pdftotext` and `pdftoppm`) for PDFs. Optional Tesseract
adds OCR and text changes to selected screencast or whiteboard states. Supply
the appropriate installed languages with `ocr_language`. Slide extraction
uses stable images and a configurable crop supplied by the plan. It filters
small changes, merges additive text builds, records repeated visits and
exports a deck. Text matching for document alignment is approximate and
unmatched pages remain untimed. Image similarity, transitions, OCR and
estimated alignments should be checked against originals. The model interprets
legible formulas and operations from the selected states.

## Choose interactive or background roles

By default the active agent performs both roles. Workers cannot call into a
running Codex or Claude session. For unattended personal jobs choose
`--planner configured --understanding configured` and configure a loopback
model below. An absent runner leaves the role waiting for the agent. For
different defaults add tables to the vault's `neumann.toml`.

```toml
[video.planner]
provider = "agent"
# reasoning = "medium"

[video.understanding]
provider = "agent"
context_tokens = 128000
output_tokens = 8192
image_tokens = 2048
max_images = 60
# reasoning = "high"

[video.inspection]
max_rounds = 3
max_frames = 16
max_download_mb = 30
max_documents = 3
timeout_seconds = 90

[video.extraction]
ocr = true
ocr_language = "eng"
export_pdf = true
```

Reasoning is advisory for the interactive agent. Set it for a configured
model only if its endpoint accepts `reasoning_effort`. For an independent
planner model, add `[video_planner]` alongside `[video_runner]` in user
settings with the same fields and vault binding. A configured planner uses
`video_runner` when that additional table is absent.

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
by UTF-8 byte length, then spends the remaining budget on images. `image_tokens`
is the allowance per image or grid. Complete speech and selected document text
are kept. Required frames, dense slides and document pages take precedence
over optional scene samples. Repeated visits share a picture. Remaining
overview frames are spread across the recording in timestamped 2×2 grids. If the transcript or minimum image input cannot fit,
the job fails with a reason. Increase the server and client context limits and
run `neumann video retry 3`, or request text mode for a new job. Neumann never
truncates the transcript or generates separate chapter summaries. Configure
the server to reject overlong requests as well.

Optional extraction and concurrency settings go in the vault's `neumann.toml`.

```toml
[video]
discover_workers = 2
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
for plain preparation. Adaptive detail presets use up to 120 candidates when
this limit is unset. Device options are `cpu`, `cuda` and `auto`.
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

A `completed` job saves a standalone Markdown article under `notes/videos/`.
`neumann video notes ID` shows a short lead and sections organized by idea.
The title links to the original recording when a canonical URL is available.
Examples and counterarguments from different parts of a recording can appear
in the same section. Timecodes, frame references and study questions stay
in `analysis.json`, available through `notes ID --json`. Each new article
moment uses a 1-based `section` number. `chapters ID` lists the passages in
playback order. Existing notes remain unchanged.

A local SQLite FTS5 index covers summaries, article sections, chapters,
transcript cues, OCR and document text from published notes. Section matches
have no single timestamp. `ask` retrieves matching evidence and
uses the local runner for a cited answer when configured. Without it, inspect
the matches with your agent. Follow-up questions are separate from note generation.

Review proposed concepts, links and practice questions against the recording,
including any generated visual descriptions. Use `neumann video ingest 3 --write`
only after reviewing the preview. To edit the proposed coverage, supply your own
[reviewed plan](../skills/neumann-video/references/import.md) through
`neumann video <snapshot> --plan <file>`. Run `neumann check <id>` in the returned
review order. Only the user promotes drafts or grades recall.
