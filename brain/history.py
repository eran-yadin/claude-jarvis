"""Conversation history in jarvis-data/history.sqlite.

Only the spoken text is stored (what you said, what Jarvis answered), not
tool payloads, so email bodies from a briefing do not pile up on disk.
Search uses SQLite FTS5.
"""
import sqlite3
import threading
from datetime import datetime, timedelta

from .config import DATA_DIR

DB_PATH = DATA_DIR / "history.sqlite"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    started TEXT NOT NULL,
    client TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    ts TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    text TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    text, content='messages', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text);
END;
"""

_lock = threading.Lock()   # agents run in worker threads; one writer at a time


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(_SCHEMA)
    return conn


def start_conversation(client: str = "") -> int:
    with _lock, _connect() as conn:
        return conn.execute("INSERT INTO conversations (started, client) VALUES (?, ?)",
                            (_now(), client)).lastrowid


def add_message(conversation_id: int, role: str, text: str) -> None:
    with _lock, _connect() as conn:
        conn.execute("INSERT INTO messages (conversation_id, ts, role, text) VALUES (?, ?, ?, ?)",
                     (conversation_id, _now(), role, text))


def search(query: str, limit: int = 10) -> list[dict]:
    """Full-text search, newest first. Each word must appear (any order)."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in query).split() if w]
    if not words:
        return []
    fts_query = " ".join(f'"{w}"' for w in words)   # quoted = no FTS syntax injection
    with _connect() as conn:
        rows = conn.execute(
            """SELECT m.ts, m.role, m.text, m.conversation_id FROM messages_fts f
               JOIN messages m ON m.id = f.rowid
               WHERE messages_fts MATCH ? ORDER BY m.id DESC LIMIT ?""",
            (fts_query, limit)).fetchall()
    return [{"ts": ts, "role": role, "text": text, "conversation": cid} for ts, role, text, cid in rows]


def recent(hours: float = 24, limit: int = 40) -> list[dict]:
    """Messages from the last `hours`, oldest first (the newest `limit` of them)."""
    since = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
    with _connect() as conn:
        rows = conn.execute(
            """SELECT ts, role, text, conversation_id FROM messages WHERE ts >= ?
               ORDER BY id DESC LIMIT ?""", (since, limit)).fetchall()
    return [{"ts": ts, "role": role, "text": text, "conversation": cid} for ts, role, text, cid in reversed(rows)]
