from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import uuid
from dataclasses import dataclass, field
from functools import wraps
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from ai import AIError, VocabularyAI
from config import Config, format_hhmm, parse_hhmm
from db import Database, from_iso, utcnow
from fsrs_scheduler import rating_name
from memory import (
    build_vocab_context,
    format_history_for_prompt,
    format_memory_for_prompt,
    format_memory_list,
    format_vocab_context,
    process_memory_updates,
)
from quiz import QuizService
from scheduler import maybe_send_daily_quiz, schedule_daily_job
from stats import format_stats, get_stats
from ui import (
    STATE_LABELS,
    agent_keyboard,
    followup_keyboard,
    format_paragraph_result,
    format_result,
    format_reveal,
    format_summary,
    format_word_card,
    humanize_due,
    memory_keyboard,
    mode_keyboard,
    override_keyboard,
    pending_keyboard,
    reveal_keyboard,
    send_question,
    split_text,
    truncate,
    undo_only_keyboard,
    undo_select_keyboard,
)

logger = logging.getLogger(__name__)

PAGE_SIZE = 8

HELP_TEXT = """📖 راهنمای ربات واژگان

🤖 حالت هوشمند (پیش‌فرض):
فقط با ربات حرف بزن؛ خودش تصمیم می‌گیره چی بگه، چه کلمه‌هایی رو ذخیره کنه و چه دکمه‌های ادامه‌ای بده. کلمه‌های مهم رو خودکار ذخیره می‌کنه (با دکمه «برگردون» می‌تونی برگردونی) و یادداشت‌های بلندمدت از سطح و سلیقه‌ات نگه می‌داره.

📥 ارسال متن:
یک کلمه، عبارت یا پاراگراف انگلیسی بفرست (می‌تونی یک دستور کوتاه هم کنارش بنویسی). در حالت ساده، ربات معنی/ترجمه و مثال رو می‌سازه و ذخیره می‌کنه.

⚙️ /mode — تغییر بین حالت هوشمند و ساده
🧠 /memory — دیدن و پاک‌کردن حافظه بلندمدت ربات
🎯 /quiz — شروع آزمون مرور (چندگزینه‌ای)
📊 /stats یا /progress — آمار پیشرفت، استریک و پیش‌بینی ۷ روزه
📚 /list [صفحه] — لیست کلمات ذخیره‌شده
🔍 /search <عبارت> — جستجو در کلمات و معنی‌ها
🗑 /delete <کلمه یا شناسه> — حذف کلمه (با تأیید)
📤 /export [csv|json] — گرفتن خروجی از کلمات
⏰ /schedule HH:MM — تنظیم ساعت آزمون روزانه
⏸ /pause — توقف آزمون روزانه
▶️ /resume — فعال‌کردن دوباره آزمون روزانه
❌ /cancel — لغو آزمون یا انتخاب فعلی

🧠 مرور با الگوریتم FSRS-5 انجام می‌شه. بعد از هر پاسخ می‌تونی امتیاز واقعی‌ت رو با دکمه‌های Again / Hard / Good / Easy اصلاح کنی."""

MODE_SMART = "smart"
MODE_CLASSIC = "classic"
QUIZ_FOLLOWUP_KEYWORDS = ("کوئیز", "کوییز", "آزمون", "quiz")

QUIZ_ERROR_MESSAGES = {
    "already_answered": "این سؤال قبلاً پاسخ داده شده.",
    "stale_question": "این سؤال دیگر فعال نیست.",
    "invalid_session": "این آزمون تمام شده یا دیگر معتبر نیست.",
    "invalid_option": "گزینه نامعتبر است.",
    "not_answered": "اول به این سؤال پاسخ بده.",
}


def quiz_error_message(result: dict[str, Any]) -> str:
    return QUIZ_ERROR_MESSAGES.get(result.get("error"), "خطای غیرمنتظره‌ای پیش آمد.")


@dataclass
class Services:
    config: Config
    db: Database
    ai: VocabularyAI
    fsrs: Any
    quiz_service: QuizService
    pending_batches: dict[str, dict[str, Any]] = field(default_factory=dict)
    daily_job: Any = None


def resolve_owner(db: Database, env_owner_id: int | None, user_id: int, is_start: bool = False) -> tuple[bool, int | None]:
    stored = db.get_setting("owner_id")
    stored_id = int(stored) if stored and str(stored).strip().isdigit() else None
    owner_id = env_owner_id if env_owner_id is not None else stored_id
    if owner_id is None:
        if is_start:
            db.set_setting("owner_id", str(user_id))
            return True, int(user_id)
        return False, None
    return (int(user_id) == int(owner_id)), owner_id


def owner_only(func: Any) -> Any:
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args: Any, **kwargs: Any) -> Any:
        services: Services = context.application.bot_data["services"]
        user = update.effective_user
        if user is None:
            return None
        text = update.message.text if update.message and update.message.text else ""
        is_start = text.startswith("/start")
        allowed, _ = resolve_owner(services.db, services.config.owner_telegram_id, user.id, is_start=is_start)
        if not allowed:
            if update.callback_query:
                await update.callback_query.answer("⛔ این ربات خصوصی است.", show_alert=True)
            elif update.message:
                await update.message.reply_text("⛔ این ربات خصوصی است.")
            return None
        try:
            return await func(update, context, *args, **kwargs)
        except Exception:
            logger.exception("Handler %s failed", func.__name__)
            try:
                if update.callback_query:
                    await update.callback_query.answer("خطای غیرمنتظره‌ای پیش آمد.", show_alert=True)
                elif update.message:
                    await update.message.reply_text("❌ خطای غیرمنتظره‌ای پیش آمد. لطفاً دوباره تلاش کن.")
            except Exception:
                pass
            return None

    return wrapper


def _services(context: ContextTypes.DEFAULT_TYPE) -> Services:
    return context.application.bot_data["services"]


# ---- commands ----


@owner_only
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    name = (user.first_name if user else "") or "دوست من"
    text = (
        f"سلام {name}! 👋\n"
        "من دستیار واژگان انگلیسی تو هستم.\n\n"
        "📥 یک کلمه، عبارت یا پاراگراف انگلیسی بفرست تا معنی/ترجمه و مثالش رو بگم و ذخیره کنم.\n"
        "🎯 /quiz — شروع آزمون مرور\n"
        "📊 /stats — آمار پیشرفت\n"
        "📚 /list — لیست کلمات\n"
        "❓ /help — همه دستورها"
    )
    await update.message.reply_text(text)


@owner_only
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(HELP_TEXT)


def _list_page(db: Database, page: int) -> tuple[str, int, int]:
    total = db.count_words()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, pages))
    words = db.list_words(PAGE_SIZE, (page - 1) * PAGE_SIZE)
    lines = [f"📚 کلمات ذخیره‌شده — صفحه {page} از {pages} ({total} کلمه)", ""]
    if not words:
        lines.append("هنوز کلمه‌ای ذخیره نکردی. یک کلمه یا پاراگراف بفرست!")
    now = utcnow()
    for index, word in enumerate(words, (page - 1) * PAGE_SIZE + 1):
        state_fa = STATE_LABELS.get(word["state"], word["state"])
        due = from_iso(word["due"])
        due_txt = ""
        if word["state"] != "new" and due is not None:
            due_txt = f" | ⏰ {humanize_due(due, now, db.tz)}"
        lines.append(f"{index}. {word['display_word']} — {word['meaning']}")
        lines.append(f"   {state_fa} (شناسه {word['id']}){due_txt}")
    return "\n".join(lines), page, pages


def _list_keyboard(page: int, pages: int) -> InlineKeyboardMarkup | None:
    if pages <= 1:
        return None
    row = []
    if page > 1:
        row.append(InlineKeyboardButton("◀️ قبلی", callback_data=f"l:{page - 1}"))
    if page < pages:
        row.append(InlineKeyboardButton("بعدی ▶️", callback_data=f"l:{page + 1}"))
    return InlineKeyboardMarkup([row]) if row else None


@owner_only
async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    page = 1
    if context.args:
        try:
            page = int(context.args[0])
        except ValueError:
            page = 1
    text, page, pages = _list_page(services.db, page)
    await update.message.reply_text(text, reply_markup=_list_keyboard(page, pages))


@owner_only
async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    query = " ".join(context.args).strip() if context.args else ""
    if not query:
        await update.message.reply_text("استفاده: /search <کلمه یا معنی>")
        return
    words = services.db.search_words(query, limit=20)
    if not words:
        await update.message.reply_text(f"🔍 چیزی برای «{query}» پیدا نشد.")
        return
    lines = [f"🔍 نتایج جستجو برای «{query}» ({len(words)}):", ""]
    for word in words:
        lines.append(f"• {word['display_word']} — {word['meaning']} (شناسه {word['id']})")
    await update.message.reply_text("\n".join(lines))


@owner_only
async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    arg = " ".join(context.args).strip() if context.args else ""
    if not arg:
        await update.message.reply_text("استفاده: /delete <کلمه یا شناسه>")
        return
    db = services.db
    candidates: list[dict[str, Any]] = []
    if arg.isdigit():
        word = db.get_word(int(arg))
        if word is not None:
            candidates = [word]
    if not candidates:
        word = db.get_word_by_key(arg)
        if word is not None:
            candidates = [word]
    if not candidates:
        candidates = db.search_words(arg, limit=5)
    if not candidates:
        await update.message.reply_text(f"«{arg}» پیدا نشد.")
        return
    if len(candidates) == 1:
        word = candidates[0]
        text = f"🗑 مطمئنی می‌خوای «{word['display_word']}» ({word['meaning']}) حذف بشه؟"
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("بله، حذف کن", callback_data=f"d:{word['id']}:1"),
                    InlineKeyboardButton("لغو", callback_data=f"d:{word['id']}:0"),
                ]
            ]
        )
        await update.message.reply_text(text, reply_markup=keyboard)
        return
    lines = ["چند مورد پیدا شد؛ کدام حذف شود؟"]
    rows = []
    for word in candidates:
        lines.append(f"• {word['display_word']} — {word['meaning']} (شناسه {word['id']})")
        rows.append(
            [
                InlineKeyboardButton(
                    f"🗑 {truncate(word['display_word'], 25)} ({word['id']})",
                    callback_data=f"d:{word['id']}:1",
                )
            ]
        )
    rows.append([InlineKeyboardButton("لغو", callback_data="d:0:0")])
    await update.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


@owner_only
async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    fmt = context.args[0].lower() if context.args else "csv"
    if fmt not in ("csv", "json"):
        await update.message.reply_text("استفاده: /export [csv|json]")
        return
    words = services.db.all_words()
    today = utcnow().astimezone(services.db.tz).date().isoformat()
    if fmt == "json":
        payload = json.dumps(words, ensure_ascii=False, indent=2).encode("utf-8")
        filename = f"vocabulary_{today}.json"
    else:
        buffer = io.StringIO()
        fieldnames = [
            "id",
            "word",
            "display_word",
            "meaning",
            "example",
            "part_of_speech",
            "pronunciation",
            "source",
            "state",
            "stability",
            "difficulty",
            "due",
            "reps",
            "lapses",
            "last_review",
            "correct_count",
            "wrong_count",
            "created_at",
            "updated_at",
        ]
        writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for word in words:
            writer.writerow(word)
        payload = ("\ufeff" + buffer.getvalue()).encode("utf-8")
        filename = f"vocabulary_{today}.csv"
    await update.message.reply_document(
        document=io.BytesIO(payload),
        filename=filename,
        caption=f"📤 خروجی {len(words)} کلمه ({fmt.upper()})",
    )


@owner_only
async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    stats = get_stats(services.db)
    await update.message.reply_text(format_stats(stats))


@owner_only
async def cmd_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message

    async def send(out_text: str, reply_markup: Any = None) -> None:
        await message.reply_text(out_text, reply_markup=reply_markup)

    await start_quiz_flow(context, update.effective_chat.id, update.effective_user.id, send)


@owner_only
async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    arg = " ".join(context.args).strip() if context.args else ""
    if not arg:
        current = services.db.get_setting("quiz_time", services.config.quiz_time)
        await update.message.reply_text(
            f"⏰ ساعت فعلی آزمون روزانه: {current}\nبرای تغییر: /schedule HH:MM (مثلاً /schedule 08:30)"
        )
        return
    try:
        hour, minute = parse_hhmm(arg)
    except ValueError as exc:
        await update.message.reply_text(f"❌ {exc}\nمثال: /schedule 08:00")
        return
    value = format_hhmm(hour, minute)
    services.db.set_setting("quiz_time", value)
    schedule_daily_job(context.application, services)
    paused = services.db.get_setting("quiz_paused", "0") == "1"
    note = " (فعلاً متوقف است؛ با /resume فعالش کن)" if paused else ""
    await update.message.reply_text(f"⏰ ساعت آزمون روزانه به {value} ({services.config.tz}) تغییر کرد.{note}")


@owner_only
async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    services.db.set_setting("quiz_paused", "1")
    await update.message.reply_text("⏸ آزمون روزانه متوقف شد. با /resume دوباره فعالش کن.")


@owner_only
async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    services.db.set_setting("quiz_paused", "0")
    await update.message.reply_text("▶️ آزمون روزانه فعال شد.")
    await maybe_send_daily_quiz(context.application, services, catch_up=True)


@owner_only
async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    owner_id = update.effective_user.id
    cancelled = services.quiz_service.cancel(owner_id)
    for batch_id in [key for key, value in services.pending_batches.items() if value["owner_id"] == owner_id]:
        services.pending_batches.pop(batch_id, None)
    if cancelled:
        await update.message.reply_text("❌ آزمون فعال لغو شد.")
    else:
        await update.message.reply_text("چیزی برای لغو نبود.")


@owner_only
async def on_unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("دستور ناشناخته بود. /help رو بزن تا راهنما رو ببینی.")


# ---- capture (plain text) ----


def get_mode(services: Services) -> str:
    stored = services.db.get_setting("mode")
    mode = (stored or services.config.agent_mode or MODE_SMART).strip().lower()
    return mode if mode in (MODE_SMART, MODE_CLASSIC) else MODE_SMART


def is_quiz_followup(label: str) -> bool:
    lowered = str(label or "").lower()
    return any(keyword in lowered for keyword in QUIZ_FOLLOWUP_KEYWORDS)


def mode_text(mode: str) -> str:
    if mode == MODE_SMART:
        return (
            "⚙️ حالت فعلی: حالت هوشمند 🤖\n"
            "ربات خودش تصمیم می‌گیره چی بگه، چه کلمه‌هایی رو ذخیره کنه و چه دکمه‌های ادامه‌ای بده؛ "
            "کلمه‌های مهم رو خودکار ذخیره می‌کنه و از حافظه بلندمدت استفاده می‌کنه."
        )
    return (
        "⚙️ حالت فعلی: حالت ساده 📝\n"
        "ربات فقط کلمه/عبارت/پاراگراف رو ترجمه و ذخیره می‌کنه (رفتار قبلی)."
    )


async def classic_capture(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    owner_id: int,
    text: str,
    send: Any,
) -> str | None:
    services = _services(context)
    try:
        await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
    except Exception:
        pass
    try:
        result = await asyncio.to_thread(services.ai.analyze, text)
    except AIError as exc:
        logger.info("AI analyze failed: %s", exc)
        error_text = "❌ متأسفانه در ارتباط با هوش مصنوعی خطایی پیش آمد. لطفاً چند لحظه بعد دوباره تلاش کن."
        await send(error_text)
        return error_text
    except Exception:
        logger.exception("Unexpected error in AI analyze")
        error_text = "❌ خطای غیرمنتظره‌ای پیش آمد. لطفاً دوباره تلاش کن."
        await send(error_text)
        return error_text

    if result.kind == "word" and len(result.items) == 1:
        item = result.items[0]
        word_id, status = services.db.add_or_update_word(
            item.word,
            item.meaning,
            item.example,
            item.part_of_speech,
            item.pronunciation,
            source="word",
        )
        word = services.db.get_word(word_id)
        card = format_word_card(word, status)
        await send(card)
        return card

    if len(result.items) == 1:
        item = result.items[0]
        word_id, status = services.db.add_or_update_word(
            item.word,
            item.meaning,
            item.example,
            item.part_of_speech,
            item.pronunciation,
            source="paragraph",
        )
        word = services.db.get_word(word_id)
        combined = format_paragraph_result(result) + "\n\n" + format_word_card(word, status)
        chunks = split_text(combined)
        for chunk in chunks[:-1]:
            await send(chunk)
        await send(chunks[-1])
        return combined

    batch_id = uuid.uuid4().hex[:8]
    selected = set(range(len(result.items)))
    services.pending_batches[batch_id] = {
        "owner_id": owner_id,
        "chat_id": chat_id,
        "items": result.items,
        "selected": selected,
        "result": result,
    }
    while len(services.pending_batches) > 20:
        services.pending_batches.pop(next(iter(services.pending_batches)))
    text_out = (
        format_paragraph_result(result)
        + "\n\nکدام واژه‌ها ذخیره شوند؟ (روی هر مورد بزن تا انتخاب/لغو شود)"
    )
    chunks = split_text(text_out)
    for chunk in chunks[:-1]:
        await send(chunk)
    await send(chunks[-1], pending_keyboard(batch_id, result.items, selected))
    return text_out


async def start_quiz_flow(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    owner_id: int,
    send: Any,
) -> None:
    services = _services(context)
    result = services.quiz_service.start_session(owner_id, now=utcnow(), is_daily=False)
    if result is None:
        if services.db.count_words() == 0:
            await send("هنوز کلمه‌ای ذخیره نکردی! یک کلمه یا پاراگراف انگلیسی بفرست تا شروع کنیم.")
        else:
            await send(
                "🎉 الان کلمه‌ای برای مرور نیست! کمی بعد یا بعد از اضافه‌کردن کلمه جدید دوباره امتحان کن."
            )
        return
    header = "⏳ ادامه آزمون قبلی" if result["resumed"] else "🎯 آزمون مرور"
    await send_question(context.bot, chat_id, result["session"], result["index"], header=header)


async def start_quiz_for_chat(context: ContextTypes.DEFAULT_TYPE, chat_id: int, owner_id: int) -> None:
    async def send(out_text: str, reply_markup: Any = None) -> None:
        await context.bot.send_message(chat_id=chat_id, text=out_text, reply_markup=reply_markup)

    await start_quiz_flow(context, chat_id, owner_id, send)


async def smart_turn(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    owner_id: int,
    text: str,
    send: Any,
) -> None:
    services = _services(context)
    db = services.db
    now = utcnow()
    try:
        await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
    except Exception:
        pass
    history = db.get_recent_exchanges(chat_id, services.config.context_messages)
    memory_text = format_memory_for_prompt(db)
    vocab_text = format_vocab_context(build_vocab_context(db, now=now))
    history_text = format_history_for_prompt(history)
    try:
        agent_result = await asyncio.to_thread(
            services.ai.agent_reply,
            text,
            memory_text=memory_text,
            vocab_context=vocab_text,
            history=history_text,
        )
    except Exception as exc:
        logger.info("Agent call failed, falling back to classic flow: %s", exc)
        reply_text = await classic_capture(context, chat_id, owner_id, text, send)
        db.add_conversation_message(chat_id, "user", text, now)
        if reply_text:
            db.add_conversation_message(chat_id, "assistant", reply_text, now)
        db.trim_conversation(chat_id, services.config.context_messages * 2)
        return

    try:
        process_memory_updates(db, agent_result.remember, agent_result.forget, now)
    except Exception:
        logger.exception("Failed to update memory notes")

    saved_items: list[dict[str, Any]] = []
    for item in agent_result.save:
        existing = db.get_word_by_key(item.word)
        pre_state = dict(existing) if existing is not None else None
        word_id, status = db.add_or_update_word(
            item.word,
            item.meaning_fa,
            item.example_en,
            source="agent",
            now=now,
        )
        saved_items.append(
            {
                "word_id": word_id,
                "word": item.word,
                "meaning": item.meaning_fa,
                "status": status,
                "pre_state": pre_state,
            }
        )

    batch_id = uuid.uuid4().hex[:8] if saved_items else None
    followup_id = uuid.uuid4().hex[:8] if agent_result.followups else None
    if followup_id:
        db.save_followups(followup_id, chat_id, agent_result.followups, now)
    if batch_id:
        db.save_saved_batch(batch_id, chat_id, saved_items, followup_id=followup_id, now=now)

    db.add_conversation_message(chat_id, "user", text, now)
    db.add_conversation_message(chat_id, "assistant", agent_result.reply, now)
    db.trim_conversation(chat_id, services.config.context_messages * 2)

    out_text = agent_result.reply
    if saved_items:
        saved_line = "💾 ذخیره شد: " + "، ".join(
            f"{item['word']} — {item['meaning']}" for item in saved_items
        )
        out_text = f"{out_text}\n\n{saved_line}"
    keyboard = agent_keyboard(followup_id, agent_result.followups, batch_id)
    chunks = split_text(out_text)
    for chunk in chunks[:-1]:
        await send(chunk)
    await send(chunks[-1], keyboard)

    if agent_result.quiz_request:
        await start_quiz_for_chat(context, chat_id, owner_id)


@owner_only
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    message = update.message
    text = (message.text or "").strip()
    if not text:
        return
    chat_id = update.effective_chat.id
    owner_id = update.effective_user.id

    async def send(out_text: str, reply_markup: Any = None) -> None:
        await message.reply_text(out_text, reply_markup=reply_markup)

    if get_mode(services) == MODE_CLASSIC:
        await classic_capture(context, chat_id, owner_id, text, send)
        return
    await smart_turn(context, chat_id, owner_id, text, send)


# ---- callbacks ----


@owner_only
async def on_pending(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    parts = query.data.split(":")
    batch_id = parts[1]
    action = parts[2]
    batch = services.pending_batches.get(batch_id)
    if batch is None or batch["owner_id"] != update.effective_user.id:
        await query.answer("این انتخاب منقضی شده.", show_alert=True)
        return
    items = batch["items"]
    selected = batch["selected"]
    if action == "t":
        index = int(parts[3])
        if index in selected:
            selected.discard(index)
        else:
            selected.add(index)
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=pending_keyboard(batch_id, items, selected))
        return
    if action == "c":
        services.pending_batches.pop(batch_id, None)
        await query.answer("لغو شد")
        await query.edit_message_text("لغو شد.")
        return
    if action == "a":
        indices = list(range(len(items)))
    elif action == "s":
        indices = sorted(selected)
        if not indices:
            await query.answer("هیچ موردی انتخاب نشده!", show_alert=True)
            return
    else:
        await query.answer()
        return
    added = updated = 0
    for index in indices:
        item = items[index]
        _, status = services.db.add_or_update_word(
            item.word,
            item.meaning,
            item.example,
            item.part_of_speech,
            item.pronunciation,
            source="paragraph",
        )
        if status == "added":
            added += 1
        else:
            updated += 1
    services.pending_batches.pop(batch_id, None)
    await query.answer("ذخیره شد")
    await query.edit_message_text(f"✅ {len(indices)} واژه ذخیره شد ({added} جدید، {updated} به‌روزرسانی).")


@owner_only
async def on_quiz_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    _, sid, qi, oi = query.data.split(":")
    qi, oi = int(qi), int(oi)
    result = services.quiz_service.answer(sid, qi, oi)
    if "error" in result:
        await query.answer(quiz_error_message(result), show_alert=False)
        return
    await query.answer("✅ درست!" if result["answer"]["correct"] else "❌ اشتباه")
    await query.edit_message_text(
        format_result(result, services.db.tz),
        reply_markup=override_keyboard(
            sid,
            qi,
            result["answer"]["rating"],
            include_next=True,
            is_last=result["is_last"],
        ),
    )


@owner_only
async def on_quiz_reveal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    _, sid, qi = query.data.split(":")
    qi = int(qi)
    info = services.quiz_service.get_question(sid, qi)
    if info is None:
        await query.answer("آزمون معتبر نیست.", show_alert=True)
        return
    if info["answered"]:
        await query.answer("این سؤال قبلاً پاسخ داده شده.")
        return
    await query.answer()
    await query.edit_message_text(
        format_reveal(info["question"], qi, len(info["session"]["questions"])),
        reply_markup=reveal_keyboard(sid, qi),
    )


@owner_only
async def on_quiz_self_grade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    _, sid, qi, rating = query.data.split(":")
    qi, rating = int(qi), int(rating)
    result = services.quiz_service.self_grade(sid, qi, rating)
    if "error" in result:
        await query.answer(quiz_error_message(result))
        return
    await query.answer(f"ثبت شد: {rating_name(rating)}")
    await query.edit_message_text(
        format_result(result, services.db.tz),
        reply_markup=override_keyboard(
            sid,
            qi,
            result["answer"]["rating"],
            include_next=True,
            is_last=result["is_last"],
        ),
    )


@owner_only
async def on_quiz_override(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    _, sid, qi, rating = query.data.split(":")
    qi, rating = int(qi), int(rating)
    result = services.quiz_service.override(sid, qi, rating)
    if "error" in result:
        await query.answer(quiz_error_message(result), show_alert=False)
        return
    await query.answer(f"ثبت شد: {rating_name(rating)}")
    await query.edit_message_text(
        format_result(result, services.db.tz),
        reply_markup=override_keyboard(
            sid,
            qi,
            result["answer"]["rating"],
            include_next=True,
            is_last=result["is_last"],
        ),
    )


@owner_only
async def on_quiz_next(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    _, sid, qi = query.data.split(":")
    qi = int(qi)
    result = services.quiz_service.next(sid, qi)
    if "error" in result:
        await query.answer(quiz_error_message(result), show_alert=False)
        return
    await query.answer()
    if result["done"]:
        await query.edit_message_reply_markup(reply_markup=None)
        await context.bot.send_message(chat_id=update.effective_chat.id, text=format_summary(result))
        return
    session = result["session"]
    previous_answer = session["answers"].get(str(qi))
    if previous_answer:
        try:
            await query.edit_message_reply_markup(
                reply_markup=override_keyboard(sid, qi, previous_answer["rating"], include_next=False)
            )
        except Exception:
            pass
    await send_question(
        context.bot,
        update.effective_chat.id,
        session,
        result["index"],
        header="🎯 آزمون مرور",
    )


@owner_only
async def on_list_page(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    page = int(query.data.split(":")[1])
    text, page, pages = _list_page(services.db, page)
    await query.answer()
    await query.edit_message_text(text, reply_markup=_list_keyboard(page, pages))


@owner_only
async def on_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    _, word_id_raw, confirm = query.data.split(":")
    word_id = int(word_id_raw)
    if confirm != "1" or word_id == 0:
        await query.answer("لغو شد")
        await query.edit_message_text("لغو شد.")
        return
    word = services.db.get_word(word_id)
    if word is None:
        await query.answer("پیدا نشد")
        await query.edit_message_text("این کلمه قبلاً حذف شده.")
        return
    services.db.delete_word(word_id)
    await query.answer("حذف شد")
    await query.edit_message_text(f"✅ «{word['display_word']}» حذف شد.")


# ---- mode, memory, followups, undo ----


@owner_only
async def cmd_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    mode = get_mode(services)
    await update.message.reply_text(mode_text(mode), reply_markup=mode_keyboard(mode))


@owner_only
async def on_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    parts = query.data.split(":")
    mode = parts[1] if len(parts) > 1 else ""
    if mode not in (MODE_SMART, MODE_CLASSIC):
        await query.answer("حالت نامعتبر است.", show_alert=True)
        return
    services.db.set_setting("mode", mode)
    await query.answer("حالت هوشمند فعال شد 🤖" if mode == MODE_SMART else "حالت ساده فعال شد 📝")
    await query.edit_message_text(mode_text(mode), reply_markup=mode_keyboard(mode))


@owner_only
async def cmd_memory(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    notes = services.db.list_memory_notes(active_only=True)
    await update.message.reply_text(format_memory_list(services.db), reply_markup=memory_keyboard(notes))


@owner_only
async def on_memory(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action == "clear":
        count = services.db.clear_memory_notes()
        await query.answer(f"{count} یادداشت پاک شد")
        await query.edit_message_text("🧠 همه یادداشت‌های حافظه پاک شدند.", reply_markup=None)
        return
    if action == "del" and len(parts) > 2:
        note_id = int(parts[2])
        removed = services.db.deactivate_memory_note(note_id)
        await query.answer("پاک شد" if removed else "قبلاً پاک شده بود")
        notes = services.db.list_memory_notes(active_only=True)
        await query.edit_message_text(format_memory_list(services.db), reply_markup=memory_keyboard(notes))
        return
    await query.answer()


def _undo_item(services: Services, item: dict[str, Any]) -> None:
    db = services.db
    word_id = int(item["word_id"])
    if item.get("status") == "added":
        db.delete_word(word_id)
    elif item.get("pre_state"):
        db.restore_word(word_id, item["pre_state"])


def _followups_only_keyboard(services: Services, followup_id: str | None) -> InlineKeyboardMarkup | None:
    if not followup_id:
        return None
    row = services.db.get_followups(followup_id)
    if not row or not row["labels"]:
        return None
    return followup_keyboard(followup_id, row["labels"])


@owner_only
async def on_followup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    parts = query.data.split(":")
    followup_id = parts[1]
    index = int(parts[2])
    row = services.db.get_followups(followup_id)
    if row is None or not (0 <= index < len(row["labels"])):
        await query.answer("این گزینه منقضی شده.", show_alert=True)
        return
    label = row["labels"][index]
    await query.answer()
    batch = services.db.get_saved_batch_by_followup(followup_id)
    try:
        await query.edit_message_reply_markup(reply_markup=undo_only_keyboard(batch["id"] if batch else None))
    except Exception:
        pass
    chat_id = update.effective_chat.id
    owner_id = update.effective_user.id
    if is_quiz_followup(label):
        await start_quiz_for_chat(context, chat_id, owner_id)
        return

    async def send(out_text: str, reply_markup: Any = None) -> None:
        await context.bot.send_message(chat_id=chat_id, text=out_text, reply_markup=reply_markup)

    await smart_turn(context, chat_id, owner_id, label, send)


@owner_only
async def on_undo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    services = _services(context)
    parts = query.data.split(":")
    batch_id = parts[1]
    action = parts[2] if len(parts) > 2 else "open"
    batch = services.db.get_saved_batch(batch_id)
    if batch is None:
        await query.answer("این مورد قبلاً برگردونده شده.")
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        return
    items = batch["items"]
    followup_id = batch.get("followup_id")
    if action == "open":
        if len(items) <= 1:
            if items:
                _undo_item(services, items[0])
            services.db.delete_saved_batch(batch_id)
            await query.answer("برگردونده شد ↩️")
            await query.edit_message_reply_markup(reply_markup=_followups_only_keyboard(services, followup_id))
            return
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=undo_select_keyboard(batch_id, items))
        return
    if action == "cancel":
        await query.answer("لغو شد")
        await query.edit_message_reply_markup(reply_markup=_followups_only_keyboard(services, followup_id))
        return
    if action == "all":
        for item in items:
            _undo_item(services, item)
        services.db.delete_saved_batch(batch_id)
        await query.answer("همه برگردونده شد ↩️")
        await query.edit_message_reply_markup(reply_markup=_followups_only_keyboard(services, followup_id))
        return
    if action == "i":
        index = int(parts[3])
        if not (0 <= index < len(items)):
            await query.answer("این مورد قبلاً برگردونده شده.")
            return
        item = items.pop(index)
        _undo_item(services, item)
        if items:
            services.db.update_saved_batch_items(batch_id, items)
            await query.answer(f"«{item['word']}» برگردونده شد ↩️")
            await query.edit_message_reply_markup(reply_markup=undo_select_keyboard(batch_id, items))
        else:
            services.db.delete_saved_batch(batch_id)
            await query.answer(f"«{item['word']}» برگردونده شد ↩️")
            await query.edit_message_reply_markup(reply_markup=_followups_only_keyboard(services, followup_id))
        return
    await query.answer()


@owner_only
async def on_non_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None:
        return
    await update.message.reply_text("فقط پیام متنی پشتیبانی می‌شود؛ یک کلمه یا متن انگلیسی بفرست 🙏")


def register_handlers(app: Application) -> None:
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("delete", cmd_delete))
    app.add_handler(CommandHandler("export", cmd_export))
    app.add_handler(CommandHandler(["stats", "progress"], cmd_stats))
    app.add_handler(CommandHandler("quiz", cmd_quiz))
    app.add_handler(CommandHandler("schedule", cmd_schedule))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("mode", cmd_mode))
    app.add_handler(CommandHandler("memory", cmd_memory))
    app.add_handler(CallbackQueryHandler(on_mode, pattern=r"^m:"))
    app.add_handler(CallbackQueryHandler(on_memory, pattern=r"^mem:"))
    app.add_handler(CallbackQueryHandler(on_followup, pattern=r"^f:"))
    app.add_handler(CallbackQueryHandler(on_undo, pattern=r"^u:"))
    app.add_handler(CallbackQueryHandler(on_quiz_answer, pattern=r"^q:"))
    app.add_handler(CallbackQueryHandler(on_quiz_reveal, pattern=r"^v:"))
    app.add_handler(CallbackQueryHandler(on_quiz_self_grade, pattern=r"^g:"))
    app.add_handler(CallbackQueryHandler(on_quiz_override, pattern=r"^r:"))
    app.add_handler(CallbackQueryHandler(on_quiz_next, pattern=r"^n:"))
    app.add_handler(CallbackQueryHandler(on_list_page, pattern=r"^l:"))
    app.add_handler(CallbackQueryHandler(on_delete_confirm, pattern=r"^d:"))
    app.add_handler(CallbackQueryHandler(on_pending, pattern=r"^p:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & ~filters.TEXT & ~filters.COMMAND, on_non_text))
    app.add_handler(MessageHandler(filters.COMMAND, on_unknown_command))
