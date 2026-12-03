"""Pull the latest bot code and restart."""
from __future__ import annotations

import discord

from ... import selfupdate
from ...lanes import Lane
from ...ui import embeds
from .._common import deny


def option_help() -> dict[str, str]:
    """Slash option descriptions for /admin reload."""
    return {"force": "Restart even if jobs are running (they are cancelled)"}


def _heavy(bot) -> list[int]:
    """IDs of active jobs worth protecting from a restart (light ones can simply be rerun)."""
    return [job_id for job_id, job in bot.jobs.active.items() if job.lane != Lane.LIGHT.value]


def _job_lines(bot) -> str:
    """What a restart would interrupt."""
    return "\n".join(f"#{job_id} {job.title[:60]} ({job.status})" for job_id, job in bot.jobs.active.items())


async def main(bot, interaction: discord.Interaction, force: bool = False) -> None:
    """Pull the latest bot code from GitHub and restart."""
    blocking = _heavy(bot)
    if blocking and not force:
        ids = ", ".join(f"#{job_id}" for job_id in blocking)
        await deny(interaction, f"Jobs still running ({ids}). Wait, or use `force: True`.")
        return
    ephemeral = bot.cfg.ephemeral_for(interaction.channel_id, interaction.guild_id)
    # git + pip take far longer than Discord's 3 s reply window.
    await interaction.response.defer(ephemeral=ephemeral, thinking=True)

    async def show(done: int, detail: str = "", failed: bool = False):
        """Redraw the one reply that tracks this update."""
        return await interaction.edit_original_response(
            embed=embeds.reload_embed(done, detail, failed, _job_lines(bot))
        )

    await show(0)
    ok, message = await selfupdate.update(bot.cfg.bash)
    if not ok:
        # Failure output names server paths: keep it private.
        await show(0, "Not restarting.", failed=True)
        await interaction.followup.send(f"```\n{message[-1900:]}\n```", ephemeral=True)
        return
    # A job may have started during the pull.
    if _heavy(bot) and not force:
        await show(1, f"{message[:900]}\nA job started meanwhile; run again to restart.", failed=True)
        return
    reply = await show(1, message)
    running = list(bot.jobs.active)
    for job_id in running:
        bot.jobs.cancel(job_id)
    for job_id in running:
        await bot.jobs.wait(job_id)
    # The new process edits this same reply once it is connected.
    selfupdate.save_notice(
        bot.cfg.data_dir,
        {
            "application_id": interaction.application_id,
            "token": interaction.token,
            "message_id": reply.id,
            "detail": message[:900],
        },
    )
    selfupdate.spawn_restart(bot.cfg.bash)
