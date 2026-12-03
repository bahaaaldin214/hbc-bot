"""GGIR coverage per study, drawn from ``pipeline ggir-status``."""
from __future__ import annotations

import shlex
from pathlib import Path

import discord

from ... import coverage, toolargs
from ...jobs import JobStatus
from ...ui import embeds
from .._common import autocomplete_choices, command_error, deny, visible_tools


def option_help() -> dict[str, str]:
    """Slash option descriptions for /progress pipeline."""
    return {"study": "int (8000s), obs (7000s) or all (default)"}


async def autocomplete_study(bot, interaction: discord.Interaction, current: str):
    """Offer the three study choices."""
    return autocomplete_choices(("all", "int", "obs"), current)


async def main(bot, interaction: discord.Interaction, study: str = "all") -> None:
    """Show how many staged subjects have GGIR output."""
    bands = {"int": ("INT (8000s)", "8000"), "obs": ("OBS / OO (7000s)", "7000")}
    wanted = list(bands) if study == "all" else [study]
    if any(key not in bands for key in wanted):
        await deny(interaction, "`study` must be `int`, `obs` or `all`.")
        return
    spec = visible_tools(bot, interaction).get("pipeline")
    error = bot.policy.tool_denial(interaction, spec) or command_error(spec, "ggir-status")
    if error is not None:
        await deny(interaction, error)
        return
    # Jobs of one tool run one at a time: waiting behind a long run would outlive the reply token.
    busy = [job for job in bot.jobs.active.values() if job.tool == spec.name]
    ephemeral = bot.cfg.ephemeral_for(interaction.channel_id, interaction.guild_id)
    if busy:
        await interaction.response.send_message(
            "A pipeline job is running; coverage is available when it finishes.",
            embed=embeds.job_embed(busy[0], bot.cfg.show_log_tail),
            ephemeral=ephemeral,
        )
        return
    await interaction.response.defer(ephemeral=ephemeral, thinking=True)
    schema = spec.commands["ggir-status"].schema
    results = []
    for key in wanted:
        title, band = bands[key]
        argv = toolargs.to_argv(schema, toolargs.validate(schema, {"band": band}))
        full = [bot.cfg.bash, str(bot.cfg.launcher), spec.name, "ggir-status", *argv]
        user = interaction.user
        job = bot.jobs.submit(
            spec.name, "ggir-status", shlex.join(argv), full, user.id, user.display_name
        )
        await bot.jobs.wait(job.id)
        found = None
        if job.status == JobStatus.SUCCEEDED.value:
            log = Path(job.log_path).read_text(encoding="utf-8", errors="replace")
            found = coverage.parse_status(log)
        results.append((title, job.id, found))
    await interaction.followup.send(embed=embeds.coverage_embed(results), ephemeral=ephemeral)
