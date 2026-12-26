from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_QUIZ_TIME = "08:00"
DEFAULT_TZ = "Asia/Tehran"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_TIMEOUT_SECONDS = 30.0
PROXY_ENV_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")
DEFAULT_AGENT_MODE = "smart"
DEFAULT_CONTEXT_MESSAGES = 16
AGENT_MODES = ("smart", "classic")
DEFAULT_DESIRED_RETENTION = 0.9
DEFAULT_DAILY_NEW_LIMIT = 10
DEFAULT_QUIZ_SIZE = 10

_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


class ConfigError(Exception):
    pass


def parse_hhmm(value: str) -> tuple[int, int]:
    text = (value or "").strip()
    match = _HHMM_RE.match(text)
    if not match:
        raise ValueError("زمان باید به شکل HH:MM باشد (مثلاً 08:00)")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("ساعت باید بین 00:00 تا 23:59 باشد")
    return hour, minute


def format_hhmm(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    gemini_api_key: str
    owner_telegram_id: int | None = None
    quiz_time: str = DEFAULT_QUIZ_TIME
    tz: str = DEFAULT_TZ
    gemini_model: str = DEFAULT_GEMINI_MODEL
    gemini_timeout_seconds: float = DEFAULT_GEMINI_TIMEOUT_SECONDS
    proxy_env: dict[str, str] = field(default_factory=dict)
    agent_mode: str = DEFAULT_AGENT_MODE
    context_messages: int = DEFAULT_CONTEXT_MESSAGES
    desired_retention: float = DEFAULT_DESIRED_RETENTION
    daily_new_limit: int = DEFAULT_DAILY_NEW_LIMIT
    quiz_size: int = DEFAULT_QUIZ_SIZE
    db_path: Path = BASE_DIR / "data" / "vocab.db"

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.tz)


def _parse_int(raw: str | None, default: int, name: str, minimum: int = 0, maximum: int | None = None) -> int:
    text = (raw or "").strip()
    if not text:
        return default
    try:
        value = int(text)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer.") from exc
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f">= {minimum}" if maximum is None else f"between {minimum} and {maximum}"
        raise ConfigError(f"{name} must be {bounds}.")
    return value


def load_config(env: dict[str, str] | None = None, *, load_dotenv_file: bool = True) -> Config:
    if env is None:
        if load_dotenv_file:
            load_dotenv(BASE_DIR / ".env")
        env = dict(os.environ)

    token = (env.get("TELEGRAM_BOT_TOKEN") or "").strip()
    api_key = (env.get("GEMINI_API_KEY") or "").strip()
    if not token:
        raise ConfigError("TELEGRAM_BOT_TOKEN is missing. Copy .env.example to .env and fill it in.")
    if not api_key:
        raise ConfigError("GEMINI_API_KEY is missing. Copy .env.example to .env and fill it in.")

    owner_raw = (env.get("OWNER_TELEGRAM_ID") or "").strip()
    owner_id: int | None = None
    if owner_raw:
        try:
            owner_id = int(owner_raw)
        except ValueError as exc:
            raise ConfigError("OWNER_TELEGRAM_ID must be a numeric Telegram user id.") from exc

    quiz_time_raw = (env.get("QUIZ_TIME") or DEFAULT_QUIZ_TIME).strip()
    try:
        hour, minute = parse_hhmm(quiz_time_raw)
    except ValueError as exc:
        raise ConfigError(f"QUIZ_TIME is invalid: {exc}") from exc
    quiz_time = format_hhmm(hour, minute)

    tz_name = (env.get("TZ") or DEFAULT_TZ).strip()
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(f"TZ is invalid: {tz_name}") from exc

    model = (env.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()

    timeout_raw = (env.get("GEMINI_TIMEOUT_SECONDS") or str(DEFAULT_GEMINI_TIMEOUT_SECONDS)).strip()
    try:
        timeout_seconds = float(timeout_raw)
    except ValueError as exc:
        raise ConfigError("GEMINI_TIMEOUT_SECONDS must be a number of seconds.") from exc
    if not 1 <= timeout_seconds <= 600:
        raise ConfigError("GEMINI_TIMEOUT_SECONDS must be between 1 and 600 seconds.")

    proxy_env: dict[str, str] = {}
    for key in PROXY_ENV_KEYS:
        value = (env.get(key) or env.get(key.lower()) or "").strip()
        if value:
            proxy_env[key] = value

    agent_mode = (env.get("AGENT_MODE") or DEFAULT_AGENT_MODE).strip().lower()
    if agent_mode not in AGENT_MODES:
        raise ConfigError("AGENT_MODE must be 'smart' or 'classic'.")
    context_messages = _parse_int(
        env.get("CONTEXT_MESSAGES"),
        DEFAULT_CONTEXT_MESSAGES,
        "CONTEXT_MESSAGES",
        minimum=0,
        maximum=50,
    )

    retention_raw = (env.get("DESIRED_RETENTION") or str(DEFAULT_DESIRED_RETENTION)).strip()
    try:
        retention = float(retention_raw)
    except ValueError as exc:
        raise ConfigError("DESIRED_RETENTION must be a number between 0.5 and 0.99.") from exc
    if not 0.5 <= retention <= 0.99:
        raise ConfigError("DESIRED_RETENTION must be between 0.5 and 0.99.")

    daily_new_limit = _parse_int(env.get("DAILY_NEW_LIMIT"), DEFAULT_DAILY_NEW_LIMIT, "DAILY_NEW_LIMIT", minimum=0)
    quiz_size = _parse_int(env.get("QUIZ_SIZE"), DEFAULT_QUIZ_SIZE, "QUIZ_SIZE", minimum=1, maximum=50)

    db_raw = (env.get("DB_PATH") or "").strip()
    db_path = Path(db_raw).expanduser() if db_raw else BASE_DIR / "data" / "vocab.db"
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    return Config(
        telegram_bot_token=token,
        gemini_api_key=api_key,
        owner_telegram_id=owner_id,
        quiz_time=quiz_time,
        tz=tz_name,
        gemini_model=model,
        gemini_timeout_seconds=timeout_seconds,
        proxy_env=proxy_env,
        agent_mode=agent_mode,
        context_messages=context_messages,
        desired_retention=retention,
        daily_new_limit=daily_new_limit,
        quiz_size=quiz_size,
        db_path=db_path,
    )


def apply_proxy_env(config: Config, environ: dict[str, str] | None = None) -> list[str]:
    target = os.environ if environ is None else environ
    applied: list[str] = []
    for key, value in config.proxy_env.items():
        if value:
            target[key] = value
            applied.append(key)
    return applied
