from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ui import (
    format_question,
    format_result,
    humanize_due,
    override_keyboard,
    pending_keyboard,
    question_keyboard,
    split_text,
)

TEHRAN = ZoneInfo("Asia/Tehran")


def test_humanize_due_formats_minutes_today_tomorrow_and_days():
    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    assert humanize_due(now - timedelta(minutes=1), now, TEHRAN) == "همین حالا"
    assert "10 دقیقه دیگر" in humanize_due(now + timedelta(minutes=10), now, TEHRAN)
    assert humanize_due(now + timedelta(hours=4), now, TEHRAN).startswith("امروز")
    assert humanize_due(now + timedelta(days=1), now, TEHRAN).startswith("فردا")
    assert "روز دیگر" in humanize_due(now + timedelta(days=5), now, TEHRAN)


def test_split_text_respects_limit_and_preserves_content():
    short = "سلام"
    assert split_text(short, limit=100) == [short]
    long_text = "\n".join(f"line {i} " + "x" * 40 for i in range(20))
    chunks = split_text(long_text, limit=120)
    assert len(chunks) > 1
    assert all(len(chunk) <= 120 for chunk in chunks)
    joined = "\n".join(chunks)
    for i in range(20):
        assert f"line {i}" in joined


def test_question_keyboard_and_override_keyboard():
    question = {
        "word": "apple",
        "meaning": "سیب",
        "direction": "en_to_fa",
        "options": ["سیب", "موز", "پرتقال"],
        "correct_index": 0,
        "needs_reveal": False,
    }
    text = format_question(question, 0, 3, header="🎯 آزمون مرور")
    assert "سؤال 1 از 3" in text
    assert "apple" in text
    keyboard = question_keyboard("abc123", 0, question)
    assert [b.callback_data for b in keyboard.inline_keyboard[0]] == ["q:abc123:0:0"]
    assert len(keyboard.inline_keyboard) == 3

    reveal_question = {**question, "options": ["سیب"], "needs_reveal": True}
    reveal_kb = question_keyboard("abc123", 0, reveal_question)
    assert reveal_kb.inline_keyboard[0][0].callback_data == "v:abc123:0"

    override = override_keyboard("abc123", 0, 3, include_next=True, is_last=False)
    assert [b.callback_data for b in override.inline_keyboard[0]] == [
        "r:abc123:0:1",
        "r:abc123:0:2",
        "r:abc123:0:3",
        "r:abc123:0:4",
    ]
    assert "✅ Good" in override.inline_keyboard[0][2].text
    assert override.inline_keyboard[1][0].callback_data == "n:abc123:0"

    last_override = override_keyboard("abc123", 2, 1, include_next=True, is_last=True)
    assert "پایان" in last_override.inline_keyboard[1][0].text


def test_format_result_shows_due_date_and_rating():
    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    result = {
        "session": {"questions": [{}, {}]},
        "question": {
            "word": "apple",
            "meaning": "سیب",
            "example": "I ate an apple.",
            "direction": "en_to_fa",
        },
        "q_index": 0,
        "answer": {
            "rating": 3,
            "correct": True,
            "auto": True,
            "chosen": "سیب",
            "due": (now + timedelta(minutes=10)).isoformat(timespec="seconds"),
        },
    }
    text = format_result(result, TEHRAN, now=now)
    assert "درست" in text
    assert "مرور بعدی" in text
    assert "10 دقیقه دیگر" in text
    assert "Good" in text
    assert "خودکار" in text


def test_pending_keyboard_marks_selection():
    class Item:
        def __init__(self, word):
            self.word = word

    items = [Item("apple"), Item("banana")]
    keyboard = pending_keyboard("batch1", items, {0})
    assert keyboard.inline_keyboard[0][0].text.startswith("✅")
    assert keyboard.inline_keyboard[1][0].text.startswith("⬜")
    assert keyboard.inline_keyboard[2][0].callback_data == "p:batch1:s"
    assert keyboard.inline_keyboard[3][0].callback_data == "p:batch1:a"
    assert keyboard.inline_keyboard[3][1].callback_data == "p:batch1:c"
