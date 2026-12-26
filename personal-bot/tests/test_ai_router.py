from __future__ import annotations

import unittest

from app.ai_router import AiExhaustedError, AiRouter, truncate_reply
from app.config import AiConfig, ProviderSettings
from app.main import mask_api_key


class _FakeResponse:
    def __init__(self, status_code: int, payload=None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        return self._payload


class TestAiRouter(unittest.TestCase):
    def test_gemini_success_uses_header_not_url(self) -> None:
        calls: list[dict] = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append({"url": url, "headers": headers or {}, "json": json or {}, "timeout": timeout})
            return _FakeResponse(
                200,
                {
                    "candidates": [
                        {"content": {"parts": [{"text": "Chào bạn! Mình là trợ lý."}]}}
                    ]
                },
            )

        cfg = AiConfig(
            providers=("gemini", "groq"),
            provider_settings=ProviderSettings(gemini_api_key="gem-secret-key", gemini_model="gemini-2.5-flash"),
        )
        router = AiRouter(cfg, http_post=fake_post)
        res = router.generate_reply(
            history=[{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}],
            user_message="Bạn khỏe không?",
            sender_name="Nam",
        )

        self.assertEqual(res.provider, "gemini")
        self.assertEqual(res.model, "gemini-2.5-flash")
        self.assertEqual(res.text, "Chào bạn! Mình là trợ lý.")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("gem-secret-key", calls[0]["url"])
        self.assertEqual(calls[0]["headers"].get("x-goog-api-key"), "gem-secret-key")
        self.assertIn("systemInstruction", calls[0]["json"])

    def test_429_fallback_and_circuit_breaker(self) -> None:
        clock = [1000.0]
        called_providers: list[str] = []

        def fake_post(url, headers=None, json=None, timeout=None):
            if "generativelanguage.googleapis.com" in url:
                called_providers.append("gemini")
                return _FakeResponse(429, text="quota exceeded")
            if "api.groq.com" in url:
                called_providers.append("groq")
                return _FakeResponse(
                    200,
                    {"choices": [{"message": {"content": "Trả lời từ Groq"}}]},
                )
            raise AssertionError(f"Unexpected URL: {url}")

        cfg = AiConfig(
            providers=("gemini", "groq"),
            provider_settings=ProviderSettings(gemini_api_key="g-key", groq_api_key="q-key"),
        )
        router = AiRouter(cfg, http_post=fake_post, now_fn=lambda: clock[0])

        res1 = router.generate_reply(history=[], user_message="Xin chào")
        self.assertEqual(res1.provider, "groq")
        self.assertEqual(called_providers, ["gemini", "groq"])
        self.assertEqual(len(res1.attempts), 1)
        self.assertEqual(res1.attempts[0].provider, "gemini")

        # Next call within 60s cooldown should skip gemini directly
        called_providers.clear()
        res2 = router.generate_reply(history=[], user_message="Câu 2")
        self.assertEqual(res2.provider, "groq")
        self.assertEqual(called_providers, ["groq"])

        # After cooldown expires, gemini is retried
        clock[0] += 61.0
        called_providers.clear()
        res3 = router.generate_reply(history=[], user_message="Câu 3")
        self.assertEqual(res3.provider, "groq")
        self.assertEqual(called_providers, ["gemini", "groq"])

    def test_multi_hop_fallback_to_openrouter_and_custom(self) -> None:
        seen: list[str] = []

        def fake_post(url, headers=None, json=None, timeout=None):
            if "generativelanguage.googleapis.com" in url:
                seen.append("gemini")
                return _FakeResponse(503, text="overloaded")
            if "api.groq.com" in url:
                seen.append("groq")
                return _FakeResponse(401, text="bad key")
            if "openrouter.ai" in url:
                seen.append("openrouter")
                self.assertEqual(headers.get("HTTP-Referer"), "https://example.com")
                self.assertEqual(headers.get("X-Title"), "MyBot")
                return _FakeResponse(500, text="server error")
            if "localhost:11434" in url:
                seen.append("custom")
                self.assertNotIn("Authorization", headers or {})
                return _FakeResponse(
                    200,
                    {"choices": [{"message": {"content": [{"type": "text", "text": "Từ custom Ollama"}]}}]},
                )
            raise AssertionError(f"Unexpected URL: {url}")

        cfg = AiConfig(
            providers=("gemini", "groq", "openrouter", "custom"),
            provider_settings=ProviderSettings(
                gemini_api_key="g",
                groq_api_key="q",
                openrouter_api_key="o",
                openrouter_site_url="https://example.com",
                openrouter_app_name="MyBot",
                custom_base_url="http://localhost:11434/v1",
                custom_api_key="",
                custom_model="qwen2.5:7b",
            ),
        )
        router = AiRouter(cfg, http_post=fake_post)
        res = router.generate_reply(history=[], user_message="Test")
        self.assertEqual(seen, ["gemini", "groq", "openrouter", "custom"])
        self.assertEqual(res.provider, "custom")
        self.assertEqual(res.text, "Từ custom Ollama")

    def test_all_providers_failed_aggregates_errors(self) -> None:
        def fake_post(url, headers=None, json=None, timeout=None):
            if "generativelanguage" in url:
                return _FakeResponse(429, text="rate limit")
            return _FakeResponse(502, text="bad gateway")

        cfg = AiConfig(
            providers=("gemini", "groq"),
            provider_settings=ProviderSettings(gemini_api_key="g", groq_api_key="q"),
        )
        router = AiRouter(cfg, http_post=fake_post)
        with self.assertRaises(AiExhaustedError) as ctx:
            router.generate_reply(history=[], user_message="Alo")
        self.assertEqual(len(ctx.exception.attempts), 2)
        self.assertIn("gemini", str(ctx.exception))
        self.assertIn("groq", str(ctx.exception))

    def test_truncate_reply_strips_control_chars_and_breaks_cleanly(self) -> None:
        raw = "Xin chào\x00 bạn.\nĐây là một đoạn văn rất dài dùng để kiểm tra việc cắt gọn câu trả lời tự nhiên."
        out = truncate_reply(raw, 40)
        self.assertNotIn("\x00", out)
        self.assertTrue(out.endswith("..."))
        self.assertLessEqual(len(out), 40)

    def test_truncate_reply_strips_think_blocks(self) -> None:
        raw = "<think>phân tích nội bộ\nnhiều dòng</think>\nChào bạn, mình hỗ trợ được gì ạ?"
        self.assertEqual(truncate_reply(raw, 500), "Chào bạn, mình hỗ trợ được gì ạ?")

    def test_groq_multi_key_round_robin_and_per_key_failover(self) -> None:
        clock = [2000.0]
        seen_auth: list[str] = []

        def fake_post(url, headers=None, json=None, timeout=None):
            auth = (headers or {}).get("Authorization", "")
            seen_auth.append(auth)
            if auth == "Bearer k1" and len(seen_auth) >= 3:
                return _FakeResponse(429, text="rate limit on k1")
            return _FakeResponse(200, {"choices": [{"message": {"content": f"ok:{auth}"}}]})

        ps = ProviderSettings(groq_api_key="k1", groq_api_keys=("k1", "k2", "k2"))
        self.assertEqual(ps.groq_api_keys, ("k1", "k2"))
        cfg = AiConfig(providers=("groq",), provider_settings=ps)
        router = AiRouter(cfg, http_post=fake_post, now_fn=lambda: clock[0])
        self.assertEqual(router.summarize_providers(), "groq x2 (qwen/qwen3.8-27b)")

        # Round-robin alternates k1 -> k2
        r1 = router.generate_reply(history=[], user_message="1")
        r2 = router.generate_reply(history=[], user_message="2")
        self.assertEqual(r1.provider, "groq#1")
        self.assertEqual(r2.provider, "groq#2")

        # k1 hits 429 -> immediately fails over to k2 in same request
        r3 = router.generate_reply(history=[], user_message="3")
        self.assertEqual(r3.provider, "groq#2")
        self.assertEqual(len(r3.attempts), 1)
        self.assertEqual(r3.attempts[0].provider, "groq#1")

        # During cooldown, k1 is skipped and k2 answers directly
        seen_auth.clear()
        r4 = router.generate_reply(history=[], user_message="4")
        self.assertEqual(r4.provider, "groq#2")
        self.assertEqual(seen_auth, ["Bearer k2"])

    def test_all_groq_keys_fail_falls_back_to_gemini(self) -> None:
        def fake_post(url, headers=None, json=None, timeout=None):
            if "api.groq.com" in url:
                return _FakeResponse(429, text="all groq busy")
            return _FakeResponse(200, {"candidates": [{"content": {"parts": [{"text": "from gemini"}]}}]})

        cfg = AiConfig(
            providers=("groq", "gemini"),
            provider_settings=ProviderSettings(groq_api_keys=("k1", "k2"), gemini_api_key="g1"),
        )
        router = AiRouter(cfg, http_post=fake_post)
        res = router.generate_reply(history=[], user_message="hi")
        self.assertEqual(res.provider, "gemini")
        self.assertEqual(res.text, "from gemini")
        self.assertEqual([a.provider for a in res.attempts], ["groq#1", "groq#2"])

    def test_mask_api_key(self) -> None:
        self.assertEqual(mask_api_key("gsk_1234567890abcd"), "gsk_...abcd")
        self.assertEqual(mask_api_key("short"), "*****")


if __name__ == "__main__":
    unittest.main()
