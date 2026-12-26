from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import PBKDF2
from Crypto.Random import get_random_bytes

from app.config import ZaloConfig
from app.cookies import load_zalo_credentials
from app.nvault import (
    NVAULT_FORMAT,
    NvaultError,
    decrypt_nvault,
    extract_imei_from_web_storage,
    extract_zalo_credentials_from_nvault,
    find_latest_nvault_in_downloads,
    upsert_env_values,
)


def _encrypt_nvault(profiles: list[dict], password: str, iterations: int = 1000) -> str:
    salt = get_random_bytes(16)
    iv = get_random_bytes(12)
    key = PBKDF2(password.encode("utf-8"), salt, dkLen=32, count=iterations, hmac_hash_module=SHA256)
    payload = json.dumps({"version": 1, "exportedAt": "2026-12-27T00:00:00Z", "profiles": profiles}).encode("utf-8")
    cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
    ct, tag = cipher.encrypt_and_digest(payload)
    envelope = {
        "format": NVAULT_FORMAT,
        "kdf": "PBKDF2-SHA256",
        "iterations": iterations,
        "cipher": "AES-256-GCM",
        "profileCount": len(profiles),
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ciphertext": base64.b64encode(ct + tag).decode("ascii"),
    }
    return json.dumps(envelope, indent=2)


class TestNvault(unittest.TestCase):
    def setUp(self) -> None:
        self.profiles = [
            {
                "id": "prof-fb",
                "name": "FB",
                "domain": "facebook.com",
                "origin": "https://www.facebook.com",
                "cookies": [{"name": "c_user", "value": "123"}],
                "updatedAt": 2000,
                "lastUsedAt": 2000,
            },
            {
                "id": "prof-zalo-old",
                "name": "zalo-old",
                "domain": "zalo.me",
                "origin": "https://chat.zalo.me",
                "cookies": [{"name": "zpw_sek", "value": "old-tok"}],
                "webStorage": {"localStorage": {"z_uuid": "old-uuid"}},
                "updatedAt": 1000,
                "lastUsedAt": 1000,
            },
            {
                "id": "prof-zalo-new",
                "name": "zalo",
                "domain": "zalo.me",
                "origin": "https://chat.zalo.me",
                "cookies": [
                    {"name": "zpw_sek", "value": "new-tok"},
                    {"name": "_zlang", "value": "vn"},
                ],
                "webStorage": {
                    "origin": "https://chat.zalo.me",
                    "localStorage": {"z_uuid": '"abc-123-md5hash"'},
                },
                "updatedAt": 5000,
                "lastUsedAt": 5000,
            },
        ]

    def test_decrypt_and_select_latest_zalo_profile(self) -> None:
        text = _encrypt_nvault(self.profiles, "secret-pass")
        cookies, imei, name = extract_zalo_credentials_from_nvault(text, "secret-pass")
        self.assertEqual(name, "zalo")
        self.assertEqual(cookies, {"zpw_sek": "new-tok", "_zlang": "vn"})
        self.assertEqual(imei, "abc-123-md5hash")

        cookies_old, imei_old, name_old = extract_zalo_credentials_from_nvault(
            text, "secret-pass", profile_name="zalo-old"
        )
        self.assertEqual(name_old, "zalo-old")
        self.assertEqual(cookies_old, {"zpw_sek": "old-tok"})
        self.assertEqual(imei_old, "old-uuid")

    def test_wrong_password_and_bad_format(self) -> None:
        text = _encrypt_nvault(self.profiles, "correct")
        with self.assertRaises(NvaultError):
            decrypt_nvault(text, "wrong")
        with self.assertRaises(NvaultError):
            decrypt_nvault('{"format": "other"}', "correct")
        with self.assertRaises(NvaultError):
            decrypt_nvault("not json", "correct")

    def test_load_zalo_credentials_from_nvault_file(self) -> None:
        text = _encrypt_nvault(self.profiles, "vault-pw")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "backup.nvault"
            p.write_text(text, encoding="utf-8")
            creds = load_zalo_credentials(
                ZaloConfig(cookies_path=str(p), nvault_password="vault-pw")
            )
            self.assertEqual(creds.cookies, {"zpw_sek": "new-tok", "_zlang": "vn"})
            self.assertEqual(creds.imei, "abc-123-md5hash")

            with self.assertRaises(ValueError):
                load_zalo_credentials(ZaloConfig(cookies_path=str(p)))

    def test_extract_imei_and_find_latest_downloads(self) -> None:
        self.assertEqual(extract_imei_from_web_storage({"sessionStorage": {"Z_UUID": "sess-99"}}), "sess-99")
        self.assertEqual(extract_imei_from_web_storage({}), "")
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.assertIsNone(find_latest_nvault_in_downloads(d))
            older = d / "old.nvault"
            newer = d / "new.nvault"
            older.write_text("{}", encoding="utf-8")
            newer.write_text("{}", encoding="utf-8")
            import os

            os.utime(older, (1000, 1000))
            os.utime(newer, (2000, 2000))
            self.assertEqual(find_latest_nvault_in_downloads(d), newer)

    def test_upsert_env_values_preserves_comments_and_other_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "# Comment line\nGEMINI_API_KEY=keep-me\nPERSONAL_ZALO_IMEI=old\n",
                encoding="utf-8",
            )
            upsert_env_values(
                env_file,
                {
                    "PERSONAL_ZALO_IMEI": "new-imei",
                    "PERSONAL_ZALO_COOKIES_PATH": "./cookies.json",
                },
            )
            lines = env_file.read_text(encoding="utf-8").splitlines()
            self.assertIn("# Comment line", lines)
            self.assertIn("GEMINI_API_KEY=keep-me", lines)
            self.assertIn("PERSONAL_ZALO_IMEI=new-imei", lines)
            self.assertIn("PERSONAL_ZALO_COOKIES_PATH=./cookies.json", lines)


if __name__ == "__main__":
    unittest.main()
