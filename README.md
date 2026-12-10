# hbc-bot

Discord front-end for the `bahaa` lab tools. Runs on `vosslink` as `vosslab-svc`.

- `/pipeline command` — opens a native form built from the command's `args.toml`, asks for a confirm button when the schema says so, then one embed updates live (status, progress bar, log tail, Cancel button) showing recent output as markdown. A tool posts a report by printing `::file <path.pdf>`; full logs stay on the bot host (`data/logs/`).
- `/jobs list | show | cancel` — job history (SQLite).
- `/help [tool]` — tool list / `HELP.md`.
- `/reload` — rescan the tools folder (tools, `config.toml`, `args.toml`), re-register commands, report newer code on GitHub.
- `/progress pipeline [study]` — GGIR coverage bars per study (runs `pipeline ggir-status`).
- `/admin reload [force]` — pull the latest bot code and restart.

Tools are discovered from `BAHAA_TOOLS_DIR` (`<tool>/tool.sh`, `<tool>/<command>/run.sh`, `HELP.md`) and always executed as `bash <launcher> <tool> <command> <args…>` with no shell interpolation. A new tool appears after `/reload` with no bot change.

Slash commands are discovered the same way from `src/hbc_bot/commands/`: add `foo.py` with `async def main(bot, interaction, …)` → `/foo` (no cog registration). Subfolder `bar/baz.py` → `/bar baz`.

## Design rule: Discord does it, we don't

Prefer a platform feature over bot logic whenever it covers the need.

| Need | Used | Not built |
|------|------|-----------|
| Pick dry vs apply, study, … | String Select inside a modal (`select` args) | free-text `args=` parsing |
| Text / lists / files | Text Input, paragraph Text Input, File Upload in the same modal | path pasting, custom parsers |
| Confirm a write | Button (red when the schema says `danger`) | "type yes" |
| Who may run / in which channel | Discord command permissions (Integrations page) | bot-side user/role/channel allowlists |
| Where commands exist | command `contexts` (server; bot DM only if `HBC_ALLOW_DM`), guild-install only | per-command DM checks |
| Tool / command names | Autocomplete | — |
| Errors and refusals | Ephemeral replies | public error messages |

Bot-side checks remain only where Discord has no equivalent: the trusted server (`HBC_GUILD_ID` — command permissions are per server, so another server's admins must not count), the DM user allowlist, per-tool surface + host (`config.toml`), and who may press a button (buttons are outside command permissions).

## Tool contract: config.toml + args.toml

Lives in the tools tree, next to the tool. One validator (`src/hbc_commander/toolargs.py`, stdlib only) is used by the bot **and** by the terminal path (`tool.sh` → `_lib/toolargs.sh`), so both follow the same rules. Discord only collects values; the validator decides.

```
tools/<tool>/config.toml           [run] host = vosslink|argon|other   [discord] guild / dm = true|false
tools/<tool>/args.toml             optional specs merged under every command (command wins on same name)
tools/<tool>/<command>/args.toml   command schema
tools/_lib/toolargs.{py,sh}        vendored copy: python -m hbc_bot.toolargs install <tools_dir>
```

Fail closed: no `config.toml` → the tool is not on Discord. No (or broken) `args.toml` → the command cannot be started from Discord. In the terminal a command without `args.toml` runs as before; with one, unknown or invalid args exit 2 before `run.sh`.

`[[arg]]` kinds:

| kind | argv | Discord |
|------|------|---------|
| `select` | `flag` + chosen value, or per-choice `argv = ["--apply", "--land"]` (switch style; the flags present must spell exactly one choice) | String Select |
| `string` | `flag VALUE`, or positional when `flag` is omitted; optional `pattern` | Text Input |
| `string_list` | `flag a,b,c` (`join`, default `,`); `pattern` per item | paragraph Text Input (comma / newline) |
| `file` | `flag PATH`; must exist; optional `extensions` | File Upload, staged under `data/uploads/` |
| `confirm` | nothing | button before start; `when = { mode = ["apply"] }`, `danger = true` |

Common keys: `name`, `label`, `help`, `required`, `default`, `discord = false` (terminal-only). At most 5 Discord-visible args per command (modal limit). Values may not start with `-` or contain control characters. Unknown keys are errors.

Pilot: `tools/pipeline/config.toml` + `tools/pipeline/debrief/args.toml` (mirrored in `tests/fixtures/tools/`).

```bash
python -m hbc_bot.toolargs check <tools_dir>/pipeline            # lint a tool's toml
python -m hbc_bot.toolargs argv <tools_dir>/pipeline debrief -- --apply --land
python -m hbc_bot.toolargs install <tools_dir>                   # after editing toolargs.py / toolargs.sh
```

## Setup

1. Discord Developer Portal → New Application → **Bot** → Reset Token. No privileged intents needed. Keep **Public Bot** off and install to the server only (not as a user app).
2. Invite: OAuth2 → URL Generator → scopes `bot` + `applications.commands`; permissions View Channels, Send Messages, Embed Links, Attach Files, Read Message History.
3. `.env` (see `.env.example`): `DISCORD_TOKEN`, `HBC_GUILD_ID` (required for server use — the bot refuses every other server), info replies always stay in channel history. For private DMs with the bot set `HBC_DM_USER_IDS` (`HBC_ALLOW_DM=1`).
4. **Access:** every member of the lab server can use the commands; only `/admin` is admin-only. Narrow access or channels under Server Settings → Integrations → hbc-bot.
5. Run:

```bash
python -m venv .venv && .venv/bin/pip install -e .
.venv/bin/python -m hbc_bot
```

Service + health-check cron on vosslink (no sudo): see `deploy/README.md`.

## Scheduling: lanes and pipeline stages

`<tool>/<command>/job.toml` (see `src/hbc_bot/lanes.py`) picks a lane:

| lane | waits for | used by |
|------|-----------|---------|
| `light` | nothing (4 at once) | status, previews, dry runs |
| `queued` | other jobs of its `group` (also the default, grouped by tool) | GGIR, reports, staging |
| `staged` | nothing in the bot; stage locks in the wrapper | Globus, EXTEND |

Wrappers run their heavy parts through `_lib/stage.py <stage> -r DATA -w DATA -- cmd`.
One job per stage; readers of a dataset share it, a writer waits for them. The locks are
files in `~/.bahaa-locks`, so cron, terminal and bot all obey them. A script that bypasses
the wrappers (such as the GGIR crontab line calling `cron.sh` directly) takes no locks.

## Progress bars

A tool can print `::progress <0-100> [message]` on stdout; the embed shows it as a bar. Tools that don't are shown with their last output lines.
When a command has a summarizer in `src/hbc_commander/summaries.py` (e.g. `pipeline ggir-status`), the finished embed shows that plain-language summary instead of raw output.

## Layout

```
src/hbc_commander/        no Discord imports; used by the bot, the CLI and agents
  api.py            plan / submit / Commander (list, describe, run, status, tail, cancel, history)
  cli.py, __main__.py  `python -m hbc_commander ...`
  worker.py         detached runner for CLI-launched jobs (`_worker <job_id>`)
  config.py         CommanderConfig (non-secret settings)
  store.py          JobStore: shared SQLite (WAL), migrations, reap, cancel
  locks.py          cross-process file lock (queued lane)
  toolargs.py       config.toml + args.toml loader, shared validator, CLI (stdlib only)
  toolargs.sh       bash hook for tool.sh (vendored to tools/_lib/ with toolargs.py)
  registry.py       scan bahaa tools tree (+ schemas)
  lanes.py, stage.py, runner.py, jobs.py, progress.py, summaries.py, coverage.py
  sql/              SQLite schema + migrations
src/hbc_bot/              Discord adapter (old module paths are aliases of hbc_commander)
  config.py         env / .env (+ commander_config())
  command_loader.py scan commands/ → slash cmds
  policy.py         bot-side gates Discord cannot express
  ui/               embeds, job/prompt buttons, schema → modal form
  commands/         one file (or group folder) per slash command
```

`hbc_commander` does not import discord; test with `pytest` (`pip install -e ".[dev]"`).

## Commander (Python + CLI, no Discord)

`hbc_commander` is the transport-agnostic layer under the bot: list the tools, validate
arguments with `args.toml`, run them as tracked jobs, watch and cancel them. An AI agent or a
script uses it directly; the bot is a thin adapter over the same functions.

API (`from hbc_commander import api`; module functions use `CommanderConfig.from_env()`):

- `list_commands()`, `describe(tool, cmd)` return JSON-safe dicts (args, choices, confirm, lane).
- `run(tool, cmd, args, confirmed=False, requester=None, wait=False)`: `args` is a dict or raw tool argv.
  Raises `CommanderError` with `.code`: `unknown_command`, `not_runnable`, `wrong_host`,
  `invalid_args`, `confirm_required`, `unknown_job`.
- `status(id)` (adds `progress`, `stage`, `files`, `summary`), `tail(id, n)`, `cancel(id)`, `history(limit)`.
- Pure core used by the bot: `plan(tool_spec, command_spec, values)`, `full_argv(...)`, `submit(jobs, plan, ..., confirmed)`.

CLI (`--json` prints exactly one JSON document on stdout, errors included):

```
python -m hbc_commander --json list
python -m hbc_commander --json describe pipeline debrief
python -m hbc_commander --json run pipeline debrief --set mode=dry --set ids=8080,9031 --wait
python -m hbc_commander --json run pipeline debrief --set mode=apply --confirm --as agent:claude
python -m hbc_commander --json run pipeline debrief -- --study int --ids 8080
python -m hbc_commander --json status 12 ; ... tail 12 -n 20 ; ... cancel 12 ; ... history --limit 5
```

Global options: `--json`, `--tools-dir`, `--data-dir` (`--tools-dir` also points the launcher at
`<tools-dir>/bahaa`). Exit codes: 0 ok, 1 other failure / waited job not succeeded, 2 invalid or unknown
request / not runnable / wrong host, 3 confirm required, 4 unknown job. A command that needs a confirm
(`args.toml` confirm arg) is refused without `--confirm` and no job is created.

### Shared job store

- One SQLite file (`<data_dir>/jobs.sqlite3`, WAL, busy timeout) is shared by the bot, the CLI and workers.
  Rows carry `owner_pid`, `pgid`, `host`, `lane`, `grp`, `argv` and `cancel_requested`.
- `run` records the row (owner = the CLI), starts a detached worker (`python -m hbc_commander _worker <id>`,
  own session, stdio to /dev/null) and hands ownership to it. The worker runs the job through `JobManager`.
- Liveness-based reap replaces the blanket "interrupted" sweep: a queued/running row on this host whose owner pid
  is gone becomes `interrupted`. Old bot jobs still become interrupted after a bot restart (their owner died);
  CLI worker jobs survive bot restarts. Rows from other hosts are left alone.
- Cross-process cancel: `cancel_requested=1` plus SIGTERM to the tool's process group; the owner polls the flag
  (about once a second), escalates to SIGKILL and finalises the row as `cancelled`. Orphaned rows are cancelled directly.
- Queued lane: in-process FIFO lock plus an `flock` file under `<data_dir>/locks/` (one job at a time per tool/group
  across processes). `light` / `staged` caps are per process, not global.
- Caveats: pid reuse can make a dead owner look alive (accepted). Run the CLI as the same user and from the clone
  directory (or set `HBC_BOT_DATA_DIR`) so it shares `data/jobs.sqlite3` with the bot. The CLI has no Discord
  surface or guild gates: only `config.toml` host, `args.toml` validation and the confirm gate apply.

## Not built yet

- Bot jobs surviving a bot restart (a restart still kills them and marks them interrupted; CLI worker jobs survive).
- Multi-value `select` (Discord supports it; `string_list` covers lists for now).
- More than 5 form fields per command (would need a second modal page).
- LLM help assistant.
