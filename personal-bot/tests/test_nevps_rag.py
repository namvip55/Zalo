from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from app.ai_router import AiReplyResult, AiRouter
from app.bot import DmReplyEngine, build_hanoi_time_context
from app.config import AiConfig, AppConfig, ProviderSettings, ZaloConfig
from app.db import BotDatabase
from app.nevps_rag import (
    LiveCatalogFetcher,
    NevpsKnowledgeBase,
    NevpsRagService,
    detect_message_intent,
    format_catalog_plans,
    strip_accents,
)
from app.stickers import StickerStore


class _CapturingRouter(AiRouter):
    def __init__(self, reply_text: str = "Em nghe ạ!") -> None:
        super().__init__(AiConfig(provider_settings=ProviderSettings(gemini_api_key="dummy")))
        self.reply_text = reply_text
        self.calls: list[dict] = []

    def generate_reply(
        self,
        *,
        history,
        user_message,
        sender_name="",
        extra_system_note="",
        system_prompt_override=None,
    ):
        self.calls.append(
            {
                "history": list(history),
                "user_message": user_message,
                "sender_name": sender_name,
                "extra_system_note": extra_system_note,
                "system_prompt_override": system_prompt_override,
            }
        )
        return AiReplyResult(
            text=self.reply_text,
            provider="groq#1",
            model="qwen/qwen3.8-27b",
            latency_ms=15,
            attempts=(),
        )


class _FakeTransport:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.stickers: list[dict] = []
        self._counter = 100

    def send_reply(self, *, text, reply_msg, thread_id, quote):
        self._counter += 1
        msg_id = f"bot-{self._counter}"
        self.sent.append({"msg_id": msg_id, "text": text, "thread_id": thread_id, "quote": quote})
        return msg_id

    def send_sticker(self, *, sticker_type, sticker_id, cate_id, thread_id):
        self._counter += 1
        self.stickers.append({"thread_id": thread_id, "sticker_id": sticker_id})
        return f"stk-{self._counter}"

    def set_typing(self, thread_id: str) -> None:
        pass

    def mark_as_read(self, *, msg_id, cli_msg_id, sender_id, thread_id) -> None:
        pass

    def fetch_display_name(self, user_id: str, message_object) -> str:
        return str(getattr(message_object, "dName", "") or f"User-{user_id}")


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def _msg_obj(*, uid_from: str, ts_ms: int, dname: str = "Khách Test"):
    return SimpleNamespace(uidFrom=uid_from, ts=str(ts_ms), cliMsgId="cli1", dName=dname)


class TestNevpsRagModule(unittest.TestCase):
    def setUp(self) -> None:
        self.kb_path = Path(__file__).resolve().parent.parent / "knowledge" / "nevps_kb.md"
        self.kb = NevpsKnowledgeBase.from_markdown_file(self.kb_path)

    def test_strip_accents_and_kb_loaded(self) -> None:
        self.assertEqual(strip_accents("Đổi mật khẩu VPS ở đâu?"), "doi mat khau vps o dau?")
        self.assertGreaterEqual(len(self.kb.chunks), 12)

    def test_search_key_topics(self) -> None:
        cases = (
            ("treo nro nen dung goi nao", "microemulator"),
            ("ldplayer bluestacks chay duoc khong", "khong ho tro"),
            ("ubuntu mat mang ssh timeout", "changip"),
            ("upload file zip tu dien thoai", "80mb"),
            ("ai mcp antigravity", "customer-agent"),
            ("nap tien vietqr bao lau cong", "15 phut"),
        )
        for query, expected_substr in cases:
            results = self.kb.search(query, top_k=3)
            self.assertTrue(results, f"No results for {query!r}")
            blob = strip_accents("\n".join(f"{r.title} {r.content}" for r in results))
            self.assertIn(expected_substr, blob, f"Expected {expected_substr!r} in results for {query!r}")

    def test_detect_message_intent_priority(self) -> None:
        self.assertEqual(detect_message_intent("alo anh oi"), None)
        self.assertEqual(detect_message_intent("giá VPS 2-2 bao nhiêu vậy shop?"), "customer")
        self.assertEqual(detect_message_intent("máy ubuntu mất mạng rồi"), "customer")
        self.assertEqual(detect_message_intent("tối nay về nhà ăn cơm nhé"), "personal")
        self.assertEqual(detect_message_intent("mày ơi đi nhậu không"), "personal")
        # Friend asking about VPS -> customer takes precedence so price/specs stay accurate.
        self.assertEqual(detect_message_intent("mày ơi cho tao thuê vps 1-1"), "customer")

    def test_live_catalog_fetcher_cache_and_fallback(self) -> None:
        calls = 0
        now = [1000.0]
        sample_payload = {
            "ok": True,
            "plans": [
                {
                    "name": "VPS 1-1 IP NAT",
                    "cpu": "1 Cpu",
                    "ram": "1 GB Ram",
                    "disk": "15G",
                    "stock": 12,
                    "is_visible": True,
                    "sell_prices": {"1d": 1200, "monthly": 24000},
                },
                {
                    "name": "VPS 4-8 IP NAT",
                    "cpu": "4 Cpu",
                    "ram": "8 GB Ram",
                    "disk": "80G",
                    "stock": 0,
                    "is_visible": True,
                    "sell_prices": {"monthly": 114000},
                },
                {
                    "name": "Hidden Plan",
                    "is_visible": False,
                    "sell_prices": {"monthly": 999999},
                },
            ],
        }

        def fake_get(url, headers=None, timeout=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                return _FakeResponse(200, sample_payload)
            return _FakeResponse(503, {})

        fetcher = LiveCatalogFetcher(ttl_sec=600, http_get=fake_get, now_fn=lambda: now[0])
        first = fetcher.get_formatted_catalog()
        self.assertIn("VPS 1-1 IP NAT", first)
        self.assertIn("1.200đ", first)
        self.assertIn("[Còn 12]", first)
        self.assertIn("[Tạm hết hàng]", first)
        self.assertNotIn("Hidden Plan", first)
        self.assertEqual(calls, 1)

        # Within TTL -> cache hit
        now[0] += 100.0
        second = fetcher.get_formatted_catalog()
        self.assertEqual(second, first)
        self.assertEqual(calls, 1)

        # After TTL expires and upstream returns 503 -> keeps stale good text
        now[0] += 600.0
        third = fetcher.get_formatted_catalog()
        self.assertEqual(third, first)
        self.assertEqual(calls, 2)

        # Backoff skips immediate retry within 60s
        now[0] += 10.0
        fourth = fetcher.get_formatted_catalog()
        self.assertEqual(fourth, first)
        self.assertEqual(calls, 2)

        self.assertEqual(format_catalog_plans({}), "")


class TestContactModeRouting(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "bot.db"
        self.db = BotDatabase(self.db_path)
        self.stickers_path = Path(self.tmp.name) / "stickers.json"
        self.store = StickerStore(self.stickers_path)
        self.store.add(1001, 2001, 1)
        self.store.rename(1, "cuoi", "cười vui")
        self.clock_ms = 1_760_000_000_000
        self.transport = _FakeTransport()
        self.router = _CapturingRouter("Dạ chào anh! [sticker:cuoi]")

        kb_path = Path(__file__).resolve().parent.parent / "knowledge" / "nevps_kb.md"
        fetcher = LiveCatalogFetcher(
            http_get=lambda *_a, **_k: _FakeResponse(
                200,
                {
                    "plans": [
                        {
                            "name": "VPS 2-2 IP NAT",
                            "cpu": "2 Cpu",
                            "ram": "2 GB Ram",
                            "disk": "25G",
                            "stock": 9,
                            "sell_prices": {"1d": 2400, "monthly": 42000},
                        }
                    ]
                },
            )
        )
        self.rag = NevpsRagService.from_config(
            knowledge_path=kb_path,
            catalog_url="https://example.invalid/catalog",
        )
        self.rag.catalog_fetcher = fetcher

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _make_engine(self) -> DmReplyEngine:
        cfg = AppConfig(
            db_path=str(self.db_path),
            zalo=ZaloConfig(),
            ai=AiConfig(
                enabled=True,
                dry_run=False,
                debounce_ms=0,
                reply_delay_ms=0,
                user_cooldown_ms=0,
                human_handover_min=30,
                system_prompt="PERSONAL_PROMPT_DE_ANH_NAM",
                customer_system_prompt="CUSTOMER_PROMPT_NEVPS",
                neutral_system_prompt="NEUTRAL_PROMPT_POLITE",
                stickers_enabled=True,
                stickers_path=str(self.stickers_path),
                sticker_chance=1.0,
                rag_enabled=True,
                provider_settings=ProviderSettings(gemini_api_key="dummy"),
            ),
        )
        return DmReplyEngine(
            config=cfg,
            db=self.db,
            ai_router=self.router,
            transport=self.transport,
            own_uid="999",
            cloud_thread_id="cloud-999",
            started_at_ms=self.clock_ms,
            rag_service=self.rag,
            sleep_fn=lambda _s: None,
            now_ms_fn=lambda: self.clock_ms,
            jitter_fn=lambda: 0,
            random_fn=lambda: 0.0,
        )

    def _send_user(self, engine: DmReplyEngine, *, tid: str, mid: str, text: str) -> None:
        self.clock_ms += 1000
        engine.on_incoming_message(
            mid=mid,
            author_id=tid,
            message=text,
            message_object=_msg_obj(uid_from=tid, ts_ms=self.clock_ms),
            thread_id=tid,
            thread_type=SimpleNamespace(name="USER"),
        )

    def _send_owner(self, engine: DmReplyEngine, *, tid: str, mid: str, text: str) -> None:
        self.clock_ms += 1000
        engine.on_incoming_message(
            mid=mid,
            author_id="999",
            message=text,
            message_object=_msg_obj(uid_from="0", ts_ms=self.clock_ms),
            thread_id=tid,
            thread_type=SimpleNamespace(name="USER"),
        )

    def test_default_personal_then_auto_customer_sticky_with_rag_and_no_stickers(self) -> None:
        engine = self._make_engine()
        # 1. Ambiguous greeting -> defaults straight to personal prompt, GMT+7 time context, allows stickers, no RAG
        self._send_user(engine, tid="u1", mid="m1", text="Chào bạn")
        call1 = self.router.calls[-1]
        self.assertIsNone(call1["system_prompt_override"])
        self.assertIn("GMT+7 Hà Nội", call1["extra_system_note"])
        self.assertNotIn("DỮ LIỆU NEVPS CHÍNH THỨC", call1["extra_system_note"])
        self.assertIn("sticker", call1["extra_system_note"].lower())
        self.assertEqual(len(self.transport.stickers), 1)

        # 2. Mentions VPS -> customer prompt, live catalog + KB RAG, GMT+7 time context, no sticker
        self.transport.stickers.clear()
        self._send_user(engine, tid="u1", mid="m2", text="Giá VPS 2-2 treo NRO bao nhiêu vậy?")
        call2 = self.router.calls[-1]
        self.assertEqual(call2["system_prompt_override"], "CUSTOMER_PROMPT_NEVPS")
        self.assertIn("GMT+7 Hà Nội", call2["extra_system_note"])
        self.assertIn("DỮ LIỆU NEVPS CHÍNH THỨC", call2["extra_system_note"])
        self.assertIn("42.000đ", call2["extra_system_note"])
        self.assertNotIn("sticker", call2["extra_system_note"].lower())
        self.assertEqual(self.transport.stickers, [])

        # 3. Follow-up without keywords -> stays sticky customer!
        self._send_user(engine, tid="u1", mid="m3", text="Ok để anh chuyển luôn nhé")
        call3 = self.router.calls[-1]
        self.assertEqual(call3["system_prompt_override"], "CUSTOMER_PROMPT_NEVPS")
        self.assertIn("DỮ LIỆU NEVPS CHÍNH THỨC", call3["extra_system_note"])

    def test_personal_chat_uses_personal_prompt_no_rag_and_allows_stickers(self) -> None:
        engine = self._make_engine()
        self._send_user(engine, tid="friend-1", mid="f1", text="Tối nay đi nhậu không mày ơi?")
        call = self.router.calls[-1]
        self.assertIsNone(call["system_prompt_override"])
        self.assertNotIn("DỮ LIỆU NEVPS CHÍNH THỨC", call["extra_system_note"])
        self.assertIn("sticker", call["extra_system_note"].lower())
        self.assertEqual(len(self.transport.stickers), 1)

    def test_owner_mode_commands_and_cloud_modes_summary(self) -> None:
        engine = self._make_engine()
        # /mode ban locks friend thread even if they mention VPS, and does NOT trigger handover
        self._send_owner(engine, tid="u2", mid="o1", text="/mode ban")
        self.assertIsNone(self.db.get_bot_state("ai_handover_until:u2"))
        self.assertTrue(any("BẠN BÈ/GIA ĐÌNH" in s["text"] for s in self.transport.sent if s["thread_id"] == "cloud-999"))
        self.assertFalse(any(s["thread_id"] == "u2" for s in self.transport.sent))

        self._send_user(engine, tid="u2", mid="m21", text="Thuê vps 2-2 bao nhiêu mày?")
        self.assertIsNone(self.router.calls[-1]["system_prompt_override"])
        self.assertNotIn("DỮ LIỆU NEVPS CHÍNH THỨC", self.router.calls[-1]["extra_system_note"])

        # /mode vps locks thread as customer
        self._send_owner(engine, tid="u3", mid="o2", text="/mode vps")
        self._send_user(engine, tid="u3", mid="m31", text="Alo em")
        self.assertEqual(self.router.calls[-1]["system_prompt_override"], "CUSTOMER_PROMPT_NEVPS")
        self.assertIn("DỮ LIỆU NEVPS CHÍNH THỨC", self.router.calls[-1]["extra_system_note"])

        # /bot modes reports both manual labels
        self._send_owner(engine, tid="cloud-999", mid="c1", text="/bot modes")
        cloud_msgs = [s["text"] for s in self.transport.sent if s["thread_id"] == "cloud-999"]
        self.assertTrue(any("u3" in m and "u2" in m for m in cloud_msgs))

        # /mode auto restores default personal mode for ambiguous greeting
        self._send_owner(engine, tid="u3", mid="o3", text="/mode auto")
        self._send_user(engine, tid="u3", mid="m32", text="Chào bạn")
        self.assertIsNone(self.router.calls[-1]["system_prompt_override"])
        self.assertIn("GMT+7 Hà Nội", self.router.calls[-1]["extra_system_note"])

    def test_hanoi_time_context_and_cloud_status_command(self) -> None:
        hanoi = timezone(timedelta(hours=7))
        night_ms = int(datetime(2026, 12, 31, 23, 45, tzinfo=hanoi).timestamp() * 1000)
        lunch_ms = int(datetime(2026, 12, 31, 12, 15, tzinfo=hanoi).timestamp() * 1000)
        night_note = build_hanoi_time_context(night_ms, contact_mode="personal")
        self.assertIn("23:45", night_note)
        self.assertIn("đang ngủ", night_note)
        customer_night = build_hanoi_time_context(night_ms, contact_mode="customer")
        self.assertIn("24/7", customer_night)
        lunch_note = build_hanoi_time_context(lunch_ms, contact_mode="personal")
        self.assertIn("nghỉ trưa", lunch_note)
        override_note = build_hanoi_time_context(night_ms, owner_status="đang đi cafe với bạn")
        self.assertIn("đang đi cafe với bạn", override_note)

        engine = self._make_engine()
        self._send_owner(engine, tid="cloud-999", mid="st1", text="/status đang bận họp")
        self.assertEqual(self.db.get_bot_state("ai_owner_status"), "đang bận họp")
        self._send_user(engine, tid="f-st", mid="fs1", text="anh Nam đâu rồi")
        self.assertIn("đang bận họp", self.router.calls[-1]["extra_system_note"])

        self._send_owner(engine, tid="cloud-999", mid="st2", text="/status auto")
        self.assertIsNone(self.db.get_bot_state("ai_owner_status"))
        self._send_user(engine, tid="f-st", mid="fs2", text="ơi")
        self.assertNotIn("đang bận họp", self.router.calls[-1]["extra_system_note"])


if __name__ == "__main__":
    unittest.main()
