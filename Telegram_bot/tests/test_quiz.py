from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from fsrs import Rating

from fsrs_scheduler import STATE_LEARNING, STATE_REVIEW
from quiz import QuizService, build_questions
from stats import format_quiz_summary

NOW = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
OWNER = 111


def _seed(db, count=4, now=NOW):
    words = []
    for index in range(count):
        word_id, _ = db.add_or_update_word(
            f"word{index}",
            f"معنی{index}",
            f"Example {index}.",
            now=now + timedelta(seconds=index),
        )
        words.append(db.get_word(word_id))
    return words


def test_build_questions_options_and_directions(db):
    seeded = _seed(db, 5)
    questions = build_questions(seeded[:4], seeded, rng=random.Random(7))
    assert len(questions) == 4
    assert [q["direction"] for q in questions] == ["en_to_fa", "fa_to_en", "en_to_fa", "fa_to_en"]
    for question in questions:
        assert len(question["options"]) == 4
        assert len({o.lower() for o in question["options"]}) == 4
        correct = question["options"][question["correct_index"]]
        if question["direction"] == "en_to_fa":
            assert correct == question["meaning"]
            assert question["prompt"] == question["word"]
        else:
            assert correct == question["word"]
            assert question["prompt"] == question["meaning"]
        assert question["needs_reveal"] is False


def test_build_questions_single_word_needs_reveal(db):
    words = _seed(db, 1)
    questions = build_questions(words, words, rng=random.Random(1))
    assert len(questions) == 1
    assert questions[0]["options"] == [words[0]["meaning"]]
    assert questions[0]["needs_reveal"] is True


def test_answer_correct_maps_to_good_and_wrong_to_again(db, scheduler):
    _seed(db, 4)
    service = QuizService(db, scheduler, quiz_size=10, daily_new_limit=10, rng=random.Random(3))
    started = service.start_session(OWNER, now=NOW)
    assert started is not None
    session = started["session"]
    q0 = session["questions"][0]

    correct_result = service.answer(session["id"], 0, q0["correct_index"], now=NOW)
    assert correct_result["answer"]["rating"] == int(Rating.Good)
    assert correct_result["answer"]["correct"] is True
    assert correct_result["answer"]["auto"] is True
    word0 = db.get_word(q0["word_id"])
    assert word0["state"] == STATE_LEARNING
    assert word0["reps"] == 1
    assert word0["correct_count"] == 1

    q1 = session["questions"][1]
    wrong_index = (q1["correct_index"] + 1) % len(q1["options"])
    wrong_result = service.answer(session["id"], 1, wrong_index, now=NOW + timedelta(seconds=30))
    assert wrong_result["answer"]["rating"] == int(Rating.Again)
    assert wrong_result["answer"]["correct"] is False
    word1 = db.get_word(q1["word_id"])
    assert word1["wrong_count"] == 1
    assert word1["correct_count"] == 0

    logs = db.conn.execute("SELECT * FROM review_log ORDER BY id").fetchall()
    assert [row["rating"] for row in logs] == [int(Rating.Good), int(Rating.Again)]

    # Answering the same question again is rejected.
    duplicate = service.answer(session["id"], 0, q0["correct_index"], now=NOW)
    assert duplicate == {"error": "already_answered"}


def test_override_regrades_without_duplicate_review_log(db, scheduler):
    _seed(db, 4)
    service = QuizService(db, scheduler, quiz_size=10, daily_new_limit=10, rng=random.Random(5))
    started = service.start_session(OWNER, now=NOW)
    session = started["session"]
    q0 = session["questions"][0]
    wrong_index = (q0["correct_index"] + 1) % len(q0["options"])

    first = service.answer(session["id"], 0, wrong_index, now=NOW)
    assert first["answer"]["rating"] == int(Rating.Again)
    again_word = db.get_word(q0["word_id"])
    assert again_word["state"] == STATE_LEARNING
    assert again_word["wrong_count"] == 1

    overridden = service.override(session["id"], 0, int(Rating.Good), now=NOW + timedelta(seconds=5))
    assert overridden["answer"]["rating"] == int(Rating.Good)
    assert overridden["answer"]["correct"] is True
    assert overridden["answer"]["auto"] is False
    good_word = db.get_word(q0["word_id"])
    assert good_word["state"] == STATE_LEARNING
    assert good_word["reps"] == 1
    assert good_word["correct_count"] == 1
    assert good_word["wrong_count"] == 0
    assert good_word["stability"] > again_word["stability"]

    logs = db.conn.execute("SELECT * FROM review_log WHERE word_id = ?", (q0["word_id"],)).fetchall()
    assert len(logs) == 1
    assert logs[0]["rating"] == int(Rating.Good)
    assert logs[0]["correct"] == 1

    # Overriding again replaces the same single log entry.
    hard = service.override(session["id"], 0, int(Rating.Hard), now=NOW + timedelta(seconds=10))
    assert hard["answer"]["rating"] == int(Rating.Hard)
    assert hard["answer"]["correct"] is True
    logs = db.conn.execute("SELECT * FROM review_log WHERE word_id = ?", (q0["word_id"],)).fetchall()
    assert len(logs) == 1
    assert logs[0]["rating"] == int(Rating.Hard)
    hard_word = db.get_word(q0["word_id"])
    assert hard_word["stability"] < good_word["stability"]


def test_quiz_completion_summary_and_daily_stats(db, scheduler):
    _seed(db, 2)
    service = QuizService(db, scheduler, quiz_size=10, daily_new_limit=10, rng=random.Random(11))
    started = service.start_session(OWNER, now=NOW)
    session = started["session"]
    sid = session["id"]

    q0 = session["questions"][0]
    service.answer(sid, 0, q0["correct_index"], now=NOW)
    step = service.next(sid, 0, now=NOW + timedelta(seconds=1))
    assert step["done"] is False
    assert step["index"] == 1

    q1 = session["questions"][1]
    wrong_index = (q1["correct_index"] + 1) % len(q1["options"])
    service.answer(sid, 1, wrong_index, now=NOW + timedelta(seconds=2))
    finished = service.next(sid, 1, now=NOW + timedelta(seconds=3))
    assert finished["done"] is True
    assert finished["score"] == 1
    assert finished["total"] == 2
    assert finished["streak"] == 1
    expected = format_quiz_summary(1, 2, 1, finished["due_tomorrow"])
    assert finished["summary"] == expected
    assert "1/2" in finished["summary"]
    assert "استریک" in finished["summary"]

    daily = db.get_daily_stats(NOW.date())
    assert daily is not None
    assert daily["quiz_score"] == 1
    assert daily["quiz_total"] == 2
    assert expected in daily["summary"]
    assert daily["reviews"] == 2
    assert daily["correct"] == 1
    assert daily["wrong"] == 1

    # A second quiz on the same day appends another summary line.
    second = service.start_session(OWNER, now=NOW + timedelta(hours=1))
    assert second is not None
    sid2 = second["session"]["id"]
    total2 = len(second["session"]["questions"])
    for index in range(total2):
        question = second["session"]["questions"][index]
        service.answer(sid2, index, question["correct_index"], now=NOW + timedelta(hours=1, seconds=index))
    done2 = service.next(sid2, total2 - 1, now=NOW + timedelta(hours=1, seconds=total2))
    assert done2["done"] is True
    daily = db.get_daily_stats(NOW.date())
    assert len(daily["summary"].splitlines()) == 2


def test_self_grade_after_reveal(db, scheduler):
    _seed(db, 1)
    service = QuizService(db, scheduler, quiz_size=10, daily_new_limit=10, rng=random.Random(2))
    started = service.start_session(OWNER, now=NOW)
    session = started["session"]
    assert session["questions"][0]["needs_reveal"] is True

    result = service.self_grade(session["id"], 0, int(Rating.Good), now=NOW)
    assert result["answer"]["rating"] == int(Rating.Good)
    assert result["answer"]["auto"] is False
    assert result["answer"]["correct"] is True
    word = db.get_word(session["questions"][0]["word_id"])
    assert word["reps"] == 1
    assert word["state"] == STATE_LEARNING


def test_resume_active_session_and_abandon_previous_day(db, scheduler):
    _seed(db, 4)
    service = QuizService(db, scheduler, quiz_size=10, daily_new_limit=10, rng=random.Random(4))
    first = service.start_session(OWNER, now=NOW)
    sid = first["session"]["id"]
    q0 = first["session"]["questions"][0]
    service.answer(sid, 0, q0["correct_index"], now=NOW)

    resumed = service.start_session(OWNER, now=NOW + timedelta(minutes=5))
    assert resumed["resumed"] is True
    assert resumed["session"]["id"] == sid
    assert resumed["index"] == 1

    next_day = NOW + timedelta(days=1)
    fresh = service.start_session(OWNER, now=next_day)
    assert fresh["resumed"] is False
    assert fresh["session"]["id"] != sid
    assert db.get_quiz_session(sid)["status"] == "abandoned"


def test_cancel_active_session(db, scheduler):
    _seed(db, 2)
    service = QuizService(db, scheduler, quiz_size=10, daily_new_limit=10, rng=random.Random(6))
    started = service.start_session(OWNER, now=NOW)
    assert service.cancel(OWNER, now=NOW) == 1
    assert db.get_quiz_session(started["session"]["id"])["status"] == "abandoned"
    assert service.cancel(OWNER, now=NOW) == 0


def test_start_session_returns_none_when_nothing_due(db, scheduler):
    service = QuizService(db, scheduler, quiz_size=10, daily_new_limit=0, rng=random.Random(1))
    _seed(db, 2)
    assert service.start_session(OWNER, now=NOW) is None
