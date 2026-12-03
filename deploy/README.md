# Deploy (vosslink, no sudo)

Clone lives at `~/hbc-bot` as `vosslab-svc`. Secrets stay in gitignored `.env`.

## Runbook (vosslink)

Normal life needs no shell: cron keeps the bot up, `/admin reload` deploys.

| Task | How |
|------|-----|
| Deploy new code | push to `main`, then `/admin reload` |
| First install / repair | `sudo -u vosslab-svc -i`, then `bash ~/hbc-bot/deploy/install.sh` |
| Change token or settings | edit `~/hbc-bot/.env`, then `~/hbc-bot/deploy/restart.sh` |
| Bot silent | `tail -n 80 ~/logs/hbc-bot.log` (the journal is not readable by `vosslab-svc`) |
| Health check history | `tail ~/logs/hbc-bot-update.log` |
| Stop on purpose | `~/hbc-bot/deploy/stop.sh` (stays off until `restart.sh`) |

### Network: vosslink needs the proxy

Direct connections to Discord never complete; traffic must go through
`proxy.divms.uiowa.edu:8888` (the machine's own `https_proxy`, no login needed).
`install.sh` copies the shell's proxy variables into `.env`, because the service and cron
do not inherit them. The bot uses `HBC_PROXY`, else `https_proxy`, and adds `http://`
when missing. Replacing `.env` drops those lines: run `install.sh` again afterwards.

### Problems already solved (first install, 2026-12-03)

| Symptom | Cause | Handled by |
|---------|-------|------------|
| `No module named pip` | half-built system-Python venv | `install.sh` builds a conda env in `.venv/` |
| running but silent, sockets in `SYN-SENT` | bot bypassed the proxy | `install.sh` + `config.py` |
| `InvalidURL: proxy.divms...:8888` | proxy variable without `http://` | `config.py` |
| two bot processes | shell without `XDG_RUNTIME_DIR` fell back to pidfile mode | deploy scripts set it; `healthcheck.py` stops extra copies |

Commands are open to every lab-server member; only `/admin` starts admin-only (grant it under
Server Settings -> Integrations -> hbc-bot, or use it from an allowlisted DM).

## Quick install

```bash
git clone https://github.com/bahaaaldin214/hbc-bot.git ~/hbc-bot
bash ~/hbc-bot/deploy/install.sh
```

Does conda env (in `.venv/`), `.env` prompts, service, health-check cron, start. Safe to re-run. Manual steps below.

## One-time setup

```bash
# 1) Clone (after GitHub remote exists)
cd ~
git clone git@github.com:bahaaaldin214/hbc-bot.git   # or HTTPS
cd hbc-bot
conda create -y -p .venv python=3.12 pip && .venv/bin/python -m pip install -e .
cp .env.example .env   # fill DISCORD_TOKEN, HBC_GUILD_ID, HBC_DM_USER_IDS
# Access in the server is granted in Discord: Server Settings -> Integrations -> hbc-bot

# 2a) Preferred: systemd user unit (restart without sudo)
mkdir -p ~/.config/systemd/user
cp deploy/hbc-bot.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hbc-bot
# Optional once (may need admin): keep unit after logout
#   loginctl enable-linger "$USER"

# 2b) Or skip systemd — auto-update.sh uses pidfile + nohup fallback

# 3) Cron health check
mkdir -p ~/logs
crontab -e
# paste the line from deploy/crontab.example
```

## Day to day

Push to `main`, then run `/admin reload` in Discord. It pulls (fast-forward only, refuses a
dirty tree), reinstalls, checks that the new code imports (rolls back if not) and restarts.
It refuses while jobs run unless `force: True`.

Cron runs `deploy/healthcheck.py` every 2 minutes. It restarts the bot if the process is gone,
or has written no heartbeat (`data/heartbeat`) for 10 minutes. It does not pull code.

Manual:

```bash
~/hbc-bot/deploy/auto-update.sh          # pull + restart if moved
~/hbc-bot/deploy/restart.sh
~/hbc-bot/deploy/stop.sh                 # stays stopped until restart.sh
~/hbc-bot/deploy/status.sh
tail -f ~/logs/hbc-bot-update.log
```

## Notes

- No GitHub Actions runner required on vosslink.
- Private repo: `vosslab-svc` needs read access (deploy key or HTTPS credential).
- Running jobs die on restart (see README “Not built yet”).
