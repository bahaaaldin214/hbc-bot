"""Shared SQLite job store: bot, CLI and detached workers all open the same file.

WAL + busy_timeout let several processes read and write it. Liveness is judged by
``owner_pid`` on this host (``os.kill(pid, 0)``); pid reuse can make a dead owner look
alive. That risk is accepted.
"""
from __future__ import annotations

import os
import signal
import socket
import sqlite3
import time
from pathlib import Path

def active_states() -> tuple[str, str]:
    """Statuses of a job that has not finished."""
    return ("queued", "running")


def pid_alive(pid: int | None) -> bool:
    """True when ``pid`` exists (PermissionError counts as alive); False for None / invalid."""
    if pid is None or pid <= 0:
        return False
    if os.name != "posix":
        # os.kill(pid, 0) would terminate the process on Windows; only our own pid is known alive.
        return pid == os.getpid()
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class JobStore:
    """Open the shared jobs database, migrate it, and do row CRUD, reap and cancel."""

    def __init__(self, db_path: Path, host: str | None = None):
        """Connect (WAL, busy_timeout), create the schema, apply pending migrations."""
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.host = host or socket.gethostname()
        self.db = sqlite3.connect(db_path, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        sql_dir = Path(__file__).resolve().parent / "sql"
        self.db.executescript((sql_dir / "jobs_schema.sql").read_text(encoding="utf-8"))
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(jobs)")}
        if "owner_pid" not in columns:
            self.db.executescript((sql_dir / "migrate_001_owner.sql").read_text(encoding="utf-8"))
        self.db.commit()

    def close(self) -> None:
        """Close the connection."""
        self.db.close()

    def insert(
        self,
        tool: str,
        command: str,
        args: str,
        user_id: int,
        user_name: str,
        *,
        lane: str,
        grp: str,
        argv_json: str,
        owner_pid: int | None,
        created_at: float | None = None,
    ) -> int:
        """Insert a queued job row owned by ``owner_pid`` on this host; returns its id."""
        cur = self.db.execute(
            "INSERT INTO jobs (tool, command, args, user_id, user_name, status, created_at,"
            " owner_pid, host, lane, grp, argv) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                tool, command, args, user_id, user_name, "queued",
                time.time() if created_at is None else created_at,
                owner_pid, self.host, lane, grp, argv_json,
            ),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def get(self, job_id: int) -> sqlite3.Row | None:
        """Row for ``job_id`` or None."""
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()

    def recent(self, limit: int = 10) -> list[sqlite3.Row]:
        """Newest rows first."""
        return self.db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def save_state(
        self,
        job_id: int,
        status: str,
        returncode: int | None,
        started_at: float | None,
        ended_at: float | None,
        log_path: str | None,
    ) -> None:
        """Persist the mutable lifecycle fields."""
        self.db.execute(
            "UPDATE jobs SET status=?, returncode=?, started_at=?, ended_at=?, log_path=? WHERE id=?",
            (status, returncode, started_at, ended_at, log_path, job_id),
        )
        self.db.commit()

    def set_owner(self, job_id: int, pid: int) -> None:
        """Record ``pid`` (and this host) as the supervising process."""
        self.db.execute(
            "UPDATE jobs SET owner_pid=?, host=? WHERE id=?", (pid, self.host, job_id)
        )
        self.db.commit()

    def set_pgid(self, job_id: int, pgid: int) -> None:
        """Record the tool subprocess' process group."""
        self.db.execute("UPDATE jobs SET pgid=? WHERE id=?", (pgid, job_id))
        self.db.commit()

    def flag_cancel(self, job_id: int) -> None:
        """Set cancel_requested without signalling anything."""
        self.db.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (job_id,))
        self.db.commit()

    def cancel_requested(self, job_id: int) -> bool:
        """True when a cancel was requested (by any process) for this job."""
        row = self.db.execute(
            "SELECT cancel_requested FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        return bool(row and row["cancel_requested"])

    def is_orphaned(self, row: sqlite3.Row) -> bool:
        """True for a non-final row on this host whose owner pid is missing or dead."""
        if row["status"] not in active_states():
            return False
        # Legacy rows have no host: they were written by the bot on this machine.
        if row["host"] is not None and row["host"] != self.host:
            return False
        return not pid_alive(row["owner_pid"])

    def reap(self) -> list[int]:
        """Mark orphaned active rows interrupted; returns their ids."""
        rows = self.db.execute(
            "SELECT * FROM jobs WHERE status IN (?, ?)", active_states()
        ).fetchall()
        dead = [r["id"] for r in rows if self.is_orphaned(r)]
        now = time.time()
        for job_id in dead:
            self.db.execute(
                "UPDATE jobs SET status='interrupted', ended_at=? WHERE id=? AND status IN (?, ?)",
                (now, job_id, *active_states()),
            )
        self.db.commit()
        return dead

    def request_cancel(self, job_id: int) -> bool:
        """Ask for cancellation from any process. False if the row is missing or final.

        Sets cancel_requested, SIGTERMs a live tool process group on this host, and marks
        an orphaned row cancelled directly (no owner is left to finalise it). The owner
        escalates to SIGKILL and finalises otherwise.
        """
        row = self.get(job_id)
        if row is None or row["status"] not in active_states():
            return False
        self.flag_cancel(job_id)
        local = row["host"] is None or row["host"] == self.host
        if local and row["pgid"] and os.name == "posix":
            try:
                os.killpg(row["pgid"], signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        if self.is_orphaned(row):
            self.db.execute(
                "UPDATE jobs SET status='cancelled', ended_at=? WHERE id=? AND status IN (?, ?)",
                (time.time(), job_id, *active_states()),
            )
            self.db.commit()
        return True
