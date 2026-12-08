"""/progress pipeline: parsing the status output and drawing it."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from hbc_bot import coverage
from hbc_bot.commands.progress import pipeline
from hbc_bot.ui import embeds


def _row(sid: str, csv: int, ggir: bool) -> str:
    """One subject line in the format status_subjects.py prints."""
    return (
        f"{sid} band=BOOST_INT obs_csv=0 int_csv={csv} obs_ggir=False int_ggir={ggir} "
        "obs_ses=- int_ses=- manifest_n=0 labs=-"
    )


def test_parse_status():
    """Rows are grouped; headers and summaries are ignored."""
    text = "\n".join(
        ["system=x", "---", _row("8001", 2, True), _row("8002", 1, False), _row("8003", 0, False),
         "  rdss: a", "staged_but_no_ggir=['8002']"]
    )
    cov = coverage.parse_status(text)
    assert (cov.done, cov.waiting, cov.empty) == (("8001",), ("8002",), ("8003",))
    assert cov.percent == 50


@pytest.mark.parametrize("done, waiting, empty", [(0, 0, 0), (200, 1, 0), (1, 1, 1), (7, 0, 90)])
def test_stacked_bar(done, waiting, empty):
    """The bar keeps its width and never hides a non-empty group."""
    cov = coverage.Coverage(("a",) * done, ("b",) * waiting, ("c",) * empty)
    bar = coverage.stacked_bar(cov)
    assert len(bar) == 12
    assert ("🟨" in bar) is bool(waiting)


def test_embed_fits_discord_limits():
    """Hundreds of subjects still fit in a field; a failed study is flagged."""
    ids = tuple(str(7000 + i) for i in range(300))
    embed = embeds.coverage_embed([("A", 1, coverage.Coverage(ids, ids, ids)), ("B", 2, None)])
    assert all(len(f.value) <= 1024 for f in embed.fields)
    assert "failed" in embed.fields[1].value


def test_rejects_unknown_study():
    """Anything but int/obs/all is refused before a job starts."""
    bot = SimpleNamespace(jobs=MagicMock())
    interaction = MagicMock()
    interaction.response.send_message = AsyncMock()
    asyncio.run(pipeline.main(bot, interaction, "nope"))
    bot.jobs.submit.assert_not_called()


def test_ggir_status_summary_is_plain_language():
    """The embed summary names each participant's state without paths or flags."""
    from hbc_bot import summaries

    text = "\n".join([
        "system=vosslnxft", "INT_DIR=/mnt/x", "---",
        "8901 band=BOOST_INT obs_csv=0 int_csv=4 obs_ggir=False int_ggir=False obs_ses=- "
        "int_ses=['ses-1', 'ses-2', 'ses-3', 'ses-4'] manifest_n=4 labs=['1901']",
        "  rdss: 1901 (2025-12-06)RAW.csv, 1901 (2026-04-23)RAW.csv",
        "8902 band=BOOST_INT obs_csv=0 int_csv=3 obs_ggir=False int_ggir=True obs_ses=- "
        "int_ses=['ses-1', 'ses-2', 'ses-3'] manifest_n=3 labs=['1902']",
        "8903 band=BOOST_INT obs_csv=0 int_csv=0 obs_ggir=False int_ggir=False obs_ses=- "
        "int_ses=- manifest_n=0 labs=-",
        "---", "also vosslnx OBS_DIR=/mnt/y",
        "8901 obs-test csv=0 ses=-", "---", "staged_but_no_ggir=['8901']",
    ])
    lines = summaries.summarize("pipeline", "ggir-status", text)
    body = "\n".join(lines)
    assert lines[0].startswith("**1 of 3 done**")
    assert "**8902** (Intervention): ✅" in body and "3 visits (1, 2, 3)" in body
    assert "**8901** (Intervention): 🟨" in body
    assert "**8903** (Intervention): ⬜ Not in the pipeline's participant list" in body
    assert "/mnt" not in body and "obs_csv" not in body
    assert summaries.summarize("pipeline", "other", text) == []
