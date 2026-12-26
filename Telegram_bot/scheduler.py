from __future__ import annotations

import logging
from datetime import time
from zoneinfo import ZoneInfo

from telegram.ext import Application, ContextTypes

from config import format_hhmm, parse_hhmm
from db import utcnow
from ui import send_question

logger = logging.getLogger(__name__)

DAILY_JOB_NAME = "daily_quiz"
MISFIRE_GRACE_SECONDS = 6 * 3600


def resolve_owner_id(services: object) -> int | None:
    if services.config.owner_telegram_id is not None:
        return services.config.owner_telegram_id
    stored = services.db.get_setting("owner_id")
    if stored and str(stored).strip().isdigit():
        return int(stored)
    return None


def schedule_daily_job(application: Application, services: object) -> None:
    job_queue = application.job_queue
    if job_queue is None:
        logger.warning("JobQueue is not available; scheduled quizzes are disabled.")
        return
    for job in job_queue.get_jobs_by_name(DAILY_JOB_NAME):
        job.schedule_removal()
    hour, minute = parse_hhmm(services.db.get_setting("quiz_time", services.config.quiz_time))
    tz = ZoneInfo(services.config.tz)
    job = job_queue.run_daily(
        daily_quiz_job,
        time=time(hour=hour, minute=minute, tzinfo=tz),
        name=DAILY_JOB_NAME,
        job_kwargs={
            "misfire_grace_time": MISFIRE_GRACE_SECONDS,
            "coalesce": True,
            "max_instances": 1,
        },
    )
    services.daily_job = job
    logger.info("Daily quiz scheduled at %s (%s)", format_hhmm(hour, minute), services.config.tz)


async def daily_quiz_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    services = context.application.bot_data["services"]
    await maybe_send_daily_quiz(context.application, services, catch_up=False)


async def maybe_send_daily_quiz(application: Application, services: object, catch_up: bool = False) -> bool:
    db = services.db
    if db.get_setting("quiz_paused", "0") == "1":
        return False
    owner_id = resolve_owner_id(services)
    if owner_id is None:
        return False
    now = utcnow()
    local_now = now.astimezone(db.tz)
    today = local_now.date().isoformat()
    if db.get_setting("last_quiz_date") == today:
        return False
    hour, minute = parse_hhmm(db.get_setting("quiz_time", services.config.quiz_time))
    scheduled_today = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if catch_up and local_now < scheduled_today:
        return False

    previous = db.get_setting("last_quiz_date")
    db.set_setting("last_quiz_date", today)
    try:
        result = services.quiz_service.start_session(owner_id, now=now, is_daily=True)
        if result is None:
            text = "☀️ سلام! امروز کلمه‌ای برای مرور نداری. یک کلمه یا پاراگراف جدید بفرست تا ذخیره شود."
            await application.bot.send_message(chat_id=owner_id, text=text)
            return True
        await send_question(
            application.bot,
            owner_id,
            result["session"],
            result["index"],
            header="☀️ آزمون روزانه",
        )
        return True
    except Exception:
        if previous is None:
            db.delete_setting("last_quiz_date")
        else:
            db.set_setting("last_quiz_date", previous)
        logger.exception("Failed to send daily quiz")
        return False
