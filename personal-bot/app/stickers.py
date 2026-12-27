from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_STICKER_TAG_RE = re.compile(r"\[sticker\s*[:=\s]\s*([^\]]+?)\s*\]", re.IGNORECASE)
_BARE_BRACKET_RE = re.compile(r"\[([^\[\]]{1,48})\]")


def _normalize_sticker_key(name: str) -> str:
    return re.sub(r"[\s\-]+", "_", (name or "").strip().lower())


@dataclass(frozen=True)
class StickerEntry:
    name: str
    sticker_id: int
    cate_id: int
    sticker_type: int
    desc: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "sticker_id": self.sticker_id,
            "cate_id": self.cate_id,
            "sticker_type": self.sticker_type,
            "desc": self.desc,
        }


def _to_int(val: Any) -> int | None:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _get_field(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def extract_sticker_from_message(message: Any, message_object: Any) -> tuple[int, int, int] | None:
    """Extract (sticker_id, cate_id, sticker_type) from a zlapi chat.sticker payload."""
    msg_type = str(_get_field(message_object, "msgType") or "").strip().lower()
    payload = message
    if not isinstance(payload, dict) and not hasattr(payload, "catId"):
        payload = _get_field(message_object, "content")

    if msg_type and msg_type != "chat.sticker":
        # Some payloads might omit msgType; only reject when msgType is explicitly something else.
        return None

    sticker_id = _to_int(_get_field(payload, "id") or _get_field(payload, "stickerId"))
    cate_id = _to_int(_get_field(payload, "catId") or _get_field(payload, "cateId"))
    sticker_type = _to_int(_get_field(payload, "type") or _get_field(payload, "stickerType"))
    if sticker_id is None or cate_id is None or sticker_type is None:
        return None
    return (sticker_id, cate_id, sticker_type)


def parse_sticker_tag(text: str, known_names: Iterable[str] | None = None) -> tuple[str, str | None]:
    """Strip [sticker:<name>] tags (and bare [<known_name>] LLM variants) from text."""
    if not text:
        return "", None
    first_tag: str | None = None

    def _replace_explicit(match: re.Match[str]) -> str:
        nonlocal first_tag
        name = match.group(1).strip()
        if first_tag is None and name:
            first_tag = name
        return ""

    cleaned = _STICKER_TAG_RE.sub(_replace_explicit, text)

    if known_names:
        known_map: dict[str, str] = {}
        for raw_name in known_names:
            norm = _normalize_sticker_key(raw_name)
            if norm and norm not in known_map:
                known_map[norm] = raw_name.strip()
        if known_map:
            def _replace_bare(match: re.Match[str]) -> str:
                nonlocal first_tag
                key = _normalize_sticker_key(match.group(1))
                canonical = known_map.get(key)
                if canonical is None:
                    return match.group(0)
                if first_tag is None:
                    first_tag = canonical
                return ""

            cleaned = _BARE_BRACKET_RE.sub(_replace_bare, cleaned)

    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned, first_tag


class StickerStore:
    """Thread-safe JSON store for favorite Zalo stickers (auto-reloads on external edits)."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load_unlocked(self) -> list[StickerEntry]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        entries: list[StickerEntry] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            sid = _to_int(item.get("sticker_id"))
            cid = _to_int(item.get("cate_id"))
            stype = _to_int(item.get("sticker_type"))
            name = str(item.get("name") or "").strip()
            if sid is None or cid is None or stype is None or not name:
                continue
            entries.append(
                StickerEntry(
                    name=name,
                    sticker_id=sid,
                    cate_id=cid,
                    sticker_type=stype,
                    desc=str(item.get("desc") or "").strip(),
                )
            )
        return entries

    def _save_unlocked(self, entries: list[StickerEntry]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = [e.to_dict() for e in entries]
        self.path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def list_entries(self) -> list[StickerEntry]:
        with self._lock:
            return self._load_unlocked()

    def add(
        self,
        sticker_id: int,
        cate_id: int,
        sticker_type: int,
        *,
        name: str = "",
        desc: str = "",
    ) -> tuple[StickerEntry, bool]:
        """Add sticker if not present. Returns (entry, added_flag)."""
        with self._lock:
            entries = self._load_unlocked()
            for existing in entries:
                if (
                    existing.sticker_id == int(sticker_id)
                    and existing.cate_id == int(cate_id)
                    and existing.sticker_type == int(sticker_type)
                ):
                    return existing, False

            label = name.strip()
            if not label:
                used = {e.name.lower() for e in entries}
                n = len(entries) + 1
                while f"s{n}" in used:
                    n += 1
                label = f"s{n}"

            entry = StickerEntry(
                name=label,
                sticker_id=int(sticker_id),
                cate_id=int(cate_id),
                sticker_type=int(sticker_type),
                desc=desc.strip(),
            )
            entries.append(entry)
            self._save_unlocked(entries)
            return entry, True

    def rename(self, index: int, name: str, desc: str | None = None) -> StickerEntry:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("Tên sticker không được để trống.")
        with self._lock:
            entries = self._load_unlocked()
            if index < 1 or index > len(entries):
                raise IndexError(f"Số thứ tự sticker không hợp lệ (1..{len(entries)}).")
            old = entries[index - 1]
            updated = StickerEntry(
                name=clean_name,
                sticker_id=old.sticker_id,
                cate_id=old.cate_id,
                sticker_type=old.sticker_type,
                desc=old.desc if desc is None else desc.strip(),
            )
            entries[index - 1] = updated
            self._save_unlocked(entries)
            return updated

    def remove(self, index: int) -> StickerEntry:
        with self._lock:
            entries = self._load_unlocked()
            if index < 1 or index > len(entries):
                raise IndexError(f"Số thứ tự sticker không hợp lệ (1..{len(entries)}).")
            removed = entries.pop(index - 1)
            self._save_unlocked(entries)
            return removed

    def find_by_name(self, name: str) -> StickerEntry | None:
        target = (name or "").strip().lower()
        if not target:
            return None
        target_norm = _normalize_sticker_key(target)
        with self._lock:
            entries = self._load_unlocked()
            for entry in entries:
                if entry.name.lower() == target:
                    return entry
            for entry in entries:
                if _normalize_sticker_key(entry.name) == target_norm:
                    return entry
        return None

    def format_prompt_hint(self) -> str:
        entries = self.list_entries()
        if not entries:
            return ""
        items = [f"{e.name} ({e.desc})" if e.desc else e.name for e in entries]
        example_name = entries[0].name
        return (
            "Sticker Zalo yêu thích có sẵn: "
            + ", ".join(items)
            + ". Nếu thật sự hợp cảm xúc (chào hỏi, cười, đồng ý, trêu nhẹ...), "
            f"bạn có thể gắn DUY NHẤT 1 thẻ ở cuối tin nhắn. "
            f"LUÔN viết đúng dạng [sticker:tên] (ví dụ [sticker:{example_name}]), "
            "không viết thiếu chữ sticker:; không lạm dụng ở mọi tin."
        )
