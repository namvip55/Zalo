#!/usr/bin/env bash
set -euo pipefail

BOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "$BOT_DIR/.." && pwd)"
WEB_DIR="$REPO_DIR/web"
cd "$BOT_DIR"

if [ ! -f "$BOT_DIR/.env" ]; then
  cp "$BOT_DIR/.env.example" "$BOT_DIR/.env"
  echo "Created bot/.env from .env.example."
fi

if ! command -v npm >/dev/null 2>&1; then
  echo "npm is not installed or not in PATH."
  exit 1
fi

if ! command -v pm2 >/dev/null 2>&1; then
  echo "pm2 is not installed. Installing globally..."
  npm install -g pm2
fi

npm install
npm rebuild better-sqlite3
npm run typecheck

if [ -d "$WEB_DIR" ]; then
  cd "$WEB_DIR"
  npm install
  npm rebuild better-sqlite3
  npm run typecheck
  npm run build
  cd "$BOT_DIR"
fi

PERSONAL_BOT_DIR="$REPO_DIR/personal-bot"
if [ -d "$PERSONAL_BOT_DIR" ]; then
  if [ ! -f "$PERSONAL_BOT_DIR/.env" ] && [ -f "$PERSONAL_BOT_DIR/.env.example" ]; then
    cp "$PERSONAL_BOT_DIR/.env.example" "$PERSONAL_BOT_DIR/.env"
    echo "Created personal-bot/.env from .env.example."
  fi
  if command -v apt-get >/dev/null 2>&1 || command -v dnf >/dev/null 2>&1 || command -v yum >/dev/null 2>&1 || command -v python3 >/dev/null 2>&1; then
    if ! command -v python3 >/dev/null 2>&1 || ! python3 -c "import venv, ensurepip" >/dev/null 2>&1; then
      if [ "$(id -u)" -eq 0 ]; then
        PY_SUDO=""
      elif command -v sudo >/dev/null 2>&1; then
        PY_SUDO="sudo"
      else
        PY_SUDO=""
      fi
      echo "Installing python3 / venv / pip system packages..."
      if command -v apt-get >/dev/null 2>&1; then
        $PY_SUDO apt-get update -y
        $PY_SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y python3 python3-venv python3-pip ca-certificates
      elif command -v dnf >/dev/null 2>&1; then
        $PY_SUDO dnf install -y python3 python3-pip ca-certificates
      elif command -v yum >/dev/null 2>&1; then
        $PY_SUDO yum install -y python3 python3-pip ca-certificates
      fi
    fi
  fi
  if command -v python3 >/dev/null 2>&1 && python3 -c "import venv, ensurepip" >/dev/null 2>&1; then
    cd "$PERSONAL_BOT_DIR"
    if [ ! -d ".venv" ]; then
      python3 -m venv .venv
    fi
    .venv/bin/pip install -q -r requirements.txt
    .venv/bin/python -m unittest discover -s tests -t .
    cd "$BOT_DIR"
  else
    echo "Warning: python3 or venv/ensurepip not available — skipping personal-bot setup."
  fi
fi

pm2 startOrReload ecosystem.config.cjs
pm2 save

if "$BOT_DIR/scripts/validate-env.sh"; then
  npm run install-cron
  cron_status="installed"
else
  cron_status="not installed (complete bot/.env, then run setup-vps again)"
fi

echo
echo "VPS setup complete."
echo "Dashboard: http://<VPS-IP>:${WEB_PORT:-5831}/login"
echo "Cron: $cron_status"
echo
echo "Next checks:"
echo "  pm2 status"
echo "  pm2 logs zalo-bot"
echo "  pm2 logs zalo-web"
echo "  crontab -l"
echo "  tail -f data/telegram-poll.log"
echo
echo "Important: run 'pm2 startup' once and execute the sudo command it prints,"
echo "so PM2 restores zalo-bot and zalo-web after VPS reboot."
