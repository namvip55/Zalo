from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.ai_router import AiReplyResult, AiRouter
from app.bot import DmReplyEngine
from app.config import AiConfig, AppConfig, ProviderSettings, ZaloConfig
from app.db import BotDatabase
from app.stickers import StickerStore, extract_sticker_from_message, parse_sticker_tag, parse_sticker_tags


class _StickerFakeRouter(AiRouter):
    def __init__(self, reply_text: str) -> None:
        super().__init__(AiConfig(provider_settings=ProviderSettings(gemini_api_key="dummy")))
        self.reply_text = reply_text
        self.notes: list[str] = []

    def generate_reply(self, *, history, user_message, sender_name="", extra_system_note=""):
        self.notes.append(extra_system_note)
        return AiReplyResult(
            text=self.reply_text,
            provider="groq",
            model="qwen/qwen3.8-27b",
            latency_ms=33,
            attempts=(),
        )


class _StickerFakeTransport:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.stickers: list[dict] = []

    def send_reply(self, *, text, reply_msg, thread_id, quote):
        self.sent.append({"text": text, "thread_id": thread_id, "quote": quote})
        return "msg-1"

    def send_sticker(self, *, sticker_type, sticker_id, cate_id, thread_id):
        self.stickers.append(
            {
                "sticker_type": sticker_type,
                "sticker_id": sticker_id,
                "cate_id": cate_id,
                "thread_id": thread_id,
            }
        )
        return "stk-1"

    def set_typing(self, thread_id: str) -> None:
        pass

    def mark_as_read(self, *, msg_id, cli_msg_id, sender_id, thread_id) -> None:
        pass

    def fetch_display_name(self, user_id: str, message_object) -> str:
        return "Quyền"


class TestStickers(unittest.TestCase):
    def test_extract_sticker_and_parse_tag(self) -> None:
        self.assertEqual(
            extract_sticker_from_message(
                {"id": 123, "catId": 45, "type": 7},
                SimpleNamespace(msgType="chat.sticker"),
            ),
            (123, 45, 7),
        )
        self.assertIsNone(
            extract_sticker_from_message("xin chào", SimpleNamespace(msgType="webchat"))
        )
        self.assertEqual(
            parse_sticker_tag("Ok nha [sticker:cuoi] [sticker:ok]"),
            ("Ok nha", "cuoi"),
        )
        self.assertEqual(parse_sticker_tag("[sticker:chao]"), ("", "chao"))

    def test_sticker_store_crud_and_prompt_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StickerStore(Path(tmp) / "stickers.json")
            e1, added1 = store.add(10, 20, 7)
            e1_dup, added_dup = store.add(10, 20, 7)
            self.assertTrue(added1)
            self.assertFalse(added_dup)
            self.assertEqual(e1.name, "s1")
            self.assertEqual(e1_dup.name, "s1")

            renamed = store.rename(1, "cuoi", "cười vui")
            self.assertEqual(renamed.name, "cuoi")
            self.assertEqual(renamed.desc, "cười vui")
            self.assertIn("cuoi (cười vui)", store.format_prompt_hint())
            self.assertIsNotNone(store.find_by_name("CUOI"))

            removed = store.remove(1)
            self.assertEqual(removed.sticker_id, 10)
            self.assertEqual(store.list_entries(), [])

    def test_auto_capture_in_cloud_and_send_with_ai_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = BotDatabase(Path(tmp) / "bot.db")
            stickers_path = Path(tmp) / "stickers.json"
            router = _StickerFakeRouter("Haha chuẩn luôn Quyền ơi [sticker:cuoi]")
            transport = _StickerFakeTransport()
            now_ms = 1_760_000_000_000
            cfg = AppConfig(
                db_path=str(Path(tmp) / "bot.db"),
                zalo=ZaloConfig(),
                ai=AiConfig(
                    enabled=True,
                    dry_run=False,
                    debounce_ms=0,
                    reply_delay_ms=0,
                    user_cooldown_ms=0,
                    stickers_enabled=True,
                    stickers_path=str(stickers_path),
                    sticker_chance=1.0,
                    provider_settings=ProviderSettings(groq_api_key="dummy"),
                ),
            )
            engine = DmReplyEngine(
                config=cfg,
                db=db,
                ai_router=router,
                transport=transport,
                own_uid="999",
                started_at_ms=now_ms,
                sleep_fn=lambda _s: None,
                now_ms_fn=lambda: now_ms,
                jitter_fn=lambda: 0,
                random_fn=lambda: 0.1,
            )
            try:
                # 1. Owner drops sticker into "Cloud của tôi" (thread_id == own_uid)
                engine.on_incoming_message(
                    mid="c1",
                    author_id="999",
                    message={"id": 888, "catId": 77, "type": 7},
                    message_object=SimpleNamespace(uidFrom="0", ts=str(now_ms), msgType="chat.sticker"),
                    thread_id="999",
                    thread_type=SimpleNamespace(name="USER"),
                )
                self.assertEqual(transport.sent, [])
                self.assertEqual(transport.stickers, [])
                entries = engine.sticker_store.list_entries()
                self.assertEqual(len(entries), 1)
                engine.sticker_store.rename(1, "cuoi", "cười ha ha")

                # 2. Contact sends DM -> AI attaches [sticker:cuoi] -> tag stripped & sticker sent!
                engine.on_incoming_message(
                    mid="u1",
                    author_id="111",
                    message="nay vui ghê",
                    message_object=SimpleNamespace(uidFrom="111", ts=str(now_ms + 100), msgType="webchat"),
                    thread_id="111",
                    thread_type=SimpleNamespace(name="USER"),
                )
                self.assertIn("cuoi (cười ha ha)", router.notes[0])
                self.assertEqual(transport.sent[0]["text"], "Haha chuẩn luôn Quyền ơi")
                self.assertEqual(
                    transport.stickers,
                    [{"sticker_type": 7, "sticker_id": 888, "cate_id": 77, "thread_id": "111"}],
                )
            finally:
                db.close()

    def test_auto_capture_via_separate_cloud_thread_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = BotDatabase(Path(tmp) / "bot.db")
            stickers_path = Path(tmp) / "stickers.json"
            router = _StickerFakeRouter("unused")
            transport = _StickerFakeTransport()
            now_ms = 1_760_000_000_000
            cfg = AppConfig(
                db_path=str(Path(tmp) / "bot.db"),
                zalo=ZaloConfig(),
                ai=AiConfig(
                    enabled=True,
                    dry_run=False,
                    debounce_ms=0,
                    reply_delay_ms=0,
                    stickers_enabled=True,
                    stickers_path=str(stickers_path),
                    provider_settings=ProviderSettings(groq_api_key="dummy"),
                ),
            )
            engine = DmReplyEngine(
                config=cfg,
                db=db,
                ai_router=router,
                transport=transport,
                own_uid="636317215721682479",
                cloud_thread_id="4856986667684138652",
                started_at_ms=now_ms,
                sleep_fn=lambda _s: None,
                now_ms_fn=lambda: now_ms,
                jitter_fn=lambda: 0,
            )
            try:
                engine.on_incoming_message(
                    mid="cloud-1",
                    author_id="636317215721682479",
                    message={"id": 42831, "catId": 11752, "type": 3},
                    message_object=SimpleNamespace(uidFrom="0", ts=str(now_ms), msgType="chat.sticker"),
                    thread_id="4856986667684138652",
                    thread_type=SimpleNamespace(name="USER"),
                )
                self.assertEqual(transport.sent, [])
                self.assertEqual(transport.stickers, [])
                self.assertIsNone(db.get_bot_state("ai_handover_until:4856986667684138652"))
                entries = engine.sticker_store.list_entries()
                self.assertEqual(len(entries), 1)
                self.assertEqual((entries[0].sticker_id, entries[0].cate_id, entries[0].sticker_type), (42831, 11752, 3))
            finally:
                db.close()

    def test_bare_and_variant_sticker_tags(self) -> None:
        known = ["ninh", "hoi_cham"]
        self.assertEqual(
            parse_sticker_tag("bỏ qua cho em.\n[ninh]", known_names=known),
            ("bỏ qua cho em.", "ninh"),
        )
        self.assertEqual(
            parse_sticker_tag("cụ thể được.\n[hoi_cham]", known_names=known),
            ("cụ thể được.", "hoi_cham"),
        )
        self.assertEqual(
            parse_sticker_tag("Ủa sao thế [hoi-cham]", known_names=known),
            ("Ủa sao thế", "hoi_cham"),
        )
        self.assertEqual(
            parse_sticker_tag("Dạ ok anh [sticker=hoi_cham]", known_names=known),
            ("Dạ ok anh", "hoi_cham"),
        )
        self.assertEqual(
            parse_sticker_tag("Dạ ok anh [sticker ninh]", known_names=known),
            ("Dạ ok anh", "ninh"),
        )
        self.assertEqual(
            parse_sticker_tag("[1] Lưu ý [quan trọng]", known_names=known),
            ("[1] Lưu ý [quan trọng]", None),
        )

    def test_bare_sticker_tag_stripped_and_sent_by_engine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = BotDatabase(Path(tmp) / "bot.db")
            stickers_path = Path(tmp) / "stickers.json"
            store = StickerStore(stickers_path)
            store.add(17027, 10068, 3, name="ninh", desc="nịnh nọt")
            store.add(38578, 11482, 3, name="hoi_cham", desc="khó hiểu")

            router = _StickerFakeRouter("Dạ để em nhắn lại nha\n[ninh]")
            transport = _StickerFakeTransport()
            now_ms = 1_760_000_000_000
            cfg = AppConfig(
                db_path=str(Path(tmp) / "bot.db"),
                zalo=ZaloConfig(),
                ai=AiConfig(
                    enabled=True,
                    dry_run=False,
                    debounce_ms=0,
                    reply_delay_ms=0,
                    user_cooldown_ms=0,
                    stickers_enabled=True,
                    stickers_path=str(stickers_path),
                    sticker_chance=1.0,
                    provider_settings=ProviderSettings(groq_api_key="dummy"),
                ),
            )
            engine = DmReplyEngine(
                config=cfg,
                db=db,
                ai_router=router,
                transport=transport,
                own_uid="999",
                started_at_ms=now_ms,
                sleep_fn=lambda _s: None,
                now_ms_fn=lambda: now_ms,
                jitter_fn=lambda: 0,
                random_fn=lambda: 0.99,
            )
            try:
                engine.on_incoming_message(
                    mid="b1",
                    author_id="111",
                    message="cảm ơn nhé",
                    message_object=SimpleNamespace(uidFrom="111", ts=str(now_ms + 100), msgType="webchat"),
                    thread_id="111",
                    thread_type=SimpleNamespace(name="USER"),
                )
                self.assertEqual(transport.sent[0]["text"], "Dạ để em nhắn lại nha")
                self.assertNotIn("[ninh]", transport.sent[0]["text"])
                self.assertEqual(
                    transport.stickers,
                    [{"sticker_type": 3, "sticker_id": 17027, "cate_id": 10068, "thread_id": "111"}],
                )
                self.assertIn("[sticker:ninh]", router.notes[0])
                self.assertIsNotNone(store.find_by_name("hoi-cham"))
            finally:
                db.close()

    def test_multi_sticker_parse_and_duplicate_send(self) -> None:
        known = ["cuoi", "ninh", "ok"]
        self.assertEqual(
            parse_sticker_tags("Haha [sticker:cuoi] [sticker:cuoi]", known_names=known, max_count=3),
            ("Haha", ["cuoi", "cuoi"]),
        )
        self.assertEqual(
            parse_sticker_tags("Oke [cuoi] [sticker:ninh] [ok] [cuoi]", known_names=known, max_count=3),
            ("Oke", ["cuoi", "ninh", "ok"]),
        )
        self.assertEqual(
            parse_sticker_tags("[sticker:cuoi] [sticker:cuoi]", known_names=known, max_count=3),
            ("", ["cuoi", "cuoi"]),
        )

        with tempfile.TemporaryDirectory() as tmp:
            db = BotDatabase(Path(tmp) / "bot.db")
            stickers_path = Path(tmp) / "stickers.json"
            store = StickerStore(stickers_path)
            store.add(101, 201, 3, name="cuoi", desc="cười to")

            router = _StickerFakeRouter("Ok đại ca [sticker:cuoi] [sticker:cuoi]")
            transport = _StickerFakeTransport()
            now_ms = 1_760_000_000_000
            cfg = AppConfig(
                db_path=str(Path(tmp) / "bot.db"),
                zalo=ZaloConfig(),
                ai=AiConfig(
                    enabled=True,
                    dry_run=False,
                    debounce_ms=0,
                    reply_delay_ms=0,
                    user_cooldown_ms=0,
                    stickers_enabled=True,
                    stickers_path=str(stickers_path),
                    sticker_chance=1.0,
                    max_stickers_per_reply=3,
                    provider_settings=ProviderSettings(groq_api_key="dummy"),
                ),
            )
            engine = DmReplyEngine(
                config=cfg,
                db=db,
                ai_router=router,
                transport=transport,
                own_uid="999",
                started_at_ms=now_ms,
                sleep_fn=lambda _s: None,
                now_ms_fn=lambda: now_ms,
                jitter_fn=lambda: 0,
                random_fn=lambda: 0.0,
            )
            try:
                engine.on_incoming_message(
                    mid="m1",
                    author_id="111",
                    message="nay vui quá",
                    message_object=SimpleNamespace(uidFrom="111", ts=str(now_ms + 100), msgType="webchat"),
                    thread_id="111",
                    thread_type=SimpleNamespace(name="USER"),
                )
                self.assertEqual(transport.sent[0]["text"], "Ok đại ca")
                self.assertEqual(len(transport.stickers), 2)
                self.assertEqual([s["sticker_id"] for s in transport.stickers], [101, 101])
            finally:
                db.close()

    def test_sticker_only_reply_bypasses_chance_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = BotDatabase(Path(tmp) / "bot.db")
            stickers_path = Path(tmp) / "stickers.json"
            store = StickerStore(stickers_path)
            store.add(555, 666, 3, name="cuoi", desc="cười")

            router = _StickerFakeRouter("[sticker:cuoi] [sticker:cuoi]")
            transport = _StickerFakeTransport()
            now_ms = 1_760_000_000_000
            cfg = AppConfig(
                db_path=str(Path(tmp) / "bot.db"),
                zalo=ZaloConfig(),
                ai=AiConfig(
                    enabled=True,
                    dry_run=False,
                    debounce_ms=0,
                    reply_delay_ms=0,
                    user_cooldown_ms=0,
                    stickers_enabled=True,
                    stickers_path=str(stickers_path),
                    sticker_chance=0.0,
                    max_stickers_per_reply=3,
                    provider_settings=ProviderSettings(groq_api_key="dummy"),
                ),
            )
            engine = DmReplyEngine(
                config=cfg,
                db=db,
                ai_router=router,
                transport=transport,
                own_uid="999",
                started_at_ms=now_ms,
                sleep_fn=lambda _s: None,
                now_ms_fn=lambda: now_ms,
                jitter_fn=lambda: 0,
                random_fn=lambda: 0.99,
            )
            try:
                engine.on_incoming_message(
                    mid="s1",
                    author_id="111",
                    message="haha",
                    message_object=SimpleNamespace(uidFrom="111", ts=str(now_ms + 100), msgType="webchat"),
                    thread_id="111",
                    thread_type=SimpleNamespace(name="USER"),
                )
                self.assertEqual(transport.sent, [])
                self.assertEqual([s["sticker_id"] for s in transport.stickers], [555, 555])
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
