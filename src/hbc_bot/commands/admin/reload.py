"""Pull the latest bot code and restart."""
from __future__ import annotations

import discord

from ... import selfupdate
from .._common import deny


def option_help() -> dict[str, str]:
    """Slash option descriptions for /admin reload."""
    return {"force": "Restart even if jobs are running (they are cancelled)"}


async def main(bot, interaction: discord.Interaction, force: bool = False) -> None:
    """Pull the latest bot code from GitHub and restart."""
    if bot.jobs.active and not force:
        ids = ", ".join(f"#{job_id}" for job_id in bot.jobs.active)
        await deny(interaction, f"Jobs still running ({ids}). Wait, or use `force: True`.")
        return
    ephemeral = bot.cfg.ephemeral_for(interaction.channel_id, interaction.guild_id)
    # git + pip take far longer than Discord's 3 s reply window.
    await interaction.response.defer(ephemeral=ephemeral, thinking=True)
    ok, message = await selfupdate.update(bot.cfg.bash)
    if not ok:
        # Failure output names server paths: keep it private.
        await interaction.followup.send(
            f"Not restarting.\n```\n{message[-1700:]}\n```", ephemeral=True
        )
        return
    # A job may have started during the pull.
    if bot.jobs.active and not force:
        await interaction.followup.send(
            f"{message[:1500]}\nA job started meanwhile; run again to restart.",
            ephemeral=ephemeral,
        )
        return
    await interaction.followup.send(
        f"{message[:1800]}\nRestarting now; back in about 15 s.", ephemeral=ephemeral
    )
    running = list(bot.jobs.active)
    for job_id in running:
        bot.jobs.cancel(job_id)
    for job_id in running:
        await bot.jobs.wait(job_id)
    selfupdate.spawn_restart(bot.cfg.bash)
