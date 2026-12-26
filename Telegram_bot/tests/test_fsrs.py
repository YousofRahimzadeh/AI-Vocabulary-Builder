from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fsrs import Rating

from fsrs_scheduler import (
    FSRS_WEIGHTS,
    STATE_LEARNING,
    STATE_NEW,
    STATE_RELEARNING,
    STATE_REVIEW,
    grade_word,
    make_scheduler,
    rating_from_answer,
    rating_from_value,
    select_due_words,
)

NOW = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)


def _add(db, word="apple", meaning="سیب", now=NOW):
    word_id, _ = db.add_or_update_word(word, meaning, source="test", now=now)
    return word_id


def test_fsrs5_has_19_weights():
    assert len(FSRS_WEIGHTS) == 19
    scheduler = make_scheduler(0.9)
    assert len(scheduler.parameters) == 19
    assert tuple(scheduler.parameters) == FSRS_WEIGHTS


def test_rating_mapping_correct_to_good_wrong_to_again():
    assert rating_from_answer(True) == Rating.Good
    assert rating_from_answer(False) == Rating.Again
    assert rating_from_value(1) == Rating.Again
    assert rating_from_value(2) == Rating.Hard
    assert rating_from_value(3) == Rating.Good
    assert rating_from_value(4) == Rating.Easy


def test_new_card_graded_good_gets_future_due_date(db, scheduler):
    word_id = _add(db)
    result = grade_word(db, word_id, Rating.Good, scheduler, now=NOW)
    word = db.get_word(word_id)

    assert result["due"] > NOW
    assert result["scheduled_days"] > 0
    assert word["state"] == STATE_LEARNING
    assert word["stability"] > 0
    assert word["difficulty"] > 0
    assert word["reps"] == 1
    assert word["lapses"] == 0
    assert word["last_review"] == NOW.isoformat(timespec="seconds")
    assert word["correct_count"] == 1
    assert word["wrong_count"] == 0

    log = db.get_review_log(result["review_log_id"])
    assert log["rating"] == int(Rating.Good)
    assert log["correct"] == 1
    assert log["elapsed_days"] == 0
    assert log["scheduled_days"] > 0
    assert log["state_before"] == STATE_NEW
    assert log["state_after"] == STATE_LEARNING


def test_again_shortens_interval_compared_to_good(db, scheduler):
    good_id = _add(db, "apple", "سیب")
    again_id = _add(db, "banana", "موز")
    good = grade_word(db, good_id, Rating.Good, scheduler, now=NOW)
    again = grade_word(db, again_id, Rating.Again, scheduler, now=NOW)

    assert again["due"] < good["due"]
    assert again["scheduled_days"] < good["scheduled_days"]
    again_word = db.get_word(again_id)
    good_word = db.get_word(good_id)
    assert again_word["state"] == STATE_LEARNING
    assert again_word["step"] == 0
    assert again_word["stability"] < good_word["stability"]
    assert again_word["wrong_count"] == 1
    assert again_word["correct_count"] == 0


def test_repeated_good_grows_stability(db, scheduler):
    word_id = _add(db)
    first = grade_word(db, word_id, Rating.Good, scheduler, now=NOW)
    s1 = db.get_word(word_id)["stability"]

    second_time = NOW + timedelta(minutes=10)
    grade_word(db, word_id, Rating.Good, scheduler, now=second_time)
    word2 = db.get_word(word_id)
    s2 = word2["stability"]
    assert s2 > s1
    assert word2["state"] == STATE_REVIEW
    assert word2["reps"] == 2

    third_time = second_time + timedelta(days=4)
    grade_word(db, word_id, Rating.Good, scheduler, now=third_time)
    word3 = db.get_word(word_id)
    assert word3["stability"] > s2
    assert word3["state"] == STATE_REVIEW
    assert word3["reps"] == 3
    assert first["due"] < third_time


def test_again_on_review_card_resets_to_relearning_and_lapses(db, scheduler):
    word_id = _add(db)
    grade_word(db, word_id, Rating.Good, scheduler, now=NOW)
    second_time = NOW + timedelta(minutes=10)
    grade_word(db, word_id, Rating.Good, scheduler, now=second_time)
    review_word = db.get_word(word_id)
    assert review_word["state"] == STATE_REVIEW
    review_due = datetime.fromisoformat(review_word["due"])
    review_stability = review_word["stability"]

    lapse_time = review_due
    result = grade_word(db, word_id, Rating.Again, scheduler, now=lapse_time)
    lapsed = db.get_word(word_id)
    assert lapsed["state"] == STATE_RELEARNING
    assert lapsed["lapses"] == 1
    assert lapsed["stability"] < review_stability
    assert result["due"] < review_due + timedelta(days=1)
    assert result["scheduled_days"] < 1


def test_desired_retention_changes_review_interval(db):
    low = make_scheduler(0.8, enable_fuzzing=False)
    high = make_scheduler(0.95, enable_fuzzing=False)
    low_id = _add(db, "apple", "سیب")
    high_id = _add(db, "banana", "موز")
    for word_id, sched in ((low_id, low), (high_id, high)):
        grade_word(db, word_id, Rating.Good, sched, now=NOW)
        grade_word(db, word_id, Rating.Good, sched, now=NOW + timedelta(minutes=10))
    low_due = datetime.fromisoformat(db.get_word(low_id)["due"])
    high_due = datetime.fromisoformat(db.get_word(high_id)["due"])
    assert high_due < low_due


def test_select_due_words_orders_by_due_and_respects_new_limit(db, scheduler):
    base = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
    ids = []
    for index in range(5):
        word_id, _ = db.add_or_update_word(f"word{index}", f"معنی{index}", now=base + timedelta(hours=index))
        ids.append(word_id)

    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    selected = select_due_words(db, now=now, daily_new_limit=3, quiz_size=10)
    assert [w["id"] for w in selected] == ids[:3]
    assert all(w["state"] == STATE_NEW for w in selected)

    # Introduce one new card today; the daily new-card budget shrinks by one.
    grade_word(db, ids[0], Rating.Good, scheduler, now=now)
    selected_after = select_due_words(db, now=now + timedelta(minutes=1), daily_new_limit=3, quiz_size=10)
    new_ids = [w["id"] for w in selected_after if w["state"] == STATE_NEW]
    assert len(new_ids) == 2
    assert ids[0] not in new_ids


def test_select_due_words_includes_overdue_and_excludes_future(db, scheduler):
    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    due_id = _add(db, "due", "سررسید", now=now - timedelta(days=2))
    future_id = _add(db, "future", "آینده", now=now)
    db.update_word_fsrs(
        due_id,
        {
            "state": STATE_REVIEW,
            "stability": 4.0,
            "difficulty": 5.0,
            "due": (now - timedelta(days=1)).isoformat(timespec="seconds"),
            "reps": 2,
            "last_review": (now - timedelta(days=5)).isoformat(timespec="seconds"),
        },
    )
    db.update_word_fsrs(
        future_id,
        {
            "state": STATE_REVIEW,
            "stability": 4.0,
            "difficulty": 5.0,
            "due": (now + timedelta(days=2)).isoformat(timespec="seconds"),
            "reps": 2,
            "last_review": (now - timedelta(days=2)).isoformat(timespec="seconds"),
        },
    )

    selected = select_due_words(db, now=now, daily_new_limit=0, quiz_size=10)
    selected_ids = [w["id"] for w in selected]
    assert due_id in selected_ids
    assert future_id not in selected_ids

    # Ordering is by due date ascending.
    dues = [w["due"] for w in selected]
    assert dues == sorted(dues)


def test_select_due_words_respects_quiz_size(db):
    now = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)
    for index in range(6):
        db.add_or_update_word(f"w{index}", f"م{index}", now=now + timedelta(seconds=index))
    selected = select_due_words(db, now=now + timedelta(minutes=1), daily_new_limit=10, quiz_size=4)
    assert len(selected) == 4
