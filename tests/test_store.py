"""Shared job store: migration, reap, cross-process cancel and the queued-lane file lock."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from hbc_commander.jobs import JobManager, JobStatus
from hbc_commander.store import JobStore


def _dead_pid() -> int:
    """Pid of a process that has already exited."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _insert(store: JobStore, status: str, owner_pid: int | None) -> int:
    """Insert a bare row with the given status and owner."""
    job_id = store.insert(
        "t", "c", "", 0, "u", lane="queued", grp="", argv_json="[]", owner_pid=owner_pid
    )
    store.db.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
    store.db.commit()
    return job_id


def test_migrates_old_schema(tmp_path: Path) -> None:
    """An old-schema DB gains the new columns and its rows stay readable."""
    path = tmp_path / "jobs.sqlite3"
    old = sqlite3.connect(path)
    old.execute(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, tool TEXT NOT NULL,"
        " command TEXT NOT NULL, args TEXT NOT NULL, user_id INTEGER NOT NULL,"
        " user_name TEXT NOT NULL, status TEXT NOT NULL, returncode INTEGER,"
        " created_at REAL NOT NULL, started_at REAL, ended_at REAL, log_path TEXT)"
    )
    old.execute("INSERT INTO jobs VALUES (1,'t','c','a',7,'u','succeeded',0,1.0,2.0,3.0,'x.log')")
    old.commit()
    old.close()
    store = JobStore(path)
    columns = {r["name"] for r in store.db.execute("PRAGMA table_info(jobs)")}
    assert {"owner_pid", "pgid", "host", "lane", "grp", "argv", "cancel_requested"} <= columns
    row = store.get(1)
    assert row["user_name"] == "u" and row["cancel_requested"] == 0 and row["owner_pid"] is None
    assert store.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    JobStore(path).close()  # reopening a migrated DB is a no-op
    store.close()


def test_reap_marks_dead_owner_only(tmp_path: Path) -> None:
    """Rows with a dead or missing owner become interrupted; a live owner is left alone."""
    store = JobStore(tmp_path / "jobs.sqlite3")
    dead = _insert(store, "running", _dead_pid())
    none = _insert(store, "queued", None)
    live = _insert(store, "running", os.getpid())
    done = _insert(store, "succeeded", _dead_pid())
    assert sorted(store.reap()) == [dead, none]
    assert store.get(dead)["status"] == JobStatus.INTERRUPTED.value
    assert store.get(dead)["ended_at"] is not None
    assert store.get(live)["status"] == "running"
    assert store.get(done)["status"] == "succeeded"
    other_host = _insert(store, "running", _dead_pid())
    store.db.execute("UPDATE jobs SET host='elsewhere' WHERE id=?", (other_host,))
    store.db.commit()
    assert store.reap() == []
    store.close()


def test_request_cancel_orphan(tmp_path: Path) -> None:
    """Cancelling an orphaned row finalises it cancelled; final or missing rows return False."""
    store = JobStore(tmp_path / "jobs.sqlite3")
    job_id = _insert(store, "running", _dead_pid())
    assert store.request_cancel(job_id) is True
    row = store.get(job_id)
    assert row["status"] == JobStatus.CANCELLED.value and row["cancel_requested"] == 1
    assert store.request_cancel(job_id) is False
    assert store.request_cancel(999) is False
    live = _insert(store, "queued", os.getpid())
    assert store.request_cancel(live) is True
    assert store.get(live)["status"] == "queued"  # owner finalises, not the canceller
    store.close()


def test_cancel_from_other_connection(tmp_path: Path) -> None:
    """A cancel issued through a separate store ends the running job cancelled, group dead."""

    async def scenario():
        mgr = JobManager(tmp_path / "jobs.sqlite3", tmp_path / "logs")
        mgr.poll_interval = 0.1
        argv = [sys.executable, "-c", "import time; time.sleep(60)"]
        job = mgr.submit("t", "slow", "", argv, 1, "u")
        other = JobStore(tmp_path / "jobs.sqlite3")
        for _ in range(100):
            row = other.get(job.id)
            if row["status"] == "running" and row["pgid"]:
                break
            await asyncio.sleep(0.1)
        pgid = row["pgid"]
        assert row["owner_pid"] == os.getpid() and row["argv"]
        assert other.request_cancel(job.id) is True
        await asyncio.wait_for(mgr.wait(job.id), 20)
        assert job.status == JobStatus.CANCELLED.value
        assert other.get(job.id)["status"] == "cancelled"
        try:
            os.killpg(pgid, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        assert not alive
        other.close()
        await mgr.shutdown()

    asyncio.run(scenario())


def test_cancel_while_waiting_for_gate(tmp_path: Path) -> None:
    """A queued job waiting behind another can be cancelled from outside; the first is unaffected."""

    async def scenario():
        mgr = JobManager(tmp_path / "jobs.sqlite3", tmp_path / "logs")
        mgr.poll_interval = 0.1
        sleep = [sys.executable, "-c", "import time; time.sleep(3)"]
        first = mgr.submit("t", "c", "", sleep, 1, "u", group="g")
        second = mgr.submit("t", "c", "", sleep, 1, "u", group="g")
        await asyncio.sleep(0.5)
        other = JobStore(tmp_path / "jobs.sqlite3")
        assert other.request_cancel(second.id)
        await asyncio.wait_for(mgr.wait(second.id), 10)
        assert second.status == JobStatus.CANCELLED.value
        assert first.status == JobStatus.RUNNING.value
        assert mgr.cancel(first.id)
        await asyncio.wait_for(mgr.wait(first.id), 20)
        assert first.status == JobStatus.CANCELLED.value
        other.close()
        await mgr.shutdown()

    asyncio.run(scenario())


def test_queued_lane_file_lock_excludes_across_managers(tmp_path: Path) -> None:
    """Two managers on one DB never overlap queued jobs in the same (tool, group)."""
    marks = tmp_path / "marks.txt"
    code = (
        "import sys, time\n"
        "m = sys.argv[1]\n"
        "open(sys.argv[2], 'a').write(m + '+\\n')\n"
        "time.sleep(0.6)\n"
        "open(sys.argv[2], 'a').write(m + '-\\n')\n"
    )

    async def scenario():
        db, logs = tmp_path / "jobs.sqlite3", tmp_path / "logs"
        one, two = JobManager(db, logs), JobManager(db, logs)
        one.poll_interval = two.poll_interval = 0.1
        a = one.submit("t", "c", "", [sys.executable, "-c", code, "A", str(marks)], 1, "u", group="g")
        b = two.submit("t", "c", "", [sys.executable, "-c", code, "B", str(marks)], 1, "u", group="g")
        await asyncio.wait_for(asyncio.gather(one.wait(a.id), two.wait(b.id)), 20)
        assert a.status == b.status == JobStatus.SUCCEEDED.value
        await one.shutdown()
        await two.shutdown()

    asyncio.run(scenario())
    lines = marks.read_text().split()
    assert len(lines) == 4
    assert lines[0][0] == lines[1][0] and lines[2][0] == lines[3][0]  # X+ X- Y+ Y-


def test_run_existing_runs_cli_row(tmp_path: Path) -> None:
    """run_existing adopts a stored row, takes ownership and runs it to completion."""

    async def scenario():
        db = tmp_path / "jobs.sqlite3"
        store = JobStore(db)
        argv = [sys.executable, "-c", "print('hi')"]
        job_id = store.insert(
            "t", "c", "", 0, "cli:me", lane="queued", grp="", argv_json=json.dumps(argv),
            owner_pid=os.getpid() + 0,  # the CLI / spawning process, alive at reap time
        )
        mgr = JobManager(db, tmp_path / "logs")
        mgr.poll_interval = 0.1
        job = await asyncio.wait_for(mgr.run_existing(job_id), 20)
        assert job.status == JobStatus.SUCCEEDED.value and job.owner_pid == os.getpid()
        assert store.get(job_id)["owner_pid"] == os.getpid()
        store.close()
        await mgr.shutdown()

    asyncio.run(scenario())
