from __future__ import annotations

import random
import uuid
from datetime import datetime
from typing import Any

from db import Database, ensure_utc, from_iso, to_iso, utcnow
from fsrs_scheduler import (
    grade_word,
    rating_from_answer,
    rating_from_value,
    regrade_word,
    select_due_words,
)
from stats import format_quiz_summary, get_stats

PRE_STATE_FIELDS = (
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
)


def _pre_state(word: dict[str, Any]) -> dict[str, Any]:
    return {key: word.get(key) for key in PRE_STATE_FIELDS}


def build_questions(
    words: list[dict[str, Any]],
    all_words: list[dict[str, Any]],
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    rng = rng or random.Random()
    questions: list[dict[str, Any]] = []
    for index, word in enumerate(words):
        direction = "en_to_fa" if index % 2 == 0 else "fa_to_en"
        if direction == "en_to_fa":
            prompt = word["display_word"]
            correct = word["meaning"]
            pool = [w["meaning"] for w in all_words if w["id"] != word["id"] and w.get("meaning")]
        else:
            prompt = word["meaning"]
            correct = word["display_word"]
            pool = [w["display_word"] for w in all_words if w["id"] != word["id"] and w.get("display_word")]
        seen = {correct.strip().lower()}
        distractors: list[str] = []
        rng.shuffle(pool)
        for option in pool:
            key = option.strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            distractors.append(option)
            if len(distractors) == 3:
                break
        options = [correct] + distractors
        rng.shuffle(options)
        questions.append(
            {
                "word_id": int(word["id"]),
                "word": word["display_word"],
                "meaning": word["meaning"],
                "example": word.get("example") or "",
                "direction": direction,
                "prompt": prompt,
                "options": options,
                "correct_index": options.index(correct),
                "needs_reveal": len(options) < 2,
            }
        )
    return questions


class QuizService:
    def __init__(
        self,
        db: Database,
        scheduler: Any,
        quiz_size: int = 10,
        daily_new_limit: int = 10,
        rng: random.Random | None = None,
    ):
        self.db = db
        self.scheduler = scheduler
        self.quiz_size = quiz_size
        self.daily_new_limit = daily_new_limit
        self.rng = rng or random.Random()

    def start_session(
        self,
        owner_id: int,
        now: datetime | None = None,
        is_daily: bool = False,
    ) -> dict[str, Any] | None:
        now = ensure_utc(now or utcnow())
        today = now.astimezone(self.db.tz).date()
        active = self.db.get_active_quiz_session(owner_id)
        if active is not None:
            created = from_iso(active["created_at"])
            same_day = created is not None and created.astimezone(self.db.tz).date() == today
            if same_day and active["index"] < len(active["questions"]):
                return {
                    "session": active,
                    "question": active["questions"][active["index"]],
                    "index": active["index"],
                    "resumed": True,
                }
            self.db.update_quiz_session(active["id"], status="abandoned", updated_at=to_iso(now))
        words = select_due_words(self.db, now, self.daily_new_limit, self.quiz_size)
        if not words:
            return None
        all_words = self.db.all_words()
        questions = build_questions(words, all_words, self.rng)
        session = {
            "id": uuid.uuid4().hex[:10],
            "owner_id": int(owner_id),
            "questions": questions,
            "index": 0,
            "answers": {},
            "is_daily": bool(is_daily),
            "status": "active",
            "created_at": to_iso(now),
            "updated_at": to_iso(now),
        }
        self.db.save_quiz_session(session)
        return {"session": session, "question": questions[0], "index": 0, "resumed": False}

    def _get_session(self, session_id: str) -> dict[str, Any] | None:
        session = self.db.get_quiz_session(session_id)
        if session is None or session["status"] != "active":
            return None
        return session

    def _save(self, session: dict[str, Any], now: datetime) -> None:
        session["updated_at"] = to_iso(now)
        self.db.save_quiz_session(session)

    def _result_payload(self, session: dict[str, Any], q_index: int) -> dict[str, Any]:
        question = session["questions"][q_index]
        answer = session["answers"][str(q_index)]
        return {
            "session": session,
            "question": question,
            "q_index": q_index,
            "answer": answer,
            "word": self.db.get_word(question["word_id"]),
            "is_last": q_index == len(session["questions"]) - 1,
        }

    def _grade_answer(
        self,
        session: dict[str, Any],
        q_index: int,
        rating: Any,
        now: datetime,
        auto: bool,
        chosen: str | None = None,
    ) -> dict[str, Any]:
        question = session["questions"][q_index]
        word = self.db.get_word(question["word_id"])
        if word is None:
            return {"error": "word_not_found"}
        pre = _pre_state(word)
        result = grade_word(self.db, question["word_id"], rating, self.scheduler, now=now)
        session["answers"][str(q_index)] = {
            "rating": int(rating),
            "correct": bool(result["correct"]),
            "auto": bool(auto),
            "chosen": chosen,
            "pre_state": pre,
            "review_log_id": result["review_log_id"],
            "reviewed_at": to_iso(now),
            "due": to_iso(result["due"]),
            "scheduled_days": result["scheduled_days"],
        }
        session["index"] = q_index + 1
        self._save(session, now)
        return self._result_payload(session, q_index)

    def answer(self, session_id: str, q_index: int, option_index: int, now: datetime | None = None) -> dict[str, Any]:
        now = ensure_utc(now or utcnow())
        session = self._get_session(session_id)
        if session is None:
            return {"error": "invalid_session"}
        if str(q_index) in session["answers"]:
            return {"error": "already_answered"}
        if q_index != session["index"] or not (0 <= q_index < len(session["questions"])):
            return {"error": "stale_question"}
        question = session["questions"][q_index]
        if not (0 <= option_index < len(question["options"])):
            return {"error": "invalid_option"}
        is_correct = option_index == question["correct_index"]
        rating = rating_from_answer(is_correct)
        return self._grade_answer(
            session,
            q_index,
            rating,
            now,
            auto=True,
            chosen=question["options"][option_index],
        )

    def self_grade(self, session_id: str, q_index: int, rating_value: int, now: datetime | None = None) -> dict[str, Any]:
        now = ensure_utc(now or utcnow())
        session = self._get_session(session_id)
        if session is None:
            return {"error": "invalid_session"}
        if str(q_index) in session["answers"]:
            return {"error": "already_answered"}
        if q_index != session["index"] or not (0 <= q_index < len(session["questions"])):
            return {"error": "stale_question"}
        return self._grade_answer(session, q_index, rating_from_value(rating_value), now, auto=False)

    def override(self, session_id: str, q_index: int, rating_value: int, now: datetime | None = None) -> dict[str, Any]:
        now = ensure_utc(now or utcnow())
        session = self._get_session(session_id)
        if session is None:
            return {"error": "invalid_session"}
        key = str(q_index)
        if key not in session["answers"]:
            return {"error": "not_answered"}
        answer = session["answers"][key]
        question = session["questions"][q_index]
        rating = rating_from_value(rating_value)
        reviewed_at = from_iso(answer["reviewed_at"]) or now
        result = regrade_word(
            self.db,
            question["word_id"],
            answer["review_log_id"],
            answer["pre_state"],
            rating,
            self.scheduler,
            reviewed_at,
        )
        answer.update(
            {
                "rating": int(rating),
                "correct": bool(result["correct"]),
                "auto": False,
                "review_log_id": result["review_log_id"],
                "due": to_iso(result["due"]),
                "scheduled_days": result["scheduled_days"],
            }
        )
        self._save(session, now)
        return self._result_payload(session, q_index)

    def next(self, session_id: str, q_index: int, now: datetime | None = None) -> dict[str, Any]:
        now = ensure_utc(now or utcnow())
        session = self._get_session(session_id)
        if session is None:
            return {"error": "invalid_session"}
        if str(q_index) not in session["answers"]:
            return {"error": "not_answered"}
        if session["index"] < len(session["questions"]):
            index = session["index"]
            return {
                "done": False,
                "session": session,
                "question": session["questions"][index],
                "index": index,
            }
        total = len(session["questions"])
        score = sum(1 for answer in session["answers"].values() if answer.get("correct"))
        stats = get_stats(self.db, now)
        streak = stats["current_streak"]
        due_tomorrow = stats["due_tomorrow"]
        summary = format_quiz_summary(score, total, streak, due_tomorrow)
        self.db.append_quiz_summary(now.astimezone(self.db.tz).date(), score, total, summary, now)
        session["status"] = "completed"
        self._save(session, now)
        return {
            "done": True,
            "session": session,
            "score": score,
            "total": total,
            "streak": streak,
            "due_tomorrow": due_tomorrow,
            "summary": summary,
        }

    def get_question(self, session_id: str, q_index: int) -> dict[str, Any] | None:
        session = self._get_session(session_id)
        if session is None or not (0 <= q_index < len(session["questions"])):
            return None
        return {
            "session": session,
            "question": session["questions"][q_index],
            "q_index": q_index,
            "answered": str(q_index) in session["answers"],
        }

    def cancel(self, owner_id: int, now: datetime | None = None) -> int:
        return self.db.abandon_active_sessions(owner_id, now or utcnow())
