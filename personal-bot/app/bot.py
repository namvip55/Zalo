from __future__ import annotations

import logging
import random
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from .ai_router import AiExhaustedError, AiRouter
from .config import AppConfig, is_within_active_hours
from .cookies import ZaloCredentials
from .db import BotDatabase

logger = logging.getLogger("personal-bot")

_STALE_WINDOW_MS = 15_000
_SEEN_IDS_LIMIT = 500
_SENT_IDS_LIMIT = 500
_BOT_ECHO_TTL_SEC = 20.0
_NAME_CACHE_TTL_SEC = 24 * 3600.0
_RESET_COMMANDS = frozenset({"/reset", "/clear"})
_RESET_REPLY_TEXT = "Đã làm mới ngữ cảnh trò chuyện. Bạn cần hỗ trợ gì tiếp ạ?"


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
    dt = datetime.fromtimestamp(now_ms / 1000.0)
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
        sleep_fn=time.sleep,
        now_ms_fn=None,
        jitter_fn=None,
    ) -> None:
        self.config = config
        self.db = db
        self.ai_router = ai_router
        self.transport = transport
        self.own_uid = str(own_uid or "").strip()
        self.started_at_ms = int(started_at_ms)
        self._sleep = sleep_fn
        self._now_ms = now_ms_fn or (lambda: int(time.time() * 1000))
        self._jitter_ms = jitter_fn or (lambda: random.randint(0, 800))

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

        lower = text.lower().strip()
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

        # Layer 1-3 anti-loop: self-to-self and self-originated detection
        if self.own_uid and thread_id_str == self.own_uid:
            return

        if not isinstance(message, str):
            return
        text = message.strip()
        if not text:
            return

        now_ms = self._now_ms()
        ts_ms = normalize_ts_ms(getattr(message_object, "ts", None), now_ms)

        raw_uid_from = str(getattr(message_object, "uidFrom", "") or "").strip()
        is_self = raw_uid_from == "0" or (bool(self.own_uid) and author_str == self.own_uid)
        if is_self:
            if ts_ms < self.started_at_ms - _STALE_WINDOW_MS:
                return
            self._handle_self_message(mid=mid_str, text=text, thread_id=thread_id_str, ts_ms=ts_ms, now_ms=now_ms)
            return

        if not self.config.ai.enabled:
            return

        if ts_ms < self.started_at_ms - _STALE_WINDOW_MS:
            logger.debug("Bỏ qua tin cũ thread=%s mid=%s", thread_id_str, mid_str)
            return

        dedupe_key = f"{thread_id_str}:{mid_str}" if mid_str else ""
        if dedupe_key:
            if self._remember_seen(dedupe_key) or self.db.has_processed_dm_message(thread_id_str, mid_str):
                logger.debug("Bỏ qua tin trùng thread=%s mid=%s", thread_id_str, mid_str)
                return

        allow_ids = self.config.ai.allow_user_ids
        if allow_ids and author_str not in allow_ids:
            return
        if author_str in self.config.ai.block_user_ids:
            return

        local_dt = datetime.fromtimestamp(now_ms / 1000.0)
        if not is_within_active_hours(self.config.ai.active_hours, local_dt):
            logger.debug("Ngoài khung giờ hoạt động AI_ACTIVE_HOURS=%s", self.config.ai.active_hours)
            return

        with self._batch_lock:
            generation = self._generations.get(thread_id_str, 0)
        pause_reason = self._is_paused_or_handover(thread_id_str, now_ms)
        if pause_reason:
            logger.debug("Đang tạm dừng AI cho thread=%s (%s)", thread_id_str, pause_reason)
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
            self._process_batch(thread_id, batch)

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
        try:
            result = self.ai_router.generate_reply(
                history=history,
                user_message=combined_text,
                sender_name=display_name,
            )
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

        # Re-check pause/handover in case owner jumped in while AI was generating
        if not self._can_reply(thread_id, latest.generation):
            logger.info("[handover] Bỏ qua gửi AI vì chủ tài khoản vừa can thiệp thread=%s", thread_id)
            return

        if self.config.ai.dry_run:
            logger.info(
                "[dry-run] thread=%s (%s) provider=%s/%s latency=%dms\n  IN : %s\n  OUT: %s",
                thread_id,
                display_name or latest.author_id,
                result.provider,
                result.model,
                result.latency_ms,
                combined_text,
                result.text,
            )
            self.db.log_ai_reply(
                thread_id=thread_id,
                zalo_user_id=latest.author_id,
                display_name=display_name,
                input_msg_id=latest.mid,
                input_text=combined_text,
                reply_text=result.text,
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
        try:
            sent_msg_id = self._send_with_echo_guard(
                text=result.text,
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
                reply_text=result.text,
                provider=result.provider,
                model=result.model,
                status="failed",
                error=f"send_error: {type(exc).__name__}: {exc}",
                latency_ms=result.latency_ms,
                created_at=self._now_ms(),
            )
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

        self.db.save_dm_message(
            thread_id=thread_id,
            message_id=sent_msg_id or f"ai:{latest.mid}:{sent_at_ms}",
            role="assistant",
            zalo_user_id=self.own_uid or "assistant",
            display_name="AI",
            text=result.text,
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
            reply_text=result.text,
            provider=result.provider,
            model=result.model,
            status="replied",
            latency_ms=result.latency_ms,
            created_at=sent_at_ms,
        )
        logger.info(
            "[replied] thread=%s (%s) via %s/%s (%dms, batch=%d)",
            thread_id,
            display_name or latest.author_id,
            result.provider,
            result.model,
            result.latency_ms,
            len(batch),
        )

    def shutdown(self) -> None:
        with self._batch_lock:
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
            self._pending_batches.clear()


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
                    logger.debug("replyMessage quote lỗi, fallback sendMessage thường: %s", exc)
            resp = self.sendMessage(msg, thread_id, ThreadType.USER)
            return extract_sent_msg_id(resp)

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
