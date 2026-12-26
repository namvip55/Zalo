from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import PBKDF2

NVAULT_FORMAT = "nevps-vault-v1"
DEFAULT_ITERATIONS = 250_000
_GCM_TAG_LEN = 16
_IMEI_STORAGE_KEYS = ("z_uuid", "sh_z_uuid", "imei", "zalo_imei")


class NvaultError(ValueError):
    """Raised when a .nvault backup cannot be parsed, decrypted, or matched."""


def is_nvault_json(raw_text: str) -> bool:
    """Return True if raw_text looks like a Multi-Account Vault (.nvault) JSON envelope."""
    text = (raw_text or "").strip()
    if not text or not text.startswith("{"):
        return False
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return False
    return isinstance(parsed, dict) and parsed.get("format") == NVAULT_FORMAT


def _cookies_list_to_dict(raw_cookies: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw_cookies, list):
        for item in raw_cookies:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("key") or "").strip()
            value = item.get("value")
            if name and value is not None:
                out[name] = str(value)
    elif isinstance(raw_cookies, dict):
        for key, value in raw_cookies.items():
            if key and not isinstance(value, (dict, list)) and value is not None:
                out[str(key).strip()] = str(value)
    return out


def decrypt_nvault(file_text: str, password: str) -> list[dict[str, Any]]:
    """Decrypt a nevps-vault-v1 .nvault file and return its profile list."""
    try:
        envelope = json.loads(file_text)
    except json.JSONDecodeError as exc:
        raise NvaultError("File .nvault không đúng định dạng JSON hợp lệ.") from exc

    if (
        not isinstance(envelope, dict)
        or envelope.get("format") != NVAULT_FORMAT
        or not envelope.get("salt")
        or not envelope.get("iv")
        or not envelope.get("ciphertext")
    ):
        raise NvaultError("File không phải định dạng sao lưu Multi-Account Vault (.nvault / nevps-vault-v1).")

    if not password:
        raise NvaultError("Vui lòng nhập mật khẩu để giải mã file .nvault.")

    try:
        salt = base64.b64decode(envelope["salt"])
        iv = base64.b64decode(envelope["iv"])
        combined = base64.b64decode(envelope["ciphertext"])
    except (ValueError, TypeError) as exc:
        raise NvaultError("Dữ liệu mã hóa trong file .nvault bị hỏng (base64 không hợp lệ).") from exc

    if len(combined) <= _GCM_TAG_LEN:
        raise NvaultError("Dữ liệu ciphertext trong file .nvault không hợp lệ.")

    iterations = int(envelope.get("iterations") or DEFAULT_ITERATIONS)
    if iterations < 1:
        iterations = DEFAULT_ITERATIONS

    key = PBKDF2(
        password.encode("utf-8"),
        salt,
        dkLen=32,
        count=iterations,
        hmac_hash_module=SHA256,
    )
    ct, tag = combined[:-_GCM_TAG_LEN], combined[-_GCM_TAG_LEN:]
    try:
        cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
        plaintext = cipher.decrypt_and_verify(ct, tag)
    except ValueError as exc:
        raise NvaultError("Mật khẩu giải mã .nvault không chính xác hoặc file đã bị hỏng.") from exc

    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NvaultError("Nội dung giải mã từ file .nvault không phải JSON UTF-8 hợp lệ.") from exc

    profiles = payload.get("profiles") if isinstance(payload, dict) else None
    if not isinstance(profiles, list):
        raise NvaultError("Dữ liệu hồ sơ bên trong file .nvault không hợp lệ.")
    return [p for p in profiles if isinstance(p, dict)]


def _unwrap_storage_value(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            unwrapped = json.loads(text)
            if isinstance(unwrapped, str):
                return unwrapped.strip()
        except json.JSONDecodeError:
            pass
    return text


def extract_imei_from_web_storage(web_storage: Any) -> str:
    """Extract Zalo device IMEI (z_uuid) from captured localStorage/sessionStorage."""
    if not isinstance(web_storage, dict):
        return ""
    for area_name in ("localStorage", "sessionStorage"):
        area = web_storage.get(area_name)
        if not isinstance(area, dict):
            continue
        for key in _IMEI_STORAGE_KEYS:
            candidate = _unwrap_storage_value(area.get(key))
            if candidate:
                return candidate
        # Fallback case-insensitive match for z_uuid-like keys
        for raw_key, raw_val in area.items():
            if str(raw_key).lower() in _IMEI_STORAGE_KEYS:
                candidate = _unwrap_storage_value(raw_val)
                if candidate:
                    return candidate
    return ""


def select_zalo_profile(profiles: list[dict[str, Any]], profile_name: str = "") -> dict[str, Any]:
    """Select the target Zalo profile from decrypted .nvault profiles."""
    if not profiles:
        raise NvaultError("File .nvault không chứa hồ sơ (profile) nào.")

    target = profile_name.strip().lower()
    if target:
        for prof in profiles:
            if str(prof.get("name") or "").strip().lower() == target:
                return prof
        for prof in profiles:
            if target in str(prof.get("name") or "").strip().lower():
                return prof
        names = ", ".join(str(p.get("name") or "(không tên)") for p in profiles)
        raise NvaultError(f"Không tìm thấy profile '{profile_name}' trong .nvault. Hiện có: {names}")

    zalo_matches = [
        p
        for p in profiles
        if "zalo.me" in str(p.get("domain") or "").lower()
        or "zalo.me" in str(p.get("origin") or "").lower()
    ]
    if not zalo_matches:
        zalo_matches = [p for p in profiles if "zalo" in str(p.get("name") or "").lower()]

    if not zalo_matches:
        names = ", ".join(str(p.get("name") or "(không tên)") for p in profiles)
        raise NvaultError(f"Không tìm thấy profile Zalo nào trong .nvault. Hiện có: {names}")

    zalo_matches.sort(
        key=lambda p: (int(p.get("updatedAt") or 0), int(p.get("lastUsedAt") or 0)),
        reverse=True,
    )
    return zalo_matches[0]


def extract_zalo_credentials_from_nvault(
    file_text: str,
    password: str,
    profile_name: str = "",
) -> tuple[dict[str, str], str, str]:
    """Return (cookies_dict, imei, selected_profile_name) from an encrypted .nvault file."""
    profiles = decrypt_nvault(file_text, password)
    profile = select_zalo_profile(profiles, profile_name=profile_name)
    cookies = _cookies_list_to_dict(profile.get("cookies"))
    if not cookies:
        raise NvaultError(f"Profile '{profile.get('name') or 'zalo'}' trong .nvault không có cookie nào.")
    imei = extract_imei_from_web_storage(profile.get("webStorage"))
    return cookies, imei, str(profile.get("name") or "zalo")


def find_latest_nvault_in_downloads(downloads_dir: Path | None = None) -> Path | None:
    """Return the most recently modified *.nvault file in Downloads, or None."""
    target_dir = downloads_dir if downloads_dir is not None else (Path.home() / "Downloads")
    if not target_dir.is_dir():
        return None
    files = [p for p in target_dir.glob("*.nvault") if p.is_file()]
    if not files:
        return None
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0]


def upsert_env_values(
    env_path: Path,
    updates: dict[str, str],
    *,
    example_path: Path | None = None,
) -> None:
    """Update or append key=value entries in a .env file while preserving comments and other keys."""
    if env_path.is_file():
        content = env_path.read_text(encoding="utf-8")
    elif example_path is not None and example_path.is_file():
        content = example_path.read_text(encoding="utf-8")
    else:
        content = ""

    lines = content.splitlines()
    remaining = dict(updates)
    new_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in remaining:
                new_lines.append(f"{key}={remaining.pop(key)}")
                continue
        new_lines.append(line)

    if remaining:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        for key, value in remaining.items():
            new_lines.append(f"{key}={value}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
