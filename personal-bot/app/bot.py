from __future__ import annotations

import json
import logging
import math
import random
import struct
import threading
import time
import urllib.parse
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from .ai_router import AiExhaustedError, AiRouter
from .config import AppConfig, is_within_active_hours
from .cookies import ZaloCredentials
from .db import BotDatabase
from .nevps_rag import NevpsRagService, detect_message_intent
from .stickers import StickerStore, extract_sticker_from_message, parse_sticker_tag, parse_sticker_tags

logger = logging.getLogger("personal-bot")

_STALE_WINDOW_MS = 15_000
_SEEN_IDS_LIMIT = 500
_SENT_IDS_LIMIT = 500
_BOT_ECHO_TTL_SEC = 20.0
_NAME_CACHE_TTL_SEC = 24 * 3600.0
_RESET_COMMANDS = frozenset({"/reset", "/clear"})
_RESET_REPLY_TEXT = "Đã làm mới ngữ cảnh trò chuyện. Bạn cần hỗ trợ gì tiếp ạ?"
_WS_HEARTBEAT_INTERVAL_SEC = 25.0
_GLOBAL_PAUSED_STATE_KEY = "ai_global_paused"
_OWNER_STATUS_STATE_KEY = "ai_owner_status"
_HANOI_TZ = timezone(timedelta(hours=7))
_VI_WEEKDAYS = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")
_CONTACT_MODE_PREFIX = "ai_contact_mode:"
_AUTO_MODE_PREFIX = "ai_auto_mode:"
_MODE_CUSTOMER_COMMANDS = frozenset({"/mode vps", "/mode khach", "/mode khách", "/mode customer"})
_MODE_PERSONAL_COMMANDS = frozenset({"/mode ban", "/mode bạn", "/mode personal", "/mode family", "/mode gd"})
_MODE_AUTO_COMMANDS = frozenset({"/mode auto"})
_CLOUD_OFF_COMMANDS = frozenset({"/bot off", "/bot tat", "/bot tắt", "/ai off"})
_CLOUD_ON_COMMANDS = frozenset({"/bot on", "/bot bat", "/bot bật", "/ai on"})
_CLOUD_RESUME_COMMANDS = frozenset({"/bot resume", "/bot now", "/bot r", "/ai resume"})
_CLOUD_STATUS_COMMANDS = frozenset({"/bot status", "/bot st", "/bot", "/ai status"})
_CLOUD_MODES_COMMANDS = frozenset({"/bot modes", "/bot contacts", "/bot khach", "/bot khách"})
_CLOUD_HELP_COMMANDS = frozenset({"/bot help", "/bot ?", "/ai help"})
_CLOUD_OWNER_STATUS_CLEAR = frozenset({"auto", "clear", "off", "reset"})
_CLOUD_HELP_TEXT = (
    "🤖 Lệnh điều khiển bot (My Documents):\n"
    "• /bot on (hoặc /bot bat) — Bật bot toàn cục\n"
    "• /bot off (hoặc /bot tat) — Tắt bot toàn cục\n"
    "• /bot resume — Bật ngay & gỡ hết chờ handover 10p\n"
    "• /bot status — Xem trạng thái & lượt trả lời hôm nay\n"
    "• /bot modes — Xem danh sách khách VPS / bạn bè đã gắn nhãn\n"
    "• /status <việc đang làm> — Báo trạng thái tạm cho đệ (vd: /status đang đi cafe)\n"
    "• /status auto — Xóa trạng thái tay, quay về lịch giờ Hà Nội GMT+7\n"
    "• /bot help — Hiện bảng lệnh này\n"
    "Trong chat với từng người (chủ máy gõ):\n"
    "• /mode vps (hoặc /mode khach) — Khóa là khách NeVPS (bật RAG)\n"
    "• /mode ban (hoặc /mode family) — Khóa là bạn bè/người nhà (tắt RAG)\n"
    "• /mode auto — Trả về tự nhận diện (mặc định bạn bè, hỏi VPS tự bật RAG)\n"
    "• /ai off | /ai on — Tắt/bật hẳn bot cho người đó\n"
    "(Thả sticker vào đây để bot tự lưu sticker yêu thích.)"
)


def build_hanoi_time_context(
    now_ms: int,
    *,
    owner_status: str = "",
    contact_mode: str = "personal",
) -> str:
    """Build current Hanoi (GMT+7) time & anh Nam schedule hint for the AI prompt."""
    dt = datetime.fromtimestamp(now_ms / 1000.0, tz=_HANOI_TZ)
    weekday = _VI_WEEKDAYS[dt.weekday()]
    minutes = dt.hour * 60 + dt.minute

    if minutes >= 23 * 60 + 30 or minutes < 7 * 60 + 30:
        period = "đêm khuya / rạng sáng"
        default_hint = (
            "anh Nam đang nghỉ đêm (sáng mai sẽ kiểm tra trực tiếp; riêng nạp VietQR & thuê VPS trên nevps.cloud vẫn tự động 24/7)"
            if contact_mode == "customer"
            else "anh Nam khả năng cao đang ngủ (đêm rồi, nếu hợp thì bảo đại ca/anh Nam đang ngủ, để đệ ghi lại sáng mai báo)"
        )
    elif minutes < 11 * 60 + 30:
        period = "buổi sáng"
        default_hint = "anh Nam có thể đang bận làm việc/học buổi sáng"
    elif minutes < 13 * 60 + 30:
        period = "buổi trưa"
        default_hint = "anh Nam có thể đang ăn trưa hoặc nghỉ trưa"
    elif minutes < 18 * 60:
        period = "buổi chiều"
        default_hint = "anh Nam có thể đang bận làm việc/học buổi chiều"
    else:
        period = "buổi tối"
        default_hint = "anh Nam có thể đang ăn tối, làm việc tối hoặc nghỉ ngơi"

    manual = (owner_status or "").strip()
    if manual:
        status_line = f"Trạng thái hiện tại do chính anh Nam báo: {manual} (ưu tiên dùng thông tin này)."
    else:
        status_line = f"Gợi ý sinh hoạt theo giờ: {default_hint}."

    return (
        f"[THỜI GIAN HIỆN TẠI: {weekday}, {dt.strftime('%d/%m/%Y lúc %H:%M')} (GMT+7 Hà Nội — {period})]\n"
        f"{status_line}\n"
        "Lưu ý: chỉ nhắc giờ hoặc trạng thái này thi thoảng khi thật tự nhiên và hợp ngữ cảnh, "
        "tuyệt đối không lặp máy móc giờ giấc ở mọi câu."
    )


def build_zalo_ws_heartbeat(now_ms: int, req_seq: int) -> bytes:
    """Build Zalo WebSocket application heartbeat frame (version=1, cmd=2, subCmd=1)."""
    header = struct.pack("<BHB", 1, 2, 1)
    payload = json.dumps({"eventId": int(now_ms), "req_id": f"req_{req_seq}"}).encode("utf-8")
    return header + payload


def normalize_ts_ms(raw: Any, fallback_ms: int) -> int:
    """Normalize Zalo timestamp (seconds or milliseconds string/int) into epoch ms."""
    try:
        num = float(raw)
    except (TypeError, ValueError):
        return fallback_ms
    if num <= 0:
        return fallback_ms
    if num < 1e12:
        return int(round(num * 1000.0))
    return int(round(num))


def extract_sent_msg_id(resp: Any) -> str | None:
    """Defensively extract msgId from zlapi sendMessage/replyMessage response."""
    if resp is None:
        return None
    if isinstance(resp, dict):
        for key in ("msgId", "msg_id"):
            val = resp.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()
        data = resp.get("data")
        if isinstance(data, dict):
            return extract_sent_msg_id(data)
        return None
    for attr in ("msgId", "msg_id"):
        val = getattr(resp, attr, None)
        if val is not None and str(val).strip():
            return str(val).strip()
    data = getattr(resp, "data", None)
    if data is not None and data is not resp:
        return extract_sent_msg_id(data)
    return None


class ZaloTransport(Protocol):
    def send_reply(
        self,
        *,
        text: str,
        reply_msg: Any,
        thread_id: str,
        quote: bool,
    ) -> str | None: ...

    def send_sticker(
        self,
        *,
        sticker_type: int,
        sticker_id: int,
        cate_id: int,
        thread_id: str,
    ) -> str | None: ...

    def set_typing(self, thread_id: str) -> None: ...

    def mark_as_read(self, *, msg_id: str, cli_msg_id: str, sender_id: str, thread_id: str) -> None: ...

    def fetch_display_name(self, user_id: str, message_object: Any) -> str: ...


@dataclass(frozen=True)
class _PendingMessage:
    mid: str
    author_id: str
    text: str
    message_object: Any
    ts_ms: int
    generation: int


def _start_of_local_day_ms(now_ms: int) -> int:
    dt = datetime.fromtimestamp(now_ms / 1000.0, tz=_HANOI_TZ)
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight.timestamp() * 1000)


class DmReplyEngine:
    """Core DM auto-reply engine decoupled from zlapi sockets for clean unit testing."""

    def __init__(
        self,
        *,
        config: AppConfig,
        db: BotDatabase,
        ai_router: AiRouter,
        transport: ZaloTransport,
        own_uid: str,
        started_at_ms: int,
        cloud_thread_id: str = "",
        rag_service: NevpsRagService | None = None,
        sleep_fn=time.sleep,
        now_ms_fn=None,
        jitter_fn=None,
        random_fn=None,
    ) -> None:
        self.config = config
        self.db = db
        self.ai_router = ai_router
        self.transport = transport
        self.own_uid = str(own_uid or "").strip()
        self.cloud_thread_id = str(cloud_thread_id or "").strip()
        self.started_at_ms = int(started_at_ms)
        self._sleep = sleep_fn
        self._now_ms = now_ms_fn or (lambda: int(time.time() * 1000))
        self._jitter_ms = jitter_fn or (lambda: random.randint(0, 800))
        self._random = random_fn or random.random
        self.sticker_store = (
            StickerStore(Path(config.ai.stickers_path)) if config.ai.stickers_path else None
        )
        if rag_service is not None:
            self.rag_service: NevpsRagService | None = rag_service
        elif config.ai.rag_enabled and config.ai.rag_knowledge_path:
            self.rag_service = NevpsRagService.from_config(
                knowledge_path=config.ai.rag_knowledge_path,
                catalog_url=config.ai.rag_catalog_url,
                catalog_ttl_sec=config.ai.rag_catalog_ttl_sec,
                top_k=config.ai.rag_top_k,
            )
        else:
            self.rag_service = None

        self._state_lock = threading.Lock()
        self._seen_msg_ids: OrderedDict[str, None] = OrderedDict()
        self._bot_sent_ids: OrderedDict[str, None] = OrderedDict()
        self._recent_bot_texts: dict[str, list[tuple[str, float]]] = {}
        self._last_reply_at_ms: dict[str, int] = {}

        self._batch_lock = threading.Lock()
        self._generations: dict[str, int] = {}
        self._pending_batches: dict[str, list[_PendingMessage]] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._thread_locks: dict[str, threading.Lock] = {}
        self.global_paused: bool = self.db.get_bot_state(_GLOBAL_PAUSED_STATE_KEY) == "1"

    def _get_thread_lock(self, thread_id: str) -> threading.Lock:
        with self._state_lock:
            lock = self._thread_locks.get(thread_id)
            if lock is None:
                lock = threading.Lock()
                self._thread_locks[thread_id] = lock
            return lock

    def _remember_seen(self, key: str) -> bool:
        """Return True if already seen, else record and return False."""
        with self._state_lock:
            if key in self._seen_msg_ids:
                self._seen_msg_ids.move_to_end(key)
                return True
            self._seen_msg_ids[key] = None
            while len(self._seen_msg_ids) > _SEEN_IDS_LIMIT:
                self._seen_msg_ids.popitem(last=False)
            return False

    def _remember_bot_sent_id(self, msg_id: str | None) -> None:
        if not msg_id:
            return
        with self._state_lock:
            self._bot_sent_ids[msg_id] = None
            while len(self._bot_sent_ids) > _SENT_IDS_LIMIT:
                self._bot_sent_ids.popitem(last=False)

    def _is_bot_echo(self, thread_id: str, msg_id: str, text: str) -> bool:
        now_sec = self._now_ms() / 1000.0
        with self._state_lock:
            if msg_id and msg_id in self._bot_sent_ids:
                return True
            entries = self._recent_bot_texts.get(thread_id)
            if not entries:
                return False
            fresh = [(t, ts) for (t, ts) in entries if now_sec - ts <= _BOT_ECHO_TTL_SEC]
            for idx, (sent_text, _ts) in enumerate(fresh):
                if sent_text == text:
                    fresh.pop(idx)
                    self._recent_bot_texts[thread_id] = fresh
                    return True
            self._recent_bot_texts[thread_id] = fresh
            return False

    def _send_with_echo_guard(
        self,
        *,
        text: str,
        reply_msg: Any,
        thread_id: str,
        quote: bool,
    ) -> str | None:
        now_sec = self._now_ms() / 1000.0
        cleaned = text.strip()
        with self._state_lock:
            entries = self._recent_bot_texts.setdefault(thread_id, [])
            entries = [(t, ts) for (t, ts) in entries if now_sec - ts <= _BOT_ECHO_TTL_SEC]
            entries.append((cleaned, now_sec))
            self._recent_bot_texts[thread_id] = entries

        try:
            msg_id = self.transport.send_reply(
                text=cleaned,
                reply_msg=reply_msg,
                thread_id=thread_id,
                quote=quote,
            )
        except Exception:
            with self._state_lock:
                entries = self._recent_bot_texts.get(thread_id, [])
                for idx in range(len(entries) - 1, -1, -1):
                    if entries[idx][0] == cleaned:
                        entries.pop(idx)
                        break
            raise

        self._remember_bot_sent_id(msg_id)
        return msg_id

    def _is_paused_or_handover(self, thread_id: str, now_ms: int) -> str | None:
        if self.global_paused:
            return "global_paused"
        manual = self.db.get_bot_state(f"ai_paused:{thread_id}")
        if manual == "manual":
            return "manual_paused"
        handover_raw = self.db.get_bot_state(f"ai_handover_until:{thread_id}")
        if handover_raw:
            try:
                if int(handover_raw) > now_ms:
                    return "human_handover"
            except ValueError:
                pass
        return None

    def _set_global_paused_locked(self, paused: bool) -> bool:
        self.global_paused = bool(paused)
        if self.global_paused:
            thread_ids = set(self._pending_batches.keys()) | set(self._timers.keys())
            for tid in thread_ids:
                self._generations[tid] = self._generations.get(tid, 0) + 1
                timer = self._timers.pop(tid, None)
                if timer is not None:
                    timer.cancel()
                self._pending_batches.pop(tid, None)
            self.db.set_bot_state(_GLOBAL_PAUSED_STATE_KEY, "1", self._now_ms())
        else:
            self.db.delete_bot_state(_GLOBAL_PAUSED_STATE_KEY)
        return self.global_paused

    def set_global_paused(self, paused: bool) -> bool:
        """Persist and apply global pause state safely."""
        with self._batch_lock:
            return self._set_global_paused_locked(paused)

    def resume_all_now(self) -> int:
        """Immediately lift global pause, manual /ai off, and all active handover timers."""
        self.set_global_paused(False)
        cleared_handover = self.db.delete_bot_state_prefix("ai_handover_until:")
        cleared_manual = self.db.delete_bot_state_prefix("ai_paused:")
        return cleared_handover + cleared_manual

    def toggle_global_pause(self) -> bool:
        """Toggle global pause on/off. Returns True if AI is now paused globally."""
        with self._batch_lock:
            return self._set_global_paused_locked(not self.global_paused)

    def get_status_summary(self) -> str:
        """Return a concise Vietnamese status summary for terminal hotkey [S] and /bot status."""
        now_ms = self._now_ms()
        handovers = self.db.list_bot_state_prefix("ai_handover_until:")
        active_handovers = sum(1 for _k, v in handovers if v.isdigit() and int(v) > now_ms)
        manual_paused = len(self.db.list_bot_state_prefix("ai_paused:"))
        replied_today = self.db.count_ai_replies_since(_start_of_local_day_ms(now_ms))
        state = "TẠM DỪNG TOÀN CỤC" if self.global_paused else "ĐANG BẬT"
        sticker_suffix = (
            f" | sticker={len(self.sticker_store.list_entries())}"
            if self.sticker_store is not None
            else ""
        )
        rag_suffix = ""
        if self.config.ai.rag_enabled:
            kb_count = len(self.rag_service.knowledge_base.chunks) if self.rag_service is not None else 0
            rag_suffix = f" | RAG=BẬT ({kb_count} mục)"
        owner_status = (self.db.get_bot_state(_OWNER_STATUS_STATE_KEY) or "").strip()
        status_suffix = f" | trạng thái='{owner_status}'" if owner_status else ""
        return (
            f"AI={state} | handover đang chờ={active_handovers} | "
            f"tắt thủ công (/ai off)={manual_paused} | đã trả lời hôm nay={replied_today}"
            f"{sticker_suffix}{rag_suffix}{status_suffix}"
        )

    def _parse_auto_mode(self, raw: str | None, now_ms: int) -> str | None:
        if not raw or ":" not in raw:
            return None
        mode, ts_raw = raw.split(":", 1)
        if mode not in {"customer", "personal"} or not ts_raw.isdigit():
            return None
        ttl_ms = max(1, self.config.ai.auto_mode_ttl_days) * 86_400_000
        if now_ms - int(ts_raw) > ttl_ms:
            return None
        return mode

    def _resolve_contact_mode(
        self,
        *,
        thread_id: str,
        author_id: str,
        text: str,
        history: list[dict[str, str]],
        now_ms: int,
    ) -> tuple[str, str]:
        manual = self.db.get_bot_state(f"{_CONTACT_MODE_PREFIX}{thread_id}")
        if manual in {"customer", "personal"}:
            return manual, "manual"

        if author_id in self.config.ai.customer_user_ids or thread_id in self.config.ai.customer_user_ids:
            return "customer", "env"
        if author_id in self.config.ai.personal_user_ids or thread_id in self.config.ai.personal_user_ids:
            return "personal", "env"

        direct_intent = detect_message_intent(text)
        if direct_intent in {"customer", "personal"}:
            self.db.set_bot_state(f"{_AUTO_MODE_PREFIX}{thread_id}", f"{direct_intent}:{now_ms}", now_ms)
            return direct_intent, "auto_msg"

        sticky = self._parse_auto_mode(self.db.get_bot_state(f"{_AUTO_MODE_PREFIX}{thread_id}"), now_ms)
        if sticky in {"customer", "personal"}:
            return sticky, "auto_sticky"

        # Check recent user turns in current history window (customer takes priority).
        saw_personal = False
        for item in reversed(history):
            if item.get("role") != "user":
                continue
            hist_intent = detect_message_intent(str(item.get("content") or ""))
            if hist_intent == "customer":
                self.db.set_bot_state(f"{_AUTO_MODE_PREFIX}{thread_id}", f"customer:{now_ms}", now_ms)
                return "customer", "auto_history"
            if hist_intent == "personal":
                saw_personal = True
        if saw_personal:
            return "personal", "auto_history"

        return "personal", "default"

    def _format_modes_summary(self) -> str:
        now_ms = self._now_ms()
        manual_rows = self.db.list_bot_state_prefix(_CONTACT_MODE_PREFIX)
        manual_customers = [k[len(_CONTACT_MODE_PREFIX):] for k, v in manual_rows if v == "customer"]
        manual_personal = [k[len(_CONTACT_MODE_PREFIX):] for k, v in manual_rows if v == "personal"]
        auto_rows = self.db.list_bot_state_prefix(_AUTO_MODE_PREFIX)
        auto_customers = [
            k[len(_AUTO_MODE_PREFIX):]
            for k, v in auto_rows
            if self._parse_auto_mode(v, now_ms) == "customer"
        ]
        auto_personal = [
            k[len(_AUTO_MODE_PREFIX):]
            for k, v in auto_rows
            if self._parse_auto_mode(v, now_ms) == "personal"
        ]
        lines = [
            "🏷️ Danh sách phân loại liên hệ:",
            f"• Khách NeVPS gắn tay (/mode vps): {len(manual_customers)}"
            + (f" — {', '.join(manual_customers[:10])}" if manual_customers else ""),
            f"• Bạn bè/GĐ gắn tay (/mode ban): {len(manual_personal)}"
            + (f" — {', '.join(manual_personal[:10])}" if manual_personal else ""),
            f"• Tự nhận diện khách VPS (sticky): {len(auto_customers)}"
            + (f" — {', '.join(auto_customers[:10])}" if auto_customers else ""),
            f"• Tự nhận diện bạn bè (sticky): {len(auto_personal)}",
        ]
        return "\n".join(lines)

    def _notify_cloud_quietly(self, text: str) -> None:
        if not self.cloud_thread_id or self.config.ai.dry_run:
            return
        try:
            self._send_with_echo_guard(
                text=text,
                reply_msg=None,
                thread_id=self.cloud_thread_id,
                quote=False,
            )
        except Exception as exc:
            logger.debug("[cloud] Không gửi được thông báo riêng vào My Documents: %s", exc)

    def _handle_cloud_command(
        self,
        *,
        mid: str,
        text: str,
        thread_id: str,
        ts_ms: int,
        now_ms: int,
    ) -> None:
        reply_thread = self.cloud_thread_id or thread_id
        if self._is_bot_echo(reply_thread, mid, text) or (
            thread_id != reply_thread and self._is_bot_echo(thread_id, mid, text)
        ):
            return
        if ts_ms < self.started_at_ms - _STALE_WINDOW_MS:
            return

        cmd = " ".join(text.lower().split())
        if cmd in _CLOUD_OFF_COMMANDS:
            self.set_global_paused(True)
            logger.info("[cloud] Đã TẮT bot toàn cục qua My Documents (%r).", text)
            reply_text = (
                "⏸️ Đã TẮT bot tự động trả lời toàn cục.\n"
                "Gõ /bot on để bật lại (hoặc /bot status để kiểm tra)."
            )
        elif cmd in _CLOUD_ON_COMMANDS:
            self.set_global_paused(False)
            handovers = self.db.list_bot_state_prefix("ai_handover_until:")
            active_handovers = sum(1 for _k, v in handovers if v.isdigit() and int(v) > now_ms)
            manual_paused = len(self.db.list_bot_state_prefix("ai_paused:"))
            paused_threads = active_handovers + manual_paused
            logger.info("[cloud] Đã BẬT bot toàn cục qua My Documents (%r).", text)
            reply_text = "✅ Đã BẬT bot tự động trả lời DM."
            if paused_threads > 0:
                reply_text += (
                    f"\n(Đang có {paused_threads} đoạn chat tạm nghỉ handover/tắt riêng — "
                    "gõ /bot resume để bật ngay cho tất cả.)"
                )
        elif cmd in _CLOUD_RESUME_COMMANDS:
            cleared = self.resume_all_now()
            logger.info("[cloud] Đã kích hoạt lại AI NGAY qua My Documents (gỡ %d trạng thái).", cleared)
            reply_text = f"⚡ Đã kích hoạt lại AI NGAY (đã gỡ {cleared} trạng thái tạm dừng/handover)."
        elif cmd in _CLOUD_STATUS_COMMANDS:
            reply_text = f"🤖 Trạng thái bot:\n{self.get_status_summary()}"
        elif cmd in _CLOUD_MODES_COMMANDS:
            reply_text = self._format_modes_summary()
        elif cmd == "/status" or cmd.startswith("/status "):
            arg = " ".join(text.split()[1:]).strip()
            if not arg:
                dt = datetime.fromtimestamp(now_ms / 1000.0, tz=_HANOI_TZ)
                current_status = (self.db.get_bot_state(_OWNER_STATUS_STATE_KEY) or "").strip()
                if current_status:
                    reply_text = (
                        f"🕒 Hiện tại: {dt.strftime('%H:%M %d/%m/%Y')} (GMT+7)\n"
                        f"📌 Trạng thái anh Nam (đặt tay): {current_status}\n"
                        "Gõ /status auto để quay về lịch giờ tự động."
                    )
                else:
                    reply_text = (
                        f"🕒 Hiện tại: {dt.strftime('%H:%M %d/%m/%Y')} (GMT+7)\n"
                        "📌 Trạng thái anh Nam: đang dùng lịch giờ Hà Nội tự động.\n"
                        "Ví dụ: /status đang đi cafe"
                    )
            elif arg.lower() in _CLOUD_OWNER_STATUS_CLEAR:
                self.db.delete_bot_state(_OWNER_STATUS_STATE_KEY)
                logger.info("[cloud] Đã xóa trạng thái thủ công, quay về lịch GMT+7 tự động.")
                reply_text = "🕒 Đã xóa trạng thái đặt tay — đệ quay về đoán theo giờ Hà Nội (GMT+7) tự động."
            else:
                saved_status = arg[:160]
                self.db.set_bot_state(_OWNER_STATUS_STATE_KEY, saved_status, now_ms)
                logger.info("[cloud] Đã đặt trạng thái anh Nam: %r", saved_status)
                reply_text = f"📌 Đã ghi nhớ trạng thái anh Nam: {saved_status}\n(Gõ /status auto để tắt khi xong.)"
        elif cmd in _CLOUD_HELP_COMMANDS:
            reply_text = _CLOUD_HELP_TEXT
        else:
            return

        if mid and self._remember_seen(f"cloud:{thread_id}:{mid}"):
            return

        if self.config.ai.dry_run:
            logger.info("[cloud][dry-run] cmd=%r -> %s", cmd, reply_text)
            return

        try:
            self._send_with_echo_guard(
                text=reply_text,
                reply_msg=None,
                thread_id=reply_thread,
                quote=False,
            )
        except Exception as exc:
            logger.warning("[cloud] Không gửi được phản hồi lệnh %r vào My Documents: %s", cmd, exc)

    def _cancel_pending(self, thread_id: str) -> None:
        # Invalidate work already handed to the AI as well as the debounce queue.
        with self._batch_lock:
            self._generations[thread_id] = self._generations.get(thread_id, 0) + 1
            timer = self._timers.pop(thread_id, None)
            if timer is not None:
                timer.cancel()
            self._pending_batches.pop(thread_id, None)

    def _can_reply(self, thread_id: str, generation: int) -> bool:
        with self._batch_lock:
            if generation != self._generations.get(thread_id, 0):
                return False
        return not self._is_paused_or_handover(thread_id, self._now_ms())

    def _handle_self_message(
        self,
        *,
        mid: str,
        text: str,
        thread_id: str,
        ts_ms: int,
        now_ms: int,
    ) -> None:
        if self._is_bot_echo(thread_id, mid, text):
            logger.debug("Bỏ qua echo tin AI gửi tới thread=%s mid=%s", thread_id, mid)
            return

        lower = " ".join(text.lower().split())
        if lower == "/ai off":
            self.db.set_bot_state(f"ai_paused:{thread_id}", "manual", now_ms)
            self._cancel_pending(thread_id)
            logger.info("[owner] Đã TẮT AI thủ công cho thread=%s", thread_id)
            return
        if lower == "/ai on":
            self.db.delete_bot_state(f"ai_paused:{thread_id}")
            self.db.delete_bot_state(f"ai_handover_until:{thread_id}")
            logger.info("[owner] Đã BẬT lại AI cho thread=%s", thread_id)
            return
        if lower in _MODE_CUSTOMER_COMMANDS:
            self.db.set_bot_state(f"{_CONTACT_MODE_PREFIX}{thread_id}", "customer", now_ms)
            self.db.delete_bot_state(f"{_AUTO_MODE_PREFIX}{thread_id}")
            logger.info("[mode] Chủ tài khoản gắn nhãn KHÁCH NeVPS cho thread=%s", thread_id)
            self._notify_cloud_quietly(f"🏷️ Đã khóa thread={thread_id} là KHÁCH NeVPS (bật RAG, tắt sticker).")
            return
        if lower in _MODE_PERSONAL_COMMANDS:
            self.db.set_bot_state(f"{_CONTACT_MODE_PREFIX}{thread_id}", "personal", now_ms)
            self.db.delete_bot_state(f"{_AUTO_MODE_PREFIX}{thread_id}")
            logger.info("[mode] Chủ tài khoản gắn nhãn BẠN BÈ/GĐ cho thread=%s", thread_id)
            self._notify_cloud_quietly(f"🏷️ Đã khóa thread={thread_id} là BẠN BÈ/GIA ĐÌNH (tắt RAG VPS).")
            return
        if lower in _MODE_AUTO_COMMANDS:
            self.db.delete_bot_state(f"{_CONTACT_MODE_PREFIX}{thread_id}")
            self.db.delete_bot_state(f"{_AUTO_MODE_PREFIX}{thread_id}")
            logger.info("[mode] Chủ tài khoản đặt lại TỰ NHẬN DIỆN cho thread=%s", thread_id)
            self._notify_cloud_quietly(f"🏷️ Đã đặt lại thread={thread_id} về chế độ TỰ NHẬN DIỆN.")
            return

        # Owner manually replied from phone/PC -> record context and pause AI temporarily
        self.db.save_dm_message(
            thread_id=thread_id,
            message_id=mid or f"owner:{ts_ms}:{hash(text)}",
            role="assistant",
            zalo_user_id=self.own_uid or "owner",
            text=text,
            provider="owner",
            model="manual",
            ts=ts_ms,
            created_at=now_ms,
        )
        if self.config.ai.human_handover_min > 0:
            self._cancel_pending(thread_id)
            until_ms = now_ms + self.config.ai.human_handover_min * 60_000
            self.db.set_bot_state(f"ai_handover_until:{thread_id}", str(until_ms), now_ms)
            logger.info(
                "[handover] Chủ tài khoản vừa nhắn thread=%s -> tạm dừng AI %d phút.",
                thread_id,
                self.config.ai.human_handover_min,
            )

    def on_incoming_message(
        self,
        *,
        mid: Any,
        author_id: Any,
        message: Any,
        message_object: Any,
        thread_id: Any,
        thread_type: Any,
    ) -> None:
        thread_type_name = str(getattr(thread_type, "name", thread_type)).upper()
        if "USER" not in thread_type_name or "GROUP" in thread_type_name:
            return

        thread_id_str = str(thread_id or "").strip()
        author_str = str(author_id or "").strip()
        mid_str = str(mid or "").strip()
        if not thread_id_str:
            return

        # Layer 1-3 anti-loop: self-to-self and "Cloud của tôi" (send2me_id / My Documents).
        # Also auto-capture favorite stickers and handle remote /bot commands in My Documents!
        is_cloud_thread = (
            (bool(self.own_uid) and thread_id_str == self.own_uid)
            or (bool(self.cloud_thread_id) and thread_id_str == self.cloud_thread_id)
        )
        if is_cloud_thread:
            sticker = None
            if self.sticker_store is not None:
                sticker = extract_sticker_from_message(message, message_object)
                if sticker is not None:
                    sid, cid, stype = sticker
                    entry, added = self.sticker_store.add(sid, cid, stype)
                    if added:
                        total = len(self.sticker_store.list_entries())
                        logger.info(
                            "[sticker] Đã lưu sticker '%s' (id=%d, catId=%d, type=%d) vào stickers.json (tổng %d)!",
                            entry.name,
                            entry.sticker_id,
                            entry.cate_id,
                            entry.sticker_type,
                            total,
                        )
                    else:
                        logger.info(
                            "[sticker] Sticker '%s' (id=%d, catId=%d, type=%d) đã có sẵn trong stickers.json.",
                            entry.name,
                            entry.sticker_id,
                            entry.cate_id,
                            entry.sticker_type,
                        )
            if sticker is None and isinstance(message, str):
                text = message.strip()
                if text:
                    now_ms = self._now_ms()
                    ts_ms = normalize_ts_ms(getattr(message_object, "ts", None), now_ms)
                    self._handle_cloud_command(
                        mid=mid_str,
                        text=text,
                        thread_id=thread_id_str,
                        ts_ms=ts_ms,
                        now_ms=now_ms,
                    )
            return

        now_ms = self._now_ms()
        ts_ms = normalize_ts_ms(getattr(message_object, "ts", None), now_ms)
        raw_uid_from = str(getattr(message_object, "uidFrom", "") or "").strip()
        is_self = raw_uid_from == "0" or (bool(self.own_uid) and author_str == self.own_uid)

        if not isinstance(message, str):
            if not is_self and self.config.ai.enabled:
                logger.info("[skip] thread=%s: bỏ qua tin không phải văn bản (%s).", thread_id_str, type(message).__name__)
            return
        text = message.strip()
        if not text:
            return

        if is_self:
            if ts_ms < self.started_at_ms - _STALE_WINDOW_MS:
                return
            self._handle_self_message(mid=mid_str, text=text, thread_id=thread_id_str, ts_ms=ts_ms, now_ms=now_ms)
            return

        if not self.config.ai.enabled:
            return

        if ts_ms < self.started_at_ms - _STALE_WINDOW_MS:
            logger.info("[skip] thread=%s: bỏ qua tin cũ trước lúc bật bot (mid=%s).", thread_id_str, mid_str)
            return

        dedupe_key = f"{thread_id_str}:{mid_str}" if mid_str else ""
        if dedupe_key:
            if self._remember_seen(dedupe_key) or self.db.has_processed_dm_message(thread_id_str, mid_str):
                logger.info("[skip] thread=%s: bỏ qua tin trùng (mid=%s).", thread_id_str, mid_str)
                return

        allow_ids = self.config.ai.allow_user_ids
        if allow_ids and author_str not in allow_ids:
            logger.info("[skip] thread=%s: author=%s không nằm trong AI_ALLOW_USER_IDS.", thread_id_str, author_str)
            return
        if author_str in self.config.ai.block_user_ids:
            logger.info("[skip] thread=%s: author=%s nằm trong AI_BLOCK_USER_IDS.", thread_id_str, author_str)
            return

        local_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=_HANOI_TZ)
        if not is_within_active_hours(self.config.ai.active_hours, local_dt):
            logger.info("[skip] thread=%s: ngoài khung giờ AI_ACTIVE_HOURS=%s.", thread_id_str, self.config.ai.active_hours)
            return

        with self._batch_lock:
            generation = self._generations.get(thread_id_str, 0)
        pause_reason = self._is_paused_or_handover(thread_id_str, now_ms)
        if pause_reason:
            if pause_reason == "global_paused":
                logger.info(
                    "[skip] thread=%s: AI đang tạm dừng toàn cục (gõ /bot on trong My Documents hoặc bấm [R]/[P] trong terminal để bật lại).",
                    thread_id_str,
                )
            elif pause_reason == "human_handover":
                raw_until = self.db.get_bot_state(f"ai_handover_until:{thread_id_str}")
                remain_min = 0
                if raw_until and raw_until.isdigit():
                    remain_min = max(1, math.ceil((int(raw_until) - now_ms) / 60_000))
                logger.info(
                    "[skip] thread=%s: đang tạm dừng AI (handover còn ~%d phút — bấm [R] trong terminal hoặc gõ /ai on để bật lại ngay).",
                    thread_id_str,
                    remain_min,
                )
            else:
                logger.info(
                    "[skip] thread=%s: AI đang tắt thủ công (bấm [R] trong terminal hoặc gõ /ai on để bật lại).",
                    thread_id_str,
                )
            return

        if self.config.ai.allow_user_reset and text.lower() in _RESET_COMMANDS:
            self.db.set_bot_state(f"dm_reset:{thread_id_str}", str(now_ms), now_ms)
            self._cancel_pending(thread_id_str)
            self.db.log_ai_reply(
                thread_id=thread_id_str,
                zalo_user_id=author_str,
                input_msg_id=mid_str,
                input_text=text,
                reply_text="" if self.config.ai.dry_run else _RESET_REPLY_TEXT,
                status="reset",
                created_at=now_ms,
            )
            if not self.config.ai.dry_run:
                try:
                    self._send_with_echo_guard(
                        text=_RESET_REPLY_TEXT,
                        reply_msg=message_object,
                        thread_id=thread_id_str,
                        quote=self.config.ai.quote_message,
                    )
                except Exception as exc:
                    logger.warning("Không gửi được xác nhận /reset tới %s: %s", thread_id_str, exc)
            logger.info("[reset] Đã làm mới ngữ cảnh cho thread=%s", thread_id_str)
            return

        logger.info("[dm] Nhận tin từ thread=%s: %r", thread_id_str, text[:80])
        pending = _PendingMessage(
            mid=mid_str or f"user:{ts_ms}:{hash(text)}",
            author_id=author_str,
            text=text,
            message_object=message_object,
            ts_ms=ts_ms,
            generation=generation,
        )
        with self._batch_lock:
            if generation != self._generations.get(thread_id_str, 0):
                return
            self._pending_batches.setdefault(thread_id_str, []).append(pending)
            if self.config.ai.debounce_ms > 0:
                existing = self._timers.pop(thread_id_str, None)
                if existing is not None:
                    existing.cancel()
                timer = threading.Timer(
                    self.config.ai.debounce_ms / 1000.0, self.flush_thread, args=(thread_id_str,)
                )
                timer.daemon = True
                self._timers[thread_id_str] = timer
                timer.start()
                return
        self.flush_thread(thread_id_str)

    def flush_thread(self, thread_id: str) -> None:
        lock = self._get_thread_lock(thread_id)
        with lock:
            with self._batch_lock:
                current = threading.current_thread()
                if isinstance(current, threading.Timer) and self._timers.get(thread_id) is not current:
                    return
                timer = self._timers.pop(thread_id, None)
                if timer is not None:
                    timer.cancel()
                batch = self._pending_batches.pop(thread_id, [])
            if not batch:
                return
            try:
                self._process_batch(thread_id, batch)
            except Exception:
                logger.exception("Lỗi xử lý batch DM thread=%s", thread_id)

    def _process_batch(self, thread_id: str, batch: list[_PendingMessage]) -> None:
        now_ms = self._now_ms()
        latest = batch[-1]
        combined_text = "\n".join(item.text for item in batch)

        if not self._can_reply(thread_id, latest.generation):
            return

        # Cooldown check
        if self.config.ai.user_cooldown_ms > 0:
            last_ms = self._last_reply_at_ms.get(latest.author_id, 0)
            if last_ms and (now_ms - last_ms) < self.config.ai.user_cooldown_ms:
                logger.info("[cooldown] Bỏ qua thread=%s (chưa hết cooldown).", thread_id)
                return

        # Daily quota checks persisted in SQLite
        day_start_ms = _start_of_local_day_ms(now_ms)
        if self.config.ai.max_replies_per_day > 0:
            total_today = self.db.count_ai_replies_since(day_start_ms)
            if total_today >= self.config.ai.max_replies_per_day:
                logger.warning("[quota] Đã đạt giới hạn %d lượt/ngày toàn bot.", self.config.ai.max_replies_per_day)
                return

        if self.config.ai.max_replies_per_user_day > 0:
            user_today = self.db.count_ai_replies_since(day_start_ms, latest.author_id)
            if user_today >= self.config.ai.max_replies_per_user_day:
                logger.info(
                    "[quota] User %s đã đạt giới hạn %d lượt/ngày.",
                    latest.author_id,
                    self.config.ai.max_replies_per_user_day,
                )
                return

        display_name = ""
        try:
            display_name = self.transport.fetch_display_name(latest.author_id, latest.message_object)
        except Exception:
            display_name = ""

        # Load recent conversation history respecting TTL and /reset marker
        ttl_cutoff = now_ms - self.config.ai.context_ttl_min * 60_000
        reset_raw = self.db.get_bot_state(f"dm_reset:{thread_id}")
        reset_ts = int(reset_raw) if (reset_raw and reset_raw.isdigit()) else 0
        since_ts = max(ttl_cutoff, reset_ts + 1)
        history = self.db.list_recent_dm_messages(
            thread_id=thread_id,
            since_ts=since_ts,
            limit=self.config.ai.context_messages,
        )

        # Best-effort UX signals (mark seen + typing)
        if not self.config.ai.dry_run:
            if self.config.ai.mark_as_read:
                cli_msg_id = str(getattr(latest.message_object, "cliMsgId", "") or "")
                try:
                    self.transport.mark_as_read(
                        msg_id=latest.mid,
                        cli_msg_id=cli_msg_id,
                        sender_id=latest.author_id,
                        thread_id=thread_id,
                    )
                except Exception as exc:
                    logger.debug("markAsRead lỗi nhẹ thread=%s: %s", thread_id, exc)
            if self.config.ai.send_typing:
                try:
                    self.transport.set_typing(thread_id)
                except Exception as exc:
                    logger.debug("setTyping lỗi nhẹ thread=%s: %s", thread_id, exc)

        if not self._can_reply(thread_id, latest.generation):
            return

        contact_mode = "personal"
        mode_source = "legacy"
        system_prompt_override: str | None = None
        extra_note = ""
        allow_stickers = True

        if self.config.ai.rag_enabled:
            contact_mode, mode_source = self._resolve_contact_mode(
                thread_id=thread_id,
                author_id=latest.author_id,
                text=combined_text,
                history=history,
                now_ms=now_ms,
            )
            logger.info(
                "[mode] thread=%s (%s) -> %s (%s)",
                thread_id,
                display_name or latest.author_id,
                contact_mode,
                mode_source,
            )
            if contact_mode == "customer":
                system_prompt_override = self.config.ai.customer_system_prompt
                allow_stickers = False
                if self.rag_service is not None:
                    extra_note = self.rag_service.build_customer_context(combined_text, history)
            elif contact_mode == "neutral":
                system_prompt_override = self.config.ai.neutral_system_prompt
                allow_stickers = False
            else:
                system_prompt_override = None
                allow_stickers = True

        owner_status = (self.db.get_bot_state(_OWNER_STATUS_STATE_KEY) or "").strip()
        time_note = build_hanoi_time_context(
            now_ms,
            owner_status=owner_status,
            contact_mode=contact_mode,
        )
        extra_note = f"{time_note}\n\n{extra_note}".strip() if extra_note else time_note

        if allow_stickers and self.config.ai.stickers_enabled and self.sticker_store is not None:
            sticker_hint = self.sticker_store.format_prompt_hint(
                max_stickers=self.config.ai.max_stickers_per_reply
            )
            if sticker_hint:
                extra_note = f"{extra_note}\n\n{sticker_hint}".strip() if extra_note else sticker_hint

        call_kwargs: dict[str, Any] = {
            "history": history,
            "user_message": combined_text,
            "sender_name": display_name,
        }
        if extra_note:
            call_kwargs["extra_system_note"] = extra_note
        if system_prompt_override:
            call_kwargs["system_prompt_override"] = system_prompt_override

        try:
            result = self.ai_router.generate_reply(**call_kwargs)
        except AiExhaustedError as exc:
            logger.warning("[ai] Không tạo được câu trả lời cho thread=%s: %s", thread_id, exc)
            self.db.log_ai_reply(
                thread_id=thread_id,
                zalo_user_id=latest.author_id,
                display_name=display_name,
                input_msg_id=latest.mid,
                input_text=combined_text,
                status="failed",
                error=str(exc),
                created_at=self._now_ms(),
            )
            fallback = self.config.ai.fallback_message
            if fallback and not self.config.ai.dry_run and self._can_reply(thread_id, latest.generation):
                try:
                    self._send_with_echo_guard(
                        text=fallback,
                        reply_msg=latest.message_object,
                        thread_id=thread_id,
                        quote=self.config.ai.quote_message,
                    )
                except Exception as send_exc:
                    logger.warning("Không gửi được AI_FALLBACK_MESSAGE tới %s: %s", thread_id, send_exc)
            return

        known_sticker_names = (
            [e.name for e in self.sticker_store.list_entries()]
            if self.sticker_store is not None
            else ()
        )
        clean_text, sticker_tags = parse_sticker_tags(
            result.text,
            known_names=known_sticker_names,
            max_count=self.config.ai.max_stickers_per_reply,
        )
        matched_stickers = []
        if (
            allow_stickers
            and sticker_tags
            and self.config.ai.stickers_enabled
            and self.sticker_store is not None
        ):
            for tag in sticker_tags:
                entry = self.sticker_store.find_by_name(tag)
                if entry is not None:
                    matched_stickers.append(entry)
        if not clean_text and not matched_stickers:
            logger.warning("[ai] Phản hồi rỗng sau khi lọc thẻ sticker (tags=%r), bỏ qua gửi.", sticker_tags)
            return

        # Re-check pause/handover in case owner jumped in while AI was generating
        if not self._can_reply(thread_id, latest.generation):
            logger.info("[handover] Bỏ qua gửi AI vì chủ tài khoản vừa can thiệp thread=%s", thread_id)
            return

        if self.config.ai.dry_run:
            sticker_info = (
                " " + " ".join(f"[sticker:{entry.name}]" for entry in matched_stickers)
                if matched_stickers
                else ""
            )
            logger.info(
                "[dry-run] thread=%s (%s) provider=%s/%s latency=%dms\n  IN : %s\n  OUT: %s%s",
                thread_id,
                display_name or latest.author_id,
                result.provider,
                result.model,
                result.latency_ms,
                combined_text,
                clean_text,
                sticker_info,
            )
            self.db.log_ai_reply(
                thread_id=thread_id,
                zalo_user_id=latest.author_id,
                display_name=display_name,
                input_msg_id=latest.mid,
                input_text=combined_text,
                reply_text=clean_text + sticker_info,
                provider=result.provider,
                model=result.model,
                status="dry_run",
                latency_ms=result.latency_ms,
                created_at=self._now_ms(),
            )
            return

        if self.config.ai.reply_delay_ms > 0:
            delay_ms = self.config.ai.reply_delay_ms + max(0, int(self._jitter_ms()))
            self._sleep(delay_ms / 1000.0)

        if not self._can_reply(thread_id, latest.generation):
            return
        sent_msg_id: str | None = None
        if clean_text:
            try:
                sent_msg_id = self._send_with_echo_guard(
                    text=clean_text,
                    reply_msg=latest.message_object,
                    thread_id=thread_id,
                    quote=self.config.ai.quote_message,
                )
            except Exception as exc:
                logger.warning("[zalo] Gửi trả lời lỗi thread=%s: %s", thread_id, exc)
                self.db.log_ai_reply(
                    thread_id=thread_id,
                    zalo_user_id=latest.author_id,
                    display_name=display_name,
                    input_msg_id=latest.mid,
                    input_text=combined_text,
                    reply_text=clean_text,
                    provider=result.provider,
                    model=result.model,
                    status="failed",
                    error=f"send_error: {type(exc).__name__}: {exc}",
                    latency_ms=result.latency_ms,
                    created_at=self._now_ms(),
                )
                return

        sent_sticker_names: list[str] = []
        if matched_stickers:
            should_send_stickers = (not clean_text) or (self._random() <= self.config.ai.sticker_chance)
            if should_send_stickers:
                for idx, entry in enumerate(matched_stickers):
                    if self.config.ai.reply_delay_ms > 0:
                        self._sleep(0.4 if (idx == 0 and clean_text) else (0.35 if idx > 0 else 0.0))
                    if not self._can_reply(thread_id, latest.generation):
                        break
                    try:
                        sticker_mid = self.transport.send_sticker(
                            sticker_type=entry.sticker_type,
                            sticker_id=entry.sticker_id,
                            cate_id=entry.cate_id,
                            thread_id=thread_id,
                        )
                        self._remember_bot_sent_id(sticker_mid)
                        sent_sticker_names.append(entry.name)
                        if not sent_msg_id:
                            sent_msg_id = sticker_mid
                        logger.info("[sticker] Đã gửi kèm sticker '%s' tới thread=%s", entry.name, thread_id)
                    except Exception as exc:
                        logger.warning("[sticker] Gửi sticker '%s' lỗi thread=%s: %s", entry.name, thread_id, exc)
            else:
                logger.info(
                    "[sticker] Bỏ qua %d sticker do AI_STICKER_CHANCE=%.2f.",
                    len(matched_stickers),
                    self.config.ai.sticker_chance,
                )

        if not clean_text and not sent_sticker_names:
            return

        sent_at_ms = self._now_ms()
        self._last_reply_at_ms[latest.author_id] = sent_at_ms

        for item in batch:
            self.db.save_dm_message(
                thread_id=thread_id,
                message_id=item.mid,
                role="user",
                zalo_user_id=item.author_id,
                display_name=display_name,
                text=item.text,
                ts=item.ts_ms,
                created_at=sent_at_ms,
            )

        saved_reply_text = clean_text or f"[gửi sticker {', '.join(sent_sticker_names)}]"
        self.db.save_dm_message(
            thread_id=thread_id,
            message_id=sent_msg_id or f"ai:{latest.mid}:{sent_at_ms}",
            role="assistant",
            zalo_user_id=self.own_uid or "assistant",
            display_name="AI",
            text=saved_reply_text,
            provider=result.provider,
            model=result.model,
            ts=sent_at_ms,
            created_at=sent_at_ms,
        )
        self.db.log_ai_reply(
            thread_id=thread_id,
            zalo_user_id=latest.author_id,
            display_name=display_name,
            input_msg_id=latest.mid,
            input_text=combined_text,
            reply_text=saved_reply_text,
            provider=result.provider,
            model=result.model,
            status="replied",
            latency_ms=result.latency_ms,
            created_at=sent_at_ms,
        )
        logger.info(
            "[replied] thread=%s (%s) via %s/%s (%dms, batch=%d%s)",
            thread_id,
            display_name or latest.author_id,
            result.provider,
            result.model,
            result.latency_ms,
            len(batch),
            f", stickers={','.join(sent_sticker_names)}" if sent_sticker_names else "",
        )

    def shutdown(self) -> None:
        with self._batch_lock:
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
            self._pending_batches.clear()


def _fetch_cloud_thread_id(creds: ZaloCredentials, headers: dict[str, str]) -> str:
    """Fetch Zalo's real send2me_id ('Cloud của tôi' thread ID); zlapi overwrites it with uid."""
    import requests
    from zlapi import _util

    try:
        url = (
            f"https://wpa.chat.zalo.me/api/login/getLoginInfo"
            f"?imei={urllib.parse.quote(creds.imei)}&type=30&client_version=645&computer_name=Web&ts={_util.now()}"
        )
        resp = requests.get(url, headers=headers, cookies=creds.cookies, timeout=10)
        data = resp.json().get("data") if resp.ok else None
        if isinstance(data, dict):
            return str(data.get("send2me_id") or "").strip()
    except Exception as exc:
        logger.debug("Không lấy được send2me_id (Cloud của tôi): %s", exc)
    return ""


def create_zalo_bot(
    *,
    config: AppConfig,
    creds: ZaloCredentials,
    db: BotDatabase,
    ai_router: AiRouter,
):
    """Instantiate the zlapi-backed PersonalAutoReplyBot."""
    from zlapi import ZaloAPI, _state as zlapi_state
    from zlapi.models import Message, ThreadType

    if creds.user_agent:
        # zlapi.State.login() uses module-level headers for getLoginInfo().
        zlapi_state.headers["User-Agent"] = creds.user_agent

    cloud_thread_id = _fetch_cloud_thread_id(creds, dict(zlapi_state.headers))
    if cloud_thread_id:
        logger.info("[sticker] Đang theo dõi 'Cloud của tôi' (thread=%s) để tự bắt sticker mới.", cloud_thread_id)

    class PersonalAutoReplyBot(ZaloAPI):
        def __init__(self) -> None:
            super().__init__(
                phone=creds.phone or "</>",
                password="</>",
                imei=creds.imei,
                session_cookies=creds.cookies,
                user_agent=creds.user_agent or None,
                auto_login=True,
            )
            if creds.user_agent:
                self._state._headers["User-Agent"] = creds.user_agent
            self._name_cache: dict[str, tuple[str, float]] = {}
            self._name_lock = threading.Lock()
            self.engine = DmReplyEngine(
                config=config,
                db=db,
                ai_router=ai_router,
                transport=self,
                own_uid=str(self.uid or ""),
                cloud_thread_id=cloud_thread_id,
                started_at_ms=int(time.time() * 1000),
            )

        def send_reply(
            self,
            *,
            text: str,
            reply_msg: Any,
            thread_id: str,
            quote: bool,
        ) -> str | None:
            msg = Message(text=text)
            if quote and reply_msg is not None:
                try:
                    resp = self.replyMessage(msg, reply_msg, thread_id, ThreadType.USER)
                    return extract_sent_msg_id(resp)
                except Exception as exc:
                    logger.warning("replyMessage quote lỗi, fallback sendMessage thường: %s", exc)
            resp = self.sendMessage(msg, thread_id, ThreadType.USER)
            return extract_sent_msg_id(resp)

        def send_sticker(
            self,
            *,
            sticker_type: int,
            sticker_id: int,
            cate_id: int,
            thread_id: str,
        ) -> str | None:
            resp = self.sendSticker(sticker_type, sticker_id, cate_id, thread_id, ThreadType.USER)
            return extract_sent_msg_id(resp)

        def _listen_ws(self, thread=False, reconnect=5):
            """Override zlapi._listen_ws to add Zalo cmd=2 heartbeat, reliable reconnect, and clear logs."""
            from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK
            from websockets.sync.client import connect
            from zlapi import _util
            from zlapi._exception import ZaloUserError
            from zlapi._objects import MessageObject

            ws_urls = self._state._config.get("zpw_ws") or []
            if isinstance(ws_urls, str):
                ws_urls = [ws_urls]
            if not ws_urls:
                raise ZaloUserError("Không tìm thấy địa chỉ WebSocket zpw_ws từ phiên Zalo.")

            def _resolve_id(raw_val: Any, fallback: Any) -> str:
                text = str(raw_val or "").strip()
                if text and text != "0":
                    return text
                return str(fallback or "")

            def _dispatch(msg_dict: dict[str, Any]) -> None:
                try:
                    msg_obj = MessageObject.fromDict(msg_dict, None)
                    author_id = _resolve_id(getattr(msg_obj, "uidFrom", ""), self.uid)
                    target_thread = _resolve_id(getattr(msg_obj, "uidFrom", ""), getattr(msg_obj, "idTo", ""))
                    if thread:
                        threading.Thread(
                            target=self.onMessage,
                            args=(msg_obj.msgId, author_id, msg_obj.content, msg_obj, target_thread, ThreadType.USER),
                            daemon=True,
                        ).start()
                    else:
                        self.onMessage(msg_obj.msgId, author_id, msg_obj.content, msg_obj, target_thread, ThreadType.USER)
                except Exception as exc:
                    logger.warning("[ws] Không parse được tin nhắn DM: %s", exc)

            url_idx = 0
            req_seq = 0
            retry_delay = max(1, int(reconnect or 5))
            self._condition.clear()

            while not self._condition.is_set():
                ws_url = ws_urls[url_idx % len(ws_urls)]
                url_idx += 1
                params = {"zpw_ver": 645, "zpw_type": 30, "t": _util.now()}
                url = ws_url + "?" + urllib.parse.urlencode(params)
                user_agent = self._state._headers.get("User-Agent") or _util.HEADERS["User-Agent"]
                raw_cookies = _util.dict_to_raw_cookies(self._state.get_cookies())
                if not raw_cookies:
                    raise ZaloUserError("Không đọc được cookies để mở WebSocket.")

                headers = {
                    "Accept-Encoding": "gzip, deflate, br, zstd",
                    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
                    "Cache-Control": "no-cache",
                    "Connection": "Upgrade",
                    "Host": urllib.parse.urlparse(url).netloc,
                    "Origin": "https://chat.zalo.me",
                    "Pragma": "no-cache",
                    "Sec-Websocket-Extensions": "permessage-deflate; client_max_window_bits",
                    "Sec-Websocket-Version": "13",
                    "Upgrade": "websocket",
                    "User-Agent": user_agent,
                    "Cookie": raw_cookies,
                }

                self.ws_key = None
                wait_after_close = retry_delay
                try:
                    with connect(url, additional_headers=headers, open_timeout=15) as ws:
                        self._listening = True
                        self.onListening()
                        last_hb = time.monotonic()
                        while not self._condition.is_set():
                            now_mono = time.monotonic()
                            if self.ws_key and (now_mono - last_hb) >= _WS_HEARTBEAT_INTERVAL_SEC:
                                req_seq += 1
                                ws.send(build_zalo_ws_heartbeat(int(time.time() * 1000), req_seq))
                                last_hb = now_mono

                            try:
                                data = ws.recv(timeout=5.0)
                            except TimeoutError:
                                continue

                            if not isinstance(data, bytes) or len(data) < 4:
                                continue
                            n, cmd, s = _util.getHeader(data[:4])
                            try:
                                decoded_text = data[4:].decode("utf-8")
                            except UnicodeDecodeError:
                                continue
                            if not decoded_text:
                                continue
                            try:
                                parsed = json.loads(decoded_text)
                            except json.JSONDecodeError:
                                continue

                            if n == 1 and cmd == 1 and s == 1 and "key" in parsed:
                                self.ws_key = parsed["key"]
                                last_hb = time.monotonic()
                                logger.info("[ws] Đã kết nối WebSocket Zalo (ready).")
                                continue

                            if n == 1 and cmd == 2 and s == 1:
                                continue

                            if n == 1 and cmd == 3000 and s == 0:
                                wait_after_close = max(retry_delay, 10)
                                logger.warning(
                                    "[ws] Có phiên Zalo Web khác (vd: tab chat.zalo.me) vừa mở nên Zalo ngắt kết nối bot! "
                                    "Hãy đóng tab chat.zalo.me; thử kết nối lại sau %ds...",
                                    wait_after_close,
                                )
                                break

                            if not self.ws_key:
                                continue

                            if n == 1 and cmd == 501 and s == 0:
                                try:
                                    parsed_data = _util.zws_decode(parsed, self.ws_key)
                                except Exception as exc:
                                    logger.warning("[ws] Giải mã gói cmd=501 lỗi: %s", exc)
                                    continue
                                user_msgs = (parsed_data.get("data") or {}).get("msgs") or []
                                for msg_dict in user_msgs:
                                    if isinstance(msg_dict, dict):
                                        _dispatch(msg_dict)
                except KeyboardInterrupt:
                    self._condition.set()
                    break
                except (ConnectionClosedOK, ConnectionClosedError) as exc:
                    if not self._condition.is_set():
                        logger.warning("[ws] WebSocket bị đóng (%s). Kết nối lại sau %ds...", exc, wait_after_close)
                except Exception as exc:
                    if not self._condition.is_set():
                        logger.warning("[ws] Lỗi WebSocket (%s: %s). Kết nối lại sau %ds...", type(exc).__name__, exc, wait_after_close)
                finally:
                    self._listening = False

                if self._condition.is_set() or not getattr(self, "run_forever", True):
                    break
                self._condition.wait(wait_after_close)

        def set_typing(self, thread_id: str) -> None:
            self.setTyping(thread_id, ThreadType.USER)

        def mark_as_read(self, *, msg_id: str, cli_msg_id: str, sender_id: str, thread_id: str) -> None:
            if not msg_id or not cli_msg_id:
                return
            self.markAsRead(msg_id, cli_msg_id, sender_id, thread_id, ThreadType.USER)

        def fetch_display_name(self, user_id: str, message_object: Any) -> str:
            dname = str(getattr(message_object, "dName", "") or "").strip()
            if dname:
                return dname
            now_sec = time.time()
            with self._name_lock:
                cached = self._name_cache.get(user_id)
                if cached and now_sec - cached[1] < _NAME_CACHE_TTL_SEC:
                    return cached[0]
            try:
                info = self.fetchUserInfo(user_id)
                profiles = None
                if isinstance(info, dict):
                    profiles = info.get("changed_profiles") or info.get("unchanged_profiles")
                else:
                    profiles = getattr(info, "changed_profiles", None) or getattr(info, "unchanged_profiles", None)
                profile = None
                if isinstance(profiles, dict):
                    profile = profiles.get(user_id) or next(iter(profiles.values()), None)
                name = ""
                if isinstance(profile, dict):
                    name = str(profile.get("displayName") or profile.get("zaloName") or "").strip()
                elif profile is not None:
                    name = str(getattr(profile, "displayName", "") or getattr(profile, "zaloName", "") or "").strip()
                if name:
                    with self._name_lock:
                        self._name_cache[user_id] = (name, now_sec)
                return name
            except Exception:
                return ""

        def onMessage(
            self,
            mid=None,
            author_id=None,
            message=None,
            message_object=None,
            thread_id=None,
            thread_type=ThreadType.USER,
        ):
            try:
                self.engine.on_incoming_message(
                    mid=mid,
                    author_id=author_id,
                    message=message,
                    message_object=message_object,
                    thread_id=thread_id,
                    thread_type=thread_type,
                )
            except Exception as exc:
                logger.exception("Lỗi xử lý onMessage: %s", exc)

    return PersonalAutoReplyBot()
