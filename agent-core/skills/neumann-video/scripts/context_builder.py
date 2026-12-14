"""Budget one complete recording. Keep evidence references and speech in the same request."""
import base64
import hashlib
import json
import re

from neumann.video_evidence import compact_transcript, sightings
from local_media import MediaError
from video_download import save
import visuals


def build(evidence, settings, title, prompt, *, agent_folder=None):
    data = evidence.data
    transcript = ""
    if data.get("transcript"):
        if "transcript.txt" not in evidence.files:
            raise MediaError("missing transcript, prepare the evidence again")
        transcript = compact_transcript((evidence.folder / "transcript.txt").read_text(encoding="utf-8"))
    frames = data["frames"]
    if not transcript.strip() and not frames:
        raise MediaError("no media evidence to analyze")
    if any(f["file"] not in evidence.files or not re.fullmatch(r"frames/\d{3}\.jpg", f["file"])
           for f in frames):
        raise MediaError("invalid frame reference")
    text = prompt + json.dumps({"source_title": title, "duration_seconds": data["duration_seconds"],
                                "captions": data["caption_source"]}, ensure_ascii=False) + "\n" + transcript
    if evidence.manifest:
        strategy = evidence.manifest["plan"]["strategy"]
        text += "\n" + {
            "slides": "Relate the slide text and diagrams to the lecturer's explanation. Retain qualifications.",
            "whiteboard": "Trace the derivation through successive states. Include legible formulas in LaTeX. "
                          "Flag any unreadable symbols or missing steps.",
            "screencast": "Identify the code edits, terminal output, observed results and remaining uncertainty. "
                          "Distinguish a demonstrated command from a validated procedure.",
            "hybrid": "Relate code, slides and demonstrations to the recording, preserving changes in order.",
        }.get(strategy, "Distinguish the speaker's words from your observations.") + "\n"
        if evidence.manifest.get("chapters"):
            text += json.dumps({"chapters": evidence.manifest["chapters"]}, ensure_ascii=False)
    pages = evidence.manifest.get("documents", [])
    if pages:
        text += ("\nSupplementary sources. Distinguish documents from the speaker. For each supported "
                 'moment optionally include "sources":["d1:p1"] using only the IDs below. '
                 "Estimated alignments are hints only.\n")
        text += json.dumps(pages, ensure_ascii=False)
    # Output and message overhead are reserved first. UTF-8 bytes conservatively estimate text.
    available = settings["context_tokens"] - settings["output_tokens"] - 512 - len(text.encode())
    if available < 0:
        raise MediaError("full transcript and selected materials exceed context budget. Increase context and retry")
    required = [f for f in frames if f.get("required")]
    optional = [f for f in frames if not f.get("required")]
    page_images = [p for p in pages if p.get("image") and not p.get("represented_by")]
    capacity = min(available // settings["image_tokens"], settings["max_images"])
    slots = capacity - len(required) - len(page_images)
    if slots < bool(optional):
        raise MediaError("required visual evidence exceeds context budget. Increase context or max_images")
    # Dense images stay at native resolution. Only optional visual overviews share a grid.
    while True:
        selected = [f for f, _ in visuals.spread([(f, f.get("importance", 0)) for f in optional], slots * 4)]
        groups = [[f] for f in required] + [selected[i:i+4] for i in range(0, len(selected), 4)]
        images = [(g[0]["seconds"], g) for g in groups]
        images.extend((p.get("seconds", float("inf")), [p]) for p in page_images)
        images.sort(key=lambda pair: pair[0])
        labels = []
        for i, (_, group) in enumerate(images, 1):
            for item in group:
                if "image" in item:
                    labels.append({"image": i, "document": item["id"]})
                else:
                    labels.append({"image": i, "file": item["file"], "seconds": sightings(item),
                                   "kind": item.get("kind", "frame")})
        extra = "\nImage order and elapsed times\n" + json.dumps(labels) if labels else ""
        used = len(images)*settings["image_tokens"] + len(extra.encode())
        if used <= available:
            break
        slots -= 1
        if slots < bool(optional):
            raise MediaError("timestamped images exceed context budget. Increase context and retry")
    text += extra
    content = [{"type": "text", "text": text}]
    paths = []
    for i, (_, group) in enumerate(images):
        item = group[0]
        if "image" in item or item.get("required"):
            path = evidence.folder / item.get("image", item["file"])
            blob = path.read_bytes() if not agent_folder else None
        else:
            blob = visuals.grid(evidence.folder, group)
            if agent_folder:
                path = agent_folder / f"context-{i}.jpg"
                path.write_bytes(blob)
        if agent_folder:
            paths.append(str(path))
        else:
            url = "data:image/jpeg;base64," + base64.b64encode(blob).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": url}})
    chosen = sorted(required + selected, key=lambda f: f["seconds"])
    if agent_folder:
        key = hashlib.sha256((evidence.folder.name + text + str(settings)).encode()).hexdigest()
        save(agent_folder / "context.json", {
            "context_id": key, "text": text, "images": paths, "selected": [f["file"] for f in chosen],
            "reasoning": settings.get("reasoning"), "estimated_input": len(text.encode()) + 512 +
            len(images)*settings["image_tokens"], "remaining": available-used,
            "submit": "Read all text and images as one context. Include context_id with the JSON answer."})
    payload = {"model": settings["model"], "max_tokens": settings["output_tokens"],
               "messages": [{"role": "user", "content": content if images else text}], "stream": False}
    return payload, chosen
