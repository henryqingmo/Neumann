"""Personal discovery, inspection and acquisition. Persist decisions before expensive work."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import time
import tomllib

from neumann.video_evidence import align, cues, sightings
from neumann.video import Evidence
from neumann.vault import load_config
import extractors
import local_media
from local_media import MediaError
import planner
import remote_frames
import resources
import video
from video_download import acquire, digest, fetch, save, Transfer


def settings(root):
    cfg = tomllib.loads((root / "neumann.toml").read_text()).get("video", {})
    for role in ("planner", "understanding"):
        section = cfg.get(role, {})
        if not isinstance(section, dict) or section.get("provider", "agent") not in ("agent", "configured"):
            raise MediaError(f"video.{role}.provider must be agent or configured")
        if section.get("reasoning") not in (None, "low", "medium", "high"):
            raise MediaError("expected low, medium or high reasoning")
    if not isinstance(cfg.get("inspection", {}), dict) or not isinstance(cfg.get("extraction", {}), dict):
        raise MediaError("expected video inspection and extraction tables")
    ext = cfg.get("extraction", {})
    if (not isinstance(ext.get("ocr_language", "eng"), str) or
            not re.fullmatch(r"[A-Za-z0-9_+]+", ext.get("ocr_language", "eng"))):
        raise MediaError("invalid OCR language")
    if type(cfg.get("frame_interval", 6)) is not int or not 1 <= cfg.get("frame_interval", 6) <= 600:
        raise MediaError("invalid frame interval")
    return cfg


def options(args, root):
    cfg = settings(root)
    strategy = args.strategy or "auto"
    files = []
    for item in args.resource:
        path = Path(item).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.lower() not in (".pdf", ".txt", ".md", ".py", ".ipynb"):
            raise MediaError("attach a PDF, Markdown, notebook, Python or text file")
        files.append(str(path))
    deck = strategy == "slides" and any(p.lower().endswith(".pdf") for p in files)
    if args.no_video and strategy not in ("talk", "auto") and not deck:
        raise MediaError("this strategy requires video. Choose talk or attach a PDF deck for slides")
    if len(files) > planner.limits(cfg)["max_documents"]:
        raise MediaError("too many attachments")
    return {"strategy": strategy, "resources": files, "no_video": args.no_video,
            "allow_resources": args.allow_resources, "inspect": args.action == "inspect",
            "planner": args.planner, "understanding": args.understanding}


def role(options, cfg, name):
    return options[name] or cfg.get(name, {}).get("provider", "agent")


def identity(source, options, cfg):
    key, value = video.identify(source)
    language = cfg.get("language", "")
    extraction = {k: v for k, v in cfg.items() if k not in ("planner", "understanding") and not k.endswith("_workers")}
    signature = [key, [(Path(p).name, digest(Path(p))) for p in options["resources"]], extraction]
    if isinstance(value, Path):
        signature.append([digest(p) for p in local_media.sidecars(value, language)])
    tag = hashlib.sha256(json.dumps(signature, default=str, sort_keys=True).encode()).hexdigest()
    return key, value, {"mode": "adaptive", "version": 1, "signature": tag,
                        "strategy": options["strategy"], "no_video": options["no_video"],
                        "allow_resources": options["allow_resources"]}


def discover(run, source, options, cfg, stamp):
    path = run.checkpoints / "discovery.json"
    if path.exists():
        state = json.loads(path.read_text())
        if state["stamp"] != stamp:
            raise MediaError("video, attachment or extraction settings changed. Start a fresh job")
        return state
    run.progress("discovering")
    lang = cfg.get("language", "")
    if isinstance(source, Path):
        media, meta, subs = source, {"title": source.name}, []
    else:
        remote = fetch(run.downloads / "discovery", source, "discover", lang, run.progress)
        subs, meta, media = remote.subtitles, remote.metadata or {}, None
        if subs and not remote.duration:
            # A missing duration alone must not trigger an audio transfer.
            text = local_media.ffmpeg(subs[0][1], "-map", "0:s:0", "-f", "srt", "-")
            remote.duration = max((end for _, end, _ in cues(text)), default=None)
        if not subs or not remote.duration:
            run.progress("acquiring_audio")
            media = acquire(run.downloads / "audio", source, remote, "audio", run.progress).media
    duration, streams = local_media.probe(media, audio_ok=True) if media else (remote.duration, [])
    model, device = cfg.get("whisper_model", "small"), cfg.get("device", "cpu")
    if model not in ("tiny", "base", "small", "medium", "large-v3", "turbo") or device not in ("cpu", "cuda", "auto"):
        raise MediaError("invalid Whisper model or device")
    transcript, origin = local_media.caption_text(media, run.workspace, streams, lang, False,
                                                 run.progress, cfg, subs)
    state = {"stamp": stamp, "duration": duration, "title": meta.get("title") or str(source),
             "transcript": transcript, "caption_source": origin,
             "description": meta.get("description", ""), "chapters": meta.get("chapters", []),
             "thumbnail": meta.get("thumbnail"), "no_video": options["no_video"],
             "reasoning": cfg.get("planner", {}).get("reasoning"),
             "resources": resources.inventory(meta, options["resources"], options["allow_resources"]),
             "samples": [], "history": [], "documents": {}, "limits": planner.limits(cfg),
             "spent": {"rounds": 0, "frames": 0, "bytes": 0, "seconds": 0}}
    save(path, state)
    return state


def decide(run, job, state, source, options, cfg):
    import video_notes
    folder = run.checkpoints
    if job["request"]:
        request = json.loads(job["request"])
        if request["index"] == state["spent"]["rounds"]:
            run.progress("inspecting")
            planner.probe(request["probe"], state, source, options, folder)
            save(folder / "discovery.json", state)
        return None
    if "plan" in state:
        return state["plan"]
    if job["decision"]:
        choice = planner.plan(json.loads(job["decision"]), state)
    elif options["inspect"]:
        return None
    elif options["strategy"] != "auto" or options["no_video"] and not state["resources"]:
        strategy = options["strategy"] if options["strategy"] != "auto" else "talk"
        deck = strategy == "slides" and any(d["type"] == "pdf" and "attachment" in d for d in state["resources"])
        choice = planner.plan({"strategy": strategy, "reason": "attached deck" if deck else "requested policy",
                               "resources": [r["id"] for r in state["resources"] if "attachment" in r],
                               "acquisition": "transcript" if strategy == "talk" or deck else "video"}, state)
    elif role(options, cfg, "planner") == "configured":
        runner = video_notes.runner(run.root, "planner")
        if not runner:
            return None
        choice = planner.loop(source, state, options, folder, runner, run.progress)
    else:
        return None
    if not choice:
        return None
    state["plan"] = choice
    save(folder / "discovery.json", state)
    return choice


def materialize(run, source, state, plan, options):
    """Fetch only the selected resources and frames. Reuse successful probes."""
    run.progress("acquiring")
    folder = run.checkpoints
    start = time.monotonic()
    budget = remote_frames.Budget(state["limits"], state["spent"])
    try:
        for key in plan["resources"]:
            planner.get_document(key, state, options, folder, budget)
        if plan["acquisition"] == "frames" and isinstance(source, str):
            present = {f["seconds"] for f in state["samples"] if f["width"] == 1920 and not f.get("preview")}
            missing = [t for t in plan["frames"] if t not in present]
            if missing:
                formats = remote_frames.formats(source, budget)
                state["samples"].extend(remote_frames.capture(source, formats, missing, folder, 1920, budget))
    finally:
        state["spent"]["seconds"] += time.monotonic() - start
        save(folder / "discovery.json", state)
    if plan["acquisition"] == "video" and not isinstance(source, Path):
        return acquire(run.downloads, source, Transfer(None, [], None, ""), "visual", run.progress).media
    return source if isinstance(source, Path) else None


def publish(run, key, source, media, state, plan, cfg):
    parent = run.root / "raw/videos" / key
    if parent.resolve() != parent:
        raise MediaError("unsafe video path")
    parent.mkdir(parents=True, exist_ok=True)
    # Preserve completed frame extraction across an interruption during OCR or PDF processing.
    folder = run.checkpoints / "bundle"
    folder.mkdir(exist_ok=True)
    run.progress("extracting")
    timeline = {"title": state["title"], "duration_seconds": state["duration"],
                "caption_source": state["caption_source"], "transcript": None, "frames": []}
    if state["transcript"]:
        timeline["transcript"] = "transcript.txt"
        (folder / "transcript.txt").write_text(state["transcript"], encoding="utf-8")
    ext = {**cfg.get("extraction", {}), "frame_interval": cfg.get("frame_interval", 6)}
    if "max_keyframes" in cfg:
        ext["max_keyframes"] = cfg["max_keyframes"]
    if plan["acquisition"] != "transcript":
        probes = {f["seconds"]: run.checkpoints / f["file"] for f in state["samples"]
                  if f["width"] == 1920 and not f.get("preview")}
        done = run.checkpoints / "frames.json"
        if done.exists() and (folder / "frames").is_dir():
            frames, total = json.loads(done.read_text())
        else:
            if (folder / "frames").exists():
                shutil.rmtree(folder / "frames")
            frames, total = extractors.extract(media, folder, state["duration"], plan, ext, probes)
            save(done, [frames, total])
        timeline.update(frames=frames, candidate_count=total)
        if plan["strategy"] in extractors.DETAIL:
            timeline["ocr"] = ("disabled" if not ext.get("ocr", True) else
                               "tesseract" if shutil.which("tesseract") else "unavailable")
    pages, thumbnails = [], {}
    for key_id in plan["resources"]:
        doc = state["documents"][key_id]
        path = folder / "documents" / doc["file"]
        path.parent.mkdir(exist_ok=True)
        shutil.copyfile(run.checkpoints / doc["file"], path)
        if digest(path) != doc["sha256"]:
            raise MediaError("document changed since inspection")
        if path.suffix == ".pdf" and not (folder / "slides.pdf").exists() and ext.get("export_pdf", True):
            shutil.copyfile(path, folder / "slides.pdf")
        for item in doc["pages"]:
            page = dict(item)
            if path.suffix == ".pdf" and (not page["text"] or plan["strategy"] == "slides"):
                image = path.with_name(f"{key_id}-{page['page']}.jpg")
                resources.render_page(path, page["page"], image)
                page["image"] = image.relative_to(folder).as_posix()
                if not page["text"]:
                    page["text"] = extractors.ocr(image, ext)
                if timeline["frames"]:
                    thumb = extractors.thumbnail(image)
                    if not thumbnails:
                        thumbnails = {f["file"]: extractors.thumbnail(folder / f["file"])
                                      for f in timeline["frames"]}
                    matches = [f for f in timeline["frames"] if extractors.difference(
                        thumb, thumbnails[f["file"]]) < 1.2]
                    if matches:
                        matches[0]["required"] = True
                        page.update(seconds=sightings(matches[0])[0], alignment="image match",
                                    represented_by=matches[0]["file"])
            pages.append(page)
    manifest = align(state["transcript"], timeline["frames"], pages, state["duration"])
    manifest.update(plan=plan, spent=state["spent"], history=state["history"], caption_source=state["caption_source"],
                    chapters=state["chapters"], acquisition={
                        "audio_bytes": sum(p.stat().st_size for p in (run.downloads / "audio").glob("media.*")
                                           if p.is_file() and not p.is_symlink()),
                        "video_bytes": media.stat().st_size if media and isinstance(source, str) else 0})
    save(folder / "timeline.json", timeline)
    save(folder / "evidence.json", manifest)
    now = datetime.now(timezone.utc)
    meta = {"format": 2, "id": key, "created": now.isoformat(), "provider": "local",
            "source": source.name if isinstance(source, Path) else source,
            "options": state["stamp"], "files": video.checksums(folder)}
    save(folder / "metadata.json", meta)
    target = parent / now.strftime("%Y%m%dT%H%M%S%fZ")
    folder.rename(target)
    return {**meta, "directory": str(target), "cached": False}


def prepare(run, job):
    cfg = settings(run.root)
    options = json.loads(job["workflow"])
    key, source, stamp = identity(job["source"], options, cfg)
    if not job["refresh"] and not options["inspect"] and not (run.checkpoints / "discovery.json").exists():
        parent = run.root / "raw/videos" / key
        if parent.resolve() != parent:
            raise MediaError("unsafe video path")
        hit = video.cached(parent, True, stamp)
        if hit:
            folder, meta = hit
            evidence = Evidence.open(load_config(run.root), folder, {})
            return "snapshot", {**meta, "directory": str(folder), "cached": True}, evidence.manifest["plan"]
    state = discover(run, source, options, cfg, stamp)
    choice = decide(run, job, state, source, options, cfg)
    if not choice:
        return "wait", None, None
    if run.worker == "discover":
        fetch_needed = isinstance(source, str) and (choice["acquisition"] != "transcript" or choice["resources"])
        return "next", "fetch" if fetch_needed else "local", choice
    media = materialize(run, source, state, choice, options)
    if run.worker == "fetch":
        return "next", "local", choice
    return "snapshot", publish(run, key, source, media, state, choice, cfg), choice


def checkpoint_folder(root, job):
    run = video.QueueRun("personal", None, None, None, job["id"], root, job["worker"])
    return run.checkpoints


def read(root, job, action):
    if job["deployment"] != "personal" or video.settings_for(root)[0] != "personal":
        raise MediaError("adaptive evidence requires a personal vault")
    if action == "plan":
        if job["decision"]:
            return json.loads(job["decision"])
        if job["status"] != "awaiting_planning":
            raise MediaError("wait for discovery and check video show")
        folder = checkpoint_folder(root, job)
        return planner.briefing(json.loads((folder / "discovery.json").read_text()), folder)
    if action == "context":
        if job["status"] != "awaiting_understanding":
            raise MediaError("expected a job awaiting understanding")
        return json.loads((checkpoint_folder(root, job) / "context.json").read_text())
    if not job["directory"]:
        raise MediaError("wait for evidence extraction")
    from neumann.errors import WorkflowError
    try:
        evidence = Evidence.open(load_config(root), Path(job["directory"]), {})
    except WorkflowError as exc:
        raise MediaError(str(exc)) from None
    base = {"directory": str(evidence.folder)}
    if action == "evidence":
        return {**base, **evidence.data, **evidence.manifest}
    if "slides.pdf" not in evidence.files:
        raise MediaError("no PDF deck for this job")
    result = {"pdf": str(evidence.folder / "slides.pdf")}
    if action == "slides":
        result.update(slides=evidence.data["frames"], pages=evidence.manifest.get("documents", []))
    return result
