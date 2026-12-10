"""Detached worker: runs one already-recorded job to completion in its own process."""
from __future__ import annotations

import asyncio
import time

from .config import CommanderConfig
from .jobs import JobManager
from .store import JobStore, active_states


def _record_failure(cfg: CommanderConfig, job_id: int, exc: BaseException) -> None:
    """Write the startup error to the job log and mark the row failed (stdio is /dev/null)."""
    log = cfg.log_dir / f"job-{job_id}.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"worker error: {type(exc).__name__}: {exc}\n")
        store = JobStore(cfg.db_path)
        row = store.get(job_id)
        if row is not None and row["status"] in active_states():
            store.save_state(job_id, "failed", None, row["started_at"], time.time(), str(log))
        store.close()
    except Exception:
        pass  # nothing else can be reported from a detached worker


async def _run(cfg: CommanderConfig, job_id: int) -> bool:
    """Run the job through a JobManager; True when it succeeded."""
    jobs = JobManager(cfg.db_path, cfg.log_dir, cfg.job_timeout_s)
    try:
        job = await jobs.run_existing(job_id)
        return job.status == "succeeded"
    finally:
        jobs.store.close()


def main(job_id: int) -> int:
    """Entry for `_worker <job_id>`: exit 0 on success, else 1."""
    cfg = CommanderConfig.from_env()
    try:
        return 0 if asyncio.run(_run(cfg, job_id)) else 1
    except BaseException as exc:  # noqa: BLE001 - last resort, must be logged
        _record_failure(cfg, job_id, exc)
        return 1
