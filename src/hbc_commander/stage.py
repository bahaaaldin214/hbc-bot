#!/usr/bin/env python3
"""Run a command while holding one pipeline stage and the data it touches. Stdlib only.

    stage.py <stage> [-r DATA]... [-w DATA]... -- command [args...]

One job at a time per stage (like a CPU pipeline). Data locks stop hazards: many
readers or one writer. All locks are taken together or not at all, so waiting
jobs hold nothing and cannot deadlock. Cron, terminal and hbc-bot share them.

Source of truth: ``src/hbc_commander/stage.py``. Vendored to the bahaa tools tree (``_lib/``) by ``python -m hbc_bot.toolargs install``.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def _try_lock(fd: int, shared: bool) -> bool:
    """Non-blocking shared/exclusive lock on an open file. True when taken."""
    if os.name == "posix":
        import fcntl

        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    # Windows (tests and laptop runs): LockFileEx offers the same two modes.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class Overlapped(ctypes.Structure):
        """Minimal OVERLAPPED (offset 0)."""

        _fields_ = [
            ("a", ctypes.c_void_p),
            ("b", ctypes.c_void_p),
            ("c", wintypes.DWORD),
            ("d", wintypes.DWORD),
            ("e", wintypes.HANDLE),
        ]

    flags = 1 | (0 if shared else 2)  # FAIL_IMMEDIATELY | EXCLUSIVE_LOCK
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(fd))
    return bool(
        ctypes.windll.kernel32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(Overlapped()))
    )


def acquire(lock_dir: Path, wanted: dict[str, bool]) -> tuple[list[int], str]:
    """Take every lock in ``wanted`` (name -> shared). Returns (fds, "") or ([], busy name)."""
    held: list[int] = []
    for name in sorted(wanted):
        fd = os.open(lock_dir / f"{name}.lock", os.O_RDWR | os.O_CREAT, 0o664)
        if not _try_lock(fd, wanted[name]):
            os.close(fd)
            for other in held:
                os.close(other)
            return [], name
        held.append(fd)
    return held, ""


def _say(text: str) -> None:
    """Print a status line that hbc-bot shows on the job embed."""
    print(f"::stage {text}", flush=True)


def main(argv: list[str]) -> int:
    """Wait for the locks, run the command, return its exit code."""
    if "--" not in argv:
        print("usage: stage.py <stage> [-r DATA] [-w DATA] -- command...", file=sys.stderr)
        return 2
    split = argv.index("--")
    ap = argparse.ArgumentParser(prog="stage.py")
    ap.add_argument("stage")
    ap.add_argument("-r", "--read", action="append", default=[])
    ap.add_argument("-w", "--write", action="append", default=[])
    args = ap.parse_args(argv[:split])
    command = argv[split + 1 :]
    if not command:
        ap.error("no command after --")

    lock_dir = Path(os.environ.get("BAHAA_LOCK_DIR") or Path.home() / ".bahaa-locks")
    lock_dir.mkdir(parents=True, exist_ok=True)
    wanted = {f"stage-{args.stage}": False}
    wanted.update({f"data-{name}": True for name in args.read})
    wanted.update({f"data-{name}": False for name in args.write})

    poll = float(os.environ.get("BAHAA_STAGE_POLL") or 5)
    reported = ""
    while True:
        held, busy = acquire(lock_dir, wanted)
        if held:
            break
        if busy != reported:
            _say(f"waiting {args.stage} (busy: {busy.split('-', 1)[1]})")
            reported = busy
        time.sleep(poll)
    _say(f"running {args.stage}")
    # Resolve through PATH: Windows would otherwise prefer its own bash.exe over Git Bash.
    command[0] = shutil.which(command[0]) or command[0]
    try:
        # The child inherits the lock files, so they stay held even if only this wrapper dies.
        extra = {"pass_fds": held} if os.name == "posix" else {}
        code = subprocess.call(command, **extra)
    finally:
        for fd in held:
            os.close(fd)
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
