"""Per-command scheduling rules from ``<tool>/<command>/job.toml`` (no discord imports).

    lane = "light"    # never waits behind heavy work
    lane = "queued"   # one at a time per group (default: the whole tool)
    lane = "staged"   # starts at once; the wrapper's stage locks order the work
    group = "ggir"                # queued only
    light_when = ["--dry-run"]    # light if any of these flags is present
    light_unless = ["--apply"]    # light if none of these flags is present
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from . import toolargs


class Lane(str, Enum):
    """How a job is scheduled."""

    LIGHT = "light"
    QUEUED = "queued"
    STAGED = "staged"


@dataclass(frozen=True)
class JobRule:
    """Scheduling rule for one command; the default is the cautious one."""

    lane: Lane = Lane.QUEUED
    group: str = ""
    light_when: tuple[str, ...] = ()
    light_unless: tuple[str, ...] = ()

    def lane_for(self, argv: list[str]) -> Lane:
        """Lane for one run, given its validated arguments."""
        if any(flag in argv for flag in self.light_when):
            return Lane.LIGHT
        if self.light_unless and not any(flag in argv for flag in self.light_unless):
            return Lane.LIGHT
        return self.lane


def load_rule(command_dir: Path) -> tuple[JobRule, str]:
    """Read job.toml; a missing file is the default, a broken one the default plus an error."""
    path = command_dir / "job.toml"
    if not path.is_file():
        return JobRule(), ""
    try:
        table = toolargs._read_toml(path)
        unknown = set(table) - {"lane", "group", "light_when", "light_unless"}
        if unknown:
            raise ValueError(f"unknown keys {sorted(unknown)}")
        flags = {}
        for key in ("light_when", "light_unless"):
            value = table.get(key, [])
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"{key} must be a list of strings")
            flags[key] = tuple(value)
        return JobRule(Lane(table.get("lane", "queued")), str(table.get("group", "")), **flags), ""
    except (toolargs.SchemaError, ValueError, OSError) as exc:
        return JobRule(), f"{path.parent.name}/job.toml: {exc}"
