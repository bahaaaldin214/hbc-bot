"""Job -> Discord embed."""
from __future__ import annotations

import discord

from ..coverage import Coverage, stacked_bar
from ..jobs import Job, JobStatus


def _style_for(status: str) -> tuple[str, discord.Color]:
    """Map a job status string to (label, embed color)."""
    try:
        kind = JobStatus(status)
    except ValueError:
        return (status, discord.Color.light_grey())
    if kind is JobStatus.QUEUED:
        return ("⏳ Queued", discord.Color.light_grey())
    if kind is JobStatus.RUNNING:
        return ("🔄 Running", discord.Color.blurple())
    if kind is JobStatus.SUCCEEDED:
        return ("✅ Succeeded", discord.Color.green())
    if kind is JobStatus.FAILED:
        return ("❌ Failed", discord.Color.red())
    if kind is JobStatus.CANCELLED:
        return ("🛑 Cancelled", discord.Color.orange())
    if kind is JobStatus.TIMEOUT:
        return ("⌛ Timed out", discord.Color.orange())
    if kind is JobStatus.INTERRUPTED:
        return ("⚠️ Interrupted (bot restarted)", discord.Color.orange())
    return (status, discord.Color.light_grey())


def bar(percent: float, width: int = 20) -> str:
    """Render a text progress bar for embed descriptions."""
    filled = round(width * percent / 100)
    return "█" * filled + "░" * (width - filled) + f" {percent:.0f}%"


def _duration(seconds: float) -> str:
    """Format a duration as h/m/s for embed fields."""
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m {s}s" if h else f"{m}m {s}s" if m else f"{s}s"


def _output(lines, limit: int = 3400) -> str:
    """Recent tool output as live markdown, dropping the oldest text when too long."""
    text = "\n".join(lines)
    if len(text) > limit:
        text = "…" + text[-limit:]
    return _discord_md(text, limit + 200)


def job_embed(job: Job, show_tail: bool = True) -> discord.Embed:
    """Build the live/status embed for one job."""
    label, color = _style_for(job.status)
    embed = discord.Embed(title=f"Job #{job.id} · {job.tool} {job.command}", color=color)
    embed.add_field(name="Status", value=label)
    embed.add_field(name="Requested by", value=f"<@{job.user_id}>")

    if job.started_at and job.ended_at:
        embed.add_field(name="Duration", value=_duration(job.ended_at - job.started_at))
    elif job.started_at:
        # Discord relative timestamp: shows "x minutes ago" in the client.
        embed.add_field(name="Started", value=f"<t:{int(job.started_at)}:R>")
    if job.returncode:
        # Only worth showing when something went wrong; "0" means nothing to readers.
        embed.add_field(name="Exit code", value=str(job.returncode))

    lines = [f"`{job.title[:200]}`"]
    if job.summary:
        # Plain-language result replaces the raw output (still in the job log).
        lines.append("")
        lines.append(_discord_md("\n".join(job.summary), 3600))
        embed.description = "\n".join(lines)
        return embed
    if job.status == JobStatus.SUCCEEDED.value:
        lines.append(bar(100))
    elif job.progress is not None:
        lines.append(bar(job.progress.percent))
        if job.progress.message:
            lines.append(job.progress.message[:200])
    if job.stage and not job.finished:
        icon = "⏳" if job.stage.startswith("waiting") else "⚙️"
        lines.append(f"{icon} Stage: {job.stage[:200]}")
    if show_tail and job.tail:
        lines.append("")
        lines.append(_output(job.tail))
    embed.description = "\n".join(lines)
    return embed


def reload_embed(done: int, detail: str = "", failed: bool = False, queued: str = "") -> discord.Embed:
    """Update checklist: ``done`` steps finished, the next one running (or failed)."""
    steps = ("Pull, install and check new code", "Restart", "Back online")
    rows = []
    for index, step in enumerate(steps):
        if index < done:
            icon = "✅"
        elif index == done:
            icon = "❌" if failed else "🔄"
        else:
            icon = "⏳"
        rows.append(f"{icon} {step}")
    if failed:
        color = discord.Color.red()
    elif done >= len(steps):
        color = discord.Color.green()
    else:
        color = discord.Color.blurple()
    embed = discord.Embed(title="Bot update", color=color, description="\n".join(rows))
    if detail:
        embed.add_field(name="Details", value=detail[-1024:], inline=False)
    if queued:
        embed.add_field(name="Jobs", value=queued[:1024], inline=False)
    return embed


def _id_line(label: str, ids: tuple[str, ...], limit: int = 40) -> str:
    """Label plus subject IDs, cut off so a field stays within Discord's limit."""
    more = f" … +{len(ids) - limit} more" if len(ids) > limit else ""
    return f"{label}: {', '.join(ids[:limit])}{more}"


def coverage_embed(results: list[tuple[str, int, Coverage | None]]) -> discord.Embed:
    """One block per study: (title, job id, coverage or None if the status job failed)."""
    if any(cov is None for _, _, cov in results):
        color = discord.Color.red()
    elif any(cov.waiting for _, _, cov in results):
        color = discord.Color.gold()
    else:
        color = discord.Color.green()
    embed = discord.Embed(title="Pipeline progress · GGIR coverage", color=color)
    for title, job_id, cov in results:
        if cov is None:
            value = f"❌ Status check failed. See `/jobs show {job_id}`."
        elif not cov.total:
            value = f"No subjects reported (`/jobs show {job_id}`)."
        else:
            lines = [
                stacked_bar(cov),
                f"`{bar(cov.percent)}`",
                f"🟩 {len(cov.done)} done · 🟨 {len(cov.waiting)} waiting · ⬜ {len(cov.empty)} no CSV",
            ]
            if cov.waiting:
                lines.append(_id_line("Waiting for GGIR", cov.waiting))
            if cov.empty:
                lines.append(_id_line("No accel CSV", cov.empty, 20))
            value = "\n".join(lines)
        embed.add_field(name=title, value=value[:1024], inline=False)
    embed.set_footer(text="Done = GGIR output exists (not checked per session or date). 9000s not included.")
    return embed


def _stage_note(job: Job) -> str:
    """Short pipeline stage suffix for the job list."""
    return f" ({job.stage[:40]})" if job.stage and not job.finished else ""


def job_list_embed(items: list[Job]) -> discord.Embed:
    """Build a compact list embed of recent jobs."""
    embed = discord.Embed(title="Recent jobs", color=discord.Color.blurple())
    if not items:
        embed.description = "No jobs yet."
        return embed
    rows = []
    for job in items:
        label = _style_for(job.status)[0]
        rows.append(
            f"**#{job.id}** {label}{_stage_note(job)} · `{job.title[:60]}` · {job.user_name} · "
            f"<t:{int(job.created_at)}:R>"
        )
    embed.description = "\n".join(rows)
    return embed


def _discord_md(text: str, limit: int = 3900) -> str:
    """Lightly adapt Markdown so Discord embed formatting actually renders.

    Embeds honor **bold**, *italic*, ``code``, fences, and lists — but ATATX
    headings (``#``) stay literal, so turn those into bold lines.
    """
    lines: list[str] = []
    for line in (text or "No help text.").replace("\r\n", "\n").splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            # "# Title" / "## Title" → **Title** (Discord has no heading styles).
            lines.append(f"**{stripped.lstrip('#').strip()}**")
        else:
            lines.append(line)
    out = "\n".join(lines).strip() or "No help text."
    if len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


def help_embed(title: str, text: str) -> discord.Embed:
    """Render HELP.md (or similar) as a Discord embed with live markdown."""
    return discord.Embed(
        title=title,
        description=_discord_md(text),
        color=discord.Color.blurple(),
    )
