# tools-drafts: args.toml drafts for `bahaa pipeline`

Owner-review drafts. Nothing here is installed. The live tools tree (`$T=/mnt/vosslabhpc/Users/bahaa/tools`)
was only read. Each command below had a `run.sh` + `job.toml` on the mount but no `args.toml`, so the bot and
commander could not launch it (fail closed). No `job.toml` drafts were needed (all exist on the mount).

Already had args.toml on the mount (not drafted): `debrief`, `ggir-status`, `extend-night-avg`, `globus-both`, `globus-dry`.

## Validation

Assembled a scratch tool dir (drafts + the 5 existing args.toml + real `config.toml` + real `run.sh` copies) and ran
`python -m hbc_commander.toolargs check <dir>/pipeline`: all 16 commands `ok`, rc=0. Also ran `toolargs argv` on
sample invocations (e.g. `ggir -- --apply --study obs --subjects 7178,8066` -> same argv; bare `extend-sync` ->
`--dry-run`). A deliberately broken file was reported as ERROR, so the checker does catch problems.
`check` only lints schemas; it does not run any `run.sh`.

## Install (owner)

```bash
T=/mnt/vosslabhpc/Users/bahaa/tools
D=<hbc-bot>/deploy/tools-drafts/pipeline
for c in ggir-int-one ggir-obs-one ggir-stage-int-rdss ggir-stage-obs extend-ggir extend-sync extend ggir globus-sync globus-transfer; do
  cp "$D/$c/args.toml" "$T/pipeline/$c/args.toml"
done
python -m hbc_commander.toolargs check $T/pipeline      # must print ok for all
```
Then `/reload` in Discord. Recommend NOT installing `ggir-cron` (see below). Once a command has args.toml,
`tool.sh` validates terminal calls too: unknown args exit 2.

## Table

| command | writes? | dry-run flag | confirm | notes / risks |
|---|---|---|---|---|
| ggir | yes (GGIR derivatives, log in boost-act repo) | default; `--apply` runs | mode=apply | run.sh has unvalidated passthrough (`EXTRA`) into `act.main`; schema closes it. Needs BOOST_TOKEN in env unless `--ggir-only`. Empty subjects = whole study. |
| ggir-cron | yes (git pull, run, commit + PUSH to fork) | none, no args | always | Same as Monday cron.sh. No preview. Do not install; leave terminal-only. |
| ggir-int-one | yes (GGIR output) | default; `--apply` | mode=apply | ids required (script silently defaults 8066). |
| ggir-obs-one | yes (GGIR output) | default; `--apply` | mode=apply | ids required (script defaults 7178). |
| ggir-stage-int-rdss | yes (copies RAW.csv, skips existing) | default; `--apply` | mode=apply | lab + boost required, as in run.sh. Session numbers come from filename sort. |
| ggir-stage-obs | yes (cp -r, skips existing dest) | default; `--apply` | mode=apply | ids required (script defaults 7178). |
| extend | yes (sleep-log sync + GGIR) | `--dry-run` (sync preview, skips GGIR) | mode=run | Default becomes dry; bare terminal call used to run for real. |
| extend-ggir | yes (derivatives) | none | always, plus extra one for reprocess-all | No dry-run exists. `--overwrite` redoes everything. |
| extend-sync | yes (copies logs, rewrites sleep_log_extend.csv) | `--dry-run` | mode=run | Default becomes dry (behaviour change). |
| globus-sync | yes (NEU -> dump) | `--dry-run` | mode=run | Only `--dry-run` accepted by lib. Default becomes dry (behaviour change). |
| globus-transfer | yes (dump -> act-int-ready) | `--dry-run` | mode=run | Same. Cron uses `globus-both`, which keeps its run default. |

## Things that looked unsafe to expose

- `ggir-cron`: git commit + push to a fork with no dry-run. Only an always-on confirm is possible.
- `extend-ggir`: no dry-run; `--overwrite` reprocesses every session.
- `ggir`: passthrough of arbitrary args to `act.main`; apply with no subjects processes the entire study.
- No `git reset --hard` was found in any run.sh read. (`ggir-cron` runs `cron.sh` from the boost-act repo, which was not read; it may contain more.)
- Defaulting to dry changes bare-invocation behaviour for extend, extend-sync, globus-sync, globus-transfer. Check
  `agent/sessions/` callers first (none found in cron/jobs.txt; only `globus-both` and `debrief` are cron'd).
- Paths and `GGIR_OVERWRITE`, `DAYS_AGO`, `BOOST_SYSTEM` stay env-only on purpose.
