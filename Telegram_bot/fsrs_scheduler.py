from __future__ import annotations

from datetime import datetime
from typing import Any

from fsrs import DEFAULT_PARAMETERS, Card, Rating, Scheduler, State

from db import Database, ensure_utc, from_iso, local_day_bounds, to_iso, utcnow

# fsrs==5.1.3 is the FSRS-5 implementation: 19 weights, w[0..18].
FSRS_WEIGHTS: tuple[float, ...] = tuple(DEFAULT_PARAMETERS)
if len(FSRS_WEIGHTS) != 19:
    raise RuntimeError(f"Expected FSRS-5 with 19 weights, got {len(FSRS_WEIGHTS)}")

STATE_NEW = "new"
STATE_LEARNING = "learning"
STATE_REVIEW = "review"
STATE_RELEARNING = "relearning"
ALL_STATES = (STATE_NEW, STATE_LEARNING, STATE_REVIEW, STATE_RELEARNING)

RATING_NAMES = {
    Rating.Again: "Again",
    Rating.Hard: "Hard",
    Rating.Good: "Good",
    Rating.Easy: "Easy",
}
RATING_VALUES = {
    1: Rating.Again,
    2: Rating.Hard,
    3: Rating.Good,
    4: Rating.Easy,
}


def make_scheduler(desired_retention: float = 0.9, enable_fuzzing: bool = True) -> Scheduler:
    return Scheduler(
        parameters=FSRS_WEIGHTS,
        desired_retention=float(desired_retention),
        enable_fuzzing=enable_fuzzing,
    )


def rating_from_answer(is_correct: bool) -> Rating:
    return Rating.Good if is_correct else Rating.Again


def rating_name(rating: Rating | int) -> str:
    return RATING_NAMES[Rating(int(rating))]


def rating_from_value(value: int | str | Rating) -> Rating:
    return RATING_VALUES[int(value)]


def state_name(state: State) -> str:
    return {
        State.Learning: STATE_LEARNING,
        State.Review: STATE_REVIEW,
        State.Relearning: STATE_RELEARNING,
    }[state]


def card_from_word(word: dict[str, Any], now: datetime) -> Card:
    now = ensure_utc(now)
    state = word["state"]
    due = from_iso(word.get("due")) or now
    last_review = from_iso(word.get("last_review"))
    if state == STATE_NEW:
        return Card(
            card_id=int(word["id"]),
            state=State.Learning,
            step=0,
            stability=None,
            difficulty=None,
            due=due,
            last_review=None,
        )
    fsrs_state = {
        STATE_LEARNING: State.Learning,
        STATE_REVIEW: State.Review,
        STATE_RELEARNING: State.Relearning,
    }[state]
    step = word.get("step")
    if fsrs_state == State.Review:
        step = None
    elif step is None:
        step = 0
    return Card(
        card_id=int(word["id"]),
        state=fsrs_state,
        step=step,
        stability=word.get("stability"),
        difficulty=word.get("difficulty"),
        due=due,
        last_review=last_review,
    )


def grade_word(
    db: Database,
    word_id: int,
    rating: Rating | int,
    scheduler: Scheduler,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = ensure_utc(now or utcnow())
    rating = Rating(int(rating))
    word = db.get_word(word_id)
    if word is None:
        raise KeyError(f"word {word_id} not found")
    prev_state = word["state"]
    prev_last_review = from_iso(word.get("last_review"))
    card = card_from_word(word, now)
    new_card, _review_log = scheduler.review_card(card, rating, review_datetime=now)

    elapsed_days = (now - prev_last_review).total_seconds() / 86400 if prev_last_review else 0.0
    scheduled_days = (new_card.due - now).total_seconds() / 86400
    is_correct = 1 if rating != Rating.Again else 0
    lapses = int(word["lapses"]) + (1 if rating == Rating.Again and prev_state == STATE_REVIEW else 0)

    fields = {
        "state": state_name(new_card.state),
        "stability": new_card.stability,
        "difficulty": new_card.difficulty,
        "due": to_iso(new_card.due),
        "reps": int(word["reps"]) + 1,
        "lapses": lapses,
        "last_review": to_iso(now),
        "step": new_card.step,
        "correct_count": int(word["correct_count"]) + is_correct,
        "wrong_count": int(word["wrong_count"]) + (1 - is_correct),
    }
    db.update_word_fsrs(word_id, fields)
    log_id = db.insert_review_log(
        word_id=word_id,
        rating=int(rating),
        reviewed_at=to_iso(now),
        elapsed_days=round(elapsed_days, 4),
        scheduled_days=round(scheduled_days, 4),
        correct=is_correct,
        state_before=prev_state,
        state_after=fields["state"],
    )
    db.refresh_daily_stats(now.astimezone(db.tz).date(), now)
    return {
        "word": db.get_word(word_id),
        "review_log_id": log_id,
        "due": new_card.due,
        "scheduled_days": scheduled_days,
        "rating": rating,
        "correct": bool(is_correct),
    }


def regrade_word(
    db: Database,
    word_id: int,
    review_log_id: int,
    pre_state: dict[str, Any],
    rating: Rating | int,
    scheduler: Scheduler,
    reviewed_at: datetime,
) -> dict[str, Any]:
    db.update_word_fsrs(word_id, pre_state)
    db.delete_review_log(review_log_id)
    return grade_word(db, word_id, rating, scheduler, now=reviewed_at)


def count_new_introduced_today(db: Database, now: datetime) -> int:
    now = ensure_utc(now)
    today = now.astimezone(db.tz).date()
    start, end = local_day_bounds(today, db.tz)
    row = db.conn.execute(
        """SELECT COUNT(DISTINCT r.word_id) AS n
           FROM review_log r
           WHERE r.reviewed_at >= ? AND r.reviewed_at < ?
             AND NOT EXISTS (
                 SELECT 1 FROM review_log prev
                 WHERE prev.word_id = r.word_id AND prev.reviewed_at < ?
             )""",
        (to_iso(start), to_iso(end), to_iso(start)),
    ).fetchone()
    return int(row["n"])


def select_due_words(
    db: Database,
    now: datetime | None = None,
    daily_new_limit: int = 10,
    quiz_size: int = 10,
) -> list[dict[str, Any]]:
    now = ensure_utc(now or utcnow())
    due_rows = db.conn.execute(
        "SELECT * FROM words WHERE state != ? AND due IS NOT NULL AND due <= ? ORDER BY due ASC, id ASC LIMIT ?",
        (STATE_NEW, to_iso(now), max(0, int(quiz_size))),
    ).fetchall()
    introduced = count_new_introduced_today(db, now)
    remaining_new = max(0, int(daily_new_limit) - introduced)
    new_rows: list[Any] = []
    if remaining_new > 0:
        new_rows = db.conn.execute(
            "SELECT * FROM words WHERE state = ? ORDER BY due ASC, id ASC LIMIT ?",
            (STATE_NEW, remaining_new),
        ).fetchall()
    combined = [dict(r) for r in due_rows] + [dict(r) for r in new_rows]
    combined.sort(key=lambda w: (w.get("due") or "", int(w["id"])))
    return combined[: max(0, int(quiz_size))]
