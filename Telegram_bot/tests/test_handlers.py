from __future__ import annotations

import asyncio
import os
import random
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from ai import AIError, AIResult, VocabItem
from config import Config, ConfigError, apply_proxy_env, format_hhmm, load_config, parse_hhmm
from db import Database
from fsrs_scheduler import make_scheduler
from handlers import (
    Services,
    cmd_cancel,
    cmd_delete,
    cmd_export,
    cmd_list,
    cmd_pause,
    cmd_quiz,
    cmd_resume,
    cmd_schedule,
    cmd_start,
    cmd_stats,
    on_delete_confirm,
    on_list_page,
    on_pending,
    on_quiz_answer,
    on_quiz_next,
    on_quiz_override,
    on_text,
    resolve_owner,
)
from quiz import QuizService
from scheduler import maybe_send_daily_quiz, schedule_daily_job

OWNER = 111
STRANGER = 222


class FakeUser:
    def __init__(self, user_id=OWNER, first_name="Yousof"):
        self.id = user_id
        self.first_name = first_name


class FakeChat:
    def __init__(self, chat_id=OWNER):
        self.id = chat_id


class FakeMessage:
    def __init__(self, text="", user_id=OWNER, chat_id=OWNER):
        self.text = text
        self.replies = []
        self.documents = []

    async def reply_text(self, text, reply_markup=None, **kwargs):
        self.replies.append({"text": text, "reply_markup": reply_markup})

    async def reply_document(self, document=None, filename=None, caption=None, **kwargs):
        self.documents.append({"data": document.read(), "filename": filename, "caption": caption})


class FakeCallbackQuery:
    def __init__(self, data, user_id=OWNER, chat_id=OWNER):
        self.data = data
        self.answers = []
        self.edits = []
        self.markup_edits = []
        self.message = FakeMessage(user_id=user_id, chat_id=chat_id)

    async def answer(self, text=None, show_alert=False):
        self.answers.append(text)

    async def edit_message_text(self, text, reply_markup=None, **kwargs):
        self.edits.append({"text": text, "reply_markup": reply_markup})

    async def edit_message_reply_markup(self, reply_markup=None, **kwargs):
        self.markup_edits.append(reply_markup)


class FakeUpdate:
    def __init__(self, user_id=OWNER, chat_id=OWNER, text=None, callback_query=None):
        self.effective_user = FakeUser(user_id)
        self.effective_chat = FakeChat(chat_id)
        self.message = FakeMessage(text or "", user_id, chat_id) if callback_query is None else None
        self.callback_query = callback_query


class FakeBot:
    def __init__(self):
        self.sent = []
        self.actions = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return FakeMessage(text)

    async def send_chat_action(self, chat_id, action=None, **kwargs):
        self.actions.append((chat_id, action))


class FakeJob:
    def __init__(self):
        self.removed = False

    def schedule_removal(self):
        self.removed = True


class FakeJobQueue:
    def __init__(self):
        self.jobs = []
        self.daily_calls = []

    def get_jobs_by_name(self, name):
        return [entry["job"] for entry in self.jobs if entry["name"] == name and not entry["job"].removed]

    def run_daily(self, callback, time, days=None, data=None, name=None, chat_id=None, user_id=None, job_kwargs=None):
        job = FakeJob()
        self.jobs.append({"name": name, "job": job})
        self.daily_calls.append({"callback": callback, "time": time, "name": name, "job_kwargs": job_kwargs})
        return job


class FakeApplication:
    def __init__(self, services):
        self.bot_data = {"services": services}
        self.job_queue = FakeJobQueue()
        self.bot = FakeBot()


class FakeContext:
    def __init__(self, application, args=None):
        self.application = application
        self.bot = application.bot
        self.args = args or []


class FakeAI:
    def __init__(self, result=None, error=None, agent_result=None, agent_error=None):
        self.result = result
        self.error = error
        self.agent_result = agent_result
        self.agent_error = agent_error
        self.calls = []
        self.agent_calls = []

    def analyze(self, text):
        self.calls.append(text)
        if self.error:
            raise self.error
        return self.result

    def agent_reply(self, text, *, memory_text="", vocab_context="", history=""):
        self.agent_calls.append(
            {
                "text": text,
                "memory_text": memory_text,
                "vocab_context": vocab_context,
                "history": history,
            }
        )
        if self.agent_error:
            raise self.agent_error
        if self.agent_result is None:
            raise AIError("no agent result configured")
        return self.agent_result


def _make_services(
    tmp_path,
    ai=None,
    owner_id=OWNER,
    quiz_size=10,
    daily_new_limit=10,
    agent_mode="classic",
    context_messages=16,
):
    config = Config(
        telegram_bot_token="test-token",
        gemini_api_key="test-key",
        owner_telegram_id=owner_id,
        tz="Asia/Tehran",
        db_path=tmp_path / "bot.db",
        quiz_size=quiz_size,
        daily_new_limit=daily_new_limit,
        agent_mode=agent_mode,
        context_messages=context_messages,
    )
    db = Database(config.db_path, tz=config.tz)
    fsrs = make_scheduler(0.9, enable_fuzzing=False)
    quiz_service = QuizService(
        db,
        fsrs,
        quiz_size=quiz_size,
        daily_new_limit=daily_new_limit,
        rng=random.Random(1),
    )
    services = Services(config=config, db=db, ai=ai or FakeAI(), fsrs=fsrs, quiz_service=quiz_service)
    application = FakeApplication(services)
    return services, application


# ---- owner restriction ----


def test_owner_claim_on_first_start_and_reject_others(tmp_path):
    services, application = _make_services(tmp_path, owner_id=None)
    context = FakeContext(application)

    start_update = FakeUpdate(user_id=OWNER, text="/start")
    import asyncio

    asyncio.run(cmd_start(start_update, context))
    assert services.db.get_setting("owner_id") == str(OWNER)
    assert "سلام" in start_update.message.replies[0]["text"]

    stranger_update = FakeUpdate(user_id=STRANGER, text="hello")
    asyncio.run(on_text(stranger_update, context))
    assert "خصوصی" in stranger_update.message.replies[0]["text"]
    assert services.ai.calls == []

    owner_update = FakeUpdate(user_id=OWNER, text="hello")
    services.ai.result = AIResult(kind="word", translation="سلام", items=[VocabItem("hello", "سلام")])
    asyncio.run(on_text(owner_update, context))
    assert services.ai.calls == ["hello"]


def test_env_owner_overrides_and_rejects_others(tmp_path):
    services, application = _make_services(tmp_path, owner_id=999)
    context = FakeContext(application)
    update = FakeUpdate(user_id=OWNER, text="/start")
    import asyncio

    asyncio.run(cmd_start(update, context))
    assert "خصوصی" in update.message.replies[0]["text"]
    assert services.db.get_setting("owner_id") is None


def test_resolve_owner_pure_logic(tmp_path):
    db = Database(tmp_path / "owner.db")
    try:
        assert resolve_owner(db, None, 111, is_start=False) == (False, None)
        assert resolve_owner(db, None, 111, is_start=True) == (True, 111)
        assert resolve_owner(db, None, 222, is_start=True) == (False, 111)
        assert resolve_owner(db, None, 111, is_start=False) == (True, 111)
        assert resolve_owner(db, 999, 111, is_start=True) == (False, 999)
        assert resolve_owner(db, 999, 999, is_start=False) == (True, 999)
    finally:
        db.close()


# ---- capture flow ----


def test_text_word_saved_and_deduped(tmp_path):
    import asyncio

    ai = FakeAI(
        result=AIResult(
            kind="word",
            translation="سیب",
            items=[VocabItem("apple", "سیب", "I ate an apple.", "noun", "/ˈæp.əl/")],
        )
    )
    services, application = _make_services(tmp_path, ai=ai)
    context = FakeContext(application)

    first = FakeUpdate(text="apple")
    asyncio.run(on_text(first, context))
    reply = first.message.replies[0]["text"]
    assert "apple" in reply
    assert "سیب" in reply
    assert "ذخیره شد" in reply
    assert services.db.count_words() == 1

    second = FakeUpdate(text="apple")
    asyncio.run(on_text(second, context))
    reply2 = second.message.replies[0]["text"]
    assert "به‌روزرسانی شد" in reply2
    assert services.db.count_words() == 1


def test_text_ai_error_is_graceful(tmp_path):
    import asyncio

    ai = FakeAI(error=AIError("boom"))
    services, application = _make_services(tmp_path, ai=ai)
    context = FakeContext(application)
    update = FakeUpdate(text="apple")
    asyncio.run(on_text(update, context))
    assert "خطا" in update.message.replies[0]["text"]
    assert services.db.count_words() == 0


def test_paragraph_selection_flow(tmp_path):
    import asyncio

    result = AIResult(
        kind="paragraph",
        translation="ترجمه متن",
        items=[
            VocabItem("every", "هر", "Every day."),
            VocabItem("morning", "صبح", "Good morning."),
            VocabItem("read", "خواندن", "I read a book."),
        ],
    )
    ai = FakeAI(result=result)
    services, application = _make_services(tmp_path, ai=ai)
    context = FakeContext(application)

    update = FakeUpdate(text="Every morning I read a book.")
    asyncio.run(on_text(update, context))
    reply = update.message.replies[0]
    assert "ترجمه متن" in reply["text"]
    assert len(services.pending_batches) == 1
    batch_id = next(iter(services.pending_batches))
    keyboard = reply["reply_markup"]
    assert keyboard is not None

    # Deselect item 1 ("morning").
    toggle = FakeCallbackQuery(f"p:{batch_id}:t:1")
    asyncio.run(on_pending(FakeUpdate(callback_query=toggle), context))
    assert 1 not in services.pending_batches[batch_id]["selected"]

    # Save selected items.
    save = FakeCallbackQuery(f"p:{batch_id}:s")
    asyncio.run(on_pending(FakeUpdate(callback_query=save), context))
    assert services.db.count_words() == 2
    assert services.db.get_word_by_key("every") is not None
    assert services.db.get_word_by_key("read") is not None
    assert services.db.get_word_by_key("morning") is None
    assert "2 واژه ذخیره شد" in save.edits[0]["text"]
    assert batch_id not in services.pending_batches


# ---- schedule config ----


def test_parse_and_format_hhmm():
    assert parse_hhmm("08:00") == (8, 0)
    assert parse_hhmm("8:05") == (8, 5)
    assert parse_hhmm("23:59") == (23, 59)
    assert format_hhmm(8, 5) == "08:05"
    for bad in ("24:00", "08:60", "8", "abc", ""):
        with pytest.raises(ValueError):
            parse_hhmm(bad)


def test_schedule_command_updates_setting_and_job(tmp_path):
    import asyncio

    services, application = _make_services(tmp_path)
    context = FakeContext(application, args=["09:30"])
    update = FakeUpdate(text="/schedule 09:30")
    asyncio.run(cmd_schedule(update, context))

    assert services.db.get_setting("quiz_time") == "09:30"
    assert "09:30" in update.message.replies[0]["text"]
    assert len(application.job_queue.daily_calls) == 1
    call = application.job_queue.daily_calls[0]
    assert call["time"].hour == 9
    assert call["time"].minute == 30
    assert call["time"].tzinfo == ZoneInfo("Asia/Tehran")
    assert call["job_kwargs"]["misfire_grace_time"] == 6 * 3600
    assert call["job_kwargs"]["coalesce"] is True

    bad_context = FakeContext(application, args=["25:00"])
    bad_update = FakeUpdate(text="/schedule 25:00")
    asyncio.run(cmd_schedule(bad_update, bad_context))
    assert services.db.get_setting("quiz_time") == "09:30"
    assert "❌" in bad_update.message.replies[0]["text"]


def test_pause_and_resume_commands(tmp_path):
    import asyncio

    services, application = _make_services(tmp_path)
    context = FakeContext(application)
    asyncio.run(cmd_pause(FakeUpdate(text="/pause"), context))
    assert services.db.get_setting("quiz_paused") == "1"
    asyncio.run(cmd_resume(FakeUpdate(text="/resume"), context))
    assert services.db.get_setting("quiz_paused") == "0"


def test_load_config_defaults_and_validation(tmp_path):
    env = {
        "TELEGRAM_BOT_TOKEN": "tok",
        "GEMINI_API_KEY": "key",
        "DB_PATH": str(tmp_path / "custom.db"),
    }
    config = load_config(env, load_dotenv_file=False)
    assert config.quiz_time == "08:00"
    assert config.tz == "Asia/Tehran"
    assert config.gemini_model == "gemini-3.8-flash"
    assert config.desired_retention == 0.9
    assert config.daily_new_limit == 10
    assert config.quiz_size == 10
    assert config.owner_telegram_id is None
    assert config.db_path == tmp_path / "custom.db"
    assert config.agent_mode == "smart"
    assert config.context_messages == 16

    with pytest.raises(ConfigError):
        load_config({"GEMINI_API_KEY": "key"}, load_dotenv_file=False)
    with pytest.raises(ConfigError):
        load_config({"TELEGRAM_BOT_TOKEN": "tok"}, load_dotenv_file=False)
    with pytest.raises(ConfigError):
        load_config({**env, "QUIZ_TIME": "99:99"}, load_dotenv_file=False)
    with pytest.raises(ConfigError):
        load_config({**env, "DESIRED_RETENTION": "1.5"}, load_dotenv_file=False)
    with pytest.raises(ConfigError):
        load_config({**env, "OWNER_TELEGRAM_ID": "abc"}, load_dotenv_file=False)
    with pytest.raises(ConfigError):
        load_config({**env, "AGENT_MODE": "turbo"}, load_dotenv_file=False)
    with pytest.raises(ConfigError):
        load_config({**env, "CONTEXT_MESSAGES": "abc"}, load_dotenv_file=False)
    with pytest.raises(ConfigError):
        load_config({**env, "CONTEXT_MESSAGES": "51"}, load_dotenv_file=False)

    custom = load_config(
        {
            **env,
            "OWNER_TELEGRAM_ID": "12345",
            "QUIZ_TIME": "7:05",
            "TZ": "UTC",
            "GEMINI_MODEL": "gemini-3.6-flash",
            "DESIRED_RETENTION": "0.85",
            "DAILY_NEW_LIMIT": "4",
            "QUIZ_SIZE": "6",
            "AGENT_MODE": "classic",
            "CONTEXT_MESSAGES": "8",
        },
        load_dotenv_file=False,
    )
    assert custom.owner_telegram_id == 12345
    assert custom.quiz_time == "07:05"
    assert custom.tz == "UTC"
    assert custom.gemini_model == "gemini-3.6-flash"
    assert custom.desired_retention == 0.85
    assert custom.daily_new_limit == 4
    assert custom.quiz_size == 6
    assert custom.agent_mode == "classic"
    assert custom.context_messages == 8


# ---- quiz handlers ----


def test_quiz_handler_flow_with_override_and_summary(tmp_path):
    import asyncio

    services, application = _make_services(tmp_path, quiz_size=2)
    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    services.db.add_or_update_word("apple", "سیب", "I ate an apple.", now=now)
    services.db.add_or_update_word("banana", "موز", "A yellow banana.", now=now + timedelta(seconds=1))
    context = FakeContext(application)

    asyncio.run(cmd_quiz(FakeUpdate(text="/quiz"), context))
    assert len(application.bot.sent) == 1
    question_msg = application.bot.sent[0]
    assert "سؤال 1 از 2" in question_msg["text"]
    keyboard = question_msg["reply_markup"]
    callback_data = keyboard.inline_keyboard[0][0].callback_data
    _, sid, qi, oi = callback_data.split(":")

    # Answer the first question correctly.
    answer_query = FakeCallbackQuery(callback_data)
    asyncio.run(on_quiz_answer(FakeUpdate(callback_query=answer_query), context))
    assert len(answer_query.edits) == 1
    result_text = answer_query.edits[0]["text"]
    assert "درست" in result_text
    assert "مرور بعدی" in result_text
    override_kb = answer_query.edits[0]["reply_markup"]
    rating_buttons = [b.callback_data for b in override_kb.inline_keyboard[0]]
    assert rating_buttons == [f"r:{sid}:0:{value}" for value in (1, 2, 3, 4)]
    next_button = override_kb.inline_keyboard[1][0]
    assert next_button.callback_data == f"n:{sid}:0"

    # Override to Hard.
    override_query = FakeCallbackQuery(f"r:{sid}:0:2")
    asyncio.run(on_quiz_override(FakeUpdate(callback_query=override_query), context))
    assert "Hard" in override_query.edits[0]["text"]
    assert "دستی" in override_query.edits[0]["text"]
    logs = services.db.conn.execute("SELECT rating FROM review_log").fetchall()
    assert [row["rating"] for row in logs] == [2]

    # Move to the second question.
    next_query = FakeCallbackQuery(f"n:{sid}:0")
    asyncio.run(on_quiz_next(FakeUpdate(callback_query=next_query), context))
    assert len(application.bot.sent) == 2
    second_msg = application.bot.sent[1]
    assert "سؤال 2 از 2" in second_msg["text"]
    second_callback = second_msg["reply_markup"].inline_keyboard[0][0].callback_data
    _, sid2, qi2, oi2 = second_callback.split(":")
    assert sid2 == sid and qi2 == "1"

    # Answer the second question (any option) and finish.
    answer2 = FakeCallbackQuery(second_callback)
    asyncio.run(on_quiz_answer(FakeUpdate(callback_query=answer2), context))
    finish_query = FakeCallbackQuery(f"n:{sid}:1")
    asyncio.run(on_quiz_next(FakeUpdate(callback_query=finish_query), context))
    assert len(application.bot.sent) == 3
    summary_text = application.bot.sent[2]["text"]
    assert "آزمون تمام شد" in summary_text
    assert "استریک" in summary_text
    assert "فردا" in summary_text


# ---- manage commands ----


def test_stats_command(tmp_path):
    import asyncio

    services, application = _make_services(tmp_path)
    context = FakeContext(application)
    update = FakeUpdate(text="/stats")
    asyncio.run(cmd_stats(update, context))
    assert "پیشرفت واژگان" in update.message.replies[0]["text"]


def test_list_command_and_pagination(tmp_path):
    import asyncio

    services, application = _make_services(tmp_path)
    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    for index in range(10):
        services.db.add_or_update_word(f"word{index}", f"معنی{index}", now=now + timedelta(seconds=index))
    context = FakeContext(application)
    update = FakeUpdate(text="/list")
    asyncio.run(cmd_list(update, context))
    reply = update.message.replies[0]
    assert "صفحه 1 از 2" in reply["text"]
    assert reply["reply_markup"] is not None

    page_query = FakeCallbackQuery("l:2")
    asyncio.run(on_list_page(FakeUpdate(callback_query=page_query), context))
    assert "صفحه 2 از 2" in page_query.edits[0]["text"]


def test_delete_command_with_confirmation(tmp_path):
    import asyncio

    services, application = _make_services(tmp_path)
    word_id, _ = services.db.add_or_update_word("apple", "سیب")
    context = FakeContext(application, args=["apple"])
    update = FakeUpdate(text="/delete apple")
    asyncio.run(cmd_delete(update, context))
    reply = update.message.replies[0]
    assert "apple" in reply["text"]
    confirm_data = reply["reply_markup"].inline_keyboard[0][0].callback_data
    assert confirm_data == f"d:{word_id}:1"

    confirm_query = FakeCallbackQuery(confirm_data)
    asyncio.run(on_delete_confirm(FakeUpdate(callback_query=confirm_query), context))
    assert services.db.get_word(word_id) is None
    assert "حذف شد" in confirm_query.edits[0]["text"]


def test_export_csv_and_json(tmp_path):
    import asyncio

    services, application = _make_services(tmp_path)
    services.db.add_or_update_word("apple", "سیب", "I ate an apple.")
    context = FakeContext(application)

    csv_update = FakeUpdate(text="/export")
    asyncio.run(cmd_export(csv_update, context))
    doc = csv_update.message.documents[0]
    assert doc["filename"].endswith(".csv")
    text = doc["data"].decode("utf-8-sig")
    assert "apple" in text and "سیب" in text

    json_update = FakeUpdate(text="/export json")
    asyncio.run(cmd_export(json_update, FakeContext(application, args=["json"])))
    json_doc = json_update.message.documents[0]
    assert json_doc["filename"].endswith(".json")
    assert "apple" in json_doc["data"].decode("utf-8")


def test_cancel_command(tmp_path):
    import asyncio

    services, application = _make_services(tmp_path)
    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    services.db.add_or_update_word("apple", "سیب", now=now)
    context = FakeContext(application)
    asyncio.run(cmd_quiz(FakeUpdate(text="/quiz"), context))
    assert services.db.get_active_quiz_session(OWNER) is not None
    update = FakeUpdate(text="/cancel")
    asyncio.run(cmd_cancel(update, context))
    assert services.db.get_active_quiz_session(OWNER) is None
    assert "لغو" in update.message.replies[0]["text"]


# ---- daily scheduler ----


def test_schedule_daily_job_reschedules(tmp_path):
    services, application = _make_services(tmp_path)
    schedule_daily_job(application, services)
    assert len(application.job_queue.daily_calls) == 1
    schedule_daily_job(application, services)
    assert application.job_queue.jobs[0]["job"].removed is True
    assert len(application.job_queue.daily_calls) == 2
    assert application.job_queue.daily_calls[1]["time"].hour == 8
    assert application.job_queue.daily_calls[1]["time"].minute == 0


def test_daily_quiz_catch_up_and_no_duplicates(tmp_path, monkeypatch):
    import asyncio

    import scheduler as scheduler_module

    services, application = _make_services(tmp_path)
    services.db.set_setting("quiz_time", "08:00")

    early = datetime(2026, 12, 26, 4, 0, tzinfo=timezone.utc)  # 07:30 Tehran
    monkeypatch.setattr(scheduler_module, "utcnow", lambda: early)
    assert asyncio.run(maybe_send_daily_quiz(application, services, catch_up=True)) is False
    assert application.bot.sent == []

    now = datetime(2026, 12, 26, 5, 0, tzinfo=timezone.utc)  # 08:30 Tehran
    services.db.add_or_update_word("apple", "سیب", now=now - timedelta(days=1))
    monkeypatch.setattr(scheduler_module, "utcnow", lambda: now)
    assert asyncio.run(maybe_send_daily_quiz(application, services, catch_up=True)) is True
    assert len(application.bot.sent) == 1
    assert "آزمون روزانه" in application.bot.sent[0]["text"]
    assert services.db.get_setting("last_quiz_date") == "2026-12-26"

    assert asyncio.run(maybe_send_daily_quiz(application, services, catch_up=True)) is False
    assert len(application.bot.sent) == 1


def test_daily_quiz_respects_pause_and_empty_store(tmp_path, monkeypatch):
    import asyncio

    import scheduler as scheduler_module

    services, application = _make_services(tmp_path)
    now = datetime(2026, 12, 26, 5, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(scheduler_module, "utcnow", lambda: now)

    services.db.set_setting("quiz_paused", "1")
    assert asyncio.run(maybe_send_daily_quiz(application, services, catch_up=True)) is False
    assert application.bot.sent == []

    services.db.set_setting("quiz_paused", "0")
    assert asyncio.run(maybe_send_daily_quiz(application, services, catch_up=True)) is True
    assert len(application.bot.sent) == 1
    assert "کلمه‌ای برای مرور نداری" in application.bot.sent[0]["text"]


# ---- timeout and proxy config ----


def test_load_config_timeout_and_proxy(tmp_path):
    env = {
        "TELEGRAM_BOT_TOKEN": "tok",
        "GEMINI_API_KEY": "key",
        "DB_PATH": str(tmp_path / "custom.db"),
    }
    config = load_config(env, load_dotenv_file=False)
    assert config.gemini_timeout_seconds == 30.0
    assert config.proxy_env == {}

    with_proxy = load_config(
        {
            **env,
            "GEMINI_TIMEOUT_SECONDS": "12.5",
            "HTTPS_PROXY": "http://127.0.0.1:7890",
            "HTTP_PROXY": "http://127.0.0.1:7891",
            "ALL_PROXY": "socks5://127.0.0.1:7892",
        },
        load_dotenv_file=False,
    )
    assert with_proxy.gemini_timeout_seconds == 12.5
    assert with_proxy.proxy_env == {
        "HTTPS_PROXY": "http://127.0.0.1:7890",
        "HTTP_PROXY": "http://127.0.0.1:7891",
        "ALL_PROXY": "socks5://127.0.0.1:7892",
    }

    lowercase = load_config({**env, "https_proxy": "http://127.0.0.1:9999"}, load_dotenv_file=False)
    assert lowercase.proxy_env == {"HTTPS_PROXY": "http://127.0.0.1:9999"}

    for bad in ("abc", "0", "-5", "601"):
        with pytest.raises(ConfigError):
            load_config({**env, "GEMINI_TIMEOUT_SECONDS": bad}, load_dotenv_file=False)


def test_apply_proxy_env_exports_into_environ(tmp_path):
    env = {
        "TELEGRAM_BOT_TOKEN": "tok",
        "GEMINI_API_KEY": "key",
        "HTTPS_PROXY": "http://127.0.0.1:7890",
        "ALL_PROXY": "socks5://127.0.0.1:7892",
    }
    config = load_config(env, load_dotenv_file=False)
    target = {}
    applied = apply_proxy_env(config, target)
    assert applied == ["HTTPS_PROXY", "ALL_PROXY"]
    assert target == {
        "HTTPS_PROXY": "http://127.0.0.1:7890",
        "ALL_PROXY": "socks5://127.0.0.1:7892",
    }


def test_build_application_exports_proxy_env(tmp_path, monkeypatch):
    from bot import build_application

    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    config = Config(
        telegram_bot_token="123456:ABCDEF",
        gemini_api_key="test-key",
        db_path=tmp_path / "bot.db",
        proxy_env={"HTTPS_PROXY": "http://127.0.0.1:7890"},
    )
    build_application(config, ai=FakeAI())
    assert os.environ["HTTPS_PROXY"] == "http://127.0.0.1:7890"


# ---- concurrent update handling ----


def test_build_application_enables_bounded_concurrent_updates(tmp_path):
    from bot import build_application

    config = Config(
        telegram_bot_token="123456:ABCDEF",
        gemini_api_key="test-key",
        db_path=tmp_path / "bot.db",
    )
    app = build_application(config, ai=FakeAI())
    assert app.concurrent_updates == 20


def test_concurrent_double_tap_quiz_answer_grades_once(tmp_path):
    services, application = _make_services(tmp_path, quiz_size=1)
    services.db.add_or_update_word("apple", "سیب")
    services.db.add_or_update_word("banana", "موز")
    context = FakeContext(application)

    asyncio.run(cmd_quiz(FakeUpdate(text="/quiz"), context))
    callback_data = application.bot.sent[0]["reply_markup"].inline_keyboard[0][0].callback_data

    query_a = FakeCallbackQuery(callback_data)
    query_b = FakeCallbackQuery(callback_data)

    async def double_tap() -> None:
        await asyncio.gather(
            on_quiz_answer(FakeUpdate(callback_query=query_a), context),
            on_quiz_answer(FakeUpdate(callback_query=query_b), context),
        )

    asyncio.run(double_tap())

    logs = services.db.conn.execute("SELECT rating FROM review_log").fetchall()
    assert len(logs) == 1
    answered = [q for q in (query_a, query_b) if q.edits]
    rejected = [
        q
        for q in (query_a, query_b)
        if any("قبلاً پاسخ داده شده" in answer for answer in q.answers)
    ]
    assert len(answered) == 1
    assert len(rejected) == 1
    session = services.db.get_quiz_session(callback_data.split(":")[1])
    assert list(session["answers"].keys()) == ["0"]


def test_concurrent_quiz_commands_share_one_active_session(tmp_path):
    services, application = _make_services(tmp_path, quiz_size=2)
    services.db.add_or_update_word("apple", "سیب")
    services.db.add_or_update_word("banana", "موز")
    context = FakeContext(application)

    async def two_quizzes() -> None:
        await asyncio.gather(
            cmd_quiz(FakeUpdate(text="/quiz"), context),
            cmd_quiz(FakeUpdate(text="/quiz"), context),
        )

    asyncio.run(two_quizzes())

    assert len(application.bot.sent) == 2
    sessions = services.db.conn.execute(
        "SELECT id FROM quiz_sessions WHERE status = 'active'"
    ).fetchall()
    assert len(sessions) == 1
    sids = {
        msg["reply_markup"].inline_keyboard[0][0].callback_data.split(":")[1]
        for msg in application.bot.sent
    }
    assert sids == {sessions[0]["id"]}


def test_concurrent_duplicate_text_saves_one_row_and_replies_twice(tmp_path):
    class SlowWordAI:
        def __init__(self):
            self.calls = 0

        def analyze(self, text):
            self.calls += 1
            time.sleep(0.05)
            return AIResult(
                kind="word",
                translation="سیب",
                items=[VocabItem(word="apple", meaning="سیب")],
            )

    services, application = _make_services(tmp_path, ai=SlowWordAI(), agent_mode="classic")
    context = FakeContext(application)
    update_a = FakeUpdate(text="apple")
    update_b = FakeUpdate(text="apple")

    async def two_messages() -> None:
        await asyncio.gather(on_text(update_a, context), on_text(update_b, context))

    asyncio.run(two_messages())

    rows = services.db.conn.execute("SELECT word, meaning FROM words").fetchall()
    assert [(row["word"], row["meaning"]) for row in rows] == [("apple", "سیب")]
    assert len(update_a.message.replies) == 1
    assert len(update_b.message.replies) == 1
