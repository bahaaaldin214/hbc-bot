"""Commander API + CLI against a throwaway tools tree (real subprocesses, no Discord)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hbc_commander.api import Commander, CommanderError
from hbc_commander.config import CommanderConfig
from hbc_commander.jobs import JobManager

KEYS = {
    "id", "tool", "command", "args", "requester", "user_id", "status", "returncode",
    "created_at", "started_at", "ended_at", "log_path", "lane", "group", "owner_pid",
    "pgid", "host", "cancel_requested",
}

ARGS_TOML = """
[[arg]]
name = "mode"
kind = "select"
default = "dry"

  [[arg.choice]]
  value = "dry"
  argv = []

  [[arg.choice]]
  value = "apply"
  argv = ["--apply"]

[[arg]]
name = "nap"
kind = "string"
flag = "--nap"
pattern = '\\d{1,3}'

[[arg]]
name = "confirm"
kind = "confirm"
label = "Really apply"
help = "Writes things."
danger = true
when = { mode = ["apply"] }
"""

RUN_SH = """#!/usr/bin/env bash
nap=0
while [ $# -gt 0 ]; do
  case "$1" in --nap) nap=$2; shift;; esac
  shift
done
echo "::stage warming"
echo "::progress 50 halfway"
echo "hello from fake"
if [ -n "$FAKE_PIDFILE" ]; then echo $$ > "$FAKE_PIDFILE"; fi
if [ "$nap" != 0 ]; then sleep "$nap"; fi
echo "::progress 100 done"
"""


@pytest.fixture
def tools(tmp_path: Path) -> Path:
    """Tools tree with a `fake go` command and a launcher script."""
    root = tmp_path / "tools"
    (root / "fake" / "go").mkdir(parents=True)
    (root / "bahaa").write_text(
        '#!/usr/bin/env bash\ntool=$1; cmd=$2; shift 2\n'
        'exec bash "$(dirname "$0")/$tool/$cmd/run.sh" "$@"\n'
    )
    (root / "fake" / "tool.sh").write_text("#!/usr/bin/env bash\n")
    (root / "fake" / "config.toml").write_text('[run]\nhost = "vosslink"\n[discord]\nguild = true\n')
    (root / "fake" / "go" / "args.toml").write_text(ARGS_TOML)
    (root / "fake" / "go" / "run.sh").write_text(RUN_SH)
    return root


@pytest.fixture
def env(tmp_path: Path) -> dict:
    """Environment for CLI subprocesses: fixed host, a fake token that must never leak."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("HBC_", "BAHAA_"))}
    clean.update(
        HBC_HOST="vosslink",
        HBC_BOT_ENV=str(tmp_path / "no.env"),
        DISCORD_TOKEN="fake-secret-token-123",
        FAKE_PIDFILE=str(tmp_path / "tool.pid"),
    )
    return clean


def cli(tools: Path, tmp_path: Path, env: dict, *args: str) -> tuple[int, object, str]:
    """Run `python -m hbc_commander --json ...`; returns (exit code, parsed json, raw stdout)."""
    proc = subprocess.run(
        [sys.executable, "-m", "hbc_commander", "--json", "--tools-dir", str(tools),
         "--data-dir", str(tmp_path / "data"), *args],
        capture_output=True, text=True, env=env, timeout=60,
    )
    assert "fake-secret-token-123" not in proc.stdout + proc.stderr
    return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip() else None), proc.stdout


def wait_for(tools, tmp_path, env, job_id: int, states: set[str], limit: float = 30) -> dict:
    """Poll `status` until the job reaches one of ``states``."""
    end = time.time() + limit
    while time.time() < end:
        _, info, _ = cli(tools, tmp_path, env, "status", str(job_id))
        if info["status"] in states:
            return info
        time.sleep(0.3)
    raise AssertionError(f"job {job_id} never reached {states}: {info}")


def _commander(tools: Path, tmp_path: Path, host: str = "vosslink") -> Commander:
    """In-process Commander on the throwaway tree."""
    cfg = CommanderConfig(
        tools_dir=tools, launcher=tools / "bahaa", bash="bash",
        data_dir=tmp_path / "data", host=host, job_timeout_s=None,
    )
    return Commander(cfg)


def test_list_and_describe_shape(tools: Path, tmp_path: Path) -> None:
    """list/describe return JSON-safe documents with the agreed keys."""
    com = _commander(tools, tmp_path)
    rows = com.list_commands()
    row = next(r for r in rows if r["tool"] == "fake")
    assert {"tool", "command", "summary", "runnable", "host", "lane", "needs_confirm", "schema_error"} <= set(row)
    assert row["needs_confirm"] is True and row["runnable"] is True
    info = com.describe("fake", "go")
    assert {"help", "light_when", "light_unless", "destructive", "args", "usage", "group"} <= set(info)
    assert info["needs_confirm"] is True and info["destructive"] is True
    arg = next(a for a in info["args"] if a["name"] == "mode")
    assert {"kind", "choices", "when", "danger", "pattern", "extensions", "default"} <= set(arg)
    json.dumps(rows)
    json.dumps(info)


def test_cli_list_describe(tools: Path, tmp_path: Path, env: dict) -> None:
    """CLI list/describe emit one JSON document and leak no environment."""
    code, rows, raw = cli(tools, tmp_path, env, "list")
    assert code == 0 and any(r["command"] == "go" for r in rows)
    assert raw.lstrip().startswith("[")
    code, info, _ = cli(tools, tmp_path, env, "describe", "fake", "go")
    assert code == 0 and info["destructive"] is True
    code, err, _ = cli(tools, tmp_path, env, "describe", "fake", "nope")
    assert code == 2 and err["error"] == "unknown_command"


def test_run_wait_status_tail(tools: Path, tmp_path: Path, env: dict) -> None:
    """A dry run succeeds, reports progress, and its log can be tailed."""
    code, done, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--set", "mode=dry", "--wait", "--as", "agent")
    assert code == 0 and done["status"] == "succeeded" and KEYS <= set(done)
    assert done["requester"] == "agent" and done["user_id"] == 0
    assert done["progress"]["percent"] == 100 and done["stage"] == "warming"
    code, info, _ = cli(tools, tmp_path, env, "status", str(done["id"]))
    assert info["status"] == "succeeded"
    code, tail, _ = cli(tools, tmp_path, env, "tail", str(done["id"]), "-n", "2")
    assert code == 0 and len(tail["lines"]) == 2 and tail["lines"][-1] == "::progress 100 done"


def test_raw_args_after_double_dash(tools: Path, tmp_path: Path, env: dict) -> None:
    """Raw tool argv goes through parse_argv; --set plus raw is refused."""
    code, done, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--wait", "--", "--nap", "0")
    assert code == 0 and done["args"] == "--nap 0"
    code, err, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--set", "mode=dry", "--", "--nap", "1")
    assert code == 2 and err["error"] == "invalid_args"


def test_confirm_gate(tools: Path, tmp_path: Path, env: dict) -> None:
    """Destructive runs need --confirm and create no job without it."""
    code, err, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--set", "mode=apply", "--wait")
    assert code == 3 and err["error"] == "confirm_required"
    assert err["confirm"]["danger"] is True and err["argv"] == ["--apply"]
    code, hist, _ = cli(tools, tmp_path, env, "history")
    assert hist == []
    code, done, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--set", "mode=apply", "--confirm", "--wait")
    assert code == 0 and done["status"] == "succeeded" and done["args"] == "--apply"


def test_invalid_args_and_wrong_host(tools: Path, tmp_path: Path, env: dict) -> None:
    """Bad values are invalid_args (exit 2); another host's tool is wrong_host."""
    code, err, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--set", "mode=bogus")
    assert code == 2 and err["error"] == "invalid_args" and err["problems"]
    code, err, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--set", "nap=abc")
    assert code == 2 and err["error"] == "invalid_args"
    com = _commander(tools, tmp_path, host="argon")
    with pytest.raises(CommanderError) as caught:
        com.run("fake", "go", {})
    assert caught.value.code == "wrong_host"
    code, hist, _ = cli(tools, tmp_path, env, "history")
    assert hist == []


def test_history_newest_first(tools: Path, tmp_path: Path, env: dict) -> None:
    """history lists newest first with the stable keys and honours --limit."""
    for _ in range(2):
        cli(tools, tmp_path, env, "run", "fake", "go", "--wait")
    code, hist, _ = cli(tools, tmp_path, env, "history", "--limit", "5")
    assert [h["id"] for h in hist] == [2, 1] and KEYS <= set(hist[0])
    code, hist, _ = cli(tools, tmp_path, env, "history", "--limit", "1")
    assert len(hist) == 1


def _alive_group(pgid: int) -> bool:
    """True while some process of the group exists."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


def test_cancel_from_second_process(tools: Path, tmp_path: Path, env: dict) -> None:
    """A job started by one CLI call is cancelled by another; the tool group dies."""
    code, started, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--set", "nap=60")
    assert code == 0
    job_id = started["id"]
    info = wait_for(tools, tmp_path, env, job_id, {"running"})
    pgid = info["pgid"]
    assert pgid and _alive_group(pgid)
    code, result, _ = cli(tools, tmp_path, env, "cancel", str(job_id))
    assert code == 0 and result["cancelled"] is True
    final = wait_for(tools, tmp_path, env, job_id, {"cancelled", "failed", "succeeded"})
    assert final["status"] == "cancelled"
    end = time.time() + 10
    while _alive_group(pgid) and time.time() < end:
        time.sleep(0.2)
    assert not _alive_group(pgid)
    code, err, _ = cli(tools, tmp_path, env, "status", "999")
    assert code == 4 and err["error"] == "unknown_job"


def test_bot_manager_sees_cli_job_and_keeps_it(tools: Path, tmp_path: Path, env: dict) -> None:
    """A JobManager starting up (reap) leaves a live worker's job alone and can cancel it."""
    code, started, _ = cli(tools, tmp_path, env, "run", "fake", "go", "--set", "nap=60")
    job_id = started["id"]
    wait_for(tools, tmp_path, env, job_id, {"running"})
    manager = JobManager(tmp_path / "data" / "jobs.sqlite3", tmp_path / "data" / "logs")
    try:
        seen = {j.id: j for j in manager.recent()}
        assert manager.get(job_id).status == "running"
        assert manager.cancel(job_id) is True
    finally:
        manager.store.close()
    final = wait_for(tools, tmp_path, env, job_id, {"cancelled", "failed", "succeeded"})
    assert final["status"] == "cancelled"
