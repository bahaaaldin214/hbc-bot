"""Lanes (bot side) and stage locks (wrapper side)."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hbc_bot import lanes
from hbc_bot.jobs import JobManager, JobStatus
from hbc_bot.lanes import JobRule, Lane


@pytest.mark.parametrize(
    "rule, argv, lane",
    [
        (JobRule(), [], Lane.QUEUED),
        (JobRule(Lane.STAGED, light_when=("--dry-run",)), [], Lane.STAGED),
        (JobRule(Lane.STAGED, light_when=("--dry-run",)), ["--dry-run"], Lane.LIGHT),
        (JobRule(light_unless=("--apply",)), ["--study", "int"], Lane.LIGHT),
        (JobRule(light_unless=("--apply",)), ["--apply"], Lane.QUEUED),
    ],
)
def test_lane_for(rule, argv, lane):
    """Dry runs are light; real runs keep their lane."""
    assert rule.lane_for(argv) is lane


def test_broken_job_toml_stays_queued(tmp_path):
    """A bad rule never makes a command less cautious."""
    (tmp_path / "job.toml").write_text('lane = "turbo"\n')
    rule, error = lanes.load_rule(tmp_path)
    assert rule.lane is Lane.QUEUED and error


def test_light_and_other_groups_do_not_wait(tmp_path):
    """A long queued job blocks only its own group."""

    async def scenario():
        jobs = JobManager(tmp_path / "db", tmp_path / "logs")
        sleep = [sys.executable, "-c", "import time; time.sleep(30)"]
        quick = [sys.executable, "-c", "print('ok')"]
        long = jobs.submit("p", "ggir", "", sleep, 1, "t", group="ggir")
        behind = jobs.submit("p", "ggir", "", quick, 1, "t", group="ggir")
        light = jobs.submit("p", "status", "", quick, 1, "t", lane=Lane.LIGHT)
        other = jobs.submit("p", "stage", "", quick, 1, "t", group="stage")
        await asyncio.wait_for(asyncio.gather(jobs.wait(light.id), jobs.wait(other.id)), 20)
        assert light.status == other.status == JobStatus.SUCCEEDED.value
        assert long.status == JobStatus.RUNNING.value
        assert behind.status == JobStatus.QUEUED.value
        await jobs.shutdown()

    asyncio.run(scenario())


def _stage(tmp_path: Path, name: str, *locks: str, seconds: float = 0.0) -> subprocess.Popen:
    """Start stage.py around a command that logs when it starts and ends."""
    script = Path(__file__).resolve().parents[1] / "src" / "hbc_bot" / "stage.py"
    body = (
        "import sys,time;"
        f"f=open(r'{tmp_path / 'events'}','a');"
        f"f.write('start {name}\\n');f.flush();time.sleep({seconds});f.write('end {name}\\n')"
    )
    env = {**os.environ, "BAHAA_LOCK_DIR": str(tmp_path / "locks"), "BAHAA_STAGE_POLL": "0.05"}
    return subprocess.Popen(
        [sys.executable, str(script), *locks, "--", sys.executable, "-c", body],
        env=env, stdout=subprocess.PIPE, text=True,
    )


def _wait_for(tmp_path: Path, line: str) -> None:
    """Block until the event file contains ``line``."""
    deadline = time.time() + 20
    path = tmp_path / "events"
    while not (path.exists() and line in path.read_text()):
        assert time.time() < deadline, f"never saw {line}"
        time.sleep(0.02)


def _run_pair(tmp_path, first, second):
    """Start ``first`` (long), then ``second``; return the event order and second's output."""
    a = _stage(tmp_path, "a", *first, seconds=1.5)
    _wait_for(tmp_path, "start a")
    b = _stage(tmp_path, "b", *second)
    out = b.communicate(timeout=30)[0]
    a.communicate(timeout=30)
    assert a.returncode == 0 and b.returncode == 0
    return (tmp_path / "events").read_text().splitlines(), out


@pytest.mark.parametrize(
    "first, second, overlaps",
    [
        (["compute"], ["io"], True),  # next stage free: pipeline advances
        (["compute"], ["compute"], False),  # one job per stage
        (["compute", "-r", "d"], ["io", "-r", "d"], True),  # readers share
        (["compute", "-r", "d"], ["io", "-w", "d"], False),  # writer waits for reader
        (["io", "-w", "d"], ["compute", "-r", "d"], False),  # reader waits for writer
    ],
)
def test_stage_locks(tmp_path, first, second, overlaps):
    """Overlap exactly when neither the stage nor the data conflicts."""
    events, out = _run_pair(tmp_path, first, second)
    assert (events.index("start b") < events.index("end a")) is overlaps
    assert ("::stage waiting" in out) is not overlaps


def test_stage_passes_exit_code(tmp_path):
    """Failures still fail the wrapper."""
    script = Path(__file__).resolve().parents[1] / "src" / "hbc_bot" / "stage.py"
    code = subprocess.call(
        [sys.executable, str(script), "io", "--", sys.executable, "-c", "raise SystemExit(3)"],
        env={**os.environ, "BAHAA_LOCK_DIR": str(tmp_path)},
    )
    assert code == 3


def test_report_files_are_attached(make_cfg, tmp_path):
    """A "::file" PDF is posted even with log tails off; other paths are ignored."""
    from types import SimpleNamespace

    from hbc_bot.commands._launch import _attachments

    pdf = tmp_path / "Lab1_BOOST8094_ActivityReport.pdf"
    pdf.write_bytes(b"%PDF")

    async def scenario():
        jobs = JobManager(tmp_path / "db", tmp_path / "logs")
        script = f"print(r'::file {pdf}'); print('::file /etc/passwd'); print('::stage running report')"
        job = jobs.submit("p", "debrief", "", [sys.executable, "-c", script], 1, "t")
        await jobs.wait(job.id)
        await jobs.shutdown()
        return job

    job = asyncio.run(scenario())
    assert job.files == [str(pdf)] and job.stage == "running report"
    bot = SimpleNamespace(cfg=make_cfg(show_log_tail=False))
    assert [f.filename for f in _attachments(bot, job)] == [pdf.name]


def test_output_is_markdown_in_the_embed():
    """Tool output renders as markdown (no code fence) and keeps the newest text."""
    from hbc_bot.jobs import Job
    from hbc_bot.ui import embeds

    job = Job(1, "p", "c", "", 1, "t")
    job.tail.extend(["old " + "x" * 5000, "# Summary", "**done**"])
    text = embeds.job_embed(job).description
    assert "```" not in text and "**Summary**\n**done**" in text
    assert len(text) <= 4096
