from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

FSRS_FIELDS = (
    "state",
    "stability",
    "difficulty",
    "due",
    "reps",
    "lapses",
    "last_review",
    "step",
    "correct_count",
    "wrong_count",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word TEXT NOT NULL UNIQUE,
    display_word TEXT NOT NULL,
    meaning TEXT NOT NULL,
    example TEXT NOT NULL DEFAULT '',
    part_of_speech TEXT NOT NULL DEFAULT '',
    pronunciation TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'new',
    stability REAL,
    difficulty REAL,
    due TEXT,
    reps INTEGER NOT NULL DEFAULT 0,
    lapses INTEGER NOT NULL DEFAULT 0,
    last_review TEXT,
    step INTEGER,
    correct_count INTEGER NOT NULL DEFAULT 0,
    wrong_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_words_due ON words(due);
CREATE INDEX IF NOT EXISTS idx_words_state ON words(state);

CREATE TABLE IF NOT EXISTS review_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    word_id INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    rating INTEGER NOT NULL,
    reviewed_at TEXT NOT NULL,
    elapsed_days REAL NOT NULL DEFAULT 0,
    scheduled_days REAL NOT NULL DEFAULT 0,
    correct INTEGER NOT NULL DEFAULT 0,
    state_before TEXT,
    state_after TEXT
);
CREATE INDEX IF NOT EXISTS idx_review_log_reviewed_at ON review_log(reviewed_at);
CREATE INDEX IF NOT EXISTS idx_review_log_word ON review_log(word_id);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_stats (
    date TEXT PRIMARY KEY,
    reviews INTEGER NOT NULL DEFAULT 0,
    correct INTEGER NOT NULL DEFAULT 0,
    wrong INTEGER NOT NULL DEFAULT 0,
    quiz_score INTEGER,
    quiz_total INTEGER,
    summary TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quiz_sessions (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL,
    questions_json TEXT NOT NULL,
    current_index INTEGER NOT NULL DEFAULT 0,
    answers_json TEXT NOT NULL DEFAULT '{}',
    is_daily INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quiz_sessions_owner ON quiz_sessions(owner_id, status);

CREATE TABLE IF NOT EXISTS user_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_user_memory_active ON user_memory(active);

CREATE TABLE IF NOT EXISTS conversation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversation_chat ON conversation(chat_id, id);

CREATE TABLE IF NOT EXISTS saved_batches (
    id TEXT PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    followup_id TEXT,
    items_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS followups (
    id TEXT PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    labels_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_iso(dt: datetime) -> str:
    return ensure_utc(dt).isoformat(timespec="seconds")


def from_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return ensure_utc(dt)


def normalize_word(text: str) -> str:
    cleaned = " ".join(str(text or "").strip().lower().split())
    return cleaned.strip(" \t\r\n.,;:!?\"'()[]{}«»“”‘’")


def local_day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


class Database:
    def __init__(self, path: str | Path, tz: str = "Asia/Tehran"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self.tz = ZoneInfo(tz)

    def close(self) -> None:
        self.conn.close()

    # ---- words ----

    def _update_word_row(
        self,
        word_id: int,
        display: str,
        meaning: str,
        example: str,
        part_of_speech: str,
        pronunciation: str,
        source: str,
        now_iso: str,
    ) -> None:
        self.conn.execute(
            """UPDATE words
               SET display_word = ?, meaning = ?, example = ?, part_of_speech = ?,
                   pronunciation = ?, source = ?, updated_at = ?
               WHERE id = ?""",
            (display, meaning, example, part_of_speech, pronunciation, source, now_iso, int(word_id)),
        )
        self.conn.commit()

    def add_or_update_word(
        self,
        word: str,
        meaning: str,
        example: str = "",
        part_of_speech: str = "",
        pronunciation: str = "",
        source: str = "",
        now: datetime | None = None,
    ) -> tuple[int, str]:
        now = ensure_utc(now or utcnow())
        key = normalize_word(word)
        display = " ".join(str(word or "").strip().split())
        meaning = str(meaning or "").strip()
        if not key or not meaning:
            raise ValueError("word and meaning are required")
        existing = self.get_word_by_key(key)
        if existing is not None:
            self._update_word_row(
                int(existing["id"]),
                display,
                meaning,
                str(example or "").strip(),
                str(part_of_speech or "").strip(),
                str(pronunciation or "").strip(),
                str(source or existing["source"] or ""),
                to_iso(now),
            )
            return int(existing["id"]), "updated"
        try:
            cur = self.conn.execute(
                """INSERT INTO words
                   (word, display_word, meaning, example, part_of_speech, pronunciation, source,
                    created_at, updated_at, state, due, step)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, 0)""",
                (
                    key,
                    display,
                    meaning,
                    str(example or "").strip(),
                    str(part_of_speech or "").strip(),
                    str(pronunciation or "").strip(),
                    str(source or "").strip(),
                    to_iso(now),
                    to_iso(now),
                    to_iso(now),
                ),
            )
            self.conn.commit()
        except sqlite3.IntegrityError:
            # Another writer inserted the same word between the lookup and the insert.
            self.conn.rollback()
            existing = self.get_word_by_key(key)
            if existing is None:
                raise
            self._update_word_row(
                int(existing["id"]),
                display,
                meaning,
                str(example or "").strip(),
                str(part_of_speech or "").strip(),
                str(pronunciation or "").strip(),
                str(source or existing["source"] or ""),
                to_iso(now),
            )
            return int(existing["id"]), "updated"
        return int(cur.lastrowid), "added"

    def get_word(self, word_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM words WHERE id = ?", (int(word_id),)).fetchone()
        return dict(row) if row else None

    def get_word_by_key(self, word: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM words WHERE word = ?", (normalize_word(word),)).fetchone()
        return dict(row) if row else None

    def search_words(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        pattern = f"%{str(query or '').strip()}%"
        rows = self.conn.execute(
            """SELECT * FROM words
               WHERE word LIKE ? OR display_word LIKE ? OR meaning LIKE ?
               ORDER BY updated_at DESC, id DESC LIMIT ?""",
            (pattern, pattern, pattern, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_words(self, limit: int = 10, offset: int = 0) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM words ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (int(limit), int(offset)),
        ).fetchall()
        return [dict(r) for r in rows]

    def all_words(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM words ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def count_words(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) AS n FROM words").fetchone()["n"])

    def delete_word(self, word_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM words WHERE id = ?", (int(word_id),))
        self.conn.commit()
        return cur.rowcount > 0

    def update_word_fsrs(self, word_id: int, fields: dict[str, Any]) -> None:
        allowed = {k: v for k, v in fields.items() if k in FSRS_FIELDS}
        if not allowed:
            return
        columns = ", ".join(f"{k} = ?" for k in allowed)
        self.conn.execute(
            f"UPDATE words SET {columns} WHERE id = ?",
            (*allowed.values(), int(word_id)),
        )
        self.conn.commit()

    # ---- review log ----

    def insert_review_log(
        self,
        word_id: int,
        rating: int,
        reviewed_at: str,
        elapsed_days: float,
        scheduled_days: float,
        correct: int,
        state_before: str | None = None,
        state_after: str | None = None,
    ) -> int:
        cur = self.conn.execute(
            """INSERT INTO review_log
               (word_id, rating, reviewed_at, elapsed_days, scheduled_days, correct, state_before, state_after)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                int(word_id),
                int(rating),
                reviewed_at,
                float(elapsed_days),
                float(scheduled_days),
                int(correct),
                state_before,
                state_after,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def delete_review_log(self, log_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM review_log WHERE id = ?", (int(log_id),))
        self.conn.commit()
        return cur.rowcount > 0

    def get_review_log(self, log_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM review_log WHERE id = ?", (int(log_id),)).fetchone()
        return dict(row) if row else None

    # ---- settings ----

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        self.conn.commit()

    def delete_setting(self, key: str) -> None:
        self.conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        self.conn.commit()

    # ---- daily stats ----

    def refresh_daily_stats(self, day: date, now: datetime | None = None) -> None:
        now = ensure_utc(now or utcnow())
        start, end = local_day_bounds(day, self.tz)
        row = self.conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(correct), 0) AS c FROM review_log WHERE reviewed_at >= ? AND reviewed_at < ?",
            (to_iso(start), to_iso(end)),
        ).fetchone()
        reviews, correct = int(row["n"]), int(row["c"])
        existing = self.conn.execute("SELECT date FROM daily_stats WHERE date = ?", (day.isoformat(),)).fetchone()
        if existing is None:
            self.conn.execute(
                "INSERT INTO daily_stats (date, reviews, correct, wrong, summary, updated_at) VALUES (?, ?, ?, ?, '', ?)",
                (day.isoformat(), reviews, correct, reviews - correct, to_iso(now)),
            )
        else:
            self.conn.execute(
                "UPDATE daily_stats SET reviews = ?, correct = ?, wrong = ?, updated_at = ? WHERE date = ?",
                (reviews, correct, reviews - correct, to_iso(now), day.isoformat()),
            )
        self.conn.commit()

    def append_quiz_summary(self, day: date, score: int, total: int, summary: str, now: datetime | None = None) -> None:
        now = ensure_utc(now or utcnow())
        self.refresh_daily_stats(day, now)
        row = self.conn.execute("SELECT summary FROM daily_stats WHERE date = ?", (day.isoformat(),)).fetchone()
        existing = (row["summary"] or "").strip() if row else ""
        combined = f"{existing}\n{summary}".strip() if existing else summary
        self.conn.execute(
            "UPDATE daily_stats SET quiz_score = ?, quiz_total = ?, summary = ?, updated_at = ? WHERE date = ?",
            (int(score), int(total), combined, to_iso(now), day.isoformat()),
        )
        self.conn.commit()

    def get_daily_stats(self, day: date) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM daily_stats WHERE date = ?", (day.isoformat(),)).fetchone()
        return dict(row) if row else None

    # ---- quiz sessions ----

    def _row_to_session(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["questions"] = json.loads(data.pop("questions_json"))
        data["answers"] = json.loads(data.pop("answers_json"))
        data["index"] = int(data.pop("current_index"))
        data["is_daily"] = bool(data["is_daily"])
        return data

    def save_quiz_session(self, session: dict[str, Any]) -> None:
        self.conn.execute(
            """INSERT INTO quiz_sessions
               (id, owner_id, questions_json, current_index, answers_json, is_daily, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 questions_json = excluded.questions_json,
                 current_index = excluded.current_index,
                 answers_json = excluded.answers_json,
                 is_daily = excluded.is_daily,
                 status = excluded.status,
                 updated_at = excluded.updated_at""",
            (
                session["id"],
                int(session["owner_id"]),
                json.dumps(session["questions"], ensure_ascii=False),
                int(session["index"]),
                json.dumps(session["answers"], ensure_ascii=False),
                1 if session.get("is_daily") else 0,
                session.get("status", "active"),
                session["created_at"],
                session["updated_at"],
            ),
        )
        self.conn.commit()

    def get_quiz_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM quiz_sessions WHERE id = ?", (session_id,)).fetchone()
        return self._row_to_session(row) if row else None

    def get_active_quiz_session(self, owner_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM quiz_sessions WHERE owner_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
            (int(owner_id),),
        ).fetchone()
        return self._row_to_session(row) if row else None

    def update_quiz_session(self, session_id: str, **fields: Any) -> None:
        allowed = {"current_index", "answers_json", "status", "updated_at"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        columns = ", ".join(f"{k} = ?" for k in updates)
        self.conn.execute(
            f"UPDATE quiz_sessions SET {columns} WHERE id = ?",
            (*updates.values(), session_id),
        )
        self.conn.commit()

    def abandon_active_sessions(self, owner_id: int, now: datetime | None = None) -> int:
        now = ensure_utc(now or utcnow())
        cur = self.conn.execute(
            "UPDATE quiz_sessions SET status = 'abandoned', updated_at = ? WHERE owner_id = ? AND status = 'active'",
            (to_iso(now), int(owner_id)),
        )
        self.conn.commit()
        return int(cur.rowcount)

    # ---- long-term memory notes ----

    def list_memory_notes(self, active_only: bool = True) -> list[dict[str, Any]]:
        query = "SELECT * FROM user_memory"
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY id ASC"
        return [dict(r) for r in self.conn.execute(query).fetchall()]

    def get_memory_note(self, note_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM user_memory WHERE id = ?", (int(note_id),)).fetchone()
        return dict(row) if row else None

    def insert_memory_note(self, note: str, now: datetime | None = None) -> int:
        now = ensure_utc(now or utcnow())
        cur = self.conn.execute(
            "INSERT INTO user_memory (note, created_at, updated_at, active) VALUES (?, ?, ?, 1)",
            (note, to_iso(now), to_iso(now)),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_memory_note(self, note_id: int, note: str, now: datetime | None = None) -> None:
        now = ensure_utc(now or utcnow())
        self.conn.execute(
            "UPDATE user_memory SET note = ?, updated_at = ?, active = 1 WHERE id = ?",
            (note, to_iso(now), int(note_id)),
        )
        self.conn.commit()

    def deactivate_memory_note(self, note_id: int, now: datetime | None = None) -> bool:
        now = ensure_utc(now or utcnow())
        cur = self.conn.execute(
            "UPDATE user_memory SET active = 0, updated_at = ? WHERE id = ? AND active = 1",
            (to_iso(now), int(note_id)),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def clear_memory_notes(self, now: datetime | None = None) -> int:
        now = ensure_utc(now or utcnow())
        cur = self.conn.execute(
            "UPDATE user_memory SET active = 0, updated_at = ? WHERE active = 1",
            (to_iso(now),),
        )
        self.conn.commit()
        return int(cur.rowcount)

    def count_active_memory_notes(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) AS n FROM user_memory WHERE active = 1").fetchone()["n"])

    # ---- conversation history ----

    def add_conversation_message(self, chat_id: int, role: str, content: str, now: datetime | None = None) -> int:
        now = ensure_utc(now or utcnow())
        cur = self.conn.execute(
            "INSERT INTO conversation (chat_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (int(chat_id), role, content, to_iso(now)),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def get_recent_messages(self, chat_id: int, limit: int) -> list[dict[str, Any]]:
        if int(limit) <= 0:
            return []
        rows = self.conn.execute(
            "SELECT * FROM conversation WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
            (int(chat_id), int(limit)),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def get_recent_exchanges(self, chat_id: int, exchanges: int) -> list[dict[str, Any]]:
        return self.get_recent_messages(chat_id, max(0, int(exchanges)) * 2)

    def trim_conversation(self, chat_id: int, keep_messages: int) -> int:
        keep = max(0, int(keep_messages))
        if keep == 0:
            cur = self.conn.execute("DELETE FROM conversation WHERE chat_id = ?", (int(chat_id),))
        else:
            cur = self.conn.execute(
                """DELETE FROM conversation
                   WHERE chat_id = ? AND id NOT IN (
                       SELECT id FROM conversation WHERE chat_id = ? ORDER BY id DESC LIMIT ?
                   )""",
                (int(chat_id), int(chat_id), keep),
            )
        self.conn.commit()
        return int(cur.rowcount)

    # ---- saved batches (undo) and followups ----

    def save_saved_batch(
        self,
        batch_id: str,
        chat_id: int,
        items: list[dict[str, Any]],
        followup_id: str | None = None,
        now: datetime | None = None,
    ) -> None:
        now = ensure_utc(now or utcnow())
        self.conn.execute(
            """INSERT INTO saved_batches (id, chat_id, followup_id, items_json, created_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET items_json = excluded.items_json, followup_id = excluded.followup_id""",
            (batch_id, int(chat_id), followup_id, json.dumps(items, ensure_ascii=False), to_iso(now)),
        )
        self.conn.commit()

    def get_saved_batch(self, batch_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM saved_batches WHERE id = ?", (batch_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["items"] = json.loads(data.pop("items_json"))
        return data

    def get_saved_batch_by_followup(self, followup_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM saved_batches WHERE followup_id = ? ORDER BY created_at DESC LIMIT 1",
            (followup_id,),
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["items"] = json.loads(data.pop("items_json"))
        return data

    def update_saved_batch_items(self, batch_id: str, items: list[dict[str, Any]]) -> None:
        if not items:
            self.conn.execute("DELETE FROM saved_batches WHERE id = ?", (batch_id,))
        else:
            self.conn.execute(
                "UPDATE saved_batches SET items_json = ? WHERE id = ?",
                (json.dumps(items, ensure_ascii=False), batch_id),
            )
        self.conn.commit()

    def delete_saved_batch(self, batch_id: str) -> None:
        self.conn.execute("DELETE FROM saved_batches WHERE id = ?", (batch_id,))
        self.conn.commit()

    def save_followups(self, followup_id: str, chat_id: int, labels: list[str], now: datetime | None = None) -> None:
        now = ensure_utc(now or utcnow())
        self.conn.execute(
            """INSERT INTO followups (id, chat_id, labels_json, created_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET labels_json = excluded.labels_json""",
            (followup_id, int(chat_id), json.dumps(labels, ensure_ascii=False), to_iso(now)),
        )
        self.conn.commit()

    def get_followups(self, followup_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM followups WHERE id = ?", (followup_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["labels"] = json.loads(data.pop("labels_json"))
        return data

    def restore_word(self, word_id: int, snapshot: dict[str, Any]) -> bool:
        allowed = (
            "word",
            "display_word",
            "meaning",
            "example",
            "part_of_speech",
            "pronunciation",
            "source",
            "created_at",
            "updated_at",
            "state",
            "stability",
            "difficulty",
            "due",
            "reps",
            "lapses",
            "last_review",
            "step",
            "correct_count",
            "wrong_count",
        )
        fields = {key: snapshot.get(key) for key in allowed if key in snapshot}
        if not fields:
            return False
        columns = ", ".join(f"{key} = ?" for key in fields)
        try:
            cur = self.conn.execute(
                f"UPDATE words SET {columns} WHERE id = ?",
                (*fields.values(), int(word_id)),
            )
            self.conn.commit()
        except sqlite3.IntegrityError:
            self.conn.rollback()
            return False
        return cur.rowcount > 0
