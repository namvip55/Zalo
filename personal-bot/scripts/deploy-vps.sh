#!/usr/bin/env bash
set -euo pipefail

USE_SYSTEMD=0
for arg in "$@"; do
  case "$arg" in
    --systemd)
      USE_SYSTEMD=1
      ;;
    -h|--help)
      echo "Cách dùng: bash scripts/deploy-vps.sh [--systemd]"
      exit 0
      ;;
    *)
      echo "[cảnh báo] Bỏ qua tham số không nhận diện: $arg"
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$BOT_DIR"

if [ "$(id -u)" -eq 0 ]; then
  SUDO=""
elif command -v sudo >/dev/null 2>&1; then
  SUDO="sudo"
else
  SUDO=""
fi

install_system_packages() {
  local need_install=0
  if ! command -v python3 >/dev/null 2>&1; then
    need_install=1
  elif ! python3 -c "import venv, ensurepip" >/dev/null 2>&1; then
    need_install=1
  fi

  if [ "$need_install" -eq 0 ]; then
    echo "[setup] Python 3 + venv/ensurepip đã sẵn sàng ($(python3 --version 2>&1))."
    return 0
  fi

  echo "[setup] Đang cài đặt thư viện hệ thống Python (python3, venv, pip, ca-certificates)..."
  if command -v apt-get >/dev/null 2>&1; then
    $SUDO apt-get update -y
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y python3 python3-venv python3-pip ca-certificates
  elif command -v dnf >/dev/null 2>&1; then
    $SUDO dnf install -y python3 python3-pip ca-certificates
  elif command -v yum >/dev/null 2>&1; then
    $SUDO yum install -y python3 python3-pip ca-certificates
  else
    echo "[lỗi] Không tìm thấy trình quản lý gói (apt-get/dnf/yum). Hãy tự cài python3, python3-venv, python3-pip."
    exit 1
  fi

  if ! command -v python3 >/dev/null 2>&1 || ! python3 -c "import venv, ensurepip" >/dev/null 2>&1; then
    echo "[lỗi] python3 hoặc module venv/ensurepip vẫn chưa khả dụng sau khi cài đặt."
    exit 1
  fi
}

install_system_packages

if [ ! -f "$BOT_DIR/.env" ] && [ -f "$BOT_DIR/.env.example" ]; then
  cp "$BOT_DIR/.env.example" "$BOT_DIR/.env"
  echo "[setup] Đã tạo .env từ .env.example."
fi

for secret_file in "$BOT_DIR/.env" "$BOT_DIR/cookies.json"; do
  if [ -f "$secret_file" ]; then
    chmod 600 "$secret_file" || true
  fi
done

mkdir -p "$BOT_DIR/data" "$BOT_DIR/logs"
chmod +x "$BOT_DIR/scripts/deploy-vps.sh" "$BOT_DIR/start-local.sh" 2>/dev/null || true

VENV_DIR="$BOT_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python"
if [ ! -x "$VENV_PY" ]; then
  echo "[setup] Đang tạo môi trường ảo Python (.venv)..."
  python3 -m venv "$VENV_DIR"
fi

echo "[setup] Đang nâng cấp pip và cài thư viện từ requirements.txt..."
"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install -r "$BOT_DIR/requirements.txt"
echo "ok" > "$VENV_DIR/.deps_ok"

echo "[test] Đang chạy unit tests..."
"$VENV_PY" -m unittest discover -s "$BOT_DIR/tests" -t "$BOT_DIR"

echo
echo "[check] Kiểm tra nhanh cấu hình (không làm dừng deploy nếu có cảnh báo)..."
export PYTHONUTF8=1
export PYTHONUNBUFFERED=1
"$VENV_PY" "$BOT_DIR/run.py" groq-keys list || echo "[cảnh báo] Không kiểm tra được danh sách Groq keys."
"$VENV_PY" "$BOT_DIR/run.py" stickers list || echo "[cảnh báo] Không kiểm tra được danh sách sticker."
"$VENV_PY" "$BOT_DIR/run.py" check-session || echo "[cảnh báo] Chưa xác thực được phiên Zalo ngay lúc này (bot vẫn sẽ được khởi động)."

echo
has_pm2=0
if command -v pm2 >/dev/null 2>&1; then
  has_pm2=1
fi
has_npm=0
if command -v npm >/dev/null 2>&1; then
  has_npm=1
fi
has_systemctl=0
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  has_systemctl=1
fi
can_privileged=0
if [ "$(id -u)" -eq 0 ] || command -v sudo >/dev/null 2>&1; then
  can_privileged=1
fi

start_systemd() {
  local run_user
  run_user="$(id -un)"
  local service_path="/etc/systemd/system/zalo-personal-ai.service"
  echo "[service] Cài và khởi chạy systemd service ($service_path)..."
  $SUDO tee "$service_path" >/dev/null <<EOF
[Unit]
Description=Personal Zalo AI Auto-Reply (zlapi)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${run_user}
WorkingDirectory=${BOT_DIR}
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONUTF8=1
ExecStart=${VENV_PY} ${BOT_DIR}/run.py start
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
  $SUDO systemctl daemon-reload
  $SUDO systemctl enable --now zalo-personal-ai
  echo
  echo "[hoàn tất] Bot đã chạy 24/7 bằng systemd."
  echo "  Xem trạng thái : ${SUDO:+$SUDO }systemctl status zalo-personal-ai --no-pager"
  echo "  Xem log live   : ${SUDO:+$SUDO }journalctl -u zalo-personal-ai -f"
  echo "  Khởi động lại  : ${SUDO:+$SUDO }systemctl restart zalo-personal-ai"
}

start_pm2() {
  if [ "$has_pm2" -eq 0 ]; then
    echo "[service] Đang cài PM2 toàn cục..."
    if ! npm install -g pm2; then
      $SUDO npm install -g pm2
    fi
  fi
  echo "[service] Khởi chạy bằng PM2..."
  pm2 startOrReload "$BOT_DIR/ecosystem.config.cjs"
  pm2 save
  echo
  echo "[hoàn tất] Bot đã chạy 24/7 bằng PM2."
  echo "  Xem trạng thái : pm2 status"
  echo "  Xem log live   : pm2 logs zalo-personal-ai"
  echo "  Khởi động lại  : pm2 restart zalo-personal-ai"
  echo "  Tự bật khi reboot (chạy 1 lần nếu chưa cài): pm2 startup"
}

start_nohup() {
  local pid_file="$BOT_DIR/logs/personal-bot.pid"
  local log_file="$BOT_DIR/logs/personal-bot.log"
  if [ -f "$pid_file" ]; then
    local old_pid
    old_pid="$(cat "$pid_file" 2>/dev/null || true)"
    if [ -n "$old_pid" ] && kill -0 "$old_pid" >/dev/null 2>&1; then
      echo "[service] Đang dừng tiến trình cũ (PID $old_pid)..."
      kill "$old_pid" || true
      sleep 1
    fi
  fi
  echo "[service] Không có PM2/systemd — khởi chạy nền bằng nohup..."
  nohup "$VENV_PY" "$BOT_DIR/run.py" start >> "$log_file" 2>&1 < /dev/null &
  echo $! > "$pid_file"
  echo
  echo "[hoàn tất] Bot đã chạy nền (PID $(cat "$pid_file"))."
  echo "  Xem trạng thái : ps -p \$(cat '$pid_file')"
  echo "  Xem log live   : tail -f '$log_file'"
  echo "  Dừng bot       : kill \$(cat '$pid_file')"
}

if { [ "$USE_SYSTEMD" -eq 1 ] || { [ "$has_pm2" -eq 0 ] && [ "$has_npm" -eq 0 ]; }; } \
  && [ "$has_systemctl" -eq 1 ] && [ "$can_privileged" -eq 1 ]; then
  start_systemd
elif [ "$has_pm2" -eq 1 ] || [ "$has_npm" -eq 1 ]; then
  start_pm2
else
  start_nohup
fi

echo
echo "Lưu ý: Khi bot trên VPS đã chạy, hãy đóng bot local trên máy tính (và tab Zalo Web trùng phiên)"
echo "để tránh xung đột WebSocket (cmd=3000)."
