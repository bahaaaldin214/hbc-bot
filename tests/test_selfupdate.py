"""Health check decisions, heartbeat and the /admin reload flow."""
from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from hbc_bot import config, selfupdate
from hbc_bot.commands import reload as tools_reload
from hbc_bot.commands.admin import reload


def _healthcheck():
    """Load deploy/healthcheck.py (not part of the package)."""
    path = Path(__file__).resolve().parents[1] / "deploy" / "healthcheck.py"
    spec = importlib.util.spec_from_file_location("healthcheck", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "pid, started, beat, restart",
    [
        (None, 0, None, True),
        (5, 990, None, False),  # just started, not connected yet
        (5, 0, None, True),  # never connected
        (5, 0, (5, 990), False),
        (5, 0, (5, 100), True),  # hung
        (5, 990, (4, 100), False),  # beat left by the previous process
    ],
)
def test_diagnose(pid, started, beat, restart):
    """Restart only for a dead or silent process."""
    assert (_healthcheck().diagnose(pid, started, beat, 1000, 600) is not None) is restart


def test_beat_roundtrip(tmp_path):
    """The health check reads what the bot writes."""
    selfupdate.write_beat(tmp_path)
    assert _healthcheck().read_beat(tmp_path / "heartbeat")[0] == os.getpid()


def _setup(make_cfg, monkeypatch, *, ok=True, active=()):
    """Fake bot and interaction with update/restart stubbed out."""
    spawned: list[str] = []
    monkeypatch.setattr(selfupdate, "update", AsyncMock(return_value=(ok, "msg")))
    monkeypatch.setattr(selfupdate, "spawn_restart", spawned.append)
    jobs = SimpleNamespace(active={i: SimpleNamespace(lane="queued", title="p ggir", status="running") for i in active}, cancel=MagicMock(), wait=AsyncMock())
    bot = SimpleNamespace(cfg=make_cfg(), jobs=jobs)
    interaction = MagicMock()
    interaction.guild_id = 1
    interaction.channel_id = 222
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    interaction.application_id = 42
    interaction.token = "tok"
    interaction.edit_original_response = AsyncMock(return_value=SimpleNamespace(id=900))
    return bot, interaction, spawned


@pytest.mark.parametrize(
    "ok, active, force, restarts",
    [(True, (), False, 1), (False, (), False, 0), (True, (3,), False, 0), (True, (3,), True, 1)],
)
def test_reload(make_cfg, monkeypatch, ok, active, force, restarts):
    """Restart only after a good update, and never over running jobs unless forced."""
    bot, interaction, spawned = _setup(make_cfg, monkeypatch, ok=ok, active=active)
    asyncio.run(reload.main(bot, interaction, force))
    assert len(spawned) == restarts
    assert bot.jobs.cancel.call_count == (len(active) if force else 0)


@pytest.mark.parametrize(
    "value, expected",
    [("", None), ("host:8888", "http://host:8888"), ("http://host:8888/", "http://host:8888/")],
)
def test_proxy_url(monkeypatch, value, expected):
    """A proxy without a scheme still becomes a usable URL."""
    monkeypatch.delenv("HBC_PROXY", raising=False)
    monkeypatch.setenv("https_proxy", value)
    assert config._proxy_url() == expected


def test_find_extras(tmp_path):
    """Only other bot processes started from this clone are reported."""
    repo, other, proc = tmp_path / "repo", tmp_path / "other", tmp_path / "proc"
    repo.mkdir()
    other.mkdir()
    for pid, argv, cwd in [
        (10, "python\0-m\0hbc_bot\0", repo),  # the service
        (11, "python\0-m\0hbc_bot\0", repo),  # extra copy
        (12, "python\0-m\0hbc_bot\0", other),  # someone else's clone
        (13, "bash\0-c\0echo hbc_bot\0", repo),
    ]:
        entry = proc / str(pid)
        entry.mkdir(parents=True)
        (entry / "cmdline").write_bytes(argv.encode())
        (entry / "cwd").symlink_to(cwd, target_is_directory=True)
    assert _healthcheck().find_extras(repo, 10, proc) == [11]


def test_reload_tools_reports_waiting_code(make_cfg, monkeypatch):
    """/reload re-registers commands and points at /admin reload when GitHub is ahead."""
    monkeypatch.setattr(selfupdate, "pending", AsyncMock(return_value="abc123 new thing"))
    bot, interaction, _ = _setup(make_cfg, monkeypatch)
    bot.policy = MagicMock()
    bot.registry = MagicMock(scan=MagicMock(return_value=0), visible=MagicMock(return_value={}))
    bot.registry.problems.return_value = []
    bot.tree = SimpleNamespace(walk_commands=lambda: [SimpleNamespace(qualified_name="admin reload")])
    bot.sync_commands = AsyncMock()
    asyncio.run(tools_reload.main(bot, interaction))
    text = interaction.followup.send.await_args.args[0]
    bot.sync_commands.assert_awaited_once()
    assert "/admin reload" in text and "abc123" in text


def test_reload_message_is_finished_after_restart(make_cfg, monkeypatch, tmp_path):
    """The saved reply is edited once by the new process."""
    from hbc_bot.__main__ import HBCBot

    bot, interaction, _ = _setup(make_cfg, monkeypatch)
    asyncio.run(reload.main(bot, interaction, False))
    webhook = MagicMock(edit_message=AsyncMock())
    partial = MagicMock(return_value=webhook)
    monkeypatch.setattr("discord.Webhook.partial", partial)
    monkeypatch.setattr("hbc_bot.__main__.current_commit", AsyncMock(return_value="abc new"))
    fresh = SimpleNamespace(cfg=bot.cfg, http=SimpleNamespace(proxy="http://p:1", proxy_auth=None))
    asyncio.run(HBCBot.finish_reload(fresh))
    asyncio.run(HBCBot.finish_reload(fresh))
    assert webhook.edit_message.await_count == 1 and webhook.proxy == "http://p:1"
    assert webhook.edit_message.await_args.args[0] == 900
    embed = webhook.edit_message.await_args.kwargs["embed"]
    assert embed.description.count("✅") == 3


def test_stale_notice_is_dropped(tmp_path):
    """Discord reply tokens expire after 15 minutes."""
    selfupdate.save_notice(tmp_path, {"token": "t"})
    assert selfupdate.take_notice(tmp_path, max_age_s=-1) is None
    assert not (tmp_path / "reload-notice.json").exists()
