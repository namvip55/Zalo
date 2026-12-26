from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import logging
import os
import signal
import sys
import threading
import uuid
from pathlib import Path

from .ai_router import AiExhaustedError, AiRouter
from .bot import create_zalo_bot
from .config import load_config
from .cookies import load_zalo_credentials
from .db import BotDatabase
from .nvault import (
    NvaultError,
    extract_zalo_credentials_from_nvault,
    find_latest_nvault_in_downloads,
    upsert_env_values,
)


def _configure_utf8_stdio() -> None:
    """Ensure Vietnamese logs/prompts render cleanly on Windows CMD/PowerShell."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _idle_forever(reason: str) -> int:
    logger = logging.getLogger("personal-bot")
    stop_event = threading.Event()

    def _handle_signal(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    logger.info("%s", reason)
    logger.info("Bot đang ở chế độ chờ an toàn (không thoát để PM2 khỏi restart lặp). Ctrl+C để dừng.")
    while not stop_event.is_set():
        stop_event.wait(30.0)
    return 0


def _cmd_ai_test(args: list[str]) -> int:
    config = load_config()
    router = AiRouter(config.ai)
    providers = router.list_providers()
    if not providers:
        print("Chưa cấu hình nguồn AI miễn phí nào trong personal-bot/.env (hoặc bot/.env).")
        print("Cần ít nhất 1 trong: GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY, hoặc CUSTOM_AI_BASE_URL + CUSTOM_AI_MODEL.")
        return 1

    prompt = " ".join(args).strip() or "Xin chào, hãy tự giới thiệu ngắn gọn trong 1 câu tiếng Việt."
    print("Nguồn AI sẵn sàng:", ", ".join(f"{p['name']} ({p['model']})" for p in providers))
    print(f"Prompt: {prompt}")
    try:
        result = router.generate_reply(history=[], user_message=prompt)
    except AiExhaustedError as exc:
        print(f"THẤT BẠI: {exc}")
        return 1

    if result.attempts:
        skipped = ", ".join(f"{a.provider}: {a.error}" for a in result.attempts)
        print(f"Đã fallback bỏ qua: {skipped}")
    print(f"Trả lời bởi: {result.provider} ({result.model}) — {result.latency_ms}ms")
    print("---")
    print(result.text)
    return 0


def _cmd_check_session() -> int:
    config = load_config()
    try:
        creds = load_zalo_credentials(config.zalo)
    except FileNotFoundError as exc:
        print(f"LỖI: {exc}")
        return 1

    if not creds.imei or not creds.cookies:
        print("Thiếu PERSONAL_ZALO_IMEI hoặc cookies (PERSONAL_ZALO_COOKIES / PERSONAL_ZALO_COOKIES_PATH).")
        return 1

    print(f"Đã đọc định dạng cookies hợp lệ ({len(creds.cookies)} keys). Đang xác thực phiên Zalo...")
    from zlapi import ZaloAPI, _state as zlapi_state

    if creds.user_agent:
        zlapi_state.headers["User-Agent"] = creds.user_agent

    bot = ZaloAPI(
        phone=creds.phone or "</>",
        password="</>",
        imei=creds.imei,
        session_cookies=creds.cookies,
        user_agent=creds.user_agent or None,
        auto_login=True,
    )
    info = bot.fetchAccountInfo()
    profile = None
    if isinstance(info, dict):
        profile = info.get("profile") or info.get("data") or info
    else:
        profile = getattr(info, "profile", None) or getattr(info, "data", None) or info
    name = ""
    if isinstance(profile, dict):
        name = str(profile.get("displayName") or profile.get("zaloName") or "").strip()
    elif profile is not None:
        name = str(getattr(profile, "displayName", "") or getattr(profile, "zaloName", "") or "").strip()

    print(f"Đăng nhập thành công! UID={bot.uid} | Tên={name or '(không rõ)'}")
    return 0


def _cmd_start() -> int:
    logger = logging.getLogger("personal-bot")
    config = load_config()
    router = AiRouter(config.ai)
    providers = router.list_providers()

    if not config.ai.enabled:
        return _idle_forever(
            "AI_REPLY_ENABLED=0 (đang tắt). Điền personal-bot/.env rồi đặt AI_REPLY_ENABLED=1 và restart zalo-personal-ai."
        )

    if not providers:
        return _idle_forever(
            "Chưa có nguồn AI miễn phí nào được cấu hình (GEMINI_API_KEY / GROQ_API_KEY / OPENROUTER_API_KEY / CUSTOM_AI_BASE_URL)."
        )

    try:
        creds = load_zalo_credentials(config.zalo)
    except FileNotFoundError as exc:
        return _idle_forever(f"Không tìm thấy file cookies Zalo cá nhân: {exc}")

    if not creds.imei or not creds.cookies:
        return _idle_forever(
            "Thiếu PERSONAL_ZALO_IMEI hoặc cookies (PERSONAL_ZALO_COOKIES / PERSONAL_ZALO_COOKIES_PATH)."
        )

    logger.info("Khởi động personal-bot (zlapi)...")
    logger.info(
        "Chế độ: dry_run=%s | listen=%s | debounce=%dms | handover=%d phút | quote=%s | typing=%s",
        config.ai.dry_run,
        config.zalo.listen_type,
        config.ai.debounce_ms,
        config.ai.human_handover_min,
        config.ai.quote_message,
        config.ai.send_typing,
    )
    logger.info(
        "Nguồn AI (%d): %s",
        len(providers),
        ", ".join(f"{p['name']}({p['model']})" for p in providers),
    )

    db = BotDatabase(config.db_path)
    bot = create_zalo_bot(config=config, creds=creds, db=db, ai_router=router)

    def _shutdown(_signum, _frame):
        logger.info("Đang dừng personal-bot...")
        bot.engine.shutdown()
        try:
            bot.stopListening()
        except Exception:
            pass
        db.close()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    logger.info("Đã đăng nhập tài khoản cá nhân UID=%s. Đang lắng nghe DM 1-1...", bot.uid)
    try:
        bot.listen(
            thread=True,
            type=config.zalo.listen_type,
            run_forever=True,
            reconnect=config.zalo.reconnect_delay_sec,
        )
    finally:
        bot.engine.shutdown()
        db.close()
    return 0


def _cmd_import_nvault(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="import-nvault",
        description="Giải mã file sao lưu .nvault của Multi-Account Vault và trích xuất cookie/IMEI Zalo.",
    )
    parser.add_argument("file", nargs="?", help="Đường dẫn file .nvault (bỏ trống sẽ tự tìm mới nhất trong Downloads).")
    parser.add_argument("--password", default="", help="Mật khẩu giải mã file .nvault (bỏ trống sẽ hỏi ẩn).")
    parser.add_argument("--profile", default="", help="Tên profile cần lấy (mặc định tự chọn profile zalo.me mới nhất).")
    parser.add_argument(
        "--generate-imei",
        action="store_true",
        help="Tự tạo IMEI UUID nếu file .nvault không có z_uuid trong localStorage.",
    )
    args = parser.parse_args(argv)

    personal_dir = Path(__file__).resolve().parent.parent
    config = load_config(base_dir=personal_dir)

    if args.file:
        nvault_path = Path(args.file).expanduser().resolve()
        if not nvault_path.is_file():
            print(f"LỖI: Không tìm thấy file .nvault tại: {nvault_path}")
            return 1
    else:
        nvault_path = find_latest_nvault_in_downloads()
        if nvault_path is None:
            print("Chưa tìm thấy file *.nvault nào trong thư mục Downloads.")
            print("Hãy mở tiện ích Multi-Account Vault trên trình duyệt:")
            print("  1. Chọn tab 'Sao lưu .nvault'")
            print("  2. Đặt mật khẩu (tối thiểu 4 ký tự)")
            print("  3. Bấm 'Xuất Vault (.nvault)' để tải file về Downloads")
            print("  4. Chạy lại: start-windows.bat import-nvault")
            return 1

    print(f"Đang dùng file: {nvault_path}")
    password = (
        args.password
        or os.environ.get("PERSONAL_ZALO_NVAULT_PASSWORD", "")
        or config.zalo.nvault_password
    )
    if not password:
        password = getpass.getpass("Nhập mật khẩu file .nvault: ")

    profile_name = args.profile or config.zalo.nvault_profile
    try:
        file_text = nvault_path.read_text(encoding="utf-8")
        cookies, imei, selected_name = extract_zalo_credentials_from_nvault(
            file_text,
            password,
            profile_name=profile_name,
        )
    except NvaultError as exc:
        print(f"LỖI: {exc}")
        return 1

    if not imei and args.generate_imei:
        ua = config.zalo.user_agent or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36"
        imei = f"{uuid.uuid4()}-{hashlib.md5(ua.encode('utf-8')).hexdigest()}"

    cookies_path = personal_dir / "cookies.json"
    cookies_payload = {
        "cookie": cookies,
        "imei": imei,
        "source": "nvault",
        "profile": selected_name,
    }
    cookies_path.write_text(json.dumps(cookies_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(cookies_path, 0o600)
    except OSError:
        pass

    env_updates = {
        "PERSONAL_ZALO_COOKIES_PATH": "./cookies.json",
        "PERSONAL_ZALO_COOKIES": "",
    }
    if imei:
        env_updates["PERSONAL_ZALO_IMEI"] = imei
    upsert_env_values(
        personal_dir / ".env",
        env_updates,
        example_path=personal_dir / ".env.example",
    )

    print(f"Đã trích xuất thành công profile '{selected_name}' ({len(cookies)} cookies) -> cookies.json")
    if imei:
        print("Đã tự động lấy PERSONAL_ZALO_IMEI từ webStorage và cập nhật personal-bot/.env.")
    else:
        print(
            "Lưu ý: Không tìm thấy z_uuid/IMEI trong webStorage của file .nvault. "
            "Hãy điền PERSONAL_ZALO_IMEI vào personal-bot/.env (lấy từ F12 -> getLoginInfo?imei=...)."
        )
    print("Bước tiếp theo: chạy `check-session` để xác nhận đăng nhập Zalo cá nhân.")
    return 0


def _print_usage() -> None:
    print(
        """Personal Zalo AI Auto-Reply (Its-VrxxDev/zlapi)

Cách dùng:
  python run.py start                       # chạy bot tự động trả lời DM 1-1 (tài khoản cá nhân)
  python run.py import-nvault [file.nvault] # nhập cookies/IMEI từ Multi-Account Vault (.nvault)
  python run.py ai-test [prompt]            # kiểm tra nhanh các API AI miễn phí + fallback
  python run.py check-session               # xác thực cookies & IMEI tài khoản Zalo cá nhân
"""
    )


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    _configure_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else ""

    if cmd == "start":
        return _cmd_start()
    if cmd == "import-nvault":
        return _cmd_import_nvault(args[1:])
    if cmd == "ai-test":
        return _cmd_ai_test(args[1:])
    if cmd == "check-session":
        return _cmd_check_session()

    _print_usage()
    return 0 if not cmd else 1
