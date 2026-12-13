"""Persistent per-vault queue. Invoked by the CLI, or detached to drain one worker."""

from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import video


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
ORDER = "priority DESC, id"
WORKERS = ("local", "gemini")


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
    return db


def inputs(args, deployment, strategy):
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
    batch = []
    for value, base in items:
        key, source = video.normalize(value, base=base)
        if deployment == "work" and key is not None:
            raise ValueError("work vaults accept approved local files only")
        if key and not key.startswith("youtube-"):
            raise ValueError("queue YouTube links or local files only. Other URLs can contain secrets")
        if args.public and not key:
            raise ValueError("--public requires a personal YouTube link")
        worker = "gemini" if args.public and strategy != "local" else "local"
        batch.append((str(source), deployment, worker, args.refresh))
    return batch


def enqueue(db, batch):
    ids = []
    for source, deployment, worker, refresh in batch:
        active = db.execute("""
            SELECT id FROM jobs WHERE source=? AND deployment=? AND requested=? AND refresh=?
            AND status IN ('running', 'queued')
        """, (source, deployment, worker, refresh)).fetchone()
        if active:
            job_id = active["id"]
        else:
            job_id = db.execute("""
                INSERT INTO jobs(source, deployment, requested, worker, refresh) VALUES (?, ?, ?, ?, ?)
            """, (source, deployment, worker, worker, refresh)).lastrowid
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
    db.execute("DELETE FROM jobs WHERE id=?", (job["id"],))


def change(root, db, args):
    job = get(db, args.id)
    if args.action == "remove":
        remove(root, db, job)
        return []
    if args.action == "prioritize":
        if job["status"] != "queued":
            raise ValueError("only a queued video can be prioritized")
        db.execute("UPDATE jobs SET priority=(SELECT MAX(priority)+1 FROM jobs) WHERE id=?", (args.id,))
    if args.action == "retry":
        if job["status"] != "failed":
            raise ValueError("only a failed video can be retried")
        db.execute("""UPDATE jobs SET status='queued', stage=NULL, error=NULL, finished_at=NULL,
                      worker=requested, fallback=NULL WHERE id=?""", (args.id,))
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
    if worker not in WORKERS:
        raise ValueError("invalid video worker")
    return sqlite3.connect(storage(root) / f"{worker}.lock", timeout=0)


def requeue_interrupted(root, db, worker):
    # Only the owner of this worker lock can discard an interrupted attempt.
    # Completed snapshots and the direct helper's temporary files live elsewhere.
    for job in db.execute("SELECT id FROM jobs WHERE worker=? AND status='running'", (worker,)):
        for path in storage(root).glob(f"job-{job['id']}-*"):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
        db.execute("UPDATE jobs SET status='queued', stage='interrupted' WHERE id=?", (job["id"],))


def recover(root, db):
    for worker in WORKERS:
        with closing(worker_lock(root, worker)) as lock:
            if acquire(lock):
                requeue_interrupted(root, db, worker)


def start_pending(root, db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if paused(db):
            return
        for row in db.execute("SELECT DISTINCT worker FROM jobs WHERE status='queued'"):
            worker = row["worker"]
            with closing(worker_lock(root, worker)) as lock:
                if not acquire(lock):
                    continue
            # The worker takes the lock again after this transaction. Concurrent
            # additions can start extra contenders but only one will process jobs.
            try:
                subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(root), worker],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError as error:
                raise ValueError("videos saved. Cannot launch worker, run 'neumann video resume'") from error


def run_job(root, db, job):
    def progress(stage):
        with db:
            db.execute("UPDATE jobs SET stage=? WHERE id=?", (stage, job["id"]))

    try:
        with TemporaryDirectory(dir=storage(root), prefix=f"job-{job['id']}-") as workspace:
            run = video.QueueRun(job["deployment"], Path(workspace), progress, job["fallback"])
            result = video.prepare(root, job["source"], public=job["worker"] == "gemini",
                                   refresh=job["refresh"], queued=run)
    except video.LocalFallback as exc:
        with db:
            db.execute("""UPDATE jobs SET status='queued', worker='local', stage=NULL,
                          fallback=? WHERE id=?""", (str(exc), job["id"]))
        start_pending(root, db)
    except Exception as exc:
        # Isolate failures and never persist arbitrary provider or tool output.
        if isinstance(exc, video.local_media.MediaError):
            message = str(exc)
        elif isinstance(exc, FileNotFoundError):
            message = "file missing. Restore the file and retry"
        else:
            message = f"{type(exc).__name__} while preparing video. Check the file and vault settings"
        with db:
            db.execute("""UPDATE jobs SET status='failed', error=?, finished_at=CURRENT_TIMESTAMP
                          WHERE id=?""", (message, job["id"]))
    else:
        with db:
            db.execute("""UPDATE jobs SET status='ready', stage=NULL, provider=?, directory=?, cached=?,
                          fallback=?, finished_at=CURRENT_TIMESTAMP WHERE id=?""",
                       (result["provider"], result["directory"], result["cached"],
                        job["fallback"] or result.get("fallback"), job["id"]))


def drain(root, db, worker):
    with closing(worker_lock(root, worker)) as lock:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not acquire(lock):
                return
            requeue_interrupted(root, db, worker)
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
                db.execute("UPDATE jobs SET status='running', stage='checking' WHERE id=?", (job["id"],))
            run_job(root, db, job)


def command(root, db, args):
    action = args.action
    if action == "add":
        deployment, strategy, _ = video.settings_for(root)
        batch = inputs(args, deployment, strategy)
    with db:
        db.execute("BEGIN IMMEDIATE")
        recover(root, db)
        if action == "add":
            jobs = [get(db, i) for i in enqueue(db, batch)]
        elif action in ("list", "pause", "resume"):
            if action != "list":
                db.execute("UPDATE control SET paused=? WHERE id=1", (action == "pause",))
            jobs = db.execute(f"""SELECT * FROM jobs ORDER BY CASE status WHEN 'running' THEN 0
                                  WHEN 'queued' THEN 1 ELSE 2 END, {ORDER}""").fetchall()
        else:
            jobs = change(root, db, args)
        result = {"paused": paused(db), "jobs": [dict(job) for job in jobs]}
        if action == "remove":
            result["removed"] = args.id
    if action in ("add", "resume", "retry", "prioritize"):
        start_pending(root, db)
    return result


def display(result, args):
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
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
                display(command(root, db, args), args)
    except (ValueError, OSError, sqlite3.Error) as exc:
        sys.exit(f"video queue: {exc}")
