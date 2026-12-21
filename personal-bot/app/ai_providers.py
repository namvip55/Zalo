from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import quote

import requests


class ProviderError(Exception):
    """Structured error from an AI provider call without leaking credentials."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        status_code: int | None = None,
        rate_limited: bool = False,
        auth_error: bool = False,
        retryable: bool = True,
    ) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider
        self.message = message
        self.status_code = status_code
        self.rate_limited = rate_limited
        self.auth_error = auth_error
        self.retryable = retryable


def _classify_http_status(provider: str, status_code: int, body_text: str) -> ProviderError:
    snippet = " ".join((body_text or "").split())[:220]
    detail = f"HTTP {status_code}" + (f": {snippet}" if snippet else "")
    if status_code == 429:
        return ProviderError(provider, detail, status_code=status_code, rate_limited=True, retryable=True)
    if status_code in (401, 403):
        return ProviderError(provider, detail, status_code=status_code, auth_error=True, retryable=True)
    if status_code >= 500:
        return ProviderError(provider, detail, status_code=status_code, retryable=True)
    return ProviderError(provider, detail, status_code=status_code, retryable=True)


def _merge_adjacent_turns(history: Sequence[dict[str, str]], user_message: str) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    for item in history:
        role = "assistant" if item.get("role") == "assistant" else "user"
        content = (item.get("content") or "").strip()
        if not content:
            continue
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] += "\n" + content
        else:
            turns.append({"role": role, "content": content})

    user_text = user_message.strip()
    if user_text:
        if turns and turns[-1]["role"] == "user":
            turns[-1]["content"] += "\n" + user_text
        else:
            turns.append({"role": "user", "content": user_text})
    return turns


def _extract_openai_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts).strip()
    return ""


def _extract_gemini_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ""
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if not isinstance(parts, list):
        return ""
    texts: list[str] = []
    for part in parts:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            texts.append(part["text"])
    return "".join(texts).strip()


def _build_chat_completions_url(base_url: str) -> str:
    normalized = base_url.strip().rstrip("/")
    if normalized.endswith("/chat/completions"):
        return normalized
    return f"{normalized}/chat/completions"


def call_gemini(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    history: Sequence[dict[str, str]],
    user_message: str,
    temperature: float,
    max_output_tokens: int,
    timeout_sec: float,
    http_post: Callable[..., Any] = requests.post,
) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{quote(model, safe='')}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    turns = _merge_adjacent_turns(history, user_message)
    contents = [
        {
            "role": "model" if turn["role"] == "assistant" else "user",
            "parts": [{"text": turn["content"]}],
        }
        for turn in turns
    ]
    body: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_output_tokens,
        },
    }
    if system_prompt.strip():
        body["systemInstruction"] = {"parts": [{"text": system_prompt.strip()}]}

    try:
        resp = http_post(url, headers=headers, json=body, timeout=timeout_sec)
    except requests.RequestException as exc:
        raise ProviderError("gemini", f"Network/timeout error: {type(exc).__name__}") from exc

    status_code = int(getattr(resp, "status_code", 0) or 0)
    if status_code >= 400:
        raise _classify_http_status("gemini", status_code, getattr(resp, "text", ""))

    try:
        payload = resp.json()
    except ValueError as exc:
        raise ProviderError("gemini", "Invalid JSON response") from exc

    text = _extract_gemini_text(payload)
    if not text:
        raise ProviderError("gemini", "Empty response content")
    return text


def call_openai_compatible(
    *,
    provider_name: str,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    history: Sequence[dict[str, str]],
    user_message: str,
    temperature: float,
    max_output_tokens: int,
    timeout_sec: float,
    extra_headers: dict[str, str] | None = None,
    http_post: Callable[..., Any] = requests.post,
) -> str:
    url = _build_chat_completions_url(base_url)
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    if extra_headers:
        for key, value in extra_headers.items():
            if value:
                headers[key] = value

    messages: list[dict[str, str]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt.strip()})
    messages.extend(_merge_adjacent_turns(history, user_message))

    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_output_tokens,
    }

    try:
        resp = http_post(url, headers=headers, json=body, timeout=timeout_sec)
    except requests.RequestException as exc:
        raise ProviderError(provider_name, f"Network/timeout error: {type(exc).__name__}") from exc

    status_code = int(getattr(resp, "status_code", 0) or 0)
    if status_code >= 400:
        raise _classify_http_status(provider_name, status_code, getattr(resp, "text", ""))

    try:
        payload = resp.json()
    except ValueError as exc:
        raise ProviderError(provider_name, "Invalid JSON response") from exc

    text = _extract_openai_text(payload)
    if not text:
        raise ProviderError(provider_name, "Empty response content")
    return text
