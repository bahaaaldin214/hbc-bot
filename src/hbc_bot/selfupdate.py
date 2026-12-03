"""Heartbeat and self-update helpers (no discord imports)."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def repo_dir() -> Path:
    """Root of the git clone this package runs from (editable install)."""
    return Path(__file__).resolve().parents[2]


def write_beat(data_dir: Path) -> None:
    """Record that this process is alive; deploy/healthcheck.py reads the file."""
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = data_dir / "heartbeat.tmp"
    tmp.write_text(str(os.getpid()))
    tmp.replace(data_dir / "heartbeat")


def save_notice(data_dir: Path, notice: dict) -> None:
    """Remember which reply to finish after the restart (holds a short-lived reply token)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "reload-notice.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps({**notice, "saved_at": time.time()}))


def take_notice(data_dir: Path, max_age_s: float = 840) -> dict | None:
    """Read and delete the saved notice; None if absent, garbled or past Discord's 15 min."""
    path = data_dir / "reload-notice.json"
    try:
        notice = json.loads(path.read_text())
        path.unlink()
        fresh = time.time() - notice["saved_at"] <= max_age_s
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return notice if fresh else None


async def current_commit() -> str:
    """Short hash and subject of the running checkout."""
    _, out = await _run("git", "log", "--oneline", "-1", timeout=30)
    return out


async def _run(*argv: str, timeout: float = 600.0) -> tuple[int, str]:
    """Run argv in the repo; return (exit code, combined output)."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=repo_dir(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "timed out"
    return proc.returncode, out.decode("utf-8", "replace").strip()


async def update(bash: str) -> tuple[bool, str]:
    """Pull and reinstall without restarting. Returns (safe to restart, message).

    If the new code does not import, the checkout is put back on the old commit.
    """
    code, before = await _run("git", "rev-parse", "HEAD")
    if code:
        return False, before
    code, out = await _run(bash, "deploy/auto-update.sh", "--no-restart")
    if code:
        return False, out
    # Import every module in a fresh interpreter before giving up the working process.
    probe = (
        "import importlib, pkgutil, hbc_bot\n"
        "for m in pkgutil.walk_packages(hbc_bot.__path__, 'hbc_bot.'):\n"
        "    importlib.import_module(m.name)\n"
    )
    code, err = await _run(sys.executable, "-c", probe)
    if code:
        await _run("git", "reset", "--keep", before)
        return False, f"New code fails to import; rolled back to {before[:7]}.\n{err}"
    _, after = await _run("git", "rev-parse", "HEAD")
    if after == before:
        return True, f"Already up to date at {after[:7]}."
    _, subjects = await _run("git", "log", "--oneline", "-5", f"{before}..{after}")
    return True, f"Updated {before[:7]} -> {after[:7]}.\n{subjects}"


async def pending() -> str:
    """Commits on origin/main that this checkout lacks ("" if none or unreachable)."""
    code, _ = await _run("git", "fetch", "--quiet", "origin", "main", timeout=30)
    if code:
        return ""
    code, out = await _run("git", "log", "--oneline", "-5", "HEAD..origin/main", timeout=30)
    return "" if code else out


def spawn_restart(bash: str) -> None:
    """Start deploy/restart.sh detached, so it survives killing this process."""
    log_dir = Path.home() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    with open(log_dir / "hbc-bot-update.log", "ab") as log:
        subprocess.Popen(
            [bash, "deploy/restart.sh"],
            cwd=repo_dir(),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
