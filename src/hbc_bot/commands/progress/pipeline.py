"""GGIR coverage per study, drawn from ``pipeline ggir-status``."""
from __future__ import annotations

import asyncio
import shlex
from pathlib import Path

import discord

from ... import coverage, toolargs
from ...jobs import JobStatus
from ...lanes import Lane
from ...ui import embeds
from .._common import autocomplete_choices, command_error, deny, visible_tools


def option_help() -> dict[str, str]:
    """Slash option descriptions for /progress pipeline."""
    return {"study": "int (8000s), obs (7000s) or all (default)"}


async def autocomplete_study(bot, interaction: discord.Interaction, current: str):
    """Offer the three study choices."""
    return autocomplete_choices(("all", "int", "obs"), current)


async def _study(bot, user, tool: str, command, title: str, band: str):
    """Run ggir-status for one ID band; return (title, job id, coverage or None)."""
    argv = toolargs.to_argv(command.schema, toolargs.validate(command.schema, {"band": band}))
    full = [bot.cfg.bash, str(bot.cfg.launcher), tool, command.name, *argv]
    # Read-only, so it always takes the light lane and never waits behind heavy work.
    job = bot.jobs.submit(
        tool, command.name, shlex.join(argv), full, user.id, user.display_name, lane=Lane.LIGHT
    )
    await bot.jobs.wait(job.id)
    if job.status != JobStatus.SUCCEEDED.value:
        return title, job.id, None
    log = await asyncio.to_thread(Path(job.log_path).read_text, encoding="utf-8", errors="replace")
    return title, job.id, coverage.parse_status(log)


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
    ephemeral = bot.cfg.ephemeral_for(interaction.channel_id, interaction.guild_id)
    await interaction.response.defer(ephemeral=ephemeral, thinking=True)
    command = spec.commands["ggir-status"]
    results = await asyncio.gather(
        *(_study(bot, interaction.user, spec.name, command, *bands[key]) for key in wanted)
    )
    await interaction.followup.send(embed=embeds.coverage_embed(results), ephemeral=ephemeral)
