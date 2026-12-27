from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values

DEFAULT_SYSTEM_PROMPT = (
    "Bạn là trợ lý cá nhân trả lời tin nhắn Zalo thay chủ tài khoản. "
    "Hãy trả lời tự nhiên, lịch sự, ngắn gọn bằng tiếng Việt (hoặc theo ngôn ngữ người nhắn). "
    "Nếu câu hỏi cần quyết định quan trọng hoặc thông tin riêng tư, "
    "hãy nhắn sẽ báo chủ tài khoản phản hồi lại sau."
)

SUPPORTED_PROVIDERS = ("gemini", "groq", "openrouter", "custom")


def _parse_key_list(*raw_values: str | None) -> tuple[str, ...]:
    """Parse one or more API key env values (comma/semicolon/newline separated) and deduplicate."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        if not raw:
            continue
        for sep in (";", "\r", "\n"):
            raw = raw.replace(sep, ",")
        for part in raw.split(","):
            key = part.strip()
            if key and key not in seen:
                seen.add(key)
                out.append(key)
    return tuple(out)


@dataclass(frozen=True)
class ProviderSettings:
    gemini_api_key: str = ""
    gemini_api_keys: tuple[str, ...] = ()
    gemini_model: str = "gemini-2.5-flash"
    groq_api_key: str = ""
    groq_api_keys: tuple[str, ...] = ()
    groq_model: str = "qwen/qwen3.8-27b"
    openrouter_api_key: str = ""
    openrouter_api_keys: tuple[str, ...] = ()
    openrouter_model: str = "openrouter/free"
    openrouter_site_url: str = ""
    openrouter_app_name: str = "Bot-Member-Zalo"
    custom_base_url: str = ""
    custom_api_key: str = ""
    custom_model: str = ""

    def __post_init__(self) -> None:
        for single_attr, list_attr in (
            ("gemini_api_key", "gemini_api_keys"),
            ("groq_api_key", "groq_api_keys"),
            ("openrouter_api_key", "openrouter_api_keys"),
        ):
            keys = _parse_key_list(getattr(self, single_attr), *getattr(self, list_attr))
            object.__setattr__(self, list_attr, keys)
            object.__setattr__(self, single_attr, keys[0] if keys else "")


@dataclass(frozen=True)
class AiConfig:
    enabled: bool = False
    dry_run: bool = False
    providers: tuple[str, ...] = SUPPORTED_PROVIDERS
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    temperature: float = 0.7
    max_output_tokens: int = 512
    max_reply_chars: int = 1500
    timeout_ms: int = 20000
    fallback_message: str = ""
    debounce_ms: int = 2500
    reply_delay_ms: int = 1500
    send_typing: bool = True
    mark_as_read: bool = True
    quote_message: bool = True
    human_handover_min: int = 10
    context_messages: int = 10
    context_ttl_min: int = 120
    allow_user_reset: bool = True
    user_cooldown_ms: int = 5000
    max_replies_per_day: int = 300
    max_replies_per_user_day: int = 50
    active_hours: str = ""
    allow_user_ids: frozenset[str] = frozenset()
    block_user_ids: frozenset[str] = frozenset()
    stickers_enabled: bool = True
    stickers_path: str = ""
    sticker_chance: float = 1.0
    provider_settings: ProviderSettings = ProviderSettings()


@dataclass(frozen=True)
class ZaloConfig:
    imei: str = ""
    cookies_raw: str = ""
    cookies_path: str = ""
    nvault_password: str = ""
    nvault_profile: str = ""
    user_agent: str = ""
    phone: str = ""
    listen_type: str = "websocket"
    reconnect_delay_sec: int = 5


@dataclass(frozen=True)
class AppConfig:
    db_path: str
    zalo: ZaloConfig
    ai: AiConfig


def _parse_bool(raw: str | None, fallback: bool) -> bool:
    if raw is None or raw.strip() == "":
        return fallback
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, fallback: int, minimum: int | None = None, maximum: int | None = None) -> int:
    if raw is None or raw.strip() == "":
        value = fallback
    else:
        try:
            value = int(float(raw.strip()))
        except ValueError:
            value = fallback
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _parse_float(raw: str | None, fallback: float, minimum: float | None = None, maximum: float | None = None) -> float:
    if raw is None or raw.strip() == "":
        value = fallback
    else:
        try:
            value = float(raw.strip())
        except ValueError:
            value = fallback
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _parse_csv_set(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def _parse_providers(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return SUPPORTED_PROVIDERS
    seen: list[str] = []
    for item in raw.split(","):
        name = item.strip().lower()
        if name in SUPPORTED_PROVIDERS and name not in seen:
            seen.append(name)
    return tuple(seen) if seen else SUPPORTED_PROVIDERS


def _parse_hhmm(text: str) -> int | None:
    parts = text.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def is_within_active_hours(active_hours: str, dt: datetime) -> bool:
    """Return True if dt falls within HH:MM-HH:MM (supports overnight windows)."""
    spec = (active_hours or "").strip()
    if not spec:
        return True
    if "-" not in spec:
        return True
    start_str, end_str = spec.split("-", 1)
    start_min = _parse_hhmm(start_str)
    end_min = _parse_hhmm(end_str)
    if start_min is None or end_min is None or start_min == end_min:
        return True
    current_min = dt.hour * 60 + dt.minute
    if start_min < end_min:
        return start_min <= current_min < end_min
    return current_min >= start_min or current_min < end_min


def _read_dotenv_map(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    raw = dotenv_values(path)
    return {k: v for k, v in raw.items() if k and v is not None}


def _resolve_db_path(raw_db_path: str | None, personal_dir: Path) -> str:
    if raw_db_path and raw_db_path.strip():
        candidate = Path(raw_db_path.strip())
        if candidate.is_absolute():
            return str(candidate)
        return str((personal_dir / candidate).resolve())
    return str((personal_dir / ".." / "bot" / "data" / "bot.db").resolve())


def load_config(env_path: str | Path | None = None, base_dir: str | Path | None = None) -> AppConfig:
    """Load config from .env files without mutating global os.environ."""
    personal_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    merged: dict[str, str] = {}

    if env_path is not None:
        merged.update(_read_dotenv_map(Path(env_path)))
        raw_db_path = merged.get("SQLITE_DB_PATH")
    else:
        bot_env = _read_dotenv_map(personal_dir.parent / "bot" / ".env")
        personal_env = _read_dotenv_map(personal_dir / ".env")
        merged.update(bot_env)
        merged.update(personal_env)
        for key, value in os.environ.items():
            merged[key] = value

        # Only inherit SQLITE_DB_PATH from bot/.env if it is absolute; relative paths in bot/.env
        # are anchored to bot/, not personal-bot/.
        if "SQLITE_DB_PATH" in os.environ and os.environ["SQLITE_DB_PATH"].strip():
            raw_db_path = os.environ["SQLITE_DB_PATH"]
        elif personal_env.get("SQLITE_DB_PATH", "").strip():
            raw_db_path = personal_env["SQLITE_DB_PATH"]
        elif bot_env.get("SQLITE_DB_PATH", "").strip() and Path(bot_env["SQLITE_DB_PATH"].strip()).is_absolute():
            raw_db_path = bot_env["SQLITE_DB_PATH"]
        else:
            raw_db_path = None

    listen_type = merged.get("ZALO_LISTEN_TYPE", "websocket").strip().lower()
    if listen_type not in {"websocket", "requests"}:
        listen_type = "websocket"

    gemini_keys = _parse_key_list(merged.get("GEMINI_API_KEY"), merged.get("GEMINI_API_KEYS"))
    groq_keys = _parse_key_list(merged.get("GROQ_API_KEY"), merged.get("GROQ_API_KEYS"))
    openrouter_keys = _parse_key_list(merged.get("OPENROUTER_API_KEY"), merged.get("OPENROUTER_API_KEYS"))

    provider_settings = ProviderSettings(
        gemini_api_key=gemini_keys[0] if gemini_keys else "",
        gemini_api_keys=gemini_keys,
        gemini_model=merged.get("GEMINI_MODEL", "").strip() or "gemini-2.5-flash",
        groq_api_key=groq_keys[0] if groq_keys else "",
        groq_api_keys=groq_keys,
        groq_model=merged.get("GROQ_MODEL", "").strip() or "qwen/qwen3.8-27b",
        openrouter_api_key=openrouter_keys[0] if openrouter_keys else "",
        openrouter_api_keys=openrouter_keys,
        openrouter_model=merged.get("OPENROUTER_MODEL", "").strip() or "openrouter/free",
        openrouter_site_url=merged.get("OPENROUTER_SITE_URL", "").strip(),
        openrouter_app_name=merged.get("OPENROUTER_APP_NAME", "").strip() or "Bot-Member-Zalo",
        custom_base_url=merged.get("CUSTOM_AI_BASE_URL", "").strip(),
        custom_api_key=merged.get("CUSTOM_AI_API_KEY", "").strip(),
        custom_model=merged.get("CUSTOM_AI_MODEL", "").strip(),
    )

    raw_stickers_path = merged.get("AI_STICKERS_PATH", "").strip()
    if raw_stickers_path:
        s_candidate = Path(raw_stickers_path)
        stickers_path = str(s_candidate if s_candidate.is_absolute() else (personal_dir / s_candidate).resolve())
    else:
        stickers_path = str((personal_dir / "stickers.json").resolve())

    ai_config = AiConfig(
        enabled=_parse_bool(merged.get("AI_REPLY_ENABLED"), False),
        dry_run=_parse_bool(merged.get("AI_REPLY_DRY_RUN"), False),
        providers=_parse_providers(merged.get("AI_PROVIDERS")),
        system_prompt=merged.get("AI_SYSTEM_PROMPT", "").strip() or DEFAULT_SYSTEM_PROMPT,
        temperature=_parse_float(merged.get("AI_TEMPERATURE"), 0.7, minimum=0.0, maximum=2.0),
        max_output_tokens=_parse_int(merged.get("AI_MAX_OUTPUT_TOKENS"), 512, minimum=16, maximum=8192),
        max_reply_chars=_parse_int(merged.get("AI_MAX_REPLY_CHARS"), 1500, minimum=100, maximum=4000),
        timeout_ms=_parse_int(merged.get("AI_TIMEOUT_MS"), 20000, minimum=1000, maximum=120000),
        fallback_message=merged.get("AI_FALLBACK_MESSAGE", "").strip(),
        debounce_ms=_parse_int(merged.get("AI_DEBOUNCE_MS"), 2500, minimum=0, maximum=30000),
        reply_delay_ms=_parse_int(merged.get("AI_REPLY_DELAY_MS"), 1500, minimum=0, maximum=30000),
        send_typing=_parse_bool(merged.get("AI_SEND_TYPING"), True),
        mark_as_read=_parse_bool(merged.get("AI_MARK_AS_READ"), True),
        quote_message=_parse_bool(merged.get("AI_QUOTE_MESSAGE"), True),
        human_handover_min=_parse_int(merged.get("AI_HUMAN_HANDOVER_MIN"), 10, minimum=0, maximum=1440),
        context_messages=_parse_int(merged.get("AI_CONTEXT_MESSAGES"), 10, minimum=0, maximum=50),
        context_ttl_min=_parse_int(merged.get("AI_CONTEXT_TTL_MIN"), 120, minimum=1, maximum=10080),
        allow_user_reset=_parse_bool(merged.get("AI_ALLOW_USER_RESET"), True),
        user_cooldown_ms=_parse_int(merged.get("AI_USER_COOLDOWN_MS"), 5000, minimum=0, maximum=600000),
        max_replies_per_day=_parse_int(merged.get("AI_MAX_REPLIES_PER_DAY"), 300, minimum=0, maximum=100000),
        max_replies_per_user_day=_parse_int(merged.get("AI_MAX_REPLIES_PER_USER_DAY"), 50, minimum=0, maximum=10000),
        active_hours=merged.get("AI_ACTIVE_HOURS", "").strip(),
        allow_user_ids=_parse_csv_set(merged.get("AI_ALLOW_USER_IDS")),
        block_user_ids=_parse_csv_set(merged.get("AI_BLOCK_USER_IDS")),
        stickers_enabled=_parse_bool(merged.get("AI_STICKERS_ENABLED"), True),
        stickers_path=stickers_path,
        sticker_chance=_parse_float(merged.get("AI_STICKER_CHANCE"), 1.0, minimum=0.0, maximum=1.0),
        provider_settings=provider_settings,
    )

    zalo_config = ZaloConfig(
        imei=merged.get("PERSONAL_ZALO_IMEI", "").strip(),
        cookies_raw=merged.get("PERSONAL_ZALO_COOKIES", "").strip(),
        cookies_path=merged.get("PERSONAL_ZALO_COOKIES_PATH", "").strip(),
        nvault_password=merged.get("PERSONAL_ZALO_NVAULT_PASSWORD", ""),
        nvault_profile=merged.get("PERSONAL_ZALO_NVAULT_PROFILE", "").strip(),
        user_agent=merged.get("PERSONAL_ZALO_USER_AGENT", "").strip(),
        phone=merged.get("PERSONAL_ZALO_PHONE", "").strip(),
        listen_type=listen_type,
        reconnect_delay_sec=_parse_int(merged.get("ZALO_RECONNECT_DELAY_SEC"), 5, minimum=1, maximum=300),
    )

    return AppConfig(
        db_path=_resolve_db_path(raw_db_path, personal_dir),
        zalo=zalo_config,
        ai=ai_config,
    )
