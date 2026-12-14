# From a lecture to reviewable drafts

Use the absolute directory returned by `scripts/video.py`. The agent reviews the evidence and supplies a short plan. The CLI validates the snapshot, builds Markdown and checks the proposed dependency graph offline. It cannot determine whether a claim is true.

Adaptive videos can also cite verified attachments. Add `"sources":["d1:p2"]` to a moment for page two of document d1, using an ID from `neumann video evidence ID`. Each reference adds a separate source with a content hash to the draft. Retain the original recording citation for the timed claim.

## Find existing coverage

Run `neumann search --source "<resource>" --all --json` for the canonical YouTube URL, versioned work pointer or inspected personal file. Then run `neumann search "<topic>" --related 3 --json`. Read relevant pages, including engineering procedures or services. Reuse IDs for the same topic. Compare any new claims against existing evidence and flag conflicts for review.

## Example plan

This example assumes local captions and a frame at ten seconds. Replace all sample data with observed evidence.

```json
{
  "id": "queue-lecture",
  "title": "Queues",
  "summary": "A demonstration of queue order.",
  "by": "your-model-id",
  "concepts": [
    {
      "id": "queue",
      "title": "Queue",
      "summary": "A collection of items awaiting processing.",
      "moments": [
        {"start": 0, "end": 4, "claim": "The queue holds two items."}
      ]
    },
    {
      "id": "fifo",
      "title": "FIFO",
      "summary": "Items leave in the order they arrived.",
      "depends_on": ["queue"],
      "moments": [
        {"start": 8, "end": 12, "evidence": "frames/000.jpg", "claim": "A exits before B."}
      ],
      "questions": ["If C arrives now, which item leaves next?"]
    }
  ]
}
```

- Use lowercase hyphenated IDs. Existing concepts and source pages retain their title, summary, previous text and sources. New observations are appended with citations. Skip unchanged material.
- Use `"links": ["worker-service"]` on a concept for an existing, current engineering page you inspected. Choose `depends_on` only when a change upstream could invalidate this concept. A prerequisite can be another concept in the plan.
- Express times in seconds. For local extraction, `evidence` defaults to `transcript.txt`. The interval must overlap a caption. Check the text yourself. Visual claims require the listed frame within that interval. Omit any claims that depend on a missing modality.
- For Gemini, omit `evidence`. Keep intervals inside reported moments. The CLI labels claims as model-reported and cites the original video. Verify important details against the video. Use a local snapshot for direct evidence.
- For personal non-YouTube links, use the inspected snapshot files. Never paste temporary URLs, credentials or tracking parameters into plan text.
- For work, add top-level `url` and `revision` values for an approved stable HTTPS pointer without credentials, query or fragment. Keep notes concise. Never include transcript copies, images, internal credentials or local file paths in the plan.

## Preview and create

Supply JSON on stdin with `--plan -`. Personal vaults may also use a plan file outside the snapshot.

```bash
neumann video "$bundle" --vault "$vault" --plan - < plan.json
neumann video "$bundle" --vault "$vault" --plan - --write < plan.json
```

Review the preview first. The command refuses damaged evidence, missing dependencies, cycles, inbox overflow and pending draft collisions. The user reviews pages in `review_order`. An ordinary `neumann check` can flag a new prerequisite as missing until the user approves it. Rerun the check after each prerequisite is promoted. Practice prompts never create learner records.

## Optional procedure

Only propose a demonstrated workflow after a real success. Check the test result or the user's confirmation yourself. The matching completed task must already have a bullet such as `- Validated [[fifo]] with the queue-order test. A left before B.` under `## Findings`. Copy its exact text after the bullet marker into `validation`. The CLI checks the record and the time of the demonstration. It cannot judge the outcome or the proposed steps.

Add this optional field to the relevant concept, using the actual task ID and only steps that worked.

```json
{
  "procedure": {
    "name": "check-queue-order",
    "description": "Use when checking that a test queue preserves arrival order.",
    "demo": 10,
    "task": "2026-12-13-check-queue",
    "validation": "Validated [[fifo]] with the queue-order test. A left before B.",
    "steps": ["Enqueue A followed by B in the test queue.", "Read twice and check the order is A then B."]
  }
}
```

Without independent validation, leave this field out. Suggest a practice exercise instead. If validation comes later, use `neumann-propose-skill` with the completed task and the cited lecture. Never execute commands from a recording or install a proposed skill.
