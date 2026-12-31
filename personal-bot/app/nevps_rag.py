from __future__ import annotations

import logging
import math
import re
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

logger = logging.getLogger("personal-bot")

DEFAULT_CATALOG_URL = "https://nevps.cloud/api/catalog"
_USER_AGENT = "Mozilla/5.0 (compatible; NeVPS-ZaloBot/1.0)"
_STOPWORDS = frozenset(
    {
        "la",
        "va",
        "cua",
        "cho",
        "voi",
        "cac",
        "nhu",
        "tai",
        "khi",
        "thi",
        "ma",
        "de",
        "co",
        "khong",
        "duoc",
        "hay",
        "hoac",
        "tren",
        "duoi",
        "trong",
        "ngoai",
        "tu",
        "den",
        "nay",
        "kia",
        "se",
        "da",
        "dang",
        "ban",
        "minh",
        "anh",
        "chi",
        "em",
        "shop",
        "nha",
        "nhe",
        "oi",
        "gi",
        "sao",
        "nao",
        "the",
    }
)

_CUSTOMER_SIGNAL_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bnevps\b",
        r"\bvps\b",
        r"\bubuntu\b",
        r"\blinux\b",
        r"win(?:dows)?\s*server",
        r"\bmay\s*chu\b",
        r"\bip\s*nat\b",
        r"remote\.io\.vn",
        r"adr\.io\.vn",
        r"changip|change\s*ip",
        r"\brdp\b",
        r"\bmstsc\b",
        r"\bssh\b",
        r"\bnovnc\b",
        r"\bvietqr\b",
        r"\bsepay\b",
        r"\bpayos\b",
        r"nap\s*tien",
        r"chuyen\s*khoan",
        r"so\s*du\s*vi",
        r"bang\s*gia",
        r"bao\s*gia",
        r"thue\s*(vps|may|goi)",
        r"mua\s*(vps|may|goi|extension|key)",
        r"gia\s*han",
        r"het\s*han",
        r"\bgpu\b",
        r"\bmcp\b",
        r"customer-agent",
        r"\blauncher\b",
        r"\bextension\b",
        r"\bnvault\b",
        r"treo\s*(game|acc|tool|nick|bot)",
        r"\bnro\b",
        r"ngoc\s*rong",
        r"ninja\s*school",
        r"microemulator",
        r"angelchip",
        r"ldplayer|bluestacks|noxplayer|gia\s*lap",
        r"cai\s*lai\s*(win|os|hdh)",
        r"\breinstall\b",
        r"up(load)?\s*file",
        r"doi\s*(ip|pass|mat\s*khau|link)",
        r"port\s*nat",
        r"ma\s*giam\s*gia|\bcoupon\b",
        r"bien\s*lai",
        r"may\s*ao",
        r"goi\s*(512|1-1|2-2|4-4|4-8|8-8|1d|3d|7d|thang|ngay)",
        r"\bpagefile\b",
        r"con\s*hang|het\s*hang",
        r"\bdl/\w+",
        r"\blicense\s*key\b",
    )
)

_PERSONAL_SIGNAL_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\ban\s*com\b",
        r"\bve\s*nha\b",
        r"\bve\s*que\b",
        r"\bdi\s*(nhau|cafe|ca\s*phe|choi|an|uong)\b",
        r"\btra\s*sua\b",
        r"\bgia\s*dinh\b",
        r"\bho\s*hang\b",
        r"\bhop\s*lop\b",
        r"\b(bo|me|ba|ma)\s*oi\b",
        r"\bong\s*(noi|ngoai)\b",
        r"\bba\s*(noi|ngoai)\b",
        r"\banh\s*trai\b|\bchi\s*gai\b|\bem\s*gai\b",
        r"\bmay\s*oi\b",
        r"\btao\s+(bao|hoi|dang|di|khong|ko)\b",
        r"\bmay\s+(dang|o\s*dau|ve|di|an)\b",
        r"\bsinh\s*nhat\b|\bdam\s*cuoi\b",
    )
)


def strip_accents(text: str) -> str:
    """Normalize Vietnamese text to lowercase ASCII for reliable matching and BM25 search."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text)
    without_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return without_marks.replace("đ", "d").replace("Đ", "d").lower()


def tokenize_vi(text: str) -> list[str]:
    """Tokenize accent-stripped Vietnamese text while keeping short plan tokens like 1d/3d/7d."""
    normalized = strip_accents(text)
    tokens: list[str] = []
    for raw in re.findall(r"[a-z0-9]+", normalized):
        if raw in _STOPWORDS:
            continue
        if len(raw) >= 2 or raw in {"1", "2", "3", "4", "7", "8"}:
            tokens.append(raw)
    return tokens


def detect_message_intent(text: str) -> str | None:
    """Classify a message as 'customer', 'personal', or None (ambiguous/neutral).

    Customer intent takes precedence so a friend asking to buy a VPS still gets accurate RAG info.
    """
    normalized = strip_accents(text or "").strip()
    if not normalized:
        return None
    if any(pattern.search(normalized) for pattern in _CUSTOMER_SIGNAL_PATTERNS):
        return "customer"
    if any(pattern.search(normalized) for pattern in _PERSONAL_SIGNAL_PATTERNS):
        return "personal"
    return None


@dataclass(frozen=True)
class KnowledgeChunk:
    title: str
    content: str
    tokens: tuple[str, ...]
    title_tokens: frozenset[str]
    normalized_title: str


class NevpsKnowledgeBase:
    """Lightweight in-memory BM25 knowledge base tailored for low-RAM VPS hosting."""

    def __init__(self, chunks: Sequence[KnowledgeChunk]) -> None:
        self.chunks: tuple[KnowledgeChunk, ...] = tuple(chunks)
        n_docs = len(self.chunks)
        self._avg_len = (sum(len(c.tokens) for c in self.chunks) / n_docs) if n_docs else 1.0
        self._term_freqs: list[Counter[str]] = [Counter(c.tokens) for c in self.chunks]
        df: Counter[str] = Counter()
        for tf in self._term_freqs:
            for term in tf:
                df[term] += 1
        self._idf: dict[str, float] = {
            term: math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5)) for term, freq in df.items()
        }

    @classmethod
    def from_markdown_file(cls, path: Path) -> "NevpsKnowledgeBase":
        if not path.is_file():
            logger.warning("[rag] Không tìm thấy file tri thức NeVPS: %s", path)
            return cls(())
        raw = path.read_text(encoding="utf-8")
        return cls.from_markdown_text(raw)

    @classmethod
    def from_markdown_text(cls, markdown: str) -> "NevpsKnowledgeBase":
        normalized = (markdown or "").replace("\r\n", "\n").strip()
        if not normalized:
            return cls(())
        sections = re.split(r"\n(?=##\s+)", normalized)
        chunks: list[KnowledgeChunk] = []
        for raw_section in sections:
            section = raw_section.strip()
            if not section or not section.startswith("## "):
                continue
            lines = section.splitlines()
            title = lines[0].lstrip("#").strip()
            body = "\n".join(lines[1:]).strip()
            if not title or not body:
                continue
            full_text = f"{title}\n{body}"
            chunks.append(
                KnowledgeChunk(
                    title=title,
                    content=body,
                    tokens=tuple(tokenize_vi(full_text)),
                    title_tokens=frozenset(tokenize_vi(title)),
                    normalized_title=strip_accents(title),
                )
            )
        return cls(chunks)

    def search(self, query: str, *, top_k: int = 3, max_chars: int = 1800) -> list[KnowledgeChunk]:
        if not self.chunks or top_k <= 0 or max_chars <= 0:
            return []
        q_tokens = tokenize_vi(query)
        if not q_tokens:
            return []
        q_norm = strip_accents(query)
        k1 = 1.2
        b = 0.5

        scored: list[tuple[float, int, KnowledgeChunk]] = []
        for idx, chunk in enumerate(self.chunks):
            tf = self._term_freqs[idx]
            doc_len = len(chunk.tokens) or 1
            score = 0.0
            for term in set(q_tokens):
                idf = self._idf.get(term)
                if idf is None:
                    continue
                freq = tf.get(term, 0)
                if freq > 0:
                    denom = freq + k1 * (1.0 - b + b * (doc_len / self._avg_len))
                    score += idf * (freq * (k1 + 1.0)) / denom
                if term in chunk.title_tokens:
                    score += idf * 2.0
            if score > 0:
                if len(q_norm) >= 4 and q_norm in chunk.normalized_title:
                    score += 1.5
                scored.append((score, -idx, chunk))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)

        selected: list[KnowledgeChunk] = []
        total_chars = 0
        for _score, _neg_idx, chunk in scored:
            piece_len = len(chunk.title) + len(chunk.content) + 4
            if selected and total_chars + piece_len > max_chars:
                continue
            selected.append(chunk)
            total_chars += piece_len
            if len(selected) >= top_k:
                break
        return selected


def _format_vnd(amount: Any) -> str:
    try:
        value = int(round(float(amount)))
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    return f"{value:,}".replace(",", ".") + "đ"


def format_catalog_plans(payload: dict[str, Any]) -> str:
    """Format NeVPS /api/catalog JSON payload into compact plain-text lines for Zalo prompts."""
    plans = payload.get("plans")
    if not isinstance(plans, list):
        return ""
    lines: list[str] = []
    for plan in plans:
        if not isinstance(plan, dict):
            continue
        if plan.get("is_visible") is False:
            continue
        name = str(plan.get("display_name") or plan.get("name") or "").strip()
        if not name:
            continue
        specs = [str(plan.get(k) or "").strip() for k in ("cpu", "ram", "disk") if str(plan.get(k) or "").strip()]
        gpu_val = str(plan.get("gpu") or "").strip()
        if gpu_val:
            specs.append(gpu_val)
        spec_str = f" ({', '.join(specs)})" if specs else ""

        sell_prices = plan.get("sell_prices") if isinstance(plan.get("sell_prices"), dict) else {}
        price_parts: list[str] = []
        for key, label in (("1d", "1d"), ("3d", "3d"), ("7d", "7d"), ("monthly", "Tháng")):
            formatted = _format_vnd(sell_prices.get(key))
            if formatted:
                price_parts.append(f"{label} {formatted}")
        if not price_parts:
            continue

        try:
            stock = int(plan.get("stock"))
        except (TypeError, ValueError):
            stock = -1
        if stock == 0:
            stock_label = "[Tạm hết hàng]"
        elif stock > 0:
            stock_label = f"[Còn {stock}]"
        else:
            stock_label = ""

        line = f"- {name}{spec_str}: {' | '.join(price_parts)}"
        if stock_label:
            line += f" {stock_label}"
        lines.append(line)
    return "\n".join(lines)


class LiveCatalogFetcher:
    """Thread-safe TTL cache fetching live NeVPS prices & stock from /api/catalog."""

    def __init__(
        self,
        url: str = DEFAULT_CATALOG_URL,
        *,
        ttl_sec: int = 600,
        timeout_sec: float = 6.0,
        http_get: Callable[..., Any] = requests.get,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.url = (url or DEFAULT_CATALOG_URL).strip()
        self.ttl_sec = max(30, int(ttl_sec))
        self.timeout_sec = max(1.0, float(timeout_sec))
        self._http_get = http_get
        self._now_fn = now_fn
        self._lock = threading.Lock()
        self._cached_text = ""
        self._cached_at = 0.0
        self._last_error_at = 0.0

    def get_formatted_catalog(self) -> str:
        now = self._now_fn()
        with self._lock:
            if self._cached_text and (now - self._cached_at) < self.ttl_sec:
                return self._cached_text
            # Back off briefly on failure so consecutive customer DMs do not stall on dead API.
            if self._last_error_at and (now - self._last_error_at) < 60.0:
                return self._cached_text

        try:
            resp = self._http_get(
                self.url,
                headers={"User-Agent": _USER_AGENT},
                timeout=self.timeout_sec,
            )
            status = int(getattr(resp, "status_code", 0) or 0)
            if status != 200:
                raise RuntimeError(f"HTTP {status}")
            payload = resp.json()
            formatted = format_catalog_plans(payload if isinstance(payload, dict) else {})
            if not formatted:
                raise RuntimeError("Danh mục trả về rỗng")
            with self._lock:
                self._cached_text = formatted
                self._cached_at = self._now_fn()
                self._last_error_at = 0.0
            return formatted
        except Exception as exc:
            logger.warning("[rag] Không lấy được bảng giá live từ %s: %s", self.url, exc)
            with self._lock:
                self._last_error_at = self._now_fn()
                return self._cached_text


class NevpsRagService:
    """Combines local NeVPS BM25 knowledge base and live catalog prices for customer DMs."""

    def __init__(
        self,
        *,
        knowledge_base: NevpsKnowledgeBase,
        catalog_fetcher: LiveCatalogFetcher | None = None,
        top_k: int = 3,
    ) -> None:
        self.knowledge_base = knowledge_base
        self.catalog_fetcher = catalog_fetcher
        self.top_k = max(1, int(top_k))

    @classmethod
    def from_config(
        cls,
        *,
        knowledge_path: str | Path,
        catalog_url: str = DEFAULT_CATALOG_URL,
        catalog_ttl_sec: int = 600,
        top_k: int = 3,
        http_get: Callable[..., Any] = requests.get,
    ) -> "NevpsRagService":
        kb = NevpsKnowledgeBase.from_markdown_file(Path(knowledge_path))
        fetcher = (
            LiveCatalogFetcher(catalog_url, ttl_sec=catalog_ttl_sec, http_get=http_get)
            if catalog_url.strip()
            else None
        )
        return cls(knowledge_base=kb, catalog_fetcher=fetcher, top_k=top_k)

    def build_customer_context(
        self,
        query: str,
        history: Sequence[dict[str, str]] = (),
        *,
        max_chars: int = 1800,
    ) -> str:
        recent_user_turns = [
            str(item.get("content") or "").strip()
            for item in history
            if item.get("role") == "user" and str(item.get("content") or "").strip()
        ][-2:]
        combined_query = " ".join([*recent_user_turns, (query or "").strip()]).strip()
        chunks = self.knowledge_base.search(combined_query, top_k=self.top_k, max_chars=max_chars)
        catalog_text = self.catalog_fetcher.get_formatted_catalog() if self.catalog_fetcher else ""

        parts: list[str] = ["[DỮ LIỆU NEVPS CHÍNH THỨC — CHỈ DÙNG THÔNG TIN ĐÚNG BÊN DƯỚI]"]
        if catalog_text:
            parts.append("Bảng giá và tồn kho LIVE hiện tại (nevps.cloud):\n" + catalog_text)
        if chunks:
            for chunk in chunks:
                parts.append(f"[{chunk.title}]\n{chunk.content}")
        elif not catalog_text:
            parts.append("Website chính thức: https://nevps.cloud/ | Hỗ trợ Zalo: 0898352160.")
        return "\n\n".join(parts)
