from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fsrs_scheduler import Rating, grade_word

NOW = datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc)


def test_add_and_dedupe_updates_existing_entry(db):
    first_id, first_status = db.add_or_update_word("Apple", "سیب", "I ate an apple.", "noun", now=NOW)
    assert first_status == "added"

    second_id, second_status = db.add_or_update_word("  apple  ", "میوه سیب", "An apple a day.", "noun", now=NOW + timedelta(minutes=1))
    assert second_status == "updated"
    assert second_id == first_id
    assert db.count_words() == 1
    word = db.get_word(first_id)
    assert word["meaning"] == "میوه سیب"
    assert word["example"] == "An apple a day."
    assert word["display_word"] == "apple"


def test_dedupe_preserves_fsrs_state(db, scheduler):
    word_id, _ = db.add_or_update_word("apple", "سیب", now=NOW)
    grade_word(db, word_id, Rating.Good, scheduler, now=NOW)
    before = db.get_word(word_id)

    same_id, status = db.add_or_update_word("apple", "سیب تازه", now=NOW + timedelta(hours=1))
    assert status == "updated"
    assert same_id == word_id
    after = db.get_word(word_id)
    assert after["meaning"] == "سیب تازه"
    assert after["state"] == before["state"]
    assert after["stability"] == before["stability"]
    assert after["due"] == before["due"]
    assert after["reps"] == before["reps"]


def test_search_and_delete_cascades_review_log(db, scheduler):
    apple_id, _ = db.add_or_update_word("apple", "سیب")
    db.add_or_update_word("banana", "موز")
    grade_word(db, apple_id, Rating.Good, scheduler, now=NOW)

    assert [w["display_word"] for w in db.search_words("app")] == ["apple"]
    assert [w["display_word"] for w in db.search_words("موز")] == ["banana"]

    assert db.delete_word(apple_id) is True
    assert db.get_word(apple_id) is None
    assert db.conn.execute("SELECT COUNT(*) AS n FROM review_log WHERE word_id = ?", (apple_id,)).fetchone()["n"] == 0
    assert db.delete_word(apple_id) is False


def test_list_pagination_and_settings(db):
    for index in range(5):
        db.add_or_update_word(f"word{index}", f"معنی{index}", now=NOW + timedelta(seconds=index))
    page1 = db.list_words(limit=2, offset=0)
    page2 = db.list_words(limit=2, offset=2)
    assert [w["word"] for w in page1] == ["word4", "word3"]
    assert [w["word"] for w in page2] == ["word2", "word1"]

    assert db.get_setting("quiz_time", "08:00") == "08:00"
    db.set_setting("quiz_time", "09:30")
    assert db.get_setting("quiz_time") == "09:30"
    db.delete_setting("quiz_time")
    assert db.get_setting("quiz_time") is None
