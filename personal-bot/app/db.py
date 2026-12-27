from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bot_state (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dm_messages (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id      TEXT NOT NULL,
  message_id     TEXT NOT NULL,
  role           TEXT NOT NULL,
  zalo_user_id   TEXT NOT NULL,
  display_name   TEXT NOT NULL DEFAULT '',
  text           TEXT NOT NULL,
  provider       TEXT NOT NULL DEFAULT '',
  model          TEXT NOT NULL DEFAULT '',
  ts             INTEGER NOT NULL,
  created_at     INTEGER NOT NULL,
  UNIQUE (thread_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_dm_messages_thread_ts
  ON dm_messages(thread_id, ts);

CREATE TABLE IF NOT EXISTS ai_reply_logs (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id      TEXT NOT NULL,
  zalo_user_id   TEXT NOT NULL,
  display_name   TEXT NOT NULL DEFAULT '',
  input_msg_id   TEXT NOT NULL DEFAULT '',
  input_text     TEXT NOT NULL,
  reply_text     TEXT NOT NULL DEFAULT '',
  provider       TEXT NOT NULL DEFAULT '',
  model          TEXT NOT NULL DEFAULT '',
  status         TEXT NOT NULL,
  error          TEXT,
  latency_ms     INTEGER NOT NULL DEFAULT 0,
  created_at     INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_reply_logs_created_at
  ON ai_reply_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_ai_reply_logs_user_created_at
  ON ai_reply_logs(zalo_user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_reply_logs_thread_msg
  ON ai_reply_logs(thread_id, input_msg_id);
"""


class BotDatabase:
    """Thread-safe SQLite wrapper sharing bot/data/bot.db in WAL mode."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def save_dm_message(
        self,
        *,
        thread_id: str,
        message_id: str,
        role: str,
        zalo_user_id: str,
        text: str,
        ts: int,
        created_at: int,
        display_name: str = "",
        provider: str = "",
        model: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO dm_messages
                  (thread_id, message_id, role, zalo_user_id, display_name, text, provider, model, ts, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(thread_id),
                    str(message_id),
                    role,
                    str(zalo_user_id),
                    display_name,
                    text,
                    provider,
                    model,
                    int(ts),
                    int(created_at),
                ),
            )
            self._conn.commit()

    def list_recent_dm_messages(self, *, thread_id: str, since_ts: int, limit: int) -> list[dict[str, str]]:
        if limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT role, text
                FROM dm_messages
                WHERE thread_id = ? AND ts >= ?
                ORDER BY ts DESC, id DESC
                LIMIT ?
                """,
                (str(thread_id), int(since_ts), int(limit)),
            ).fetchall()
        rows.reverse()
        return [{"role": str(row["role"]), "content": str(row["text"])} for row in rows]

    def log_ai_reply(
        self,
        *,
        thread_id: str,
        zalo_user_id: str,
        input_msg_id: str,
        input_text: str,
        status: str,
        created_at: int,
        display_name: str = "",
        reply_text: str = "",
        provider: str = "",
        model: str = "",
        error: str | None = None,
        latency_ms: int = 0,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ai_reply_logs
                  (thread_id, zalo_user_id, display_name, input_msg_id, input_text, reply_text,
                   provider, model, status, error, latency_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(thread_id),
                    str(zalo_user_id),
                    display_name,
                    str(input_msg_id),
                    input_text,
                    reply_text,
                    provider,
                    model,
                    status,
                    error,
                    int(latency_ms),
                    int(created_at),
                ),
            )
            self._conn.commit()

    def has_processed_dm_message(self, thread_id: str, message_id: str) -> bool:
        if not message_id:
            return False
        with self._lock:
            row = self._conn.execute(
                """
                SELECT 1 FROM ai_reply_logs WHERE thread_id = ? AND input_msg_id = ? LIMIT 1
                """,
                (str(thread_id), str(message_id)),
            ).fetchone()
            if row is not None:
                return True
            row2 = self._conn.execute(
                """
                SELECT 1 FROM dm_messages WHERE thread_id = ? AND message_id = ? LIMIT 1
                """,
                (str(thread_id), str(message_id)),
            ).fetchone()
        return row2 is not None

    def count_ai_replies_since(self, since_ts: int, zalo_user_id: str | None = None) -> int:
        with self._lock:
            if zalo_user_id is not None:
                row = self._conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM ai_reply_logs
                    WHERE status = 'replied' AND created_at >= ? AND zalo_user_id = ?
                    """,
                    (int(since_ts), str(zalo_user_id)),
                ).fetchone()
            else:
                row = self._conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM ai_reply_logs
                    WHERE status = 'replied' AND created_at >= ?
                    """,
                    (int(since_ts),),
                ).fetchone()
        return int(row["n"]) if row else 0

    def get_bot_state(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set_bot_state(self, key: str, value: str, now_ms: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO bot_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(value), int(now_ms)),
            )
            self._conn.commit()

    def delete_bot_state(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM bot_state WHERE key = ?", (key,))
            self._conn.commit()

    def delete_bot_state_prefix(self, prefix: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM bot_state WHERE key LIKE ?", (f"{prefix}%",))
            self._conn.commit()
            return int(cur.rowcount or 0)

    def list_bot_state_prefix(self, prefix: str) -> list[tuple[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value FROM bot_state WHERE key LIKE ? ORDER BY key ASC",
                (f"{prefix}%",),
            ).fetchall()
        return [(str(row["key"]), str(row["value"])) for row in rows]
