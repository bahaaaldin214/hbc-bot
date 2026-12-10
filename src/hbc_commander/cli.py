"""Command line front-end for the commander API (for people and AI agents).

Exit codes: 0 ok, 1 other failure (or a waited job that did not succeed), 2 invalid or
unknown request / not runnable / wrong host, 3 confirm required, 4 unknown job.
With --json, stdout is exactly one JSON document (errors included).
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

from .api import Commander, CommanderError
from .config import CommanderConfig


def _parser() -> argparse.ArgumentParser:
    """Argument parser; global options are accepted before or after the subcommand."""
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    shared.add_argument("--tools-dir", default=argparse.SUPPRESS, help="override BAHAA_TOOLS_DIR")
    shared.add_argument("--data-dir", default=argparse.SUPPRESS, help="override HBC_BOT_DATA_DIR")
    parser = argparse.ArgumentParser(prog="hbc_commander", parents=[shared])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", parents=[shared], help="list tool commands")
    desc = sub.add_parser("describe", parents=[shared], help="describe one command")
    desc.add_argument("tool")
    desc.add_argument("command")
    run = sub.add_parser("run", parents=[shared], help="run a command (raw tool args after --)")
    run.add_argument("tool")
    run.add_argument("command")
    run.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    run.add_argument("--confirm", action="store_true", help="accept the confirm gate")
    run.add_argument("--wait", action="store_true", help="wait for the job to finish")
    run.add_argument("--as", dest="requester", default=None, help="requester name to record")
    for name in ("status", "tail", "cancel"):
        one = sub.add_parser(name, parents=[shared])
        one.add_argument("job_id", type=int)
        if name == "tail":
            one.add_argument("-n", type=int, default=40)
    hist = sub.add_parser("history", parents=[shared])
    hist.add_argument("--limit", type=int, default=10)
    worker = sub.add_parser("_worker")
    worker.add_argument("job_id", type=int)
    return parser


def _config(ns: argparse.Namespace) -> CommanderConfig:
    """Config from env/.env with the global overrides applied."""
    cfg = CommanderConfig.from_env()
    tools_dir, data_dir = getattr(ns, "tools_dir", None), getattr(ns, "data_dir", None)
    if tools_dir:
        cfg = dataclasses.replace(cfg, tools_dir=Path(tools_dir), launcher=Path(tools_dir) / "bahaa")
    if data_dir:
        cfg = dataclasses.replace(cfg, data_dir=Path(data_dir))
    return cfg


def _text(value) -> str:
    """Short human rendering of a result (list of rows or one document)."""
    if isinstance(value, list):
        return "\n".join(_text(item) for item in value) or "(none)"
    if "lines" in value:
        return "\n".join(value["lines"])
    if "usage" in value:
        return f"{value['tool']} {value['command']} ({value['host']})\n{value['summary']}\n{value['usage']}"
    if "status" in value and "cancelled" in value:
        return f"job {value['id']}: cancelled={value['cancelled']} status={value['status']}"
    if "status" in value:
        pct = value.get("progress")
        extra = f" {pct['percent']:.0f}% {pct['message']}".rstrip() if pct else ""
        return f"#{value['id']} {value['tool']} {value['command']} {value['args']} [{value['status']}]{extra}"
    return f"{value['tool']} {value['command']}  {value['summary']}"


def _exit_code(error: CommanderError) -> int:
    """Process exit code for an error."""
    return {"confirm_required": 3, "unknown_job": 4}.get(
        error.code, 2 if error.code in {"invalid_args", "unknown_command", "not_runnable", "wrong_host"} else 1
    )


def _set_values(pairs: list[str]) -> dict:
    """NAME=VALUE strings to a dict; CommanderError invalid_args on a malformed pair."""
    values = {}
    for pair in pairs:
        name, eq, value = pair.partition("=")
        if not eq or not name:
            raise CommanderError("invalid_args", [f"--set expects NAME=VALUE, got {pair!r}"])
        values[name] = value
    return values


def _dispatch(ns: argparse.Namespace, commander: Commander, raw: list[str] | None):
    """Run the chosen subcommand; returns (result, exit code)."""
    if ns.cmd == "list":
        return commander.list_commands(), 0
    if ns.cmd == "describe":
        return commander.describe(ns.tool, ns.command), 0
    if ns.cmd == "run":
        if raw is not None and ns.set:
            raise CommanderError("invalid_args", ["--set and raw args after -- are mutually exclusive"])
        args = raw if raw is not None else _set_values(ns.set)
        result = commander.run(
            ns.tool, ns.command, args, confirmed=ns.confirm, requester=ns.requester, wait=ns.wait
        )
        return result, (1 if ns.wait and result["status"] != "succeeded" else 0)
    if ns.cmd == "status":
        return commander.status(ns.job_id), 0
    if ns.cmd == "tail":
        return commander.tail(ns.job_id, ns.n), 0
    if ns.cmd == "cancel":
        return commander.cancel(ns.job_id), 0
    return commander.history(ns.limit), 0


def main(argv: list[str]) -> int:
    """CLI entry; returns the process exit code."""
    raw = None
    if "--" in argv:
        split = argv.index("--")
        argv, raw = argv[:split], argv[split + 1:]
    ns = _parser().parse_args(argv)
    if ns.cmd == "_worker":
        from .worker import main as worker_main

        return worker_main(ns.job_id)
    as_json = getattr(ns, "json", False)
    commander = Commander(_config(ns))
    try:
        result, code = _dispatch(ns, commander, raw)
    except CommanderError as exc:
        if as_json:
            print(json.dumps(exc.as_dict(), sort_keys=True, indent=2))
        else:
            print(f"error: {exc.code}", file=sys.stderr)
            for problem in exc.problems:
                print(f"  - {problem}", file=sys.stderr)
        return _exit_code(exc)
    print(json.dumps(result, sort_keys=True, indent=2) if as_json else _text(result))
    return code
