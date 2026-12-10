"""Non-secret settings shared by the bot, the CLI and workers (no Discord imports)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _read_env_file(path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    """KEY=VALUE pairs from ``path`` limited to ``keys``; os.environ is not touched."""
    found: dict[str, str] = {}
    if not path.is_file():
        return found
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key not in keys:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        found[key] = value
    return found


@dataclass(frozen=True)
class CommanderConfig:
    """Where the tools, launcher and shared job store live, and which host this is."""

    tools_dir: Path
    launcher: Path
    bash: str
    data_dir: Path
    host: str
    job_timeout_s: float | None

    @property
    def db_path(self) -> Path:
        """SQLite path for job history (shared with the bot)."""
        return self.data_dir / "jobs.sqlite3"

    @property
    def log_dir(self) -> Path:
        """Directory for per-job stdout log files."""
        return self.data_dir / "logs"

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "CommanderConfig":
        """Build from the environment plus the non-secret keys of the .env file.

        Real environment variables win. Only the keys below are read from the file, so
        the Discord token is never loaded here.
        """
        keys = (
            "BAHAA_TOOLS_DIR", "BAHAA_LAUNCHER", "HBC_BASH",
            "HBC_BOT_DATA_DIR", "HBC_HOST", "HBC_JOB_TIMEOUT_S",
        )
        path = env_file or Path(os.environ.get("HBC_BOT_ENV", ".env"))
        merged = {**_read_env_file(path, keys), **{k: os.environ[k] for k in keys if k in os.environ}}
        tools_dir = Path(merged.get("BAHAA_TOOLS_DIR") or "/mnt/nfs/lss/vosslabhpc/Users/bahaa/tools")
        timeout = float(merged.get("HBC_JOB_TIMEOUT_S") or 86400)
        return cls(
            tools_dir=tools_dir,
            launcher=Path(merged.get("BAHAA_LAUNCHER") or tools_dir / "bahaa"),
            bash=merged.get("HBC_BASH") or "bash",
            data_dir=Path(merged.get("HBC_BOT_DATA_DIR") or "data"),
            host=(merged.get("HBC_HOST") or "vosslink").strip().lower(),
            job_timeout_s=timeout if timeout > 0 else None,
        )
