from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ZaloConfig
from .nvault import extract_zalo_credentials_from_nvault, is_nvault_json


@dataclass(frozen=True)
class ZaloCredentials:
    imei: str
    cookies: dict[str, str]
    user_agent: str = ""
    phone: str = ""


def _parse_cookie_header(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in raw.split(";"):
        chunk = part.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        if name:
            out[name] = value.strip()
    return out


def _extract_from_list(items: list[Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("key") or "").strip()
        if not name:
            continue
        value = item.get("value")
        if value is None:
            continue
        out[name] = str(value)
    return out


def normalize_cookies(raw: Any) -> dict[str, str]:
    """Normalize dict, list-of-dicts, zca-js session.json, or Cookie header string into dict[str, str]."""
    if raw is None:
        return {}

    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        if text[0] in {"{", "["}:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return _parse_cookie_header(text)
            return normalize_cookies(parsed)
        return _parse_cookie_header(text)

    if isinstance(raw, list):
        return _extract_from_list(raw)

    if isinstance(raw, dict):
        # zca-js session.json wrapper: {"cookie": {"cookies": [...]} | [...], "imei": ..., "userAgent": ...}
        if "cookie" in raw and len(raw) <= 6:
            nested = raw["cookie"]
            if isinstance(nested, dict) and isinstance(nested.get("cookies"), list):
                return _extract_from_list(nested["cookies"])
            if isinstance(nested, (list, dict, str)):
                return normalize_cookies(nested)

        # Playwright/tough-cookie export: {"cookies": [...]}
        if isinstance(raw.get("cookies"), list):
            return _extract_from_list(raw["cookies"])

        out: dict[str, str] = {}
        for key, value in raw.items():
            if not key or isinstance(value, (dict, list)):
                continue
            out[str(key).strip()] = "" if value is None else str(value)
        return out

    return {}


def _extract_meta_from_raw(raw: Any) -> tuple[str, str]:
    """Extract (imei, user_agent) if the cookie source is a zca-js session object."""
    parsed = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text[0] != "{":
            return "", ""
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return "", ""
    if not isinstance(parsed, dict):
        return "", ""
    imei = str(parsed.get("imei") or "").strip()
    user_agent = str(parsed.get("userAgent") or parsed.get("user_agent") or "").strip()
    return imei, user_agent


def load_zalo_credentials(zalo_cfg: ZaloConfig, base_dir: str | Path | None = None) -> ZaloCredentials:
    """Load and normalize personal Zalo credentials from config without logging secrets."""
    source: Any = None

    if zalo_cfg.cookies_raw.strip():
        source = zalo_cfg.cookies_raw.strip()
    elif zalo_cfg.cookies_path.strip():
        path = Path(zalo_cfg.cookies_path.strip())
        if not path.is_absolute():
            anchor = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
            path = (anchor / path).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy file cookies tại: {path}")
        source = path.read_text(encoding="utf-8")

    if isinstance(source, str) and is_nvault_json(source):
        if not zalo_cfg.nvault_password:
            raise ValueError(
                "File cookies là bản sao lưu .nvault đã mã hóa. "
                "Hãy điền PERSONAL_ZALO_NVAULT_PASSWORD hoặc chạy `import-nvault` để giải mã ra cookies.json."
            )
        cookies, nvault_imei, _profile_name = extract_zalo_credentials_from_nvault(
            source,
            zalo_cfg.nvault_password,
            profile_name=zalo_cfg.nvault_profile,
        )
        return ZaloCredentials(
            imei=zalo_cfg.imei.strip() or nvault_imei,
            cookies=cookies,
            user_agent=zalo_cfg.user_agent.strip(),
            phone=zalo_cfg.phone.strip(),
        )

    cookies = normalize_cookies(source)
    meta_imei, meta_ua = _extract_meta_from_raw(source)

    imei = zalo_cfg.imei.strip() or meta_imei
    user_agent = zalo_cfg.user_agent.strip() or meta_ua

    return ZaloCredentials(
        imei=imei,
        cookies=cookies,
        user_agent=user_agent,
        phone=zalo_cfg.phone.strip(),
    )
