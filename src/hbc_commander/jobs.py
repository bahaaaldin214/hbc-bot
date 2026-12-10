"""Job model, execution and SQLite history. No Discord imports here."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from . import progress, runner, summaries
from .lanes import Lane
from .locks import FileLock
from .store import JobStore


class JobStatus(str, Enum):
    """Lifecycle states stored in the jobs.status column."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    INTERRUPTED = "interrupted"

    def is_final(self) -> bool:
        """True when the job will not change status again."""
        return self in {
            JobStatus.SUCCEEDED,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
            JobStatus.TIMEOUT,
            JobStatus.INTERRUPTED,
        }


def _job_from_row(row: sqlite3.Row) -> Job:
    """Build a Job dataclass from a sqlite3.Row (SELECT *)."""
    keys = row.keys()
    extra = {}
    if "owner_pid" in keys:
        extra = dict(
            owner_pid=row["owner_pid"],
            pgid=row["pgid"],
            host=row["host"],
            cancel_requested=bool(row["cancel_requested"]),
        )
    return Job(
        id=row["id"],
        tool=row["tool"],
        command=row["command"],
        args=row["args"],
        user_id=row["user_id"],
        user_name=row["user_name"],
        status=row["status"],
        returncode=row["returncode"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        log_path=row["log_path"],
        lane=(row["lane"] if "lane" in keys and row["lane"] else Lane.QUEUED.value),
        group=(row["grp"] if "grp" in keys and row["grp"] else ""),
        **extra,
    )


@dataclass
class Job:
    """One tool run: persisted fields plus live progress/tail for Discord embeds."""

    id: int
    tool: str
    command: str
    args: str
    user_id: int
    user_name: str
    status: str = JobStatus.QUEUED.value
    returncode: int | None = None
    created_at: float = 0.0
    started_at: float | None = None
    ended_at: float | None = None
    log_path: str | None = None
    # live-only state (not persisted)
    progress: progress.Progress | None = None
    lane: str = Lane.QUEUED.value
    group: str = ""
    stage: str = ""  # last "::stage" line from the wrappers
    files: list[str] = field(default_factory=list)  # "::file" outputs to post
    tail: deque[str] = field(default_factory=lambda: deque(maxlen=12))
    summary: list[str] = field(default_factory=list)  # plain-language result, replaces tail
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    # shared-store fields (owner process, tool process group, cancel flag)
    owner_pid: int | None = None
    pgid: int | None = None
    host: str | None = None
    cancel_requested: bool = False

    @property
    def finished(self) -> bool:
        """True when the job will not change status again."""
        try:
            return JobStatus(self.status).is_final()
        except ValueError:
            return False

    @property
    def title(self) -> str:
        """Short command line for embeds and logs."""
        return f"bahaa {self.tool} {self.command} {self.args}".rstrip()


def _summary_for(job: Job) -> list[str]:
    """Plain-language summary from the full job log; [] if none applies or the log is unreadable."""
    try:
        text = Path(job.log_path).read_text(encoding="utf-8", errors="replace")
    except (OSError, TypeError):
        return []
    return summaries.summarize(job.tool, job.command, text)


class JobManager:
    """Queue/run jobs, persist history, expose cancel/wait for Discord cogs and workers."""

    def __init__(self, db_path: Path, log_dir: Path, timeout: float | None = None):
        """Open the shared store, reap orphaned rows, prepare runtime maps."""
        self.log_dir = log_dir
        self.timeout = timeout
        self.data_dir = db_path.parent
        self.store = JobStore(db_path)
        self.db = self.store.db  # kept for callers that poke the connection
        # Rows whose owner process is gone (e.g. the previous bot process) are interrupted;
        # rows owned by a live process, such as a CLI worker, are left alone.
        self.store.reap()
        self.poll_interval = 1.0  # seconds between cancel_requested / file lock polls
        self.active: dict[int, Job] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        # Queued jobs: one at a time per (tool, group): asyncio lock in-process (FIFO),
        # plus a file lock across processes.
        self._locks: dict[str, asyncio.Lock] = {}
        # Caps on how many unqueued processes run at once; staged ones mostly wait on locks.
        self._slots = {Lane.LIGHT: asyncio.Semaphore(4), Lane.STAGED: asyncio.Semaphore(4)}

    def _save(self, job: Job) -> None:
        """Persist mutable job fields to SQLite."""
        self.store.save_state(
            job.id, job.status, job.returncode, job.started_at, job.ended_at, job.log_path
        )

    def get(self, job_id: int) -> Job | None:
        """Return a live job if active, else a row from SQLite, else None."""
        if job_id in self.active:
            return self.active[job_id]
        row = self.store.get(job_id)
        return _job_from_row(row) if row else None

    def recent(self, limit: int = 10) -> list[Job]:
        """Newest jobs, preferring in-memory objects when still active."""
        rows = self.store.recent(limit)
        return [self.active.get(r["id"]) or _job_from_row(r) for r in rows]

    def submit(
        self,
        tool: str,
        command: str,
        args: str,
        argv: list[str],
        user_id: int,
        user_name: str,
        lane: Lane = Lane.QUEUED,
        group: str = "",
    ) -> Job:
        """Record a job (owned by this process) and start it. ``lane`` decides what it may wait for."""
        now = time.time()
        job_id = self.store.insert(
            tool, command, args, user_id, user_name,
            lane=lane.value, grp=group, argv_json=json.dumps(argv),
            owner_pid=os.getpid(), created_at=now,
        )
        job = Job(job_id, tool, command, args, user_id, user_name, created_at=now)
        job.log_path = str(self.log_dir / f"job-{job.id}.log")
        job.lane, job.group = lane.value, group
        job.owner_pid, job.host = os.getpid(), self.store.host
        self.active[job.id] = job
        self._tasks[job.id] = asyncio.create_task(self._run(job, argv), name=f"job-{job.id}")
        return job

    async def run_existing(self, job_id: int) -> Job:
        """Run a row created elsewhere (CLI) in this process, returning once it is final.

        Takes over ownership (owner_pid = this pid) and reuses the normal _run path.
        """
        row = self.store.get(job_id)
        if row is None:
            raise KeyError(f"unknown job {job_id}")
        job = _job_from_row(row)
        if job.finished:
            return job
        argv = json.loads(row["argv"] or "[]")
        if not argv:
            raise ValueError(f"job {job_id} has no stored argv")
        self.store.set_owner(job_id, os.getpid())
        job.owner_pid, job.host = os.getpid(), self.store.host
        job.log_path = job.log_path or str(self.log_dir / f"job-{job.id}.log")
        self.active[job.id] = job
        task = asyncio.create_task(self._run(job, argv), name=f"job-{job.id}")
        self._tasks[job.id] = task
        await asyncio.gather(task, return_exceptions=True)
        return job

    def cancel(self, job_id: int) -> bool:
        """Cancel a job: local task directly, otherwise via the shared store. False if already done."""
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            self.store.flag_cancel(job_id)
            task.cancel()
            return True
        if task is not None:
            return False
        return self.store.request_cancel(job_id)

    async def wait(self, job_id: int) -> None:
        """Await a job task (used by tests). Ignores missing IDs."""
        task = self._tasks.get(job_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    def _on_line(self, job: Job, line: str) -> None:
        """Update progress or log tail from one stdout line; signal embed refresh."""
        p = progress.parse(line)
        if line.startswith("::file "):
            # Reports only; capped because Discord takes 10 attachments (one is the log).
            path = line[len("::file ") :].strip()
            if path.lower().endswith(".pdf") and path not in job.files and len(job.files) < 9:
                job.files.append(path)
        elif line.startswith("::stage "):
            job.stage = line[len("::stage ") :].strip()
        elif p is not None:
            job.progress = p
        elif line.strip():
            job.tail.append(line)
        job.changed.set()

    def _on_spawn(self, job: Job, pid: int) -> None:
        """Record the tool's process group (start_new_session makes pgid == pid on posix)."""
        if os.name == "posix":
            job.pgid = pid
            self.store.set_pgid(job.id, pid)

    async def _acquire(self, job: Job, gate: asyncio.Lock | asyncio.Semaphore) -> None:
        """Acquire ``gate`` (FIFO), giving up with CancelledError if a cancel is requested.

        The acquire stays a single pending future so other waiters keep their order.
        """
        acq = asyncio.ensure_future(gate.acquire())
        try:
            while True:
                done, _ = await asyncio.wait({acq}, timeout=self.poll_interval)
                if done:
                    acq.result()
                    return
                if self.store.cancel_requested(job.id):
                    raise asyncio.CancelledError
        except BaseException:
            if acq.done() and not acq.cancelled() and acq.exception() is None:
                gate.release()  # we got it just as we gave up
            else:
                acq.cancel()
            raise

    async def _run_process(self, job: Job, argv: list[str]) -> int:
        """Run the tool, polling for a cross-process cancel; returns the exit code."""
        run_task = asyncio.ensure_future(
            runner.run(
                argv,
                Path(job.log_path),
                lambda line: self._on_line(job, line),
                self.timeout,
                lambda pid: self._on_spawn(job, pid),
            )
        )

        async def watch() -> None:
            """Return once another process asked to cancel this job."""
            while not self.store.cancel_requested(job.id):
                await asyncio.sleep(self.poll_interval)

        watcher = asyncio.ensure_future(watch())
        try:
            done, _ = await asyncio.wait({run_task, watcher}, return_when=asyncio.FIRST_COMPLETED)
            if run_task not in done:
                raise asyncio.CancelledError
            return run_task.result()
        finally:
            watcher.cancel()
            if not run_task.done():
                # runner.run kills the whole process tree (SIGTERM, 5 s, SIGKILL) on cancel.
                run_task.cancel()
            await asyncio.gather(run_task, watcher, return_exceptions=True)

    async def _run(self, job: Job, argv: list[str]) -> None:
        """Execute argv once its lane allows, then finalize job status."""
        lane = Lane(job.lane)
        if lane is Lane.QUEUED:
            gate = self._locks.setdefault(f"{job.tool}/{job.group}", asyncio.Lock())
            flock = FileLock(self.data_dir / "locks" / f"queued-{job.tool}-{job.group or '_'}.lock")
        else:
            gate = self._slots[lane]
            flock = None
        held = False
        try:
            await self._acquire(job, gate)
            held = True
            if flock is not None:
                await flock.acquire(self.poll_interval / 2, lambda: self.store.cancel_requested(job.id))
            job.status, job.started_at = JobStatus.RUNNING.value, time.time()
            self._save(job)
            job.changed.set()
            job.returncode = await self._run_process(job, argv)
            if job.returncode == 0:
                job.status = JobStatus.SUCCEEDED.value
            elif self.store.cancel_requested(job.id):
                job.status = JobStatus.CANCELLED.value  # killed by a cancel from another process
            else:
                job.status = JobStatus.FAILED.value
        except asyncio.CancelledError:
            job.status = JobStatus.CANCELLED.value
        except asyncio.TimeoutError:
            job.status = JobStatus.TIMEOUT.value
        except Exception as exc:  # e.g. launcher not found
            job.status = JobStatus.FAILED.value
            job.tail.append(f"{type(exc).__name__}: {exc}")
        finally:
            if flock is not None:
                flock.release()
            if held:
                gate.release()
            job.ended_at = time.time()
            if job.status == JobStatus.SUCCEEDED.value:
                job.summary = _summary_for(job)
            self._save(job)
            self.active.pop(job.id, None)
            self._tasks.pop(job.id, None)
            job.changed.set()

    async def shutdown(self) -> None:
        """Cancel active jobs and close the database (bot shutdown)."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.store.close()
