from __future__ import annotations

import difflib
import re
from datetime import datetime
from typing import Any

from db import Database, ensure_utc, to_iso, utcnow

MAX_ACTIVE_NOTES = 20
MAX_REMEMBER_PER_CALL = 3
MAX_NOTE_LENGTH = 200
PROMPT_CHAR_CAP = 600
RECENT_WORDS_LIMIT = 30
DUE_WORDS_LIMIT = 10


def normalize_note(text: str) -> str:
    cleaned = " ".join(str(text or "").strip().lower().split())
    return cleaned.strip(" \t\r\n.,;:!?\"'()[]{}«»“”‘’")


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[\w\u0600-\u06FF]+", text.lower()))


def notes_similar(a: str, b: str) -> bool:
    na, nb = normalize_note(a), normalize_note(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    tokens_a, tokens_b = _tokens(na), _tokens(nb)
    union = tokens_a | tokens_b
    jaccard = len(tokens_a & tokens_b) / len(union) if union else 0.0
    return ratio >= 0.72 or jaccard >= 0.6


def _clean_note(note: Any) -> str:
    return " ".join(str(note or "").strip().split())[:MAX_NOTE_LENGTH]


def add_or_merge_memory_note(db: Database, note: str, now: datetime | None = None) -> tuple[int, str]:
    cleaned = _clean_note(note)
    if not cleaned:
        raise ValueError("empty memory note")
    for existing in db.list_memory_notes(active_only=True):
        if notes_similar(existing["note"], cleaned):
            db.update_memory_note(existing["id"], cleaned, now)
            return int(existing["id"]), "updated"
    note_id = db.insert_memory_note(cleaned, now)
    return note_id, "added"


def enforce_memory_cap(db: Database, now: datetime | None = None, cap: int = MAX_ACTIVE_NOTES) -> list[int]:
    notes = db.list_memory_notes(active_only=True)
    if len(notes) <= cap:
        return []
    ordered = sorted(notes, key=lambda n: (n["updated_at"], n["id"]))
    evicted: list[int] = []
    for note in ordered[: len(notes) - cap]:
        if db.deactivate_memory_note(note["id"], now):
            evicted.append(int(note["id"]))
    return evicted


def process_memory_updates(
    db: Database,
    remember: list[str] | None = None,
    forget: list[int] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = ensure_utc(now or utcnow())
    forgotten: list[int] = []
    for raw_id in (forget or [])[:MAX_ACTIVE_NOTES]:
        try:
            note_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        if db.deactivate_memory_note(note_id, now):
            forgotten.append(note_id)
    added: list[int] = []
    updated: list[int] = []
    for raw_note in (remember or [])[:MAX_REMEMBER_PER_CALL]:
        cleaned = _clean_note(raw_note)
        if not cleaned:
            continue
        note_id, status = add_or_merge_memory_note(db, cleaned, now)
        if status == "added":
            added.append(note_id)
        else:
            updated.append(note_id)
    evicted = enforce_memory_cap(db, now)
    return {
        "added": added,
        "updated": updated,
        "forgotten": forgotten,
        "evicted": evicted,
        "active_count": db.count_active_memory_notes(),
    }


def format_memory_for_prompt(db: Database, max_chars: int = PROMPT_CHAR_CAP) -> str:
    notes = db.list_memory_notes(active_only=True)
    if not notes:
        return ""
    lines: list[str] = []
    used = 0
    for note in notes:
        line = f"- #{note['id']}: {note['note']}"
        if len(line) > max_chars:
            line = line[: max_chars - 1] + "…"
        extra = len(line) + (1 if lines else 0)
        if used + extra > max_chars:
            break
        lines.append(line)
        used += extra
    return "\n".join(lines)


def format_memory_list(db: Database) -> str:
    notes = db.list_memory_notes(active_only=True)
    if not notes:
        return (
            "🧠 حافظه‌ای ذخیره نشده.\n"
            "هر چه در گفتگو یاد بگیرم (سطحت، علاقه‌هات، اشتباه‌های تکرارشونده، سلیقه‌ات) "
            "اینجا نگه می‌دارم تا بعداً هم به کارم بیاید."
        )
    lines = ["🧠 حافظه بلندمدت ربات", ""]
    for index, note in enumerate(notes, 1):
        lines.append(f"{index}. {note['note']}")
    lines.append("")
    lines.append("هر یادداشتی رو که نمی‌خوای، با دکمه‌اش پاک کن.")
    return "\n".join(lines)


def get_recent_words(db: Database, limit: int = RECENT_WORDS_LIMIT) -> list[dict[str, Any]]:
    rows = db.conn.execute(
        "SELECT display_word, meaning, created_at FROM words ORDER BY created_at DESC, id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def get_due_words_for_context(db: Database, now: datetime | None = None, limit: int = DUE_WORDS_LIMIT) -> list[dict[str, Any]]:
    now = ensure_utc(now or utcnow())
    rows = db.conn.execute(
        """SELECT display_word, meaning, due, state FROM words
           WHERE state != 'new' AND due IS NOT NULL AND due <= ?
           ORDER BY due ASC, id ASC LIMIT ?""",
        (to_iso(now), int(limit)),
    ).fetchall()
    return [dict(r) for r in rows]


def build_vocab_context(
    db: Database,
    now: datetime | None = None,
    recent_limit: int = RECENT_WORDS_LIMIT,
    due_limit: int = DUE_WORDS_LIMIT,
) -> dict[str, list[dict[str, Any]]]:
    now = ensure_utc(now or utcnow())
    return {
        "recent": get_recent_words(db, recent_limit),
        "due": get_due_words_for_context(db, now, due_limit),
    }


def format_vocab_context(context: dict[str, Any]) -> str:
    lines: list[str] = []
    recent = context.get("recent") or []
    if recent:
        lines.append("Recent saved words (oldest to newest):")
        for word in recent:
            lines.append(f"- {word['display_word']} — {word['meaning']}")
    else:
        lines.append("Recent saved words: none yet.")
    due = context.get("due") or []
    if due:
        lines.append("")
        lines.append("Words due for review now (you may weave a spaced-repetition nudge into your reply):")
        for word in due:
            due_date = str(word.get("due") or "")[:10]
            lines.append(f"- {word['display_word']} — {word['meaning']} (due {due_date})")
    return "\n".join(lines)


def format_history_for_prompt(history: list[dict[str, Any]]) -> str:
    if not history:
        return "(no previous messages)"
    lines: list[str] = []
    for message in history:
        role = "User" if message.get("role") == "user" else "Assistant"
        content = " ".join(str(message.get("content") or "").split())
        if len(content) > 500:
            content = content[:499] + "…"
        lines.append(f"{role}: {content}")
    return "\n".join(lines)
