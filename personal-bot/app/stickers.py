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


def parse_sticker_tags(
    text: str,
    known_names: Iterable[str] | None = None,
    max_count: int = 3,
) -> tuple[str, list[str]]:
    """Strip [sticker:<name>] tags (and bare [<known_name>] LLM variants) in order.

    Allows repeated identical tags (e.g. ``[sticker:cuoi] [sticker:cuoi]``) and caps
    returned tags at ``max_count`` while removing all matched tags from the text.
    """
    if not text:
        return "", []
    limit = max(1, int(max_count))
    found: list[tuple[int, str]] = []

    def _replace_explicit(match: re.Match[str]) -> str:
        name = match.group(1).strip()
        if name:
            found.append((match.start(), name))
        return ""

    # Collect matches in order across both explicit and bare forms before stripping.
    known_map: dict[str, str] = {}
    if known_names:
        for raw_name in known_names:
            norm = _normalize_sticker_key(raw_name)
            if norm and norm not in known_map:
                known_map[norm] = raw_name.strip()

    explicit_spans: list[tuple[int, int]] = []
    for match in _STICKER_TAG_RE.finditer(text):
        explicit_spans.append(match.span())
        name = match.group(1).strip()
        if name:
            found.append((match.start(), name))

    if known_map:
        for match in _BARE_BRACKET_RE.finditer(text):
            s, e = match.span()
            if any(not (e <= es or s >= ee) for es, ee in explicit_spans):
                continue
            key = _normalize_sticker_key(match.group(1))
            canonical = known_map.get(key)
            if canonical is not None:
                found.append((s, canonical))

    found.sort(key=lambda item: item[0])
    tags = [name for _pos, name in found[:limit]]

    cleaned = _STICKER_TAG_RE.sub("", text)
    if known_map:
        def _replace_bare(match: re.Match[str]) -> str:
            key = _normalize_sticker_key(match.group(1))
            return "" if key in known_map else match.group(0)

        cleaned = _BARE_BRACKET_RE.sub(_replace_bare, cleaned)

    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned, tags


def parse_sticker_tag(text: str, known_names: Iterable[str] | None = None) -> tuple[str, str | None]:
    """Strip [sticker:<name>] tags (and bare [<known_name>] LLM variants) from text."""
    cleaned, tags = parse_sticker_tags(text, known_names=known_names, max_count=1)
    return cleaned, (tags[0] if tags else None)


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

    def format_prompt_hint(self, max_stickers: int = 3) -> str:
        entries = self.list_entries()
        if not entries:
            return ""
        limit = max(1, int(max_stickers))
        items = [f"{e.name} ({e.desc})" if e.desc else e.name for e in entries]
        example_name = entries[0].name
        return (
            "Sticker Zalo yêu thích có sẵn: "
            + ", ".join(items)
            + ". Dùng sticker năng nổ & tự nhiên kiểu bạn bè/đệ ruột! "
            f"Bạn có thể gắn 1-{limit} thẻ ở cuối tin (tối đa {limit} sticker), "
            f"ví dụ lặp 2 cái giống nhau cho vui: [sticker:{example_name}] [sticker:{example_name}]. "
            "Đôi khi với tin ngắn kiểu cười, ok, chúc ngủ ngon hoặc trêu đùa, "
            f"hãy CHỈ trả lời bằng 1-2 thẻ sticker (không cần chữ). "
            f"LUÔN viết đúng dạng [sticker:tên] (ví dụ [sticker:{example_name}]), không viết thiếu chữ sticker:."
        )
