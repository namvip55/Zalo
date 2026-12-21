from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.config import ZaloConfig
from app.cookies import load_zalo_credentials, normalize_cookies


class TestCookies(unittest.TestCase):
    def test_dict_and_json_dict(self) -> None:
        self.assertEqual(normalize_cookies({"zpw_sek": "abc", "a": 123}), {"zpw_sek": "abc", "a": "123"})
        self.assertEqual(normalize_cookies('{"zpw_sek": "xyz", "k": "v"}'), {"zpw_sek": "xyz", "k": "v"})

    def test_chrome_cookie_array(self) -> None:
        raw = json.dumps(
            [
                {"name": "zpw_sek", "value": "token1", "domain": ".zalo.me"},
                {"name": "_gid", "value": "gid2"},
                {"name": "", "value": "ignore"},
            ]
        )
        self.assertEqual(normalize_cookies(raw), {"zpw_sek": "token1", " _gid".strip(): "gid2"})

    def test_raw_cookie_header_string(self) -> None:
        raw = "zpw_sek=abc=123; _zlang=vn; empty="
        self.assertEqual(normalize_cookies(raw), {"zpw_sek": "abc=123", "_zlang": "vn", "empty": ""})

    def test_zca_js_session_json_auto_extracts_meta(self) -> None:
        session = {
            "cookie": {
                "cookies": [
                    {"key": "zpw_sek", "value": "sec999"},
                    {"key": "zpsid", "value": "sid111"},
                ]
            },
            "imei": "device-imei-42",
            "userAgent": "CustomAgent/1.0",
        }
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "session.json"
            p.write_text(json.dumps(session), encoding="utf-8")
            creds = load_zalo_credentials(ZaloConfig(cookies_path=str(p)))
            self.assertEqual(creds.cookies, {"zpw_sek": "sec999", "zpsid": "sid111"})
            self.assertEqual(creds.imei, "device-imei-42")
            self.assertEqual(creds.user_agent, "CustomAgent/1.0")

    def test_malformed_input_and_missing_file(self) -> None:
        self.assertEqual(normalize_cookies(None), {})
        self.assertEqual(normalize_cookies(""), {})
        self.assertEqual(normalize_cookies("not-a-cookie-pair"), {})
        with self.assertRaises(FileNotFoundError):
            load_zalo_credentials(ZaloConfig(cookies_path="does-not-exist-999.json"))


if __name__ == "__main__":
    unittest.main()
