"""Persistent per-vault queue. Invoked by the CLI, or detached to drain one worker."""

from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import video
import video_download


SCHEMA = """
CREATE TABLE IF NOT EXISTS control (id INTEGER PRIMARY KEY, paused INTEGER NOT NULL);
INSERT OR IGNORE INTO control VALUES (1, 0);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    deployment TEXT NOT NULL,
    requested TEXT NOT NULL,
    worker TEXT NOT NULL,
    refresh INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    priority INTEGER NOT NULL DEFAULT 0,
    stage TEXT,
    provider TEXT,
    directory TEXT,
    cached INTEGER,
    fallback TEXT,
    error TEXT,
    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT
);
"""
COLUMNS = {
    "mode": "TEXT NOT NULL DEFAULT 'default'", "notes": "INTEGER NOT NULL DEFAULT 0",
    "note_directory": "TEXT", "owner": "TEXT", "attempts": "INTEGER NOT NULL DEFAULT 0",
    "progress": "TEXT", "message": "TEXT",
    "workflow": "TEXT NOT NULL DEFAULT ''", "decision": "TEXT", "request": "TEXT",
}
ORDER = "priority DESC, id"
WORKERS = {"discover": 2, "local": 1, "gemini": 1, "fetch": 2, "notes": 2}


def slots(root, worker):
    settings = tomllib.loads((root / "neumann.toml").read_text()).get("video", {})
    count = settings.get(worker + "_workers", WORKERS[worker])
    if type(count) is not int or not 1 <= count <= 8:
        raise ValueError(f"video.{worker}_workers must be between 1 and 8")
    return [worker] + [f"{worker}-{i}" for i in range(1, count)]


def storage(root):
    folder = root / ".git" / "neumann" / "video-queue"
    if not (root / ".git").is_dir() or folder.resolve() != folder:
        raise ValueError("the video queue needs a local .git directory without symlinks")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if any(path.is_symlink() for path in folder.iterdir()):
        raise ValueError("video queue storage must not follow symlinks")
    return folder


def connect(root):
    db = sqlite3.connect(storage(root) / "queue.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    with db:
        db.execute("BEGIN IMMEDIATE")
        fields = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
        for column, definition in COLUMNS.items():
            if column not in fields:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {column} {definition}")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, job INTEGER, status TEXT, message TEXT,
            created TEXT DEFAULT CURRENT_TIMESTAMP)""")
    return db


def inputs(args, deployment, strategy, workflow=""):
    """Validate the whole batch before committing. Only persist safe source pointers."""
    items = [(value, Path.cwd()) for value in args.sources]
    if args.file:
        path = Path(args.file).expanduser().resolve(strict=True)
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            value = line.strip()
            if value and not value.startswith("#"):
                items.append((value, path.parent))
    if not items:
        raise ValueError("provide at least one video or a nonempty --file watchlist")
    notes = bool(getattr(args, "notes", False))
    mode = getattr(args, "mode", None)
    if deployment == "work" and notes:
        raise ValueError("work vaults only prepare temporary local evidence")
    if mode == "gemini" and (not args.public or strategy == "local"):
        raise ValueError("gemini requires --public and an enabled personal YouTube configuration")
    if args.public and mode in ("text", "multimodal"):
        raise ValueError("--public cannot be combined with a local mode")
    mode = "multimodal" if mode == "gemini" or (not mode and notes) else mode or "default"
    batch = []
    for value, base in items:
        key, source = video.normalize(value, base=base)
        if deployment == "work" and key is not None:
            raise ValueError("work vaults accept approved local files only")
        if key and not key.startswith(("youtube-", "bilibili-")):
            raise ValueError("queue YouTube, Bilibili or local files only. Other URLs can contain secrets")
        if args.public and not (key and key.startswith("youtube-")):
            raise ValueError("--public requires a personal YouTube link")
        worker = "gemini" if args.public and strategy != "local" else "local"
        if worker == "local" and key and mode != "default":
            worker = "fetch"
        if workflow:
            worker, mode = "discover", "adaptive"
        batch.append((str(source), deployment, worker, args.refresh, mode, notes, workflow))
    return batch


def enqueue(db, batch):
    ids = []
    for source, deployment, worker, refresh, mode, notes, workflow in batch:
        active = db.execute("""
            SELECT id FROM jobs WHERE source=? AND deployment=? AND requested=? AND refresh=?
            AND mode=? AND notes=? AND workflow=?
            AND status IN ('running', 'queued', 'awaiting_planning', 'awaiting_understanding')
        """, (source, deployment, worker, refresh, mode, notes, workflow)).fetchone()
        if active:
            job_id = active["id"]
        else:
            job_id = db.execute("""
                INSERT INTO jobs(source, deployment, requested, worker, refresh, mode, notes, workflow) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (source, deployment, worker, worker, refresh, mode, notes, workflow)).lastrowid
        ids.append(job_id)
    return list(dict.fromkeys(ids))


def get(db, job_id):
    job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if job is None:
        raise ValueError(f"no video job {job_id}")
    return job


def paused(db):
    return bool(db.execute("SELECT paused FROM control WHERE id=1").fetchone()[0])


def remove(root, db, job):
    if job["status"] == "running":
        raise ValueError("cannot remove a running video. Pause and let the current attempt finish")
    if job["deployment"] == "work" and job["directory"]:
        path = Path(job["directory"])
        if (path.parent != root / ".git/neumann-video" or path.resolve() != path
                or not re.fullmatch(r"\d{8}T\d{12}Z", path.name)):
            raise ValueError("unexpected temporary work video directory")
        if path.exists():
            shutil.rmtree(path)
    video_download.discard(root, job["id"])
    db.execute("DELETE FROM jobs WHERE id=?", (job["id"],))


def change(root, db, args):
    job = get(db, args.id)
    if args.action in ("plan", "probe", "complete"):
        if not job["workflow"] or video.settings_for(root)[0] != "personal":
            raise ValueError("agent actions require a personal adaptive job")
        import planner
        import video_pipeline
        folder = video_pipeline.checkpoint_folder(root, job)
        if args.action == "complete":
            import video_notes
            if job["status"] != "awaiting_understanding":
                raise ValueError("expected a job awaiting understanding")
            video_notes.submit(root, job, folder, args.submit)
            db.execute("UPDATE jobs SET worker='notes' WHERE id=?", (args.id,))
        else:
            if job["status"] != "awaiting_planning":
                raise ValueError("expected a job awaiting planning")
            state = json.loads((folder / "discovery.json").read_text())
            if args.action == "plan":
                decision = planner.plan(args.submit, state)
                db.execute("UPDATE jobs SET decision=?, request=NULL WHERE id=?", (json.dumps(decision), args.id))
            else:
                planner.probe_spec(args.submit, state)
                request = {"index": state["spent"]["rounds"], "probe": args.submit}
                db.execute("UPDATE jobs SET request=? WHERE id=?", (json.dumps(request), args.id))
        db.execute("UPDATE jobs SET status='queued', stage=NULL, message=NULL, finished_at=NULL WHERE id=?", (args.id,))
    if args.action == "remove":
        remove(root, db, job)
        return []
    if args.action == "prioritize":
        if job["status"] != "queued":
            raise ValueError("only a queued video can be prioritized")
        db.execute("UPDATE jobs SET priority=(SELECT MAX(priority)+1 FROM jobs) WHERE id=?", (args.id,))
    if args.action == "analyze":
        if job["deployment"] != "personal" or job["status"] != "ready":
            raise ValueError("analyze requires ready personal evidence")
        db.execute("""UPDATE jobs SET notes=1, worker='notes', status='queued', message=NULL,
                      stage=NULL, finished_at=NULL WHERE id=?""", (args.id,))
    if args.action == "retry":
        if job["status"] != "failed":
            raise ValueError("only a failed video can be retried")
        db.execute("""UPDATE jobs SET status='queued', stage=NULL, error=NULL, finished_at=NULL,
                      attempts=0, progress=NULL WHERE id=?""", (args.id,))
    return [get(db, args.id)]


def acquire(lock):
    # An exclusive writer per worker, independent of short queue transactions.
    # SQLite releases the lock even on a hard crash. No PID or timeout guessing.
    try:
        lock.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
            return False
        raise
    return True


def worker_lock(root, worker):
    if not re.fullmatch(r"(?:discover|local|gemini|fetch|notes)(?:-[1-7])?", worker):
        raise ValueError("invalid video worker")
    return sqlite3.connect(storage(root) / f"{worker}.lock", timeout=0)


def requeue_interrupted(root, db, worker):
    # Only the owner of this worker lock can discard an interrupted attempt.
    # Completed snapshots and the direct helper's temporary files live elsewhere.
    for job in db.execute("SELECT id FROM jobs WHERE COALESCE(owner,worker)=? AND status='running'", (worker,)):
        for path in storage(root).glob(f"job-{job['id']}-*"):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
        db.execute("UPDATE jobs SET status='queued', stage='interrupted' WHERE id=?", (job["id"],))


def recover(root, db):
    for row in db.execute("SELECT DISTINCT COALESCE(owner,worker) FROM jobs WHERE status='running'").fetchall():
        worker = row[0]
        with closing(worker_lock(root, worker)) as lock:
            if acquire(lock):
                requeue_interrupted(root, db, worker)


def start_pending(root, db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if paused(db):
            return
        for worker, count in db.execute("SELECT worker,count(*) FROM jobs WHERE status='queued' GROUP BY worker"):
            for slot in slots(root, worker):
                with closing(worker_lock(root, slot)) as lock:
                    if not acquire(lock):
                        continue
                try:
                    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(root), slot],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
                except OSError as error:
                    raise ValueError("videos saved. Cannot launch worker, run 'neumann video resume'") from error
                count -= 1
                if not count:
                    break


def handoff(root, db, job, worker, fallback=None, result=None):
    with db:
        if result:
            record_snapshot(db, job, result)
        db.execute("""UPDATE jobs SET status='queued', worker=?, stage=NULL, owner=NULL,
                      fallback=COALESCE(?,fallback) WHERE id=?""", (worker, fallback, job["id"]))
    start_pending(root, db)


def record_snapshot(db, job, result):
    db.execute("""UPDATE jobs SET provider=?, directory=?, cached=?, fallback=? WHERE id=?""",
               (result["provider"], result["directory"], result["cached"],
                job["fallback"] or result.get("fallback"), job["id"]))


def finish(db, job_id, status, message=None, directory=None):
    with db:
        db.execute("""UPDATE jobs SET status=?, owner=NULL, stage=CASE WHEN ?='failed' THEN stage END,
                      note_directory=?, message=?, error=?, finished_at=CURRENT_TIMESTAMP WHERE id=?""",
                   (status, status, directory, message, message if status == "failed" else None, job_id))
        db.execute("INSERT INTO events(job,status,message) VALUES(?,?,?)", (job_id, status, message))


def run_job(root, db, job):
    def progress(stage, sample=None):
        with db:
            db.execute("UPDATE jobs SET stage=?, progress=? WHERE id=?",
                       (stage, json.dumps(sample) if sample else None, job["id"]))

    def process(run):
        if video.settings_for(root)[0] != job["deployment"]:
            raise ValueError("deployment changed")
        if job["worker"] == "notes":
            import video_notes
            note = video_notes.generate(root, job, run)
            if job["workflow"] and not note:
                finish(db, job["id"], "awaiting_understanding", "read video context and submit video complete")
                return
            video_download.discard(root, job["id"])
            if note:
                finish(db, job["id"], "completed", directory=str(note))
            else:
                finish(db, job["id"], "ready", "configure a local video runner, then run video analyze")
        else:
            if job["workflow"]:
                import video_pipeline
                action, result, decision = video_pipeline.prepare(run, job)
                with db:
                    db.execute("UPDATE jobs SET request=NULL, decision=? WHERE id=?",
                               (json.dumps(decision) if decision else None, job["id"]))
                if action == "wait":
                    finish(db, job["id"], "awaiting_planning", "read video plan and request a probe or submit a plan")
                    return
                if action == "next":
                    handoff(root, db, job, result)
                    return
            else:
                result = video.prepare(root, job["source"], public=job["worker"] == "gemini",
                                       refresh=job["refresh"], queued=run)
            if job["notes"]:
                handoff(root, db, job, "notes", result=result)
                return
            video_download.discard(root, job["id"])
            record_snapshot(db, job, result)
            finish(db, job["id"], "ready")

    try:
        with TemporaryDirectory(dir=storage(root), prefix=f"job-{job['id']}-") as workspace:
            run = video.QueueRun(job["deployment"], Path(workspace), progress, job["fallback"],
                                 job["id"], root, job["worker"], job["mode"])
            for attempt in range(3):
                try:
                    process(run)
                    break
                except video_download.DownloadError:
                    if attempt == 2:
                        raise
                    progress("retrying")
                    time.sleep(2 ** attempt)
    except video.Downloaded:
        handoff(root, db, job, "local")
    except video.LocalFallback as exc:
        handoff(root, db, job, "local" if job["mode"] == "default" else "fetch", str(exc))
    except Exception as exc:
        if isinstance(exc, video.local_media.MediaError):
            message = str(exc)
        elif isinstance(exc, FileNotFoundError):
            message = "file missing. Restore the file and retry"
        else:
            message = f"{type(exc).__name__} while preparing video. Check the file and vault settings"
        finish(db, job["id"], "failed", message)


def drain(root, db, slot):
    worker = slot.split("-")[0]
    with closing(worker_lock(root, slot)) as lock:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not acquire(lock):
                return
            requeue_interrupted(root, db, slot)
        while True:
            with db:
                db.execute("BEGIN IMMEDIATE")
                job = db.execute(f"""SELECT * FROM jobs WHERE status='queued' AND worker=?
                                     ORDER BY {ORDER} LIMIT 1""", (worker,)).fetchone()
                if job is None or paused(db):
                    # Release before an enqueue/resume can commit, so the next
                    # caller never sees a worker that's already decided to exit.
                    lock.rollback()
                    return
                db.execute("""UPDATE jobs SET status='running',stage='checking',owner=?,attempts=attempts+1
                              WHERE id=?""", (slot, job["id"]))
            run_job(root, db, job)


def command(root, db, args):
    action = args.action
    adding = action in ("add", "inspect")
    if adding:
        for worker in WORKERS:
            slots(root, worker)
        deployment, strategy, _ = video.settings_for(root)
        workflow = ""
        adaptive = action == "inspect" or any(getattr(args, k, None) for k in (
            "strategy", "planner", "understanding", "no_video", "resource", "allow_resources"))
        mode = getattr(args, "mode", None)
        if adaptive and (mode or args.public):
            raise ValueError("use adaptive options separately from fixed --mode or --public")
        if adaptive or (getattr(args, "notes", False) and not args.public and not mode):
            if deployment != "personal":
                raise ValueError("adaptive video processing requires a personal vault")
            import video_pipeline
            workflow = json.dumps(video_pipeline.options(args, root), sort_keys=True)
        batch = inputs(args, deployment, strategy, workflow)
    if action in ("context", "evidence", "slides", "export") or action == "plan" and not args.submit:
        import video_pipeline
        return {"result": video_pipeline.read(root, get(db, args.id), action)}
    if action == "events":
        rows = db.execute("SELECT * FROM events WHERE seq>? ORDER BY seq", (args.after,))
        return {"events": [dict(row) for row in rows]}
    with db:
        db.execute("BEGIN IMMEDIATE")
        recover(root, db)
        if adding or action == "resume":
            for row in db.execute("""SELECT id FROM jobs WHERE status='failed'
                                  AND finished_at < datetime('now','-7 days')"""):
                video_download.discard(root, row["id"])
        if adding:
            jobs = [get(db, i) for i in enqueue(db, batch)]
        elif action in ("list", "pause", "resume"):
            if action != "list":
                db.execute("UPDATE control SET paused=? WHERE id=1", (action == "pause",))
            jobs = db.execute(f"""SELECT * FROM jobs ORDER BY CASE status WHEN 'running' THEN 0
                                  WHEN 'queued' THEN 1 ELSE 2 END, {ORDER}""").fetchall()
        else:
            jobs = change(root, db, args)
        result = {"paused": paused(db), "jobs": [dict(job) for job in jobs]}
        for item in result["jobs"]:
            item.pop("request", None)
            if item["decision"]:
                item["decision"] = json.loads(item["decision"])
            if item["workflow"]:
                item["workflow"] = json.loads(item["workflow"])
            if item["progress"]:
                item["progress"] = json.loads(item["progress"])
        if action == "remove":
            result["removed"] = args.id
    if adding or action in ("resume", "retry", "prioritize", "analyze", "plan", "probe", "complete"):
        start_pending(root, db)
    return result


def display(result, args):
    if "result" in result:
        print(json.dumps(result["result"], ensure_ascii=False, indent=None if args.json else 2))
        return
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return
    if "events" in result:
        for event in result["events"]:
            print(f"{event['seq']}  video {event['job']}  {event['status']}  {event['message'] or ''}")
        return
    if result["paused"]:
        print("Queue paused. Active attempts finish. Run 'neumann video resume' to continue.")
    elif args.action == "resume":
        print("Queue resumed.")
    if "removed" in result:
        print(f"Removed video {result['removed']} from the queue.")
        return
    if not result["jobs"]:
        print("No videos in the queue.")
        return
    print(f"{'ID':>4}  {'Status':8}  {'Stage':14}  {'Provider':9}  Source")
    for job in result["jobs"]:
        provider = job["provider"] or job["worker"]
        label = job["source"] + (" (cached)" if job["cached"] else "")
        print(f"{job['id']:4}  {job['status']:8}  {job['stage'] or '-':14}  {provider:9}  {label}")
        if job["progress"]:
            p = {key: value if value is not None else "?" for key, value in job["progress"].items()}
            print(f"      {p['percent']}%  {p['downloaded_bytes']} / {p['total_bytes']} bytes  "
                  f"{p['speed']} B/s  ETA {p['eta']} s")
        if job["decision"] and args.action == "show":
            plan = job["decision"]
            print(f"      {plan['strategy']} / {plan['acquisition']}  {plan['reason']}")
        if job["note_directory"]:
            print(f"      Notes: {job['note_directory']}/note.md")
        if job["message"] and not job["error"]:
            print(f"      {job['message']}")
        if job["fallback"]:
            print(f"      Local fallback: {job['fallback']}")
        if job["error"]:
            print(f"      {job['error']}")
        if job["directory"] and args.action == "show":
            print(f"      Snapshot: {job['directory']}")
        if job["stage"] == "interrupted" and not result["paused"]:
            print("      Run 'neumann video resume' to restart interrupted work.")


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    try:
        with closing(connect(root)) as db:
            if len(sys.argv) == 3:
                drain(root, db, sys.argv[2])
            else:
                args = SimpleNamespace(**json.load(sys.stdin))
                if args.action == "events" and args.follow:
                    while True:
                        result = command(root, db, args)
                        if result["events"]:
                            display(result, args)
                            sys.stdout.flush()
                            args.after = result["events"][-1]["seq"]
                        time.sleep(1)
                else:
                    display(command(root, db, args), args)
    except KeyboardInterrupt:
        sys.exit(130)
    except (ValueError, OSError, sqlite3.Error, video.local_media.MediaError) as exc:
        sys.exit(f"video queue: {exc}")
