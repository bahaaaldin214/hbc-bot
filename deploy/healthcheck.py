#!/usr/bin/env python3
"""Cron health check: restart hbc-bot if it is dead or its heartbeat is stale.

    .venv/bin/python deploy/healthcheck.py [--dry-run] [--stale-s 600]

Does nothing after deploy/stop.sh (until deploy/restart.sh runs). Stdlib only.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import time
from pathlib import Path


def diagnose(
    pid: int | None,
    started: float,
    beat: tuple[int, float] | None,
    now: float,
    stale_s: float,
) -> str | None:
    """Reason to restart, or None if healthy. ``beat`` is (pid, written_at)."""
    if pid is None:
        return "not running"
    # A beat from an older process does not count; a new process gets stale_s to connect.
    last = beat[1] if beat and beat[0] == pid else started
    if now - last > stale_s:
        return f"pid {pid} has had no heartbeat for {int(now - last)}s"
    return None


def read_beat(path: Path) -> tuple[int, float] | None:
    """Return (pid, mtime) from the heartbeat file, or None if missing or garbled."""
    try:
        return int(path.read_text().strip()), path.stat().st_mtime
    except (OSError, ValueError):
        return None


def data_dir(repo: Path) -> Path:
    """The bot's data folder (HBC_BOT_DATA_DIR from .env, default ``data``)."""
    value = "data"
    try:
        for line in (repo / ".env").read_text(encoding="utf-8").splitlines():
            key, sep, rest = line.partition("=")
            if sep and key.strip() == "HBC_BOT_DATA_DIR" and rest.strip():
                value = rest.strip().strip("\"'")
    except OSError:
        pass
    return repo / value


def find_pid(repo: Path) -> int | None:
    """PID of the running bot (systemd user unit if installed, else pidfile)."""
    unit = "hbc-bot.service"
    try:
        has_unit = subprocess.run(
            ["systemctl", "--user", "cat", unit], capture_output=True
        ).returncode == 0
    except OSError:
        has_unit = False
    try:
        if has_unit:
            shown = subprocess.run(
                ["systemctl", "--user", "show", "-p", "MainPID", "--value", unit],
                capture_output=True, text=True,
            )
            pid = int(shown.stdout.strip() or 0)
        else:
            pid = int((repo / "data" / "hbc-bot.pid").read_text().strip())
        # After a reboot the old PID may belong to an unrelated process.
        if pid <= 0 or b"hbc_bot" not in Path(f"/proc/{pid}/cmdline").read_bytes():
            return None
    except (OSError, ValueError):
        return None
    return pid


def find_extras(repo: Path, keep: int | None, proc: Path = Path("/proc")) -> list[int]:
    """PIDs of bot processes running from this clone other than ``keep`` (double replies)."""
    extras = []
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == keep:
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
            if b"hbc_bot" not in argv or b"-m" not in argv:
                continue
            if (entry / "cwd").resolve() != repo.resolve():
                continue
        except OSError:  # gone already, or another user's process
            continue
        extras.append(int(entry.name))
    return extras


def main() -> int:
    """Check once; restart through deploy/restart.sh when needed."""
    import fcntl  # Linux only; imported here so the helpers stay testable on Windows.

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="report only")
    ap.add_argument("--stale-s", type=float, default=600.0)
    args = ap.parse_args()

    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    repo = Path(__file__).resolve().parents[1]
    (repo / "data").mkdir(exist_ok=True)
    if (repo / "data" / "stopped").exists():
        return 0
    # Same lock as auto-update.sh, so we never restart in the middle of a pull.
    with open(repo / "data" / "auto-update.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        pid = find_pid(repo)
        # With no known main process, leave it to restart.sh rather than guessing.
        for extra in find_extras(repo, pid) if pid else []:
            print(f"{time.strftime('%F %T')} [healthcheck] stopping extra copy pid {extra}", flush=True)
            if not args.dry_run:
                try:
                    os.kill(extra, signal.SIGTERM)
                except OSError:
                    pass
        started = os.stat(f"/proc/{pid}").st_mtime if pid else 0.0
        beat = read_beat(data_dir(repo) / "heartbeat")
        reason = diagnose(pid, started, beat, time.time(), args.stale_s)
        if reason is None:
            if args.dry_run:
                print(f"healthy (pid {pid})")
            return 0
        print(f"{time.strftime('%F %T')} [healthcheck] {reason}; restarting", flush=True)
        if args.dry_run:
            return 1
        return subprocess.run(["bash", str(repo / "deploy" / "restart.sh")]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
