from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from db import Database, to_iso
from fsrs_scheduler import Rating, grade_word
from stats import compute_streaks, format_quiz_summary, format_stats, get_stats

TEHRAN = ZoneInfo("Asia/Tehran")


def _local(year, month, day, hour=12, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=TEHRAN).astimezone(timezone.utc)


def _log(db, word_id, when, correct, rating=None):
    if rating is None:
        rating = int(Rating.Good) if correct else int(Rating.Again)
    return db.insert_review_log(
        word_id=word_id,
        rating=rating,
        reviewed_at=to_iso(when),
        elapsed_days=1.0,
        scheduled_days=1.0,
        correct=1 if correct else 0,
    )


def test_compute_streaks_current_and_longest():
    today = date(2026, 12, 26)
    dates = {today - timedelta(days=i) for i in range(3)}
    assert compute_streaks(dates, today) == (3, 3)

    # Streak stays alive when the last review was yesterday.
    yesterday_dates = {today - timedelta(days=1), today - timedelta(days=2)}
    assert compute_streaks(yesterday_dates, today) == (2, 2)

    # Broken streak: last review two days ago.
    broken = {today - timedelta(days=2), today - timedelta(days=3)}
    assert compute_streaks(broken, today) == (0, 2)

    # Longest streak in the past is preserved.
    mixed = {today - timedelta(days=i) for i in range(2)} | {
        today - timedelta(days=10 + i) for i in range(5)
    }
    assert compute_streaks(mixed, today) == (2, 5)

    assert compute_streaks(set(), today) == (0, 0)


def test_accuracy_today_and_overall(db):
    word_id, _ = db.add_or_update_word("apple", "سیب")
    today = date(2026, 12, 26)
    now = _local(2026, 12, 26, 20)
    _log(db, word_id, _local(2026, 12, 26, 9), True)
    _log(db, word_id, _local(2026, 12, 26, 10), True)
    _log(db, word_id, _local(2026, 12, 26, 11), False)
    _log(db, word_id, _local(2026, 12, 25, 11), True)
    _log(db, word_id, _local(2026, 12, 20, 11), False)

    stats = get_stats(db, now)
    assert stats["today"] == today.isoformat()
    assert stats["reviews_today"] == 3
    assert stats["correct_today"] == 2
    assert stats["accuracy_today"] == 2 / 3
    assert stats["reviews_7d"] == 5
    assert stats["reviews_overall"] == 5
    assert stats["correct_overall"] == 3
    assert stats["accuracy_overall"] == 3 / 5
    assert stats["current_streak"] == 2
    assert stats["longest_streak"] == 2


def test_due_counts_and_seven_day_forecast(db):
    now = _local(2026, 12, 26, 12)
    today = date(2026, 12, 26)

    def add_with_due(word, due_local):
        word_id, _ = db.add_or_update_word(word, f"معنی {word}", now=now - timedelta(days=10))
        db.update_word_fsrs(
            word_id,
            {
                "state": "review",
                "stability": 5.0,
                "difficulty": 5.0,
                "due": to_iso(due_local),
                "reps": 1,
                "last_review": to_iso(now - timedelta(days=5)),
            },
        )
        return word_id

    add_with_due("overdue", _local(2026, 12, 24, 8))
    add_with_due("today", _local(2026, 12, 26, 18))
    add_with_due("tomorrow", _local(2026, 12, 27, 8))
    add_with_due("in3", _local(2026, 12, 29, 8))
    add_with_due("far", _local(2027, 1, 10, 8))
    db.add_or_update_word("newbie", "تازه", now=now)

    stats = get_stats(db, now)
    assert stats["total_words"] == 6
    assert stats["by_state"]["new"] == 1
    assert stats["by_state"]["review"] == 5
    assert stats["due_today"] == 2  # overdue + today
    assert stats["due_now"] == 1  # overdue only (today's card is at 18:00)
    assert stats["due_tomorrow"] == 1

    forecast = {entry["date"]: entry["count"] for entry in stats["forecast"]}
    assert len(stats["forecast"]) == 7
    assert forecast[today.isoformat()] == 2
    assert forecast[(today + timedelta(days=1)).isoformat()] == 1
    assert forecast[(today + timedelta(days=3)).isoformat()] == 1
    assert forecast[(today + timedelta(days=6)).isoformat()] == 0
    assert stats["forecast"][0]["weekday"] == "شنبه"


def test_retention_30_days_excludes_older_reviews(db):
    word_id, _ = db.add_or_update_word("apple", "سیب")
    now = _local(2026, 12, 26, 20)
    _log(db, word_id, _local(2026, 12, 26, 9), True)
    _log(db, word_id, _local(2026, 12, 20, 9), True)
    _log(db, word_id, _local(2026, 12, 10, 9), True)
    _log(db, word_id, _local(2026, 12, 5, 9), False)
    _log(db, word_id, _local(2026, 10, 1, 9), False)  # older than 30 days

    stats = get_stats(db, now)
    assert stats["reviews_30d"] == 4
    assert stats["correct_30d"] == 3
    assert stats["retention_30d"] == 3 / 4


def test_predicted_retention_uses_fsrs_stability(db, scheduler):
    word_id, _ = db.add_or_update_word("apple", "سیب")
    now = _local(2026, 12, 26, 8)
    grade_word(db, word_id, Rating.Good, scheduler, now=now)
    grade_word(db, word_id, Rating.Good, scheduler, now=now + timedelta(minutes=10))
    stats = get_stats(db, now + timedelta(minutes=10))
    assert stats["predicted_retention"] is not None
    assert 0.9 <= stats["predicted_retention"] <= 1.0


def test_daily_stats_and_summary_survive_restart(tmp_path):
    path = tmp_path / "persist.db"
    db = Database(path, tz="Asia/Tehran")
    word_id, _ = db.add_or_update_word("apple", "سیب")
    now = _local(2026, 12, 26, 9)
    _log(db, word_id, now, True)
    db.refresh_daily_stats(now.astimezone(TEHRAN).date(), now)
    summary = format_quiz_summary(1, 1, 1, 2)
    db.append_quiz_summary(now.astimezone(TEHRAN).date(), 1, 1, summary, now)
    db.close()

    reopened = Database(path, tz="Asia/Tehran")
    try:
        row = reopened.get_daily_stats(date(2026, 12, 26))
        assert row is not None
        assert row["reviews"] == 1
        assert row["correct"] == 1
        assert row["wrong"] == 0
        assert row["quiz_score"] == 1
        assert row["quiz_total"] == 1
        assert summary in row["summary"]

        stats = get_stats(reopened, _local(2026, 12, 26, 20))
        assert stats["today_summaries"] == [summary]
    finally:
        reopened.close()


def test_format_stats_contains_forecast_bars(db):
    now = _local(2026, 12, 26, 12)
    word_id, _ = db.add_or_update_word("apple", "سیب", now=now - timedelta(days=5))
    db.update_word_fsrs(
        word_id,
        {
            "state": "review",
            "stability": 5.0,
            "difficulty": 5.0,
            "due": to_iso(_local(2026, 12, 27, 8)),
            "reps": 1,
            "last_review": to_iso(now - timedelta(days=1)),
        },
    )
    text = format_stats(get_stats(db, now))
    assert "پیشرفت واژگان" in text
    assert "پیش‌بینی ۷ روز آینده" in text
    assert "یکشنبه ▇" in text
    assert "استریک" in text
