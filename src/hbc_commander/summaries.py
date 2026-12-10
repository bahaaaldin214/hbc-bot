"""Plain-language job summaries for the Discord embed (no discord imports).

The raw tool output stays in the job log; the embed shows these lines instead
when a command has a summarizer here.
"""
from __future__ import annotations

from .coverage import SubjectStatus, parse_subjects


def _visits(sessions: tuple[str, ...]) -> str:
    """'3 visits (1, 2, 3)' from ('ses-1', 'ses-2', 'ses-3')."""
    numbers = ", ".join(s.replace("ses-", "") for s in sessions)
    noun = "visit" if len(sessions) == 1 else "visits"
    return f"{len(sessions)} {noun} ({numbers})" if sessions else "no visits"


def _subject_line(row: SubjectStatus) -> str:
    """One participant as a short sentence a non-engineer can act on."""
    head = f"**{row.subject}** ({row.study})"
    if row.has_ggir:
        body = f"✅ Done: activity results exist. Data for {_visits(row.sessions)}."
    elif row.csv_files:
        body = f"🟨 Waiting: data for {_visits(row.sessions)} is ready, activity results not made yet."
    elif row.raw_files:
        body = (
            f"⬜ Not ready: {row.raw_files} watch download(s) found in the lab archive, "
            "not yet prepared for processing."
        )
    elif row.lab_ids:
        body = f"⬜ No watch downloads in the lab archive yet (lab ID {', '.join(row.lab_ids)})."
    else:
        body = (
            "⬜ Not in the pipeline's participant list (no lab ID), so it can't look for "
            "watch downloads. Check REDCap for its lab ID; the list may need a refresh."
        )
    lines = [f"{head}: {body}"]
    if row.test_files:
        lines.append(f"  · Also {row.test_files} file(s) in the observational test folder.")
    return "\n".join(lines)


def ggir_status(text: str) -> list[str]:
    """Summarize ``pipeline ggir-status`` output, one line per participant."""
    rows = parse_subjects(text)
    if not rows:
        return []
    done = sum(r.has_ggir for r in rows)
    waiting = sum(1 for r in rows if not r.has_ggir and r.csv_files)
    lines = [f"**{done} of {len(rows)} done** · {waiting} waiting for processing", ""]
    lines += [_subject_line(r) for r in rows]
    lines += ["", "-# Done = at least one visit processed (not checked visit by visit)."]
    return lines


def summarize(tool: str, command: str, text: str) -> list[str]:
    """Return summary lines for a finished job, or [] to fall back to raw output."""
    if (tool, command) == ("pipeline", "ggir-status"):
        return ggir_status(text)
    return []
