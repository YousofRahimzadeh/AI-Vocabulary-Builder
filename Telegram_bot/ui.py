from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from db import from_iso, utcnow
from fsrs_scheduler import rating_name

RATING_LABELS = {1: "Again", 2: "Hard", 3: "Good", 4: "Easy"}

STATE_LABELS = {
    "new": "🆕 جدید",
    "learning": "📖 در حال یادگیری",
    "review": "🔁 مرور",
    "relearning": "⚠️ بازآموزی",
}


MAX_MESSAGE_LEN = 4000


def truncate(text: str, limit: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def split_text(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) > limit:
            if current:
                chunks.append(current.rstrip("\n"))
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
            current = line
        else:
            current += line
    if current:
        chunks.append(current.rstrip("\n"))
    return chunks or [text[:limit]]


def humanize_due(due: datetime, now: datetime, tz: Any) -> str:
    seconds = (due - now).total_seconds()
    local_due = due.astimezone(tz)
    local_now = now.astimezone(tz)
    if seconds <= 0:
        return "همین حالا"
    if seconds < 3600:
        minutes = max(1, round(seconds / 60))
        return f"{minutes} دقیقه دیگر ({local_due.strftime('%H:%M')})"
    if local_due.date() == local_now.date():
        return f"امروز {local_due.strftime('%H:%M')}"
    if local_due.date() == local_now.date() + timedelta(days=1):
        return f"فردا {local_due.strftime('%H:%M')}"
    days = (local_due.date() - local_now.date()).days
    return f"{days} روز دیگر ({local_due.strftime('%Y-%m-%d')})"


def format_question(question: dict[str, Any], index: int, total: int, header: str | None = None) -> str:
    lines: list[str] = []
    if header:
        lines.append(header)
        lines.append("")
    lines.append(f"📝 سؤال {index + 1} از {total}")
    lines.append("")
    if question["direction"] == "en_to_fa":
        lines.append(f"🇬🇧 کلمه: {question['word']}")
        lines.append("معنی این کلمه چیست؟")
    else:
        lines.append(f"🇮🇷 معنی: {question['meaning']}")
        lines.append("کدام کلمه انگلیسی درست است؟")
    return "\n".join(lines)


def question_keyboard(session_id: str, index: int, question: dict[str, Any]) -> InlineKeyboardMarkup:
    if question.get("needs_reveal"):
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("👁 نمایش پاسخ", callback_data=f"v:{session_id}:{index}")]]
        )
    rows = [
        [InlineKeyboardButton(truncate(option, 55), callback_data=f"q:{session_id}:{index}:{opt_index}")]
        for opt_index, option in enumerate(question["options"])
    ]
    return InlineKeyboardMarkup(rows)


def reveal_keyboard(session_id: str, index: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Again", callback_data=f"g:{session_id}:{index}:1"),
                InlineKeyboardButton("Good", callback_data=f"g:{session_id}:{index}:3"),
            ]
        ]
    )


def override_keyboard(
    session_id: str,
    index: int,
    current_rating: int,
    include_next: bool = True,
    is_last: bool = False,
) -> InlineKeyboardMarkup:
    row = []
    for value, label in RATING_LABELS.items():
        text = f"✅ {label}" if value == int(current_rating) else label
        row.append(InlineKeyboardButton(text, callback_data=f"r:{session_id}:{index}:{value}"))
    rows = [row]
    if include_next:
        next_label = "پایان و خلاصه 🏁" if is_last else "ادامه ➡️"
        rows.append([InlineKeyboardButton(next_label, callback_data=f"n:{session_id}:{index}")])
    return InlineKeyboardMarkup(rows)


def format_result(result: dict[str, Any], tz: Any, now: datetime | None = None) -> str:
    now = now or utcnow()
    question = result["question"]
    answer = result["answer"]
    total = len(result["session"]["questions"])
    lines = [f"📝 سؤال {result['q_index'] + 1} از {total} — {question['word']}", ""]
    if answer["correct"]:
        lines.append(f"✅ درست! (امتیاز: {rating_name(answer['rating'])})")
    else:
        lines.append(f"❌ اشتباه! (امتیاز: {rating_name(answer['rating'])})")
        if answer.get("chosen"):
            lines.append(f"✖️ پاسخ تو: {answer['chosen']}")
        correct_text = question["meaning"] if question["direction"] == "en_to_fa" else question["word"]
        lines.append(f"✔️ پاسخ درست: {correct_text}")
    lines.append(f"🇮🇷 معنی: {question['meaning']}")
    if question.get("example"):
        lines.append(f"💬 مثال: {question['example']}")
    due = from_iso(answer.get("due"))
    if due is not None:
        lines.append(f"⏰ مرور بعدی: {humanize_due(due, now, tz)}")
    source = "خودکار" if answer.get("auto") else "دستی"
    lines.append(f"🎯 امتیاز FSRS: {rating_name(answer['rating'])} ({source})")
    return "\n".join(lines)


def format_reveal(question: dict[str, Any], index: int, total: int) -> str:
    lines = [
        f"📝 سؤال {index + 1} از {total} — {question['word']}",
        "",
        f"🇮🇷 معنی: {question['meaning']}",
    ]
    if question.get("example"):
        lines.append(f"💬 مثال: {question['example']}")
    lines.append("")
    lines.append("چقدر خوب یادت بود؟ امتیاز بده:")
    return "\n".join(lines)


def format_summary(result: dict[str, Any]) -> str:
    return f"🎉 آزمون تمام شد!\n\n{result['summary']}"


def format_word_card(word: dict[str, Any], status: str) -> str:
    lines = [f"📝 {word['display_word']}"]
    meta = []
    if word.get("part_of_speech"):
        meta.append(f"🔤 {word['part_of_speech']}")
    if word.get("pronunciation"):
        meta.append(f"🗣 {word['pronunciation']}")
    if meta:
        lines.append(" | ".join(meta))
    lines.append(f"🇮🇷 {word['meaning']}")
    if word.get("example"):
        lines.append(f"💬 {word['example']}")
    if status == "added":
        lines.append(f"✅ ذخیره شد (شناسه {word['id']})")
    else:
        lines.append(f"♻️ به‌روزرسانی شد (شناسه {word['id']})")
    return "\n".join(lines)


def format_paragraph_result(result: Any) -> str:
    lines: list[str] = []
    if result.translation:
        lines.append("🌐 ترجمه:")
        lines.append(result.translation)
        lines.append("")
    lines.append(f"📚 واژه‌های استخراج‌شده ({len(result.items)}):")
    for index, item in enumerate(result.items, 1):
        extra = f" ({item.part_of_speech})" if item.part_of_speech else ""
        lines.append(f"{index}. {item.word}{extra} — {item.meaning}")
        if item.example:
            lines.append(f"   💬 {item.example}")
    return "\n".join(lines)


def pending_keyboard(batch_id: str, items: list[Any], selected: set[int]) -> InlineKeyboardMarkup:
    rows = []
    for index, item in enumerate(items):
        mark = "✅" if index in selected else "⬜"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{mark} {index + 1}. {truncate(item.word, 30)}",
                    callback_data=f"p:{batch_id}:t:{index}",
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton(f"💾 ذخیره انتخاب‌شده‌ها ({len(selected)})", callback_data=f"p:{batch_id}:s")]
    )
    rows.append(
        [
            InlineKeyboardButton("ذخیره همه", callback_data=f"p:{batch_id}:a"),
            InlineKeyboardButton("لغو", callback_data=f"p:{batch_id}:c"),
        ]
    )
    return InlineKeyboardMarkup(rows)


async def send_question(bot: Any, chat_id: int, session: dict[str, Any], index: int, header: str | None = None) -> None:
    question = session["questions"][index]
    total = len(session["questions"])
    await bot.send_message(
        chat_id=chat_id,
        text=format_question(question, index, total, header),
        reply_markup=question_keyboard(session["id"], index, question),
    )


def followup_rows(followup_id: str, labels: list[str]) -> list[list[InlineKeyboardButton]]:
    rows: list[list[InlineKeyboardButton]] = []
    current: list[InlineKeyboardButton] = []
    for index, label in enumerate(labels[:3]):
        current.append(
            InlineKeyboardButton(truncate(label, 28), callback_data=f"f:{followup_id}:{index}")
        )
        if len(current) == 2:
            rows.append(current)
            current = []
    if current:
        rows.append(current)
    return rows


def followup_keyboard(followup_id: str, labels: list[str]) -> InlineKeyboardMarkup | None:
    rows = followup_rows(followup_id, labels)
    return InlineKeyboardMarkup(rows) if rows else None


def agent_keyboard(followup_id: str | None, labels: list[str], batch_id: str | None) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    if followup_id and labels:
        rows.extend(followup_rows(followup_id, labels))
    if batch_id:
        rows.append([InlineKeyboardButton("↩️ برگردون", callback_data=f"u:{batch_id}:open")])
    return InlineKeyboardMarkup(rows) if rows else None


def undo_only_keyboard(batch_id: str | None) -> InlineKeyboardMarkup | None:
    if not batch_id:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton("↩️ برگردون", callback_data=f"u:{batch_id}:open")]])


def undo_select_keyboard(batch_id: str, items: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                f"↩️ {truncate(item.get('word', ''), 28)}",
                callback_data=f"u:{batch_id}:i:{index}",
            )
        ]
        for index, item in enumerate(items)
    ]
    rows.append([InlineKeyboardButton("↩️ برگردون همه", callback_data=f"u:{batch_id}:all")])
    rows.append([InlineKeyboardButton("لغو", callback_data=f"u:{batch_id}:cancel")])
    return InlineKeyboardMarkup(rows)


def mode_keyboard(mode: str) -> InlineKeyboardMarkup:
    smart = "✅ حالت هوشمند" if mode == "smart" else "حالت هوشمند"
    classic = "✅ حالت ساده" if mode == "classic" else "حالت ساده"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(smart, callback_data="m:smart"),
                InlineKeyboardButton(classic, callback_data="m:classic"),
            ]
        ]
    )


def memory_keyboard(notes: list[dict[str, Any]]) -> InlineKeyboardMarkup | None:
    if not notes:
        return None
    rows = [
        [
            InlineKeyboardButton(
                f"🗑 پاک کردن: {truncate(note['note'], 35)}",
                callback_data=f"mem:del:{note['id']}",
            )
        ]
        for note in notes
    ]
    rows.append([InlineKeyboardButton("🗑 پاک کردن همه‌شان", callback_data="mem:clear")])
    return InlineKeyboardMarkup(rows)
