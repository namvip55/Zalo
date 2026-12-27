#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python"
DEPS_MARKER="$VENV_DIR/.deps_ok"

if [ ! -f "$SCRIPT_DIR/.env" ] && [ -f "$SCRIPT_DIR/.env.example" ]; then
  cp "$SCRIPT_DIR/.env.example" "$SCRIPT_DIR/.env"
  echo "[setup] Đã tạo file .env từ .env.example. Hãy điền thông tin trong personal-bot/.env."
fi

ensure_venv() {
  if [ ! -x "$VENV_PY" ]; then
    if ! command -v python3 >/dev/null 2>&1; then
      echo "[lỗi] Không tìm thấy python3. Hãy cài Python 3.10+ trước."
      exit 1
    fi
    echo "[setup] Đang tạo môi trường ảo Python (.venv)..."
    python3 -m venv "$VENV_DIR"
  fi
  if [ ! -f "$DEPS_MARKER" ]; then
    echo "[setup] Đang cài đặt thư viện từ requirements.txt..."
    "$VENV_PY" -m pip install -q -r "$SCRIPT_DIR/requirements.txt"
    echo "ok" > "$DEPS_MARKER"
  fi
}

export PYTHONUTF8=1
export PYTHONUNBUFFERED=1

CMD="${1:-start}"
if [ $# -gt 0 ]; then
  shift
fi

ensure_venv

case "$CMD" in
  setup)
    echo "[setup] Đang cài lại dependencies từ requirements.txt..."
    "$VENV_PY" -m pip install -q -r "$SCRIPT_DIR/requirements.txt"
    echo "ok" > "$DEPS_MARKER"
    echo "[setup] Hoàn tất."
    ;;
  start)
    exec "$VENV_PY" "$SCRIPT_DIR/run.py" start
    ;;
  ai-test)
    exec "$VENV_PY" "$SCRIPT_DIR/run.py" ai-test "$@"
    ;;
  groq|groq-keys)
    exec "$VENV_PY" "$SCRIPT_DIR/run.py" groq-keys "$@"
    ;;
  sticker|stickers)
    exec "$VENV_PY" "$SCRIPT_DIR/run.py" stickers "$@"
    ;;
  import-nvault)
    exec "$VENV_PY" "$SCRIPT_DIR/run.py" import-nvault "$@"
    ;;
  check-session)
    exec "$VENV_PY" "$SCRIPT_DIR/run.py" check-session
    ;;
  test)
    exec "$VENV_PY" -m unittest discover -s "$SCRIPT_DIR/tests" -t "$SCRIPT_DIR" -v
    ;;
  *)
    echo "Cách dùng: ./start-local.sh [start | groq [list|add|remove|test] | stickers [list|rename|remove] | import-nvault [file] | ai-test [prompt] | check-session | test | setup]"
    exit 1
    ;;
esac
