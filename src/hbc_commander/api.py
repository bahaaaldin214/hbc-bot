"""Commander API: list, describe, plan, run, watch and cancel bahaa tool jobs (no Discord).

The bot and the CLI/agents share this layer. ``plan`` and ``submit`` are the pure
core the bot uses with its own JobManager; ``Commander`` is the standalone entry point
that launches detached workers against the shared job store.
"""
from __future__ import annotations

import functools
import getpass
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import progress, summaries, toolargs
from .config import CommanderConfig
from .jobs import Job, JobManager
from .lanes import Lane
from .registry import CommandSpec, Registry, ToolSpec
from .store import JobStore, active_states


class CommanderError(Exception):
    """A refused or failed request; ``code`` is stable, ``problems`` are human readable."""

    def __init__(self, code: str, problems: list[str] | None = None, **extra):
        """Store the code, problem lines and any extra JSON-safe detail."""
        self.code = code
        self.problems = list(problems or [])
        self.extra = extra
        super().__init__(f"{code}: {'; '.join(self.problems)}" if self.problems else code)

    def as_dict(self) -> dict:
        """JSON-safe error document."""
        return {"error": self.code, "problems": self.problems, **self.extra}


@dataclass(frozen=True)
class Plan:
    """A validated run request: what would be executed, and whether it needs a confirm."""

    tool: str
    command: str
    argv: list[str]
    args_text: str
    confirm: toolargs.ArgSpec | None
    lane: Lane
    group: str


def plan(tool: ToolSpec, command: CommandSpec, values: dict) -> Plan:
    """Validate ``values`` against the command schema. Raises toolargs.ArgsError."""
    checked = toolargs.validate(command.schema, values)
    argv = toolargs.to_argv(command.schema, checked)
    return Plan(
        tool=tool.name,
        command=command.name,
        argv=argv,
        args_text=shlex.join(argv),
        confirm=toolargs.confirm_for(command.schema, checked),
        lane=command.job.lane_for(argv),
        group=command.job.group,
    )


def full_argv(bash: str, launcher: Path, the_plan: Plan) -> list[str]:
    """Process argv for the plan: an argv list, never a shell string."""
    return [bash, str(launcher), the_plan.tool, the_plan.command, *the_plan.argv]


def confirm_detail(the_plan: Plan) -> dict:
    """JSON-safe description of the confirm a plan still needs."""
    spec = the_plan.confirm
    return {
        "confirm": {"label": spec.label, "help": spec.help, "danger": spec.danger} if spec else None,
        "argv": the_plan.argv,
    }


def submit(
    jobs: JobManager,
    the_plan: Plan,
    *,
    bash: str,
    launcher: Path,
    user_id: int,
    user_name: str,
    confirmed: bool,
) -> Job:
    """Start the plan on ``jobs``; refuses when it needs a confirm that was not given."""
    if the_plan.confirm is not None and not confirmed:
        raise CommanderError("confirm_required", [the_plan.confirm.label or "confirm"], **confirm_detail(the_plan))
    return jobs.submit(
        the_plan.tool,
        the_plan.command,
        the_plan.args_text,
        full_argv(bash, launcher, the_plan),
        user_id,
        user_name,
        lane=the_plan.lane,
        group=the_plan.group,
    )


def _has_confirm(spec: CommandSpec) -> bool:
    """True when the command's schema has a confirm arg."""
    return spec.schema is not None and any(a.kind is toolargs.ArgKind.CONFIRM for a in spec.schema.args)


def _arg_dict(spec: toolargs.ArgSpec) -> dict:
    """JSON-safe description of one arg."""
    default = list(spec.default) if isinstance(spec.default, tuple) else spec.default
    return {
        "name": spec.name,
        "kind": spec.kind.value,
        "label": spec.label,
        "help": spec.help,
        "flag": spec.flag,
        "required": spec.required,
        "default": default,
        "choices": [
            {"value": c.value, "label": c.label, "help": c.help, "argv": list(c.argv) if c.argv is not None else None}
            for c in spec.choices
        ],
        "pattern": spec.pattern,
        "extensions": list(spec.extensions),
        "when": {key: list(values) for key, values in spec.when.items()},
        "danger": spec.danger,
    }


def _job_dict(row: sqlite3.Row) -> dict:
    """Stable job document from a store row (no environment, no argv)."""
    return {
        "id": row["id"],
        "tool": row["tool"],
        "command": row["command"],
        "args": row["args"],
        "requester": row["user_name"],
        "user_id": row["user_id"],
        "status": row["status"],
        "returncode": row["returncode"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "log_path": row["log_path"],
        "lane": row["lane"],
        "group": row["grp"],
        "owner_pid": row["owner_pid"],
        "pgid": row["pgid"],
        "host": row["host"],
        "cancel_requested": bool(row["cancel_requested"]),
    }


class Commander:
    """Run and watch bahaa tool jobs from any process, through the shared job store."""

    def __init__(self, cfg: CommanderConfig, registry: Registry | None = None):
        """Bind to a config; the registry is scanned on first use."""
        self.cfg = cfg
        self._registry = registry
        self._store: JobStore | None = None

    @property
    def registry(self) -> Registry:
        """Tools registry, scanned lazily."""
        if self._registry is None:
            self._registry = Registry(self.cfg.tools_dir)
        if not self._registry.tools:
            self._registry.scan()
        return self._registry

    @property
    def store(self) -> JobStore:
        """Shared job store, opened lazily."""
        if self._store is None:
            self._store = JobStore(self.cfg.db_path)
        return self._store

    def _lookup(self, tool: str, command: str) -> tuple[ToolSpec, CommandSpec]:
        """Tool and command specs, or CommanderError unknown_command."""
        spec = self.registry.get(tool)
        if spec is None:
            raise CommanderError("unknown_command", [f"unknown tool: {tool}"])
        cmd = spec.commands.get(command)
        if cmd is None:
            raise CommanderError("unknown_command", [f"unknown command: {tool} {command}"])
        return spec, cmd

    def list_commands(self) -> list[dict]:
        """One entry per tool command."""
        rows = []
        for tool in self.registry.tools.values():
            for cmd in tool.commands.values():
                rows.append({
                    "tool": tool.name,
                    "command": cmd.name,
                    "summary": cmd.summary,
                    "runnable": tool.config is not None and cmd.runnable,
                    "host": tool.config.host.value if tool.config else None,
                    "lane": cmd.job.lane.value,
                    "needs_confirm": _has_confirm(cmd),
                    "schema_error": cmd.schema_error or tool.config_error,
                })
        return rows

    def describe(self, tool: str, command: str) -> dict:
        """Full description of one command including its args."""
        spec, cmd = self._lookup(tool, command)
        args = list(cmd.schema.args) if cmd.schema else []
        return {
            "tool": tool,
            "command": command,
            "summary": cmd.summary,
            "help": cmd.help,
            "host": spec.config.host.value if spec.config else None,
            "runnable": spec.config is not None and cmd.runnable,
            "schema_error": cmd.schema_error or spec.config_error,
            "lane": cmd.job.lane.value,
            "group": cmd.job.group,
            "light_when": list(cmd.job.light_when),
            "light_unless": list(cmd.job.light_unless),
            "needs_confirm": _has_confirm(cmd),
            "destructive": any(a.kind is toolargs.ArgKind.CONFIRM and a.danger for a in args),
            "args": [_arg_dict(a) for a in args],
            "usage": toolargs.usage(cmd.schema) if cmd.schema else "",
        }

    def plan_for(self, tool: str, command: str, args: dict | list[str]) -> Plan:
        """Gate and validate a request; raises CommanderError."""
        spec, cmd = self._lookup(tool, command)
        if spec.config is None:
            raise CommanderError("not_runnable", [spec.config_error or f"{tool} has no config.toml"])
        if spec.config.host.value != self.cfg.host:
            raise CommanderError(
                "wrong_host",
                [f"`{tool}` runs on `{spec.config.host.value}`; this host is `{self.cfg.host}`."],
            )
        if not cmd.runnable:
            raise CommanderError("not_runnable", [cmd.schema_error or f"{tool} {command} has no args.toml"])
        try:
            values = toolargs.parse_argv(cmd.schema, args) if isinstance(args, list) else args
            return plan(spec, cmd, values)
        except toolargs.ArgsError as exc:
            raise CommanderError("invalid_args", exc.problems, usage=toolargs.usage(cmd.schema)) from exc

    def run(
        self,
        tool: str,
        command: str,
        args: dict | list[str] | None = None,
        *,
        confirmed: bool = False,
        requester: str | None = None,
        wait: bool = False,
    ) -> dict:
        """Validate, record the job and start a detached worker; optionally wait for the end."""
        the_plan = self.plan_for(tool, command, args if args is not None else {})
        if the_plan.confirm is not None and not confirmed:
            raise CommanderError(
                "confirm_required", [the_plan.confirm.label or "confirm"], **confirm_detail(the_plan)
            )
        argv = full_argv(self.cfg.bash, self.cfg.launcher, the_plan)
        # Owner is this process until the worker exists, so reap() never sees an unowned row.
        job_id = self.store.insert(
            tool, command, the_plan.args_text, 0, requester or f"cli:{getpass.getuser()}",
            lane=the_plan.lane.value, grp=the_plan.group, argv_json=json.dumps(argv),
            owner_pid=os.getpid(),
        )
        log_path = self.cfg.log_dir / f"job-{job_id}.log"
        self.store.save_state(job_id, "queued", None, None, None, str(log_path))
        try:
            pid = self._spawn_worker(job_id)
        except OSError as exc:
            self.store.save_state(job_id, "failed", None, None, time.time(), str(log_path))
            raise CommanderError("spawn_failed", [str(exc)]) from exc
        self.store.set_owner(job_id, pid)
        return self._wait(job_id) if wait else self.status(job_id)

    def _spawn_worker(self, job_id: int) -> int:
        """Start `python -m hbc_commander _worker <id>` detached; returns its pid."""
        import hbc_commander

        src_dir = str(Path(hbc_commander.__file__).resolve().parents[1])
        env = {k: v for k, v in os.environ.items() if k != "DISCORD_TOKEN"}
        env["PYTHONPATH"] = os.pathsep.join([src_dir, *filter(None, [env.get("PYTHONPATH")])])
        env["BAHAA_TOOLS_DIR"] = str(self.cfg.tools_dir)
        env["BAHAA_LAUNCHER"] = str(self.cfg.launcher)
        env["HBC_BASH"] = self.cfg.bash
        env["HBC_BOT_DATA_DIR"] = str(self.cfg.data_dir.resolve())
        env["HBC_HOST"] = self.cfg.host
        env["HBC_JOB_TIMEOUT_S"] = str(self.cfg.job_timeout_s or 0)
        proc = subprocess.Popen(
            [sys.executable, "-m", "hbc_commander", "_worker", str(job_id)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
            cwd=os.getcwd(),
        )
        return proc.pid

    def _wait(self, job_id: int) -> dict:
        """Poll until the job is final; returns the final status dict."""
        while True:
            info = self.status(job_id)
            if info["status"] not in active_states():
                return info
            time.sleep(0.3)

    def _row(self, job_id: int) -> sqlite3.Row:
        """Row for ``job_id`` after reaping orphans, or CommanderError unknown_job."""
        self.store.reap()
        row = self.store.get(job_id)
        if row is None:
            raise CommanderError("unknown_job", [f"no such job: {job_id}"])
        return row

    def status(self, job_id: int) -> dict:
        """Job document plus progress, stage, files and summary derived from its log."""
        row = self._row(job_id)
        info = _job_dict(row)
        text = self._log_text(row)
        latest, stage, files = None, "", []
        for line in text.splitlines():
            parsed = progress.parse(line)
            if line.startswith("::file "):
                path = line[len("::file "):].strip()
                if path.lower().endswith(".pdf") and path not in files:
                    files.append(path)
            elif line.startswith("::stage "):
                stage = line[len("::stage "):].strip()
            elif parsed is not None:
                latest = parsed
        info["progress"] = {"percent": latest.percent, "message": latest.message} if latest else None
        info["stage"] = stage
        info["files"] = files
        info["summary"] = (
            summaries.summarize(row["tool"], row["command"], text) if row["status"] == "succeeded" else []
        )
        return info

    def _log_text(self, row: sqlite3.Row) -> str:
        """Whole job log, or "" when missing."""
        try:
            return Path(row["log_path"]).read_text(encoding="utf-8", errors="replace")
        except (OSError, TypeError):
            return ""

    def tail(self, job_id: int, n: int = 40) -> dict:
        """Last ``n`` log lines."""
        row = self._row(job_id)
        lines = self._log_text(row).splitlines()
        return {"id": job_id, "lines": lines[-n:] if n > 0 else []}

    def cancel(self, job_id: int) -> dict:
        """Ask the owner to cancel; works from any process."""
        self._row(job_id)
        ok = self.store.request_cancel(job_id)
        row = self.store.get(job_id)
        return {"id": job_id, "cancelled": ok, "status": row["status"]}

    def history(self, limit: int = 10) -> list[dict]:
        """Newest jobs first."""
        self.store.reap()
        return [_job_dict(r) for r in self.store.recent(limit)]


@functools.lru_cache(maxsize=1)
def default_commander() -> Commander:
    """Process-wide Commander built from the environment / .env."""
    return Commander(CommanderConfig.from_env())


def list_commands() -> list[dict]:
    """See Commander.list_commands."""
    return default_commander().list_commands()


def describe(tool: str, command: str) -> dict:
    """See Commander.describe."""
    return default_commander().describe(tool, command)


def run(tool: str, command: str, args=None, **kwargs) -> dict:
    """See Commander.run."""
    return default_commander().run(tool, command, args, **kwargs)


def status(job_id: int) -> dict:
    """See Commander.status."""
    return default_commander().status(job_id)


def tail(job_id: int, n: int = 40) -> dict:
    """See Commander.tail."""
    return default_commander().tail(job_id, n)


def cancel(job_id: int) -> dict:
    """See Commander.cancel."""
    return default_commander().cancel(job_id)


def history(limit: int = 10) -> list[dict]:
    """See Commander.history."""
    return default_commander().history(limit)
