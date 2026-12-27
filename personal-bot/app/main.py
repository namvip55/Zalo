from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import sys
import threading
import time
import uuid
from pathlib import Path

import requests

from .ai_router import AiExhaustedError, AiRouter
from .bot import create_zalo_bot
from .config import _parse_key_list, load_config
from .cookies import load_zalo_credentials
from .db import BotDatabase
from .stickers import StickerStore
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


def _configure_logging(log_file: str | None = None) -> None:
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"
    formatter = logging.Formatter(fmt=fmt, datefmt=datefmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not root.handlers:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)
    target_log = (log_file or os.environ.get("PERSONAL_BOT_LOG_FILE") or "").strip()
    if target_log:
        log_path = Path(target_log)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        resolved = str(log_path.resolve())
        already_attached = any(
            isinstance(h, RotatingFileHandler) and getattr(h, "baseFilename", "") == resolved
            for h in root.handlers
        )
        if not already_attached:
            file_handler = RotatingFileHandler(
                resolved,
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)


def _extract_start_log_file(args: list[str]) -> str | None:
    parser = argparse.ArgumentParser(prog="start", add_help=False)
    parser.add_argument("--log-file", default="")
    known, _unknown = parser.parse_known_args(args)
    val = (known.log_file or "").strip()
    return val or None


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


def mask_api_key(key: str) -> str:
    """Return a masked key safe to print in terminal logs."""
    cleaned = (key or "").strip()
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]}...{cleaned[-4:]}"


def _save_groq_keys(personal_dir: Path, keys: list[str]) -> None:
    deduped = list(_parse_key_list(*keys))
    if not deduped:
        updates = {"GROQ_API_KEY": "", "GROQ_API_KEYS": ""}
    elif len(deduped) == 1:
        updates = {"GROQ_API_KEY": deduped[0], "GROQ_API_KEYS": ""}
    else:
        updates = {"GROQ_API_KEY": "", "GROQ_API_KEYS": ",".join(deduped)}
    upsert_env_values(
        personal_dir / ".env",
        updates,
        example_path=personal_dir / ".env.example",
    )


def _print_groq_keys(keys: list[str], model: str) -> None:
    print(f"Groq model: {model} | Tổng số key: {len(keys)}")
    if not keys:
        print("  (chưa có key Groq nào — dán key từ https://console.groq.com/keys)")
        return
    for idx, key in enumerate(keys, start=1):
        print(f"  #{idx}  {mask_api_key(key)}")


def _test_groq_keys(keys: list[str], model: str) -> int:
    if not keys:
        print("Chưa có key Groq nào để kiểm tra.")
        return 1
    all_ok = True
    for idx, key in enumerate(keys, start=1):
        started = time.monotonic()
        try:
            resp = requests.get(
                "https://api.groq.com/openai/v1/models",
                headers={"Authorization": f"Bearer {key}"},
                timeout=15,
            )
            ms = int((time.monotonic() - started) * 1000)
            if resp.ok:
                model_ids = {str(m.get("id") or "") for m in resp.json().get("data", []) if isinstance(m, dict)}
                has_model = "có" if model in model_ids else "KHÔNG"
                print(f"  #{idx} {mask_api_key(key)}: OK ({ms}ms, model {model}: {has_model})")
                if model not in model_ids:
                    all_ok = False
            else:
                all_ok = False
                print(f"  #{idx} {mask_api_key(key)}: LỖI HTTP {resp.status_code} ({ms}ms)")
        except requests.RequestException as exc:
            all_ok = False
            print(f"  #{idx} {mask_api_key(key)}: LỖI mạng ({type(exc).__name__})")
    return 0 if all_ok else 1


def _read_pasted_keys() -> list[str]:
    print("Dán 1 hoặc nhiều Groq API key (cách nhau dấu phẩy hoặc mỗi dòng 1 key). Enter dòng trống để xong:")
    raw_lines: list[str] = []
    while True:
        try:
            line = input("> ").strip()
        except EOFError:
            break
        if not line:
            break
        raw_lines.append(line)
    return list(_parse_key_list(*raw_lines))


def _cmd_groq_keys(argv: list[str]) -> int:
    personal_dir = Path(__file__).resolve().parent.parent
    sub = argv[0].lower() if argv else "interactive"

    def _current() -> tuple[list[str], str]:
        cfg = load_config(base_dir=personal_dir)
        ps = cfg.ai.provider_settings
        return list(ps.groq_api_keys), ps.groq_model

    if sub == "list":
        keys, model = _current()
        _print_groq_keys(keys, model)
        return 0

    if sub == "add":
        existing, model = _current()
        new_keys = list(_parse_key_list(*argv[1:])) if len(argv) > 1 else _read_pasted_keys()
        if not new_keys:
            print("Không có key mới nào được thêm.")
            return 1
        merged = list(_parse_key_list(*existing, *new_keys))
        added = len(merged) - len(existing)
        _save_groq_keys(personal_dir, merged)
        print(f"Đã thêm {added} key mới (tổng {len(merged)} key Groq).")
        _print_groq_keys(merged, model)
        return 0

    if sub == "remove":
        keys, model = _current()
        if len(argv) < 2 or not argv[1].isdigit():
            print("Dùng: groq-keys remove <số_thứ_tự>")
            return 1
        idx = int(argv[1])
        if idx < 1 or idx > len(keys):
            print(f"Số thứ tự không hợp lệ (1..{len(keys)}).")
            return 1
        removed = keys.pop(idx - 1)
        _save_groq_keys(personal_dir, keys)
        print(f"Đã xóa key #{idx} ({mask_api_key(removed)}). Còn lại {len(keys)} key.")
        _print_groq_keys(keys, model)
        return 0

    if sub == "test":
        keys, model = _current()
        print(f"Đang kiểm tra {len(keys)} key Groq...")
        return _test_groq_keys(keys, model)

    if sub != "interactive":
        print("Dùng: groq-keys [list | add [k1 k2...] | remove <số> | test]")
        return 1

    while True:
        keys, model = _current()
        print()
        _print_groq_keys(keys, model)
        print("[a] Thêm key | [t] Test tất cả | [r] Xóa key | [q] Thoát")
        try:
            choice = input("Chọn: ").strip().lower()
        except EOFError:
            return 0
        if choice in ("q", "0", "exit"):
            return 0
        if choice == "a":
            new_keys = _read_pasted_keys()
            if new_keys:
                merged = list(_parse_key_list(*keys, *new_keys))
                _save_groq_keys(personal_dir, merged)
                print(f"Đã lưu tổng {len(merged)} key Groq.")
        elif choice == "t":
            _test_groq_keys(keys, model)
        elif choice == "r":
            if not keys:
                print("Chưa có key nào để xóa.")
                continue
            raw_idx = input(f"Nhập số thứ tự muốn xóa (1-{len(keys)}): ").strip()
            if raw_idx.isdigit() and 1 <= int(raw_idx) <= len(keys):
                removed = keys.pop(int(raw_idx) - 1)
                _save_groq_keys(personal_dir, keys)
                print(f"Đã xóa {mask_api_key(removed)}.")
            else:
                print("Số thứ tự không hợp lệ.")


def _cmd_ai_test(args: list[str]) -> int:
    config = load_config()
    router = AiRouter(config.ai)
    providers = router.list_providers()
    if not providers:
        print("Chưa cấu hình nguồn AI miễn phí nào trong personal-bot/.env (hoặc bot/.env).")
        print("Cần ít nhất 1 trong: GEMINI_API_KEY, GROQ_API_KEY/GROQ_API_KEYS, OPENROUTER_API_KEY, hoặc CUSTOM_AI_BASE_URL + CUSTOM_AI_MODEL.")
        return 1

    prompt = " ".join(args).strip() or "Xin chào, hãy tự giới thiệu ngắn gọn trong 1 câu tiếng Việt."
    print(f"Nguồn AI sẵn sàng: {router.summarize_providers()}")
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


def _start_terminal_hotkeys(bot, stop_event: threading.Event, on_interrupt) -> None:
    """Start single-key terminal hotkey listener on interactive Windows consoles."""
    logger = logging.getLogger("personal-bot")
    if sys.stdin is None or not sys.stdin.isatty():
        return
    try:
        import msvcrt
    except ImportError:
        return

    def _loop() -> None:
        while not stop_event.is_set():
            try:
                if not msvcrt.kbhit():
                    stop_event.wait(0.15)
                    continue
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):
                    # Consume extended key scan code so arrow/function keys never trigger actions.
                    if msvcrt.kbhit():
                        msvcrt.getwch()
                    continue
                if ch == "\x03":
                    on_interrupt()
                    return
                key = ch.lower()
                if key == "r":
                    cleared = bot.engine.resume_all_now()
                    logger.info(
                        "[hotkey] Đã kích hoạt lại AI NGAY (xóa %d trạng thái tạm dừng/handover).",
                        cleared,
                    )
                elif key == "p":
                    paused = bot.engine.toggle_global_pause()
                    if paused:
                        logger.info("[hotkey] AI toàn cục: TẠM DỪNG (bấm [P] hoặc [R] để bật lại).")
                    else:
                        logger.info("[hotkey] AI toàn cục: ĐANG BẬT.")
                elif key == "s":
                    logger.info("[status] %s", bot.engine.get_status_summary())
            except Exception as exc:
                logger.debug("Hotkey listener lỗi nhẹ: %s", exc)
                stop_event.wait(0.5)

    logger.info("Phím tắt terminal: [R] Bật AI ngay (bỏ chờ handover) | [P] Tạm dừng/bật AI | [S] Trạng thái | [Ctrl+C] Thoát")
    threading.Thread(target=_loop, name="terminal-hotkeys", daemon=True).start()


def _cmd_start(args: list[str] | None = None) -> int:
    if args:
        log_file = _extract_start_log_file(args)
        if log_file:
            _configure_logging(log_file=log_file)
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

    logger.info("Khởi động personal-bot (zlapi) | dry_run=%s | listen=%s", config.ai.dry_run, config.zalo.listen_type)
    logger.info("Nguồn AI: %s", router.summarize_providers())

    db = BotDatabase(config.db_path)
    bot = create_zalo_bot(config=config, creds=creds, db=db, ai_router=router)
    stop_event = threading.Event()

    def _stop_runtime() -> None:
        if stop_event.is_set():
            return
        stop_event.set()
        logger.info("Đang dừng personal-bot...")
        bot.engine.shutdown()
        try:
            bot.stopListening()
        except Exception:
            pass

    def _shutdown(_signum, _frame):
        _stop_runtime()
        db.close()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    logger.info("Đã đăng nhập tài khoản cá nhân UID=%s. Đang lắng nghe DM 1-1...", bot.uid)
    logger.info(
        "Lệnh điều khiển từ xa trong Zalo 'Cloud của tôi' (My Documents): "
        "/bot on | /bot off | /bot resume | /bot status | /bot help"
    )
    if bot.engine.global_paused:
        logger.warning(
            "[trạng thái] Bot đang ở chế độ TẮT toàn cục (lưu từ lệnh /bot off trước đó). "
            "Gõ /bot on trong My Documents (hoặc bấm [R]/[P]) để bật lại."
        )
    _start_terminal_hotkeys(bot, stop_event, _stop_runtime)
    try:
        bot.listen(
            thread=True,
            type=config.zalo.listen_type,
            run_forever=True,
            reconnect=config.zalo.reconnect_delay_sec,
        )
    finally:
        stop_event.set()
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


def _cmd_stickers(argv: list[str]) -> int:
    personal_dir = Path(__file__).resolve().parent.parent
    cfg = load_config(base_dir=personal_dir)
    store = StickerStore(Path(cfg.ai.stickers_path))
    sub = argv[0].lower() if argv else "list"

    def _print_list() -> None:
        entries = store.list_entries()
        print(f"File: {store.path} | Tổng sticker: {len(entries)}")
        if not entries:
            print("  (chưa có sticker nào — khi bot đang chạy, hãy thả sticker yêu thích vào 'Cloud của tôi' trên Zalo!)")
            return
        for idx, e in enumerate(entries, start=1):
            desc = f" — {e.desc}" if e.desc else ""
            print(f"  #{idx}  {e.name}{desc}  (id={e.sticker_id}, catId={e.cate_id}, type={e.sticker_type})")

    if sub == "list":
        _print_list()
        return 0
    if sub == "rename":
        if len(argv) < 3 or not argv[1].isdigit():
            print("Dùng: stickers rename <số_thứ_tự> <tên_ngắn> [mô_tả_cảm_xúc]")
            return 1
        idx = int(argv[1])
        name = argv[2]
        desc = " ".join(argv[3:]).strip() if len(argv) > 3 else None
        try:
            updated = store.rename(idx, name, desc=desc)
        except (ValueError, IndexError) as exc:
            print(f"LỖI: {exc}")
            return 1
        print(f"Đã đổi tên #{idx} -> '{updated.name}'" + (f" ({updated.desc})" if updated.desc else ""))
        return 0
    if sub == "remove":
        if len(argv) < 2 or not argv[1].isdigit():
            print("Dùng: stickers remove <số_thứ_tự>")
            return 1
        try:
            removed = store.remove(int(argv[1]))
        except IndexError as exc:
            print(f"LỖI: {exc}")
            return 1
        print(f"Đã xóa sticker '{removed.name}' (id={removed.sticker_id}).")
        return 0

    print("Dùng: stickers [list | rename <số> <tên> [mô_tả] | remove <số>]")
    return 1


def _print_usage() -> None:
    print(
        """Personal Zalo AI Auto-Reply (Its-VrxxDev/zlapi)

Cách dùng:
  python run.py start [--log-file path]           # chạy bot tự động trả lời DM 1-1 (tài khoản cá nhân)
  python run.py groq [list|add|remove|test]       # quản lý nhiều API key Groq (xoay vòng + fallback)
  python run.py stickers [list|rename|remove]     # quản lý sticker yêu thích đã bắt từ 'Cloud của tôi'
  python run.py import-nvault [file.nvault]       # nhập cookies/IMEI từ Multi-Account Vault (.nvault)
  python run.py ai-test [prompt]                  # kiểm tra nhanh các API AI miễn phí + fallback
  python run.py check-session                     # xác thực cookies & IMEI tài khoản Zalo cá nhân
"""
    )


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else ""
    log_file = _extract_start_log_file(args[1:]) if cmd == "start" else None
    _configure_logging(log_file=log_file)

    if cmd == "start":
        return _cmd_start(args[1:])
    if cmd in ("groq-keys", "groq"):
        return _cmd_groq_keys(args[1:])
    if cmd in ("stickers", "sticker"):
        return _cmd_stickers(args[1:])
    if cmd == "import-nvault":
        return _cmd_import_nvault(args[1:])
    if cmd == "ai-test":
        return _cmd_ai_test(args[1:])
    if cmd == "check-session":
        return _cmd_check_session()

    _print_usage()
    return 0 if not cmd else 1
