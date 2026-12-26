from __future__ import annotations

import logging
from typing import Any

from telegram.ext import Application, ApplicationBuilder

from ai import GeminiClient, VocabularyAI
from config import Config, ConfigError, apply_proxy_env, load_config
from db import Database
from fsrs_scheduler import make_scheduler
from handlers import Services, register_handlers
from quiz import QuizService
from scheduler import maybe_send_daily_quiz, schedule_daily_job

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

BOT_COMMANDS = [
    ("mode", "حالت هوشمند / ساده"),
    ("memory", "حافظه بلندمدت"),
    ("quiz", "شروع آزمون مرور"),
    ("stats", "آمار پیشرفت"),
    ("list", "لیست کلمات"),
    ("search", "جستجوی کلمه"),
    ("delete", "حذف کلمه"),
    ("export", "خروجی CSV/JSON"),
    ("schedule", "تنظیم ساعت آزمون روزانه"),
    ("pause", "توقف آزمون روزانه"),
    ("resume", "ادامه آزمون روزانه"),
    ("cancel", "لغو آزمون فعلی"),
    ("help", "راهنما"),
]


async def post_init(application: Application) -> None:
    services: Services = application.bot_data["services"]
    try:
        await application.bot.set_my_commands(BOT_COMMANDS)
    except Exception:
        logger.warning("Could not set bot commands", exc_info=True)
    schedule_daily_job(application, services)
    await maybe_send_daily_quiz(application, services, catch_up=True)


def build_application(
    config: Config,
    db: Database | None = None,
    ai: VocabularyAI | None = None,
    fsrs: Any = None,
    quiz_service: QuizService | None = None,
) -> Application:
    apply_proxy_env(config)
    db = db or Database(config.db_path, tz=config.tz)
    ai = ai or VocabularyAI(
        GeminiClient(
            config.gemini_api_key,
            config.gemini_model,
            timeout_seconds=config.gemini_timeout_seconds,
        ),
        config.gemini_model,
    )
    fsrs = fsrs or make_scheduler(config.desired_retention)
    quiz_service = quiz_service or QuizService(
        db,
        fsrs,
        quiz_size=config.quiz_size,
        daily_new_limit=config.daily_new_limit,
    )
    services = Services(config=config, db=db, ai=ai, fsrs=fsrs, quiz_service=quiz_service)
    # Handle updates concurrently (bounded) so a slow Gemini call never freezes
    # the bot while more messages or button taps queue up. All state mutations
    # below stay safe because every read-modify-write block in the handlers and
    # services is a synchronous block with no await inside.
    app = (
        ApplicationBuilder()
        .token(config.telegram_bot_token)
        .concurrent_updates(20)
        .post_init(post_init)
        .build()
    )
    app.bot_data["services"] = services
    register_handlers(app)
    return app


def main() -> None:
    try:
        config = load_config()
    except ConfigError as exc:
        raise SystemExit(f"Configuration error: {exc}")
    # build_application exports the proxy variables into the environment
    # before the Gemini client is constructed; only log the key names here.
    logger.info("proxy: %s", f"set ({', '.join(config.proxy_env)})" if config.proxy_env else "none")
    app = build_application(config)
    logger.info(
        "Bot starting (model=%s, timeout=%.0fs, retention=%.2f, tz=%s)",
        config.gemini_model,
        config.gemini_timeout_seconds,
        config.desired_retention,
        config.tz,
    )
    app.run_polling()


if __name__ == "__main__":
    main()
