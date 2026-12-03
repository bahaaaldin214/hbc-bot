#!/usr/bin/env bash
# Install (or repair) hbc-bot on the lab Linux box and start it. No sudo, safe to re-run.
#
#   git clone https://github.com/bahaaaldin214/hbc-bot.git ~/hbc-bot
#   bash ~/hbc-bot/deploy/install.sh
#
# Creates a conda env in .venv/ and prompts for any missing .env value.
# Overrides: CONDA=/path/to/conda  PYTHON_VERSION=3.12
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_VERSION="${PYTHON_VERSION:-3.12}"
ENV_FILE="${REPO_DIR}/.env"
UNIT="hbc-bot.service"
UNIT_DIR="${HOME}/.config/systemd/user"

die() {
  echo "ERROR: $*" >&2
  exit 1
}

# Print the value of KEY in .env (empty if unset).
env_get() {
  sed -n "s/^$1=//p" "${ENV_FILE}" | tail -n 1 | tr -d '\r'
}

# Replace or append KEY=VALUE in .env without exposing VALUE in the process list.
env_set() {
  local tmp="${ENV_FILE}.tmp"
  { grep -v "^$1=" "${ENV_FILE}" || true; printf '%s=%s\n' "$1" "$2"; } >"${tmp}"
  mv "${tmp}" "${ENV_FILE}"
}

# Ask for KEY if .env has no value. Third argument "secret" hides the input.
env_ask() {
  local value=""
  [[ -n "$(env_get "$1")" ]] && return 0
  if [[ "${3:-}" == "secret" ]]; then
    read -r -s -p "$2: " value || true
    echo
  else
    read -r -p "$2: " value || true
  fi
  value="${value//[[:space:]]/}"
  [[ -n "${value}" ]] || die "$1 is required"
  env_set "$1" "${value}"
}

cd "${REPO_DIR}"

echo "== 1/4 conda env"
# A non-interactive shell may not have conda on PATH, so also check usual installs.
find_conda() {
  local c
  for c in "${CONDA:-}" "${CONDA_EXE:-}" "$(type -P conda || true)"     "${HOME}"/{miniforge3,mambaforge,miniconda3,anaconda3}/bin/conda     /opt/{conda,miniforge3,miniconda3,anaconda3}/bin/conda; do
    if [[ -n "${c}" && -x "${c}" ]]; then
      echo "${c}"
      return 0
    fi
  done
  return 1
}
# Env lives at .venv/ so the other deploy scripts can call .venv/bin/python without activating.
if [[ ! -d .venv/conda-meta ]]; then
  CONDA_BIN="$(find_conda)" || die "conda not found; re-run with CONDA=/path/to/conda"
  rm -rf "${REPO_DIR}/.venv" # leftover non-conda env
  "${CONDA_BIN}" create -y -q -p "${REPO_DIR}/.venv" "python=${PYTHON_VERSION}" pip
fi
.venv/bin/python -m pip install -q -e .

echo "== 2/4 settings (.env)"
umask 077
[[ -f "${ENV_FILE}" ]] || cp .env.example "${ENV_FILE}"
chmod 600 "${ENV_FILE}"
env_ask DISCORD_TOKEN "Discord bot token (hidden)" secret
env_ask HBC_GUILD_ID "Discord server ID"
env_ask HBC_DM_USER_IDS "Discord user IDs allowed to DM the bot (comma separated)"
# The service and cron do not see the login shell's proxy settings, so keep a copy in .env.
for key in http_proxy https_proxy no_proxy; do
  if [[ -n "${!key:-}" && -z "$(env_get "${key}")" ]]; then env_set "${key}" "${!key}"; fi
done
[[ -n "$(env_get BAHAA_TOOLS_DIR)" ]] \
  || env_set BAHAA_TOOLS_DIR /mnt/nfs/lss/vosslabhpc/Users/bahaa/tools
TOOLS_DIR="$(env_get BAHAA_TOOLS_DIR)"
[[ -f "${TOOLS_DIR}/bahaa" ]] || die "no bahaa launcher in ${TOOLS_DIR} (is LSS mounted?)"

echo "== 3/4 service"
mkdir -p "${HOME}/logs" data
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
# A user unit only survives logout with linger on; otherwise run from a pidfile.
if [[ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null || true)" == "yes" ]] \
  && systemctl --user show-environment >/dev/null 2>&1; then
  mkdir -p "${UNIT_DIR}"
  cp "deploy/${UNIT}" "${UNIT_DIR}/${UNIT}"
  ./deploy/stop.sh >/dev/null 2>&1 || true
  systemctl --user daemon-reload
  systemctl --user enable "${UNIT}"
  echo "mode: systemd user unit"
else
  if [[ -f "${UNIT_DIR}/${UNIT}" ]]; then
    systemctl --user disable --now "${UNIT}" >/dev/null 2>&1 || true
    rm -f "${UNIT_DIR}/${UNIT}"
    systemctl --user daemon-reload >/dev/null 2>&1 || true
  fi
  echo "mode: pidfile (no linger); cron restarts the bot if it dies or the box reboots"
fi
./deploy/restart.sh

echo "== 4/4 cron health check"
CRON_LINE="*/2 * * * * XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR} ${REPO_DIR}/.venv/bin/python ${REPO_DIR}/deploy/healthcheck.py >> ${HOME}/logs/hbc-bot-update.log 2>&1"
{ crontab -l 2>/dev/null | grep -v -e 'deploy/auto-update.sh' -e 'deploy/healthcheck.py' || true; echo "${CRON_LINE}"; } | crontab -

sleep 5
./deploy/status.sh || die "bot is not running; check ${HOME}/logs/hbc-bot.log or: journalctl --user -u hbc-bot"
echo "OK: hbc-bot running. Stop any other copy using the same token (double replies)."
