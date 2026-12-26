from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from ai import (
    AIError,
    AIResult,
    AgentResult,
    AgentSaveItem,
    VocabItem,
    VocabularyAI,
    build_agent_prompt,
    parse_agent_response,
)
from db import Database
from fsrs_scheduler import Rating, grade_word, make_scheduler
from handlers import (
    cmd_memory,
    cmd_mode,
    get_mode,
    on_followup,
    on_memory,
    on_mode,
    on_text,
    on_undo,
)
from memory import (
    MAX_ACTIVE_NOTES,
    add_or_merge_memory_note,
    build_vocab_context,
    enforce_memory_cap,
    format_memory_for_prompt,
    format_vocab_context,
    notes_similar,
    process_memory_updates,
)
from test_handlers import OWNER, FakeAI, FakeCallbackQuery, FakeContext, FakeUpdate, _make_services

NOW = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)


# ---- long-term memory notes ----


def test_memory_add_merge_and_similarity(tmp_path):
    path = tmp_path / "mem.db"
    db = Database(path)
    try:
        id1, status1 = add_or_merge_memory_note(db, "همیشه مثال کوتاه بخواد", now=NOW)
        assert status1 == "added"
        id2, status2 = add_or_merge_memory_note(db, "همیشه مثال کوتاه می‌خواد", now=NOW + timedelta(minutes=1))
        assert status2 == "updated"
        assert id2 == id1
        assert db.count_active_memory_notes() == 1
        assert db.get_memory_note(id1)["note"] == "همیشه مثال کوتاه می‌خواد"

        id3, status3 = add_or_merge_memory_note(db, "کاربر سطح B1 است", now=NOW + timedelta(minutes=2))
        assert status3 == "added"
        assert id3 != id1
        assert db.count_active_memory_notes() == 2

        assert notes_similar("user likes short examples", "user likes short example sentences")
        assert not notes_similar("user likes short examples", "user is preparing for IELTS")
    finally:
        db.close()

    reopened = Database(path)
    try:
        assert reopened.count_active_memory_notes() == 2
        assert reopened.get_memory_note(id1)["note"] == "همیشه مثال کوتاه می‌خواد"
    finally:
        reopened.close()


def test_memory_cap_20_active_notes(tmp_path):
    db = Database(tmp_path / "mem.db")
    try:
        for index in range(25):
            db.insert_memory_note(f"یادداشت شماره {index} درباره موضوع {index}", now=NOW + timedelta(seconds=index))
        assert db.count_active_memory_notes() == 25
        evicted = enforce_memory_cap(db, now=NOW + timedelta(minutes=1))
        assert len(evicted) == 5
        assert db.count_active_memory_notes() == MAX_ACTIVE_NOTES == 20
        active_ids = [note["id"] for note in db.list_memory_notes(active_only=True)]
        assert active_ids == list(range(6, 26))
    finally:
        db.close()


def test_process_memory_updates_forget_and_remember(tmp_path):
    db = Database(tmp_path / "mem.db")
    try:
        n1, _ = add_or_merge_memory_note(db, "کاربر سطح B1 است", now=NOW)
        n2, _ = add_or_merge_memory_note(db, "به فیلم و سریال علاقه دارد", now=NOW)
        result = process_memory_updates(
            db,
            remember=[
                "همیشه مثال کوتاه می‌خواد",
                "درباره IELTS می‌خواند",
                "کلمات رسمی را دوست دارد",
                "یادداشت چهارم اضافه",
            ],
            forget=[n2, 9999, "bad"],
            now=NOW + timedelta(minutes=1),
        )
        assert result["forgotten"] == [n2]
        assert len(result["added"]) == 3
        assert db.get_memory_note(n2)["active"] == 0
        assert db.count_active_memory_notes() == 4

        result2 = process_memory_updates(db, remember=["کاربر سطح B1 است"], forget=[n1], now=NOW + timedelta(minutes=2))
        assert result2["forgotten"] == [n1]
        assert db.get_memory_note(n1)["active"] == 0
        assert db.count_active_memory_notes() == 4
    finally:
        db.close()


def test_format_memory_for_prompt_caps_length(tmp_path):
    db = Database(tmp_path / "mem.db")
    try:
        for index in range(20):
            db.insert_memory_note(f"یادداشت بلند شماره {index} " + "توضیح " * 10, now=NOW + timedelta(seconds=index))
        text = format_memory_for_prompt(db)
        assert len(text) <= 600
        assert text.startswith("- #1:")
        assert "#2:" in text
    finally:
        db.close()


# ---- vocab context and conversation window ----


def test_vocab_context_recent_and_due(tmp_path):
    db = Database(tmp_path / "ctx.db")
    try:
        base = NOW - timedelta(days=40)
        for index in range(35):
            db.add_or_update_word(f"word{index}", f"معنی{index}", now=base + timedelta(minutes=index))
        for index in range(12):
            word_id, _ = db.add_or_update_word(f"due{index}", f"سررسید{index}", now=base + timedelta(minutes=100 + index))
            db.update_word_fsrs(
                word_id,
                {
                    "state": "review",
                    "stability": 3.0,
                    "difficulty": 5.0,
                    "due": (NOW - timedelta(hours=12 - index)).isoformat(timespec="seconds"),
                    "reps": 1,
                    "last_review": (NOW - timedelta(days=3)).isoformat(timespec="seconds"),
                },
            )
        future_id, _ = db.add_or_update_word("future", "آینده", now=NOW)
        db.update_word_fsrs(
            future_id,
            {
                "state": "review",
                "stability": 3.0,
                "difficulty": 5.0,
                "due": (NOW + timedelta(days=2)).isoformat(timespec="seconds"),
                "reps": 1,
                "last_review": NOW.isoformat(timespec="seconds"),
            },
        )
        db.add_or_update_word("newbie", "تازه", now=NOW + timedelta(seconds=1))

        context = build_vocab_context(db, now=NOW)
        assert len(context["recent"]) == 30
        recent_words = [word["display_word"] for word in context["recent"]]
        assert "word0" not in recent_words
        assert "word34" in recent_words
        assert len(context["due"]) == 10
        due_words = [word["display_word"] for word in context["due"]]
        assert due_words == [f"due{index}" for index in range(10)]
        assert "future" not in due_words
        assert "newbie" not in due_words

        text = format_vocab_context(context)
        assert "Recent saved words" in text
        assert "Words due for review now" in text
        assert "due0" in text
    finally:
        db.close()


def test_conversation_window_16_and_trim(tmp_path):
    db = Database(tmp_path / "conv.db")
    try:
        for index in range(40):
            role = "user" if index % 2 == 0 else "assistant"
            db.add_conversation_message(111, role, f"msg {index}", now=NOW + timedelta(seconds=index))
        history = db.get_recent_exchanges(111, 16)
        assert len(history) == 32
        assert history[0]["content"] == "msg 8"
        assert history[-1]["content"] == "msg 39"

        removed = db.trim_conversation(111, 32)
        assert removed == 8
        assert len(db.get_recent_messages(111, 100)) == 32
        assert db.get_recent_messages(111, 1)[0]["content"] == "msg 39"

        db.add_conversation_message(222, "user", "other", now=NOW)
        assert len(db.get_recent_messages(222, 10)) == 1
    finally:
        db.close()


# ---- agentic JSON parsing ----


def _agent_json(**overrides):
    data = {
        "reply": "سلام! apple یعنی سیب 🍎 دوست داری یه مثال دیگه بگم؟",
        "save": [
            {
                "word": "apple",
                "meaning_fa": "سیب",
                "example_en": "I ate an apple.",
                "reason": "کلمه پرکاربرد",
            }
        ],
        "followups": ["مثال بیشتر", "مترادف و متضاد"],
        "remember": ["کاربر سطح A2 است"],
        "forget": [],
        "quiz_request": False,
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False)


def test_parse_agent_response_valid_and_defaults():
    result = parse_agent_response(_agent_json(), "apple")
    assert result.reply.startswith("سلام!")
    assert len(result.save) == 1
    assert result.save[0].word == "apple"
    assert result.save[0].meaning_fa == "سیب"
    assert result.save[0].example_en == "I ate an apple."
    assert result.save[0].reason == "کلمه پرکاربرد"
    assert result.followups == ["مثال بیشتر", "مترادف و متضاد"]
    assert result.remember == ["کاربر سطح A2 است"]
    assert result.forget == []
    assert result.quiz_request is False

    minimal = parse_agent_response('```json\n{"reply": "سلام"}\n```', "hi")
    assert minimal.reply == "سلام"
    assert minimal.save == []
    assert minimal.followups == []
    assert minimal.remember == []
    assert minimal.forget == []
    assert minimal.quiz_request is False

    with pytest.raises(ValueError):
        parse_agent_response('{"save": []}', "hi")
    with pytest.raises(ValueError):
        parse_agent_response("not json", "hi")


def test_parse_agent_response_caps_and_filters():
    words = [f"word{index}" for index in range(10)]
    user_text = " ".join(words) + " apple"
    save = [{"word": "apple", "meaning_fa": "سیب"}]
    save += [{"word": word, "meaning_fa": f"معنی {word}"} for word in words]
    save.append({"word": "injected", "meaning_fa": "تزریقی"})
    data = {
        "reply": "این جمله را ببین: apple و banana.",
        "save": save,
        "followups": ["a", "b", "c", "d", "e"],
        "remember": ["n1", "n2", "n3", "n4"],
        "forget": [1, "2", "bad", -3, 0, 3],
    }
    result = parse_agent_response(json.dumps(data, ensure_ascii=False), user_text)
    assert len(result.save) == 8
    saved_words = [item.word for item in result.save]
    assert "injected" not in saved_words
    assert "apple" in saved_words
    assert "word0" in saved_words
    assert "word7" not in saved_words
    assert result.followups == ["a", "b", "c"]
    assert result.remember == ["n1", "n2", "n3"]
    assert result.forget == [1, 2, 3]

    data2 = {"reply": "کلمه banana یعنی موز.", "save": [{"word": "banana", "meaning_fa": "موز"}]}
    result2 = parse_agent_response(json.dumps(data2, ensure_ascii=False), "یه میوه زرد")
    assert [item.word for item in result2.save] == ["banana"]


def test_build_agent_prompt_contains_sections():
    prompt = build_agent_prompt(
        "hello",
        memory_text="- #1: note",
        vocab_context="Recent saved words:\n- hi — سلام",
        history="User: hi",
    )
    assert "Current user message" in prompt
    assert "<<<\nhello\n>>>" in prompt
    assert "- #1: note" in prompt
    assert "Recent saved words" in prompt
    assert "User: hi" in prompt
    assert "remember" in prompt and "followups" in prompt and "quiz_request" in prompt


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    def generate(self, prompt):
        self.prompts.append(prompt)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_agent_reply_single_call_and_logging(caplog):
    client = FakeClient([_agent_json()])
    ai = VocabularyAI(client)
    with caplog.at_level(logging.INFO, logger="ai"):
        result = ai.agent_reply(
            "apple",
            memory_text="- #1: کاربر سطح A2 است",
            vocab_context="Recent saved words:\n- apple — سیب",
            history="User: hi\nAssistant: سلام",
        )
    assert result.reply.startswith("سلام!")
    assert len(client.prompts) == 1
    prompt = client.prompts[0]
    assert "apple" in prompt
    assert "#1: کاربر سطح A2 است" in prompt
    assert "Recent saved words" in prompt
    assert "User: hi" in prompt
    assert any("Gemini call ok in" in record.getMessage() for record in caplog.records)

    bad_client = FakeClient(["not json"])
    bad_ai = VocabularyAI(bad_client)
    with caplog.at_level(logging.INFO, logger="ai"):
        with pytest.raises(AIError):
            bad_ai.agent_reply("apple")
    assert len(bad_client.prompts) == 1
    assert any("Gemini call failed in" in record.getMessage() for record in caplog.records)


# ---- smart mode handlers ----


def test_smart_mode_auto_save_and_undo(tmp_path):
    agent_result = AgentResult(
        reply="سلام! apple یعنی سیب 🍎 دوست داری یه مثال دیگه بگم؟",
        save=[AgentSaveItem("apple", "سیب", "I ate an apple.", "کلمه پرکاربرد")],
        followups=["مثال بیشتر"],
        remember=["کاربر سطح A2 است"],
    )
    ai = FakeAI(agent_result=agent_result)
    services, application = _make_services(tmp_path, ai=ai, agent_mode="smart")
    context = FakeContext(application)
    update = FakeUpdate(text="I ate an apple")
    asyncio.run(on_text(update, context))

    reply = update.message.replies[0]
    assert "سلام!" in reply["text"]
    assert "ذخیره شد: apple — سیب" in reply["text"]
    assert services.db.count_words() == 1
    assert services.db.get_word_by_key("apple")["meaning"] == "سیب"
    assert services.db.count_active_memory_notes() == 1
    assert len(services.db.get_recent_exchanges(OWNER, 16)) == 2

    keyboard = reply["reply_markup"]
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert any(callback.startswith("f:") for callback in callbacks)
    undo_callback = [callback for callback in callbacks if callback.startswith("u:")][0]
    batch_id = undo_callback.split(":")[1]
    assert services.db.get_saved_batch(batch_id) is not None

    undo_query = FakeCallbackQuery(undo_callback)
    asyncio.run(on_undo(FakeUpdate(callback_query=undo_query), context))
    assert services.db.count_words() == 0
    assert services.db.get_saved_batch(batch_id) is None
    assert "برگردونده شد" in undo_query.answers[0]
    remaining = [button.callback_data for row in undo_query.markup_edits[-1].inline_keyboard for button in row]
    assert all(callback.startswith("f:") for callback in remaining)


def test_smart_mode_undo_restores_updated_word_fsrs_state(tmp_path):
    services, application = _make_services(tmp_path, ai=FakeAI(), agent_mode="smart")
    scheduler = make_scheduler(0.9, enable_fuzzing=False)
    word_id, _ = services.db.add_or_update_word("apple", "سیب قدیمی", "old example", now=NOW)
    grade_word(services.db, word_id, Rating.Good, scheduler, now=NOW)
    grade_word(services.db, word_id, Rating.Good, scheduler, now=NOW + timedelta(minutes=10))
    before = services.db.get_word(word_id)
    assert before["state"] == "review"
    assert before["reps"] == 2

    services.ai = FakeAI(
        agent_result=AgentResult(
            reply="apple یعنی سیب!",
            save=[AgentSaveItem("apple", "سیب جدید", "I ate an apple.")],
        )
    )
    context = FakeContext(application)
    update = FakeUpdate(text="apple")
    asyncio.run(on_text(update, context))
    after_save = services.db.get_word(word_id)
    assert after_save["meaning"] == "سیب جدید"
    assert after_save["state"] == "review"
    assert after_save["reps"] == 2
    assert services.db.count_words() == 1

    batch_id = services.db.conn.execute("SELECT id FROM saved_batches").fetchone()["id"]
    undo_query = FakeCallbackQuery(f"u:{batch_id}:open")
    asyncio.run(on_undo(FakeUpdate(callback_query=undo_query), context))
    restored = services.db.get_word(word_id)
    for field in (
        "meaning",
        "example",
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
    ):
        assert restored[field] == before[field], field
    assert services.db.count_words() == 1


def test_smart_mode_multi_item_undo_selection(tmp_path):
    ai = FakeAI(
        agent_result=AgentResult(
            reply="دو کلمه قشنگ: apple و banana.",
            save=[AgentSaveItem("apple", "سیب"), AgentSaveItem("banana", "موز")],
        )
    )
    services, application = _make_services(tmp_path, ai=ai, agent_mode="smart")
    context = FakeContext(application)
    update = FakeUpdate(text="apple and banana")
    asyncio.run(on_text(update, context))
    assert services.db.count_words() == 2
    batch_id = services.db.conn.execute("SELECT id FROM saved_batches").fetchone()["id"]

    open_query = FakeCallbackQuery(f"u:{batch_id}:open")
    asyncio.run(on_undo(FakeUpdate(callback_query=open_query), context))
    select_keyboard = open_query.markup_edits[-1]
    callbacks = [button.callback_data for row in select_keyboard.inline_keyboard for button in row]
    assert f"u:{batch_id}:i:0" in callbacks
    assert f"u:{batch_id}:i:1" in callbacks
    assert f"u:{batch_id}:all" in callbacks
    assert f"u:{batch_id}:cancel" in callbacks

    undo_one = FakeCallbackQuery(f"u:{batch_id}:i:0")
    asyncio.run(on_undo(FakeUpdate(callback_query=undo_one), context))
    assert services.db.get_word_by_key("apple") is None
    assert services.db.get_word_by_key("banana") is not None
    batch = services.db.get_saved_batch(batch_id)
    assert len(batch["items"]) == 1

    undo_all = FakeCallbackQuery(f"u:{batch_id}:all")
    asyncio.run(on_undo(FakeUpdate(callback_query=undo_all), context))
    assert services.db.count_words() == 0
    assert services.db.get_saved_batch(batch_id) is None


def test_smart_mode_fallback_to_classic_on_agent_failure(tmp_path):
    ai = FakeAI(
        agent_error=AIError("bad json"),
        result=AIResult(
            kind="word",
            translation="سیب",
            items=[VocabItem("apple", "سیب", "I ate an apple.")],
        ),
    )
    services, application = _make_services(tmp_path, ai=ai, agent_mode="smart")
    context = FakeContext(application)
    update = FakeUpdate(text="apple")
    asyncio.run(on_text(update, context))
    assert len(ai.agent_calls) == 1
    assert len(ai.calls) == 1
    reply = update.message.replies[0]["text"]
    assert "apple" in reply and "سیب" in reply and "ذخیره شد" in reply
    assert services.db.count_words() == 1
    history = services.db.get_recent_exchanges(OWNER, 16)
    assert [message["role"] for message in history] == ["user", "assistant"]


def test_mode_toggle_persistence(tmp_path):
    services, application = _make_services(tmp_path, agent_mode="smart")
    context = FakeContext(application)
    assert get_mode(services) == "smart"

    update = FakeUpdate(text="/mode")
    asyncio.run(cmd_mode(update, context))
    reply = update.message.replies[0]
    assert "حالت هوشمند" in reply["text"]
    callbacks = [button.callback_data for row in reply["reply_markup"].inline_keyboard for button in row]
    assert callbacks == ["m:smart", "m:classic"]

    to_classic = FakeCallbackQuery("m:classic")
    asyncio.run(on_mode(FakeUpdate(callback_query=to_classic), context))
    assert services.db.get_setting("mode") == "classic"
    assert get_mode(services) == "classic"
    assert "حالت ساده" in to_classic.edits[0]["text"]

    ai = FakeAI(result=AIResult(kind="word", translation="سیب", items=[VocabItem("apple", "سیب")]))
    services.ai = ai
    asyncio.run(on_text(FakeUpdate(text="apple"), context))
    assert ai.calls == ["apple"]
    assert ai.agent_calls == []

    to_smart = FakeCallbackQuery("m:smart")
    asyncio.run(on_mode(FakeUpdate(callback_query=to_smart), context))
    assert services.db.get_setting("mode") == "smart"
    assert get_mode(services) == "smart"

    classic_services, _ = _make_services(tmp_path / "classic", agent_mode="classic")
    assert get_mode(classic_services) == "classic"


def test_followup_button_sends_next_turn_and_quiz(tmp_path):
    agent_result = AgentResult(
        reply="سلام! apple یعنی سیب.",
        save=[AgentSaveItem("apple", "سیب")],
        followups=["مثال بیشتر", "کوئیز از این کلمه‌ها"],
    )
    ai = FakeAI(agent_result=agent_result)
    services, application = _make_services(tmp_path, ai=ai, agent_mode="smart")
    context = FakeContext(application)
    update = FakeUpdate(text="apple")
    asyncio.run(on_text(update, context))
    keyboard = update.message.replies[0]["reply_markup"]
    followup_callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data.startswith("f:")
    ]
    assert len(followup_callbacks) == 2
    followup_id = followup_callbacks[0].split(":")[1]

    ai.agent_result = AgentResult(reply="حتماً! این هم یک مثال دیگه: An apple a day keeps the doctor away.")
    tap = FakeCallbackQuery(f"f:{followup_id}:0")
    asyncio.run(on_followup(FakeUpdate(callback_query=tap), context))
    assert len(ai.agent_calls) == 2
    assert ai.agent_calls[1]["text"] == "مثال بیشتر"
    assert len(application.bot.sent) == 1
    assert "یک مثال دیگه" in application.bot.sent[0]["text"]

    quiz_tap = FakeCallbackQuery(f"f:{followup_id}:1")
    asyncio.run(on_followup(FakeUpdate(callback_query=quiz_tap), context))
    assert services.db.get_active_quiz_session(OWNER) is not None
    assert any("سؤال 1 از" in message["text"] for message in application.bot.sent)


def test_quiz_request_triggers_quiz(tmp_path):
    services, application = _make_services(tmp_path, ai=FakeAI(), agent_mode="smart")
    services.db.add_or_update_word("apple", "سیب", now=NOW)
    services.db.add_or_update_word("banana", "موز", now=NOW + timedelta(seconds=1))
    services.ai = FakeAI(agent_result=AgentResult(reply="باشه! بزن بریم کوئیز 🎯", quiz_request=True))
    context = FakeContext(application)
    update = FakeUpdate(text="از کلماتم کوئیز بگیر")
    asyncio.run(on_text(update, context))
    assert "کوئیز" in update.message.replies[0]["text"]
    assert any("سؤال 1 از" in message["text"] for message in application.bot.sent)
    assert services.db.get_active_quiz_session(OWNER) is not None


def test_memory_command_listing_and_clearing(tmp_path):
    services, application = _make_services(tmp_path, agent_mode="smart")
    n1, _ = add_or_merge_memory_note(services.db, "کاربر سطح B1 است", now=NOW)
    n2, _ = add_or_merge_memory_note(services.db, "به فیلم و سریال علاقه دارد", now=NOW)
    context = FakeContext(application)

    update = FakeUpdate(text="/memory")
    asyncio.run(cmd_memory(update, context))
    reply = update.message.replies[0]
    assert "کاربر سطح B1 است" in reply["text"]
    assert "به فیلم و سریال علاقه دارد" in reply["text"]
    callbacks = [button.callback_data for row in reply["reply_markup"].inline_keyboard for button in row]
    assert f"mem:del:{n1}" in callbacks
    assert f"mem:del:{n2}" in callbacks
    assert "mem:clear" in callbacks

    del_query = FakeCallbackQuery(f"mem:del:{n1}")
    asyncio.run(on_memory(FakeUpdate(callback_query=del_query), context))
    assert services.db.get_memory_note(n1)["active"] == 0
    assert "کاربر سطح B1 است" not in del_query.edits[0]["text"]
    assert "به فیلم و سریال علاقه دارد" in del_query.edits[0]["text"]

    clear_query = FakeCallbackQuery("mem:clear")
    asyncio.run(on_memory(FakeUpdate(callback_query=clear_query), context))
    assert services.db.count_active_memory_notes() == 0
    assert "پاک شدند" in clear_query.edits[0]["text"]
    assert clear_query.edits[0]["reply_markup"] is None

    empty_update = FakeUpdate(text="/memory")
    asyncio.run(cmd_memory(empty_update, context))
    assert "حافظه‌ای ذخیره نشده" in empty_update.message.replies[0]["text"]
    assert empty_update.message.replies[0]["reply_markup"] is None


def test_smart_prompt_includes_memory_vocab_and_history(tmp_path):
    services, application = _make_services(tmp_path, ai=FakeAI(), agent_mode="smart")
    add_or_merge_memory_note(services.db, "کاربر سطح B1 است", now=NOW)
    services.db.add_or_update_word("apple", "سیب", now=NOW)
    due_id, _ = services.db.add_or_update_word("banana", "موز", now=NOW + timedelta(seconds=1))
    services.db.update_word_fsrs(
        due_id,
        {
            "state": "review",
            "stability": 3.0,
            "difficulty": 5.0,
            "due": (NOW - timedelta(hours=1)).isoformat(timespec="seconds"),
            "reps": 1,
            "last_review": (NOW - timedelta(days=2)).isoformat(timespec="seconds"),
        },
    )
    services.db.add_conversation_message(OWNER, "user", "سلام", now=NOW - timedelta(minutes=2))
    services.db.add_conversation_message(OWNER, "assistant", "سلام! چطور می‌تونم کمکت کنم؟", now=NOW - timedelta(minutes=1))
    ai = FakeAI(agent_result=AgentResult(reply="سلام دوباره! 👋"))
    services.ai = ai
    context = FakeContext(application)
    asyncio.run(on_text(FakeUpdate(text="یه کلمه جدید دارم"), context))
    call = ai.agent_calls[0]
    assert "کاربر سطح B1 است" in call["memory_text"]
    assert "#" in call["memory_text"]
    assert "apple — سیب" in call["vocab_context"]
    assert "banana — موز" in call["vocab_context"]
    assert "Words due for review now" in call["vocab_context"]
    assert "User: سلام" in call["history"]
    assert "Assistant: سلام!" in call["history"]
