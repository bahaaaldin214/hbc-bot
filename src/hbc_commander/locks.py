"""Cross-process exclusive file lock (flock), polled so waiting never blocks a thread."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Callable


class FileLock:
    """Non-blocking ``flock`` on a lock file; a no-op where fcntl is unavailable (non-posix)."""

    def __init__(self, path: Path):
        """Remember the lock file path; nothing is opened until acquire."""
        self.path = path
        self._fd: int | None = None
        self._noop = False

    def try_acquire(self) -> bool:
        """Take the lock if free right now. True when held (also for the non-posix no-op)."""
        if self._fd is not None or self._noop:
            return True
        try:
            import fcntl
        except ImportError:
            self._noop = True
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    async def acquire(self, poll: float, should_stop: Callable[[], bool]) -> None:
        """Poll try_acquire every ``poll`` s; raise CancelledError once ``should_stop()`` is true."""
        while not self.try_acquire():
            if should_stop():
                raise asyncio.CancelledError
            await asyncio.sleep(poll)

    def release(self) -> None:
        """Drop the lock by closing the fd (also releases when the process dies)."""
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        self._noop = False
