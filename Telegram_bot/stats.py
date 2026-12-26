from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from db import Database, ensure_utc, from_iso, local_day_bounds, to_iso, utcnow
from fsrs_scheduler import ALL_STATES, STATE_NEW, card_from_word

# Persian weekday names indexed by datetime.weekday() (Monday == 0).
WEEKDAYS = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]


def compute_streaks(review_dates: set[date], today: date) -> tuple[int, int]:
    current = 0
    if today in review_dates:
        cursor: date | None = today
    elif (today - timedelta(days=1)) in review_dates:
        cursor = today - timedelta(days=1)
    else:
        cursor = None
    while cursor is not None and cursor in review_dates:
        current += 1
        cursor -= timedelta(days=1)

    longest = 0
    run = 0
    previous: date | None = None
    for day in sorted(review_dates):
        if previous is not None and (day - previous).days == 1:
            run += 1
        else:
            run = 1
        longest = max(longest, run)
        previous = day
    return current, longest


def get_stats(db: Database, now: datetime | None = None) -> dict[str, Any]:
    now = ensure_utc(now or utcnow())
    tz = db.tz
    today = now.astimezone(tz).date()
    today_start, today_end = local_day_bounds(today, tz)
    week_start, _ = local_day_bounds(today - timedelta(days=6), tz)
    month_start, _ = local_day_bounds(today - timedelta(days=29), tz)
    tomorrow = today + timedelta(days=1)
    tomorrow_start, tomorrow_end = local_day_bounds(tomorrow, tz)
    conn = db.conn

    total_words = int(conn.execute("SELECT COUNT(*) AS n FROM words").fetchone()["n"])
    by_state = {state: 0 for state in ALL_STATES}
    for row in conn.execute("SELECT state, COUNT(*) AS n FROM words GROUP BY state"):
        by_state[row["state"]] = int(row["n"])

    due_today = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM words WHERE state != ? AND due IS NOT NULL AND due < ?",
            (STATE_NEW, to_iso(today_end)),
        ).fetchone()["n"]
    )
    due_now = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM words WHERE state != ? AND due IS NOT NULL AND due <= ?",
            (STATE_NEW, to_iso(now)),
        ).fetchone()["n"]
    )

    def review_counts(start_iso: str, end_iso: str) -> tuple[int, int]:
        row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(correct), 0) AS c FROM review_log WHERE reviewed_at >= ? AND reviewed_at < ?",
            (start_iso, end_iso),
        ).fetchone()
        return int(row["n"]), int(row["c"])

    reviews_today, correct_today = review_counts(to_iso(today_start), to_iso(today_end))
    reviews_7d, correct_7d = review_counts(to_iso(week_start), to_iso(today_end))
    reviews_30d, correct_30d = review_counts(to_iso(month_start), to_iso(today_end))
    overall = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(correct), 0) AS c FROM review_log").fetchone()
    reviews_overall, correct_overall = int(overall["n"]), int(overall["c"])

    review_dates = {
        from_iso(row["reviewed_at"]).astimezone(tz).date()
        for row in conn.execute("SELECT reviewed_at FROM review_log")
    }
    current_streak, longest_streak = compute_streaks(review_dates, today)

    retentions: list[float] = []
    for row in conn.execute(
        "SELECT * FROM words WHERE state != ? AND stability IS NOT NULL AND last_review IS NOT NULL",
        (STATE_NEW,),
    ):
        card = card_from_word(dict(row), now)
        value = card.get_retrievability(now)
        if value is not None:
            retentions.append(float(value))
    predicted_retention = sum(retentions) / len(retentions) if retentions else None

    horizon = today + timedelta(days=6)
    forecast_counts = {today + timedelta(days=i): 0 for i in range(7)}
    for row in conn.execute("SELECT due FROM words WHERE state != ? AND due IS NOT NULL", (STATE_NEW,)):
        due_local = from_iso(row["due"]).astimezone(tz).date()
        if due_local < today:
            forecast_counts[today] += 1
        elif due_local <= horizon:
            forecast_counts[due_local] += 1
    forecast = [
        {
            "date": (today + timedelta(days=i)).isoformat(),
            "weekday": WEEKDAYS[(today + timedelta(days=i)).weekday()],
            "count": forecast_counts[today + timedelta(days=i)],
        }
        for i in range(7)
    ]

    due_tomorrow = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM words WHERE state != ? AND due IS NOT NULL AND due >= ? AND due < ?",
            (STATE_NEW, to_iso(tomorrow_start), to_iso(tomorrow_end)),
        ).fetchone()["n"]
    )

    daily = db.get_daily_stats(today)
    summaries = [
        line.strip()
        for line in ((daily or {}).get("summary") or "").splitlines()
        if line.strip()
    ]

    return {
        "now": now,
        "today": today.isoformat(),
        "total_words": total_words,
        "by_state": by_state,
        "due_today": due_today,
        "due_now": due_now,
        "reviews_today": reviews_today,
        "correct_today": correct_today,
        "reviews_7d": reviews_7d,
        "correct_7d": correct_7d,
        "reviews_30d": reviews_30d,
        "correct_30d": correct_30d,
        "reviews_overall": reviews_overall,
        "correct_overall": correct_overall,
        "accuracy_today": (correct_today / reviews_today) if reviews_today else None,
        "accuracy_overall": (correct_overall / reviews_overall) if reviews_overall else None,
        "retention_30d": (correct_30d / reviews_30d) if reviews_30d else None,
        "predicted_retention": predicted_retention,
        "current_streak": current_streak,
        "longest_streak": longest_streak,
        "due_tomorrow": due_tomorrow,
        "forecast": forecast,
        "today_summaries": summaries,
    }


def format_quiz_summary(score: int, total: int, streak: int, due_tomorrow: int) -> str:
    return f"📊 {score}/{total} درست | 🔥 استریک: {streak} روز | 📅 فردا: {due_tomorrow} کلمه"


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{round(value * 100)}%"


def format_stats(stats: dict[str, Any]) -> str:
    bs = stats["by_state"]
    lines = [
        "📊 پیشرفت واژگان",
        "",
        f"📚 کل کلمات: {stats['total_words']}",
        f"🆕 جدید: {bs['new']} | 📖 در حال یادگیری: {bs['learning']}",
        f"🔁 مرور: {bs['review']} | ⚠️ بازآموزی: {bs['relearning']}",
        "",
        f"📅 سررسید امروز: {stats['due_today']} کلمه (آماده مرور: {stats['due_now']})",
        f"🗓 مرور امروز: {stats['reviews_today']} | ۷ روز اخیر: {stats['reviews_7d']}",
        (
            f"🎯 دقت امروز: {_pct(stats['accuracy_today'])} "
            f"({stats['correct_today']}/{stats['reviews_today']}) | "
            f"کل: {_pct(stats['accuracy_overall'])} "
            f"({stats['correct_overall']}/{stats['reviews_overall']})"
        ),
        f"🔥 استریک فعلی: {stats['current_streak']} روز | 🏆 بیشترین: {stats['longest_streak']} روز",
        (
            f"🧠 یادآوری ۳۰ روز اخیر: {_pct(stats['retention_30d'])} | "
            f"پیش‌بینی FSRS: {_pct(stats['predicted_retention'])}"
        ),
        "",
        "📈 پیش‌بینی ۷ روز آینده:",
    ]
    max_count = max((d["count"] for d in stats["forecast"]), default=0)
    for day in stats["forecast"]:
        count = day["count"]
        if count > 0 and max_count > 0:
            bar = "▇" * max(1, round(count / max_count * 10))
            lines.append(f"{day['weekday']} {bar} {count}")
        else:
            lines.append(f"{day['weekday']} 0")
    if stats["today_summaries"]:
        lines.append("")
        lines.append("📝 خلاصه آزمون‌های امروز:")
        lines.extend(stats["today_summaries"])
    return "\n".join(lines)
