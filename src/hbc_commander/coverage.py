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


@dataclass
class SubjectStatus:
    """One participant from ``ggir-status``, in plain terms."""

    subject: str
    study: str
    csv_files: int  # accel CSVs staged for GGIR
    has_ggir: bool
    sessions: tuple[str, ...] = ()
    raw_files: int = 0  # RDSS RAW.csv downloads matched via the manifest
    test_files: int = 0  # CSVs in the vosslnx OBS test folder (--also-check-obs-test)
    lab_ids: tuple[str, ...] = ()  # from the boost-act manifest (data.json, built from REDCap)


def _study_name(band: str) -> str:
    """Band code from status_subjects.py → study name people use."""
    names = {
        "BOOST_OBS": "Observational",
        "BOOST_OO": "OO",
        "BOOST_INT": "Intervention",
        "BOOST_INT_NEU": "Intervention, NEU",
    }
    return names.get(band, "unknown study")


def _sessions(field: str) -> tuple[str, ...]:
    """"['ses-1', 'ses-2']" or "-" → ('ses-1', 'ses-2')."""
    return tuple(re.findall(r"ses-[\w-]+", field))


def parse_subjects(text: str) -> list[SubjectStatus]:
    """Read per-subject rows (plus their rdss / obs-test lines) from status_subjects.py."""
    row = re.compile(
        r"^(\d{4}) band=(\S+) obs_csv=(\d+) int_csv=(\d+) obs_ggir=(True|False) "
        r"int_ggir=(True|False) obs_ses=(.*?) int_ses=(.*?) manifest_n=\d+ labs=(.*)$"
    )
    test = re.compile(r"^(\d{4}) obs-test csv=(\d+) ")
    rows: dict[str, SubjectStatus] = {}
    last: SubjectStatus | None = None
    for line in text.splitlines():
        if match := row.match(line):
            sid, band, obs_csv, int_csv, obs_ggir, int_ggir, obs_ses, int_ses, labs = match.groups()
            last = rows[sid] = SubjectStatus(
                subject=sid,
                study=_study_name(band),
                csv_files=int(obs_csv) + int(int_csv),
                has_ggir="True" in (obs_ggir, int_ggir),
                sessions=tuple(sorted(set(_sessions(obs_ses) + _sessions(int_ses)))),
                lab_ids=tuple(re.findall(r"\d+", labs)),
            )
        elif line.startswith("  rdss: ") and last is not None:
            last.raw_files = len([p for p in line[len("  rdss: ") :].split(", ") if p.strip()])
        elif (match := test.match(line)) and match.group(1) in rows:
            rows[match.group(1)].test_files = int(match.group(2))
    return list(rows.values())


def parse_status(text: str) -> Coverage:
    """Group the subjects printed by status_subjects.py into done / waiting / empty."""
    groups: dict[str, list[str]] = {"done": [], "waiting": [], "empty": []}
    for row in parse_subjects(text):
        key = "done" if row.has_ggir else "waiting" if row.csv_files else "empty"
        groups[key].append(row.subject)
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
