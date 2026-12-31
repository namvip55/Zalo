from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import requests

from .ai_providers import ProviderError, call_gemini, call_openai_compatible
from .config import AiConfig

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>\s*", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class ProviderDescriptor:
    name: str
    slot_id: str
    model: str
    api_key: str
    base_url: str = ""
    extra_headers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ProviderAttempt:
    provider: str
    model: str
    error: str


@dataclass(frozen=True)
class AiReplyResult:
    text: str
    provider: str
    model: str
    latency_ms: int
    attempts: tuple[ProviderAttempt, ...]


class AiExhaustedError(Exception):
    """Raised when every configured AI provider failed."""

    def __init__(self, attempts: Sequence[ProviderAttempt]) -> None:
        self.attempts = tuple(attempts)
        summary = "; ".join(f"{a.provider}({a.model}): {a.error}" for a in self.attempts)
        super().__init__(f"Tất cả nguồn AI đều lỗi — {summary}")


def truncate_reply(text: str, max_chars: int) -> str:
    """Clean reasoning/control characters and truncate gracefully to fit Zalo chat."""
    without_think = _THINK_BLOCK_RE.sub("", text or "")
    cleaned = _CONTROL_CHAR_RE.sub("", without_think.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]

    cutoff = max_chars - 3
    window = cleaned[:cutoff]
    min_break = int(cutoff * 0.5)

    for sep in ("\n\n", "\n", ". ", "! ", "? ", " "):
        idx = window.rfind(sep)
        if idx >= min_break:
            return window[: idx + (1 if sep in (". ", "! ", "? ") else 0)].rstrip() + "..."
    return window.rstrip() + "..."


class AiRouter:
    """Multi-provider free AI router with automatic fallback and circuit-breaker cooldowns."""

    def __init__(
        self,
        config: AiConfig,
        *,
        http_post: Callable[..., Any] = requests.post,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._http_post = http_post
        self._now_fn = now_fn
        self._lock = threading.Lock()
        self._cooldown_until: dict[str, float] = {}
        self._rr_cursor: dict[str, int] = {}
        self._providers = self._build_providers(config)

    @staticmethod
    def _expand_keys(
        name: str,
        model: str,
        keys: Sequence[str],
        *,
        base_url: str = "",
        extra_headers: tuple[tuple[str, str], ...] = (),
    ) -> list[ProviderDescriptor]:
        total = len(keys)
        return [
            ProviderDescriptor(
                name=name,
                slot_id=name if total == 1 else f"{name}#{idx}",
                model=model,
                api_key=api_key,
                base_url=base_url,
                extra_headers=extra_headers,
            )
            for idx, api_key in enumerate(keys, start=1)
        ]

    def _build_providers(self, config: AiConfig) -> list[ProviderDescriptor]:
        ps = config.provider_settings
        result: list[ProviderDescriptor] = []
        for name in config.providers:
            if name == "gemini" and ps.gemini_api_keys:
                result.extend(self._expand_keys("gemini", ps.gemini_model, ps.gemini_api_keys))
            elif name == "groq" and ps.groq_api_keys:
                result.extend(
                    self._expand_keys("groq", ps.groq_model, ps.groq_api_keys, base_url=GROQ_BASE_URL)
                )
            elif name == "openrouter" and ps.openrouter_api_keys:
                headers: list[tuple[str, str]] = [("X-Title", ps.openrouter_app_name or "Bot-Member-Zalo")]
                if ps.openrouter_site_url:
                    headers.append(("HTTP-Referer", ps.openrouter_site_url))
                result.extend(
                    self._expand_keys(
                        "openrouter",
                        ps.openrouter_model,
                        ps.openrouter_api_keys,
                        base_url=OPENROUTER_BASE_URL,
                        extra_headers=tuple(headers),
                    )
                )
            elif name == "custom" and ps.custom_base_url and ps.custom_model:
                result.append(
                    ProviderDescriptor(
                        name="custom",
                        slot_id="custom",
                        model=ps.custom_model,
                        api_key=ps.custom_api_key,
                        base_url=ps.custom_base_url,
                    )
                )
        return result

    def list_providers(self) -> list[dict[str, str]]:
        return [{"name": p.slot_id, "model": p.model} for p in self._providers]

    def summarize_providers(self) -> str:
        """Compact summary such as 'groq x3 (qwen/qwen3.8-27b), gemini (gemini-2.5-flash)'."""
        if not self._providers:
            return "không có"
        counts: dict[tuple[str, str], int] = {}
        for p in self._providers:
            key = (p.name, p.model)
            counts[key] = counts.get(key, 0) + 1
        parts: list[str] = []
        for (name, model), count in counts.items():
            label = f"{name} x{count}" if count > 1 else name
            parts.append(f"{label} ({model})")
        return ", ".join(parts)

    def _ordered_candidates(self) -> list[ProviderDescriptor]:
        now = self._now_fn()
        with self._lock:
            ready = [p for p in self._providers if self._cooldown_until.get(p.slot_id, 0.0) <= now]
            if not ready:
                return sorted(self._providers, key=lambda p: self._cooldown_until.get(p.slot_id, 0.0))

            groups: dict[str, list[ProviderDescriptor]] = {}
            for p in ready:
                groups.setdefault(p.name, []).append(p)

            ordered: list[ProviderDescriptor] = []
            for name, items in groups.items():
                if len(items) > 1:
                    offset = self._rr_cursor.get(name, 0) % len(items)
                    ordered.extend(items[offset:] + items[:offset])
                    self._rr_cursor[name] = (offset + 1) % len(items)
                else:
                    ordered.extend(items)
            return ordered

    def _mark_failure(self, slot_id: str, err: ProviderError) -> None:
        if err.rate_limited:
            cooldown = 60.0
        elif err.auth_error:
            cooldown = 300.0
        else:
            cooldown = 30.0
        with self._lock:
            self._cooldown_until[slot_id] = self._now_fn() + cooldown

    def _clear_failure(self, slot_id: str) -> None:
        with self._lock:
            self._cooldown_until.pop(slot_id, None)

    def _build_system_prompt(
        self,
        sender_name: str,
        extra_system_note: str = "",
        system_prompt_override: str | None = None,
    ) -> str:
        base_prompt = (system_prompt_override or "").strip() or self.config.system_prompt.strip()
        parts = [base_prompt]
        if sender_name.strip():
            parts.append(f"Người đang nhắn tin với bạn tên là: {sender_name.strip()}.")
        if extra_system_note.strip():
            parts.append(extra_system_note.strip())
        return "\n".join(p for p in parts if p)

    def generate_reply(
        self,
        *,
        history: Sequence[dict[str, str]],
        user_message: str,
        sender_name: str = "",
        extra_system_note: str = "",
        system_prompt_override: str | None = None,
    ) -> AiReplyResult:
        if not self._providers:
            raise AiExhaustedError(
                [ProviderAttempt(provider="none", model="-", error="Chưa cấu hình API key/URL nguồn AI nào.")]
            )

        system_prompt = self._build_system_prompt(
            sender_name,
            extra_system_note,
            system_prompt_override=system_prompt_override,
        )
        timeout_sec = max(1.0, self.config.timeout_ms / 1000.0)
        attempts: list[ProviderAttempt] = []
        started = time.monotonic()

        for provider in self._ordered_candidates():
            try:
                if provider.name == "gemini":
                    raw_text = call_gemini(
                        api_key=provider.api_key,
                        model=provider.model,
                        system_prompt=system_prompt,
                        history=history,
                        user_message=user_message,
                        temperature=self.config.temperature,
                        max_output_tokens=self.config.max_output_tokens,
                        timeout_sec=timeout_sec,
                        http_post=self._http_post,
                    )
                else:
                    raw_text = call_openai_compatible(
                        provider_name=provider.name,
                        base_url=provider.base_url,
                        api_key=provider.api_key,
                        model=provider.model,
                        system_prompt=system_prompt,
                        history=history,
                        user_message=user_message,
                        temperature=self.config.temperature,
                        max_output_tokens=self.config.max_output_tokens,
                        timeout_sec=timeout_sec,
                        extra_headers=dict(provider.extra_headers) if provider.extra_headers else None,
                        http_post=self._http_post,
                    )

                final_text = truncate_reply(raw_text, self.config.max_reply_chars)
                if not final_text:
                    raise ProviderError(provider.name, "Empty response after cleanup")

                self._clear_failure(provider.slot_id)
                latency_ms = int((time.monotonic() - started) * 1000)
                return AiReplyResult(
                    text=final_text,
                    provider=provider.slot_id,
                    model=provider.model,
                    latency_ms=latency_ms,
                    attempts=tuple(attempts),
                )
            except ProviderError as exc:
                self._mark_failure(provider.slot_id, exc)
                attempts.append(ProviderAttempt(provider=provider.slot_id, model=provider.model, error=exc.message))

        raise AiExhaustedError(attempts)
