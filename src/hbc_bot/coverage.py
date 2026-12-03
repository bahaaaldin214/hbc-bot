"""Turn ``pipeline ggir-status`` output into per-study GGIR coverage (no discord imports)."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Coverage:
    """Subject IDs grouped by how far they got."""

    done: tuple[str, ...] = ()
    waiting: tuple[str, ...] = ()  # accel CSV staged, no GGIR output
    empty: tuple[str, ...] = ()  # neither

    @property
    def total(self) -> int:
        """Number of subjects reported."""
        return len(self.done) + len(self.waiting) + len(self.empty)

    @property
    def percent(self) -> float:
        """Share of processable subjects (done or waiting) that have GGIR output."""
        ready = len(self.done) + len(self.waiting)
        return 100 * len(self.done) / ready if ready else 0.0


def parse_status(text: str) -> Coverage:
    """Read the one-line-per-subject rows printed by status_subjects.py."""
    row = re.compile(
        r"^(\d{4}) band=\S+ obs_csv=(\d+) int_csv=(\d+) obs_ggir=(True|False) int_ggir=(True|False) "
    )
    groups: dict[str, list[str]] = {"done": [], "waiting": [], "empty": []}
    for line in text.splitlines():
        match = row.match(line)
        if not match:
            continue
        subject, obs_csv, int_csv, obs_ggir, int_ggir = match.groups()
        if "True" in (obs_ggir, int_ggir):
            key = "done"
        elif int(obs_csv) + int(int_csv):
            key = "waiting"
        else:
            key = "empty"
        groups[key].append(subject)
    return Coverage(**{key: tuple(ids) for key, ids in groups.items()})


def stacked_bar(cov: Coverage, width: int = 12) -> str:
    """Emoji bar: green done, yellow waiting, white nothing to process."""
    if not cov.total:
        return "⬜" * width
    counts = [len(cov.done), len(cov.waiting), len(cov.empty)]
    # A non-zero group always gets at least one square, so a single straggler stays visible.
    cells = [max(1, round(width * n / cov.total)) if n else 0 for n in counts]
    while sum(cells) != width:
        biggest = cells.index(max(cells))
        cells[biggest] += 1 if sum(cells) < width else -1
    return "".join(square * n for square, n in zip(("🟩", "🟨", "⬜"), cells))
