from __future__ import annotations

import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from app.ai_router import AiExhaustedError, AiReplyResult, AiRouter
from app.bot import DmReplyEngine, build_zalo_ws_heartbeat, extract_sent_msg_id
from app.config import AiConfig, AppConfig, ProviderSettings, ZaloConfig, is_within_active_hours
from app.db import BotDatabase


class _FakeRouter(AiRouter):
    def __init__(self, reply_text: str = "Chào bạn từ AI!") -> None:
        super().__init__(
            AiConfig(provider_settings=ProviderSettings(gemini_api_key="dummy")),
        )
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
            provider="gemini",
            model="gemini-2.5-flash",
            latency_ms=42,
            attempts=(),
        )


class _FakeTransport:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.typing_threads: list[str] = []
        self.read_calls: list[dict] = []
        self._counter = 100

    def send_reply(self, *, text, reply_msg, thread_id, quote):
        self._counter += 1
        msg_id = f"bot-{self._counter}"
        self.sent.append({"msg_id": msg_id, "text": text, "thread_id": thread_id, "quote": quote})
        return msg_id

    def send_sticker(self, *, sticker_type, sticker_id, cate_id, thread_id):
        self._counter += 1
        return f"stk-{self._counter}"

    def set_typing(self, thread_id: str) -> None:
        self.typing_threads.append(thread_id)

    def mark_as_read(self, *, msg_id, cli_msg_id, sender_id, thread_id) -> None:
        self.read_calls.append({"msg_id": msg_id, "thread_id": thread_id})

    def fetch_display_name(self, user_id: str, message_object) -> str:
        return str(getattr(message_object, "dName", "") or f"User-{user_id}")


def _msg_obj(*, uid_from: str, ts_ms: int, cli_msg_id: str = "cli1", dname: str = "Lan"):
    return SimpleNamespace(uidFrom=uid_from, ts=str(ts_ms), cliMsgId=cli_msg_id, dName=dname)


class TestDmGuards(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "bot.db"
        self.db = BotDatabase(self.db_path)
        self.clock_ms = 1_760_000_000_000
        self.transport = _FakeTransport()
        self.router = _FakeRouter()

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _make_engine(self, **ai_overrides) -> DmReplyEngine:
        defaults = dict(
            enabled=True,
            dry_run=False,
            debounce_ms=0,
            reply_delay_ms=0,
            user_cooldown_ms=0,
            human_handover_min=30,
            max_replies_per_day=300,
            max_replies_per_user_day=50,
            provider_settings=ProviderSettings(gemini_api_key="dummy"),
        )
        defaults.update(ai_overrides)
        cfg = AppConfig(db_path=str(self.db_path), zalo=ZaloConfig(), ai=AiConfig(**defaults))
        return DmReplyEngine(
            config=cfg,
            db=self.db,
            ai_router=self.router,
            transport=self.transport,
            own_uid="999",
            started_at_ms=self.clock_ms,
            sleep_fn=lambda _s: None,
            now_ms_fn=lambda: self.clock_ms,
            jitter_fn=lambda: 0,
        )

    def test_zlapi_importable_and_extract_msg_id(self) -> None:
        import zlapi
        from zlapi import ZaloAPI
        from zlapi.models import Message, ThreadType

        self.assertIsNotNone(ZaloAPI)
        self.assertEqual(ThreadType.USER.name, "USER")
        self.assertEqual(Message(text="hi").text, "hi")
        self.assertTrue(hasattr(zlapi, "__version__"))
        self.assertEqual(extract_sent_msg_id({"data": {"msgId": 555}}), "555")
        self.assertEqual(extract_sent_msg_id(SimpleNamespace(msgId="777")), "777")

    def test_group_and_stale_and_self_messages_ignored(self) -> None:
        engine = self._make_engine()
        # Group message
        engine.on_incoming_message(
            mid="g1", author_id="111", message="hi", message_object=_msg_obj(uid_from="111", ts_ms=self.clock_ms),
            thread_id="group-1", thread_type=SimpleNamespace(name="GROUP"),
        )
        # Stale pre-startup DM
        engine.on_incoming_message(
            mid="old1", author_id="111", message="hi",
            message_object=_msg_obj(uid_from="111", ts_ms=self.clock_ms - 60_000),
            thread_id="111", thread_type=SimpleNamespace(name="USER"),
        )
        # Self-to-self
        engine.on_incoming_message(
            mid="s1", author_id="999", message="note",
            message_object=_msg_obj(uid_from="0", ts_ms=self.clock_ms),
            thread_id="999", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(self.transport.sent, [])
        self.assertEqual(self.router.calls, [])

    def test_human_handover_ignores_bot_echo_but_pauses_on_owner_reply(self) -> None:
        engine = self._make_engine()
        # User sends message -> bot replies
        engine.on_incoming_message(
            mid="m1", author_id="111", message="Alo",
            message_object=_msg_obj(uid_from="111", ts_ms=self.clock_ms),
            thread_id="111", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(len(self.transport.sent), 1)
        bot_mid = self.transport.sent[0]["msg_id"]

        # Bot echo arrives -> MUST NOT trigger human handover
        engine.on_incoming_message(
            mid=bot_mid, author_id="999", message=self.router.reply_text,
            message_object=_msg_obj(uid_from="0", ts_ms=self.clock_ms + 100),
            thread_id="111", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertIsNone(self.db.get_bot_state("ai_handover_until:111"))

        # Owner replies manually from phone -> pauses AI for 30 min
        engine.on_incoming_message(
            mid="owner-1", author_id="999", message="Để anh gọi lại nhé",
            message_object=_msg_obj(uid_from="0", ts_ms=self.clock_ms + 500),
            thread_id="111", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertIsNotNone(self.db.get_bot_state("ai_handover_until:111"))

        # User replies again -> AI stays silent during handover
        engine.on_incoming_message(
            mid="m2", author_id="111", message="Dạ vâng",
            message_object=_msg_obj(uid_from="111", ts_ms=self.clock_ms + 1000),
            thread_id="111", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(len(self.transport.sent), 1)

    def test_owner_ai_off_and_ai_on_commands(self) -> None:
        engine = self._make_engine()
        engine.on_incoming_message(
            mid="o1", author_id="999", message="/ai off",
            message_object=_msg_obj(uid_from="0", ts_ms=self.clock_ms),
            thread_id="222", thread_type=SimpleNamespace(name="USER"),
        )
        engine.on_incoming_message(
            mid="m1", author_id="222", message="Có đó không?",
            message_object=_msg_obj(uid_from="222", ts_ms=self.clock_ms + 100),
            thread_id="222", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(len(self.transport.sent), 0)

        engine.on_incoming_message(
            mid="o2", author_id="999", message="/ai on",
            message_object=_msg_obj(uid_from="0", ts_ms=self.clock_ms + 200),
            thread_id="222", thread_type=SimpleNamespace(name="USER"),
        )
        engine.on_incoming_message(
            mid="m2", author_id="222", message="Bây giờ sao?",
            message_object=_msg_obj(uid_from="222", ts_ms=self.clock_ms + 300),
            thread_id="222", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(len(self.transport.sent), 1)

    def test_user_reset_clears_context(self) -> None:
        engine = self._make_engine()
        engine.on_incoming_message(
            mid="m1", author_id="333", message="Tên mình là Minh",
            message_object=_msg_obj(uid_from="333", ts_ms=self.clock_ms),
            thread_id="333", thread_type=SimpleNamespace(name="USER"),
        )
        self.clock_ms += 1000
        engine.on_incoming_message(
            mid="m2", author_id="333", message="/reset",
            message_object=_msg_obj(uid_from="333", ts_ms=self.clock_ms),
            thread_id="333", thread_type=SimpleNamespace(name="USER"),
        )
        self.clock_ms += 1000
        engine.on_incoming_message(
            mid="m3", author_id="333", message="Chào lại nhé",
            message_object=_msg_obj(uid_from="333", ts_ms=self.clock_ms),
            thread_id="333", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(self.router.calls[-1]["history"], [])

    def test_debounce_merges_consecutive_messages(self) -> None:
        engine = self._make_engine(debounce_ms=80)
        engine.on_incoming_message(
            mid="d1", author_id="444", message="Xin chào",
            message_object=_msg_obj(uid_from="444", ts_ms=self.clock_ms),
            thread_id="444", thread_type=SimpleNamespace(name="USER"),
        )
        engine.on_incoming_message(
            mid="d2", author_id="444", message="Hỏi chút chuyện",
            message_object=_msg_obj(uid_from="444", ts_ms=self.clock_ms + 20),
            thread_id="444", thread_type=SimpleNamespace(name="USER"),
        )
        time.sleep(0.25)
        self.assertEqual(len(self.router.calls), 1)
        self.assertEqual(self.router.calls[0]["user_message"], "Xin chào\nHỏi chút chuyện")
        self.assertEqual(len(self.transport.sent), 1)

    def test_cooldown_quota_and_dry_run(self) -> None:
        engine = self._make_engine(user_cooldown_ms=5000, max_replies_per_user_day=1)
        engine.on_incoming_message(
            mid="q1", author_id="555", message="Tin 1",
            message_object=_msg_obj(uid_from="555", ts_ms=self.clock_ms),
            thread_id="555", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(len(self.transport.sent), 1)
        # Blocked by cooldown
        self.clock_ms += 1000
        engine.on_incoming_message(
            mid="q2", author_id="555", message="Tin 2",
            message_object=_msg_obj(uid_from="555", ts_ms=self.clock_ms),
            thread_id="555", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(len(self.transport.sent), 1)
        # Cooldown passed, still blocked by daily quota=1
        self.clock_ms += 10_000
        engine.on_incoming_message(
            mid="q3", author_id="555", message="Tin 3",
            message_object=_msg_obj(uid_from="555", ts_ms=self.clock_ms),
            thread_id="555", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(len(self.transport.sent), 1)

        # Dry run logs without sending
        dry_engine = self._make_engine(dry_run=True)
        dry_engine.on_incoming_message(
            mid="dr1", author_id="666", message="Test dry run",
            message_object=_msg_obj(uid_from="666", ts_ms=self.clock_ms),
            thread_id="666", thread_type=SimpleNamespace(name="USER"),
        )
        self.assertEqual(len(self.transport.sent), 1)

    def _deliver(self, engine, mid, text, owner=False):
        self.clock_ms += 10
        engine.on_incoming_message(
            mid=mid, author_id="999" if owner else "111", message=text,
            message_object=_msg_obj(uid_from="0" if owner else "111", ts_ms=self.clock_ms),
            thread_id="111", thread_type=SimpleNamespace(name="USER"),
        )

    def test_off_during_delay_discards_generated_reply_even_if_reenabled(self):
        engine = self._make_engine(reply_delay_ms=1000)

        def intervene(_delay):
            self._deliver(engine, "off", "/ai off", owner=True)
            self._deliver(engine, "on", "/ai on", owner=True)

        engine._sleep = intervene
        self._deliver(engine, "user", "test")
        self.assertEqual(len(self.router.calls), 1)
        self.assertEqual(self.transport.sent, [])

    def test_owner_handover_blocks_failed_provider_fallback(self):
        engine = self._make_engine(fallback_message="offline")

        def fail(**kwargs):
            self._deliver(engine, "own", "Tôi trả lời", owner=True)
            raise AiExhaustedError([])

        self.router.generate_reply = fail
        self._deliver(engine, "user", "test")
        self.assertEqual(self.transport.sent, [])

    def test_reset_clears_queued_messages(self):
        engine = self._make_engine(debounce_ms=60_000)
        self.addCleanup(engine.shutdown)
        self._deliver(engine, "old", "before")
        self._deliver(engine, "cmd", "/reset")
        self._deliver(engine, "new", "after")
        engine.flush_thread("111")
        self.assertEqual([call["user_message"] for call in self.router.calls], ["after"])
        self.assertEqual(self.router.calls[0]["history"], [])

    def test_clear_during_delay_discards_generated_reply(self):
        engine = self._make_engine(reply_delay_ms=1000)
        engine._sleep = lambda _: self._deliver(engine, "reset", "/clear")
        self._deliver(engine, "user", "test")
        self.assertEqual(len(self.transport.sent), 1)
        self.assertNotEqual(self.transport.sent[0]["text"], self.router.reply_text)

    def test_active_hours_normal_and_overnight(self) -> None:
        self.assertTrue(is_within_active_hours("", datetime(2026, 1, 1, 3, 0)))
        self.assertTrue(is_within_active_hours("08:00-23:00", datetime(2026, 1, 1, 9, 30)))
        self.assertFalse(is_within_active_hours("08:00-23:00", datetime(2026, 1, 1, 23, 0)))
        self.assertTrue(is_within_active_hours("22:00-06:00", datetime(2026, 1, 1, 23, 30)))
        self.assertTrue(is_within_active_hours("22:00-06:00", datetime(2026, 1, 1, 5, 59)))
        self.assertFalse(is_within_active_hours("22:00-06:00", datetime(2026, 1, 1, 12, 0)))

    def test_build_zalo_ws_heartbeat_frame(self) -> None:
        import json

        frame = build_zalo_ws_heartbeat(1_798_341_963_339, 7)
        self.assertEqual(frame[:4], b"\x01\x02\x00\x01")
        payload = json.loads(frame[4:].decode("utf-8"))
        self.assertEqual(payload, {"eventId": 1_798_341_963_339, "req_id": "req_7"})

    def test_flush_thread_logs_and_swallows_unexpected_error(self) -> None:
        engine = self._make_engine(debounce_ms=60_000)
        self.addCleanup(engine.shutdown)
        self._deliver(engine, "boom", "hello")

        def crash(*_args, **_kwargs):
            raise RuntimeError("boom inside batch")

        engine._process_batch = crash
        with self.assertLogs("personal-bot", level="ERROR") as cm:
            engine.flush_thread("111")
        self.assertTrue(any("boom inside batch" in line for line in cm.output))

    def test_resume_all_now_clears_handover_and_manual_pause(self) -> None:
        engine = self._make_engine()
        # Trigger handover on 111 and manual /ai off on 222
        self._deliver(engine, "owner-1", "Anh đang nhắn tay", owner=True)
        self.clock_ms += 10
        engine.on_incoming_message(
            mid="off-2", author_id="999", message="/ai off",
            message_object=_msg_obj(uid_from="0", ts_ms=self.clock_ms),
            thread_id="222", thread_type=SimpleNamespace(name="USER"),
        )
        # Blocked before resume
        self._deliver(engine, "u-blocked", "Có đó không?")
        self.assertEqual(self.transport.sent, [])

        cleared = engine.resume_all_now()
        self.assertEqual(cleared, 2)

        # Immediately allowed after resume_all_now()
        self._deliver(engine, "u-ok", "Giờ rep được chưa?")
        self.assertEqual(len(self.transport.sent), 1)

    def test_toggle_global_pause_and_status_summary(self) -> None:
        engine = self._make_engine()
        self.assertTrue(engine.toggle_global_pause())
        self._deliver(engine, "p1", "Alo")
        self.assertEqual(self.transport.sent, [])
        self.assertIn("TẠM DỪNG TOÀN CỤC", engine.get_status_summary())

        self.assertFalse(engine.toggle_global_pause())
        self._deliver(engine, "p2", "Alo lại")
        self.assertEqual(len(self.transport.sent), 1)
        summary = engine.get_status_summary()
        self.assertIn("ĐANG BẬT", summary)
        self.assertIn("đã trả lời hôm nay=1", summary)

    def _make_cloud_engine(self, **ai_overrides) -> DmReplyEngine:
        defaults = dict(
            enabled=True,
            dry_run=False,
            debounce_ms=0,
            reply_delay_ms=0,
            user_cooldown_ms=0,
            human_handover_min=10,
            max_replies_per_day=300,
            max_replies_per_user_day=50,
            provider_settings=ProviderSettings(gemini_api_key="dummy"),
        )
        defaults.update(ai_overrides)
        cfg = AppConfig(db_path=str(self.db_path), zalo=ZaloConfig(), ai=AiConfig(**defaults))
        return DmReplyEngine(
            config=cfg,
            db=self.db,
            ai_router=self.router,
            transport=self.transport,
            own_uid="999",
            cloud_thread_id="cloud-888",
            started_at_ms=self.clock_ms,
            sleep_fn=lambda _s: None,
            now_ms_fn=lambda: self.clock_ms,
            jitter_fn=lambda: 0,
        )

    def _deliver_cloud(self, engine, mid, message, ts_ms=None, msg_obj=None):
        self.clock_ms += 10
        obj = msg_obj or _msg_obj(uid_from="0", ts_ms=self.clock_ms if ts_ms is None else ts_ms)
        engine.on_incoming_message(
            mid=mid,
            author_id="999",
            message=message,
            message_object=obj,
            thread_id="cloud-888",
            thread_type=SimpleNamespace(name="USER"),
        )

    def test_cloud_off_on_persist_across_restart_and_cancel_pending(self) -> None:
        engine = self._make_cloud_engine(debounce_ms=60_000)
        self.addCleanup(engine.shutdown)
        self._deliver(engine, "pend-1", "Chờ reply")
        self._deliver_cloud(engine, "c-off", "/bot off")

        self.assertTrue(engine.global_paused)
        self.assertEqual(self.db.get_bot_state("ai_global_paused"), "1")
        self.assertEqual(len(self.transport.sent), 1)
        self.assertEqual(self.transport.sent[0]["thread_id"], "cloud-888")
        self.assertIn("TẮT", self.transport.sent[0]["text"])

        # Pending batch must have been canceled by /bot off
        engine.flush_thread("111")
        self.assertEqual(self.router.calls, [])

        # Confirmation echo must be ignored
        echo_mid = self.transport.sent[0]["msg_id"]
        echo_text = self.transport.sent[0]["text"]
        self._deliver_cloud(engine, echo_mid, echo_text)
        self.assertEqual(len(self.transport.sent), 1)

        # Restart simulation: new DmReplyEngine loads persisted pause from SQLite
        restarted = self._make_cloud_engine()
        self.assertTrue(restarted.global_paused)
        self._deliver(restarted, "u-while-off", "Có đó không?")
        self.assertEqual(len(self.transport.sent), 1)

        # /bot bat (Vietnamese alias) re-enables and clears DB flag
        self._deliver_cloud(restarted, "c-on", "/bot bat")
        self.assertFalse(restarted.global_paused)
        self.assertIsNone(self.db.get_bot_state("ai_global_paused"))
        self.assertIn("BẬT", self.transport.sent[-1]["text"])

        # /bot tat also disables
        self._deliver_cloud(restarted, "c-tat", "/bot tat")
        self.assertTrue(restarted.global_paused)
        self.assertEqual(self.db.get_bot_state("ai_global_paused"), "1")

    def test_cloud_resume_status_and_help_commands(self) -> None:
        engine = self._make_cloud_engine()
        self._deliver(engine, "owner-1", "Anh nhắn tay", owner=True)
        self.clock_ms += 10
        engine.on_incoming_message(
            mid="off-2", author_id="999", message="/ai off",
            message_object=_msg_obj(uid_from="0", ts_ms=self.clock_ms),
            thread_id="222", thread_type=SimpleNamespace(name="USER"),
        )
        self._deliver_cloud(engine, "c-off", "/bot off")
        self._deliver_cloud(engine, "c-on", "/bot on")
        self.assertIn("2 đoạn chat", self.transport.sent[-1]["text"])

        self._deliver_cloud(engine, "c-off-2", "/bot off")
        self._deliver_cloud(engine, "c-res", "/bot resume")
        self.assertFalse(engine.global_paused)
        self.assertIsNone(self.db.get_bot_state("ai_global_paused"))
        self.assertIn("gỡ 2 trạng thái", self.transport.sent[-1]["text"])

        self._deliver_cloud(engine, "c-st", "/bot status")
        self.assertIn("ĐANG BẬT", self.transport.sent[-1]["text"])
        self.assertIn("handover đang chờ=0", self.transport.sent[-1]["text"])

        self._deliver_cloud(engine, "c-help", "/bot help")
        self.assertIn("/bot on", self.transport.sent[-1]["text"])
        self.assertIn("/bot off", self.transport.sent[-1]["text"])
        self.assertIn("/bot resume", self.transport.sent[-1]["text"])

    def test_cloud_ignores_notes_and_stale_commands_and_captures_stickers(self) -> None:
        stickers_path = Path(self.tmp.name) / "stickers.json"
        engine = self._make_cloud_engine(stickers_path=str(stickers_path))
        self._deliver_cloud(engine, "note-1", "nhớ gửi báo cáo")
        self._deliver_cloud(engine, "note-2", "/etc/hosts")
        self._deliver_cloud(engine, "stale-off", "/bot off", ts_ms=self.clock_ms - 60_000)
        self.assertFalse(engine.global_paused)
        self.assertEqual(self.transport.sent, [])

        # Sticker dropped in Cloud của tôi is still captured cleanly
        sticker_obj = SimpleNamespace(
            uidFrom="0",
            ts=str(self.clock_ms),
            cliMsgId="cli-stk",
            dName="Nam",
            msgType="chat.sticker",
            content={"id": 12345, "catId": 678, "type": 3},
        )
        self._deliver_cloud(engine, "stk-1", {"id": 12345, "catId": 678, "type": 3}, msg_obj=sticker_obj)
        self.assertEqual(len(engine.sticker_store.list_entries()), 1)
        self.assertEqual(self.transport.sent, [])


if __name__ == "__main__":
    unittest.main()
