from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from db import normalize_word

logger = logging.getLogger(__name__)


class AIError(Exception):
    pass


@dataclass
class VocabItem:
    word: str
    meaning: str
    example: str = ""
    part_of_speech: str = ""
    pronunciation: str = ""


@dataclass
class AIResult:
    kind: str
    translation: str
    items: list[VocabItem] = field(default_factory=list)


@dataclass
class AgentSaveItem:
    word: str
    meaning_fa: str
    example_en: str = ""
    reason: str = ""


@dataclass
class AgentResult:
    reply: str
    save: list[AgentSaveItem] = field(default_factory=list)
    followups: list[str] = field(default_factory=list)
    remember: list[str] = field(default_factory=list)
    forget: list[int] = field(default_factory=list)
    quiz_request: bool = False


AGENT_MAX_SAVE = 8
AGENT_MAX_FOLLOWUPS = 3
AGENT_MAX_REMEMBER = 3
AGENT_MAX_FORGET = 20


PROMPT_HEADER = """You are a smart English-to-Persian vocabulary assistant inside a Telegram bot.
The user message is between <<< and >>>. It may be:
- a single English word or short phrase,
- an English paragraph, or
- an instruction (English or Persian) together with text, e.g. "translate and save the hard words".

Return ONLY one valid JSON object (no markdown, no code fences, no extra text) with this exact shape:
{"kind": "word" or "paragraph", "translation": "Persian translation/meaning", "items": [{"word": "English word or phrase", "meaning": "fluent Persian meaning", "example": "short English example sentence", "part_of_speech": "noun/verb/adjective/...", "pronunciation": "simple phonetic hint"}]}

Rules:
- Single word/phrase: kind="word", translation = its fluent Persian meaning, items has exactly one item for that word/phrase.
- Paragraph: kind="paragraph", translation = fluent Persian translation of the whole text, items = up to 12 useful vocabulary items from the text, each with a fluent Persian meaning and a short English example (from the text or a simple new sentence).
- If the user gave an instruction, follow it (e.g. focus on hard/useful words, translate only, etc.).
- part_of_speech and pronunciation may be "" if unsure.
- Never include Persian text in "word"; never leave "meaning" empty.
"""

AGENT_PROMPT_HEADER = """You are a warm, interactive Persian English-tutor inside a Telegram bot, talking to one learner.
You are NOT a dry translator: react to what the user said, address them naturally, give the meaning/translation inline where useful, and keep the conversation going (you may ask one short friendly question back). Use light emojis sparingly and vary your phrasing.

Decide on your own what to say, which vocabulary is worth saving, and what follow-up buttons to offer.

Return ONLY one valid JSON object (no markdown, no code fences, no extra text) with this exact shape:
{"reply": "your Persian reply (plain text, no markdown/HTML)", "save": [{"word": "English word or phrase", "meaning_fa": "Persian meaning", "example_en": "short English example", "reason": "short Persian reason why it is worth saving"}], "followups": ["short Persian button label", "...", "..."], "remember": ["short durable note about the user"], "forget": [12], "quiz_request": false}

Rules:
- reply: warm, interactive Persian (RTL-friendly), plain text only (no markdown, no HTML, no code fences), ideally under 1200 characters. Include the Persian meaning/translation of the user's text inline where useful.
- save: the vocabulary items YOU judge important/useful for this learner (max 8). Only save words/phrases that actually appear in the user's message or in your reply. Each item needs word, meaning_fa, example_en and a short reason. If nothing is worth saving, return [].
- followups: up to 3 short Persian labels for the most likely next actions, e.g. «مثال بیشتر», «مترادف و متضاد», «در جمله به‌کار ببر», «کوئیز از این کلمه‌ها», «ترجمه کامل متن». Return [] if none fit.
- remember: up to 3 short durable notes about the user worth remembering long-term (level, interests, recurring mistakes, preferences like «همیشه مثال کوتاه بخواد»). Only genuinely durable facts; return [] if none.
- forget: list of memory note ids (from the memory notes below) that are clearly outdated or wrong and should be dropped; otherwise [].
- quiz_request: true only if the user is asking for a quiz from their saved words (e.g. «از کلماتم کوئیز بگیر»), otherwise false.
- Use the conversation history, memory notes and vocabulary context below to personalize your reply (reference earlier words, progress, due words for spaced-repetition nudges).
"""

RETRY_SUFFIX = (
    "\n\nIMPORTANT: Your previous answer was not valid JSON. "
    "Return ONLY the JSON object, with no markdown fences and no extra text."
)


def build_prompt(text: str) -> str:
    return f"{PROMPT_HEADER}\n<<<\n{text.strip()}\n>>>\n"


def strip_code_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
        text = text.strip()
    return text


def extract_json(raw: str) -> dict[str, Any]:
    text = strip_code_fences(raw)
    if not text:
        raise ValueError("empty AI response")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object found in AI response")
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("AI response JSON is not an object")
    return data


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).strip().split())


def parse_ai_result(data: dict[str, Any]) -> AIResult:
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("AI response has no items list")
    items: list[VocabItem] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        word = _clean_str(raw.get("word"))
        meaning = _clean_str(raw.get("meaning"))
        if not word or not meaning:
            continue
        key = normalize_word(word)
        if not key or key in seen:
            continue
        seen.add(key)
        items.append(
            VocabItem(
                word=word,
                meaning=meaning,
                example=_clean_str(raw.get("example")),
                part_of_speech=_clean_str(raw.get("part_of_speech")),
                pronunciation=_clean_str(raw.get("pronunciation")),
            )
        )
        if len(items) >= 20:
            break
    if not items:
        raise ValueError("AI response contains no valid vocabulary items")
    kind = _clean_str(data.get("kind")).lower()
    if kind not in ("word", "paragraph"):
        kind = "word" if len(items) == 1 else "paragraph"
    if len(items) > 1:
        kind = "paragraph"
    translation = _clean_str(data.get("translation"))
    if not translation:
        translation = items[0].meaning if kind == "word" else ""
    return AIResult(kind=kind, translation=translation, items=items)


def parse_response(raw: str) -> AIResult:
    return parse_ai_result(extract_json(raw))


def build_agent_prompt(
    user_text: str,
    *,
    memory_text: str = "",
    vocab_context: str = "",
    history: str = "",
) -> str:
    return (
        AGENT_PROMPT_HEADER
        + "\n\n--- Conversation so far (oldest to newest) ---\n"
        + (history or "(no previous messages)")
        + "\n\n--- Long-term memory notes (id: note) ---\n"
        + (memory_text or "(none)")
        + "\n\n--- Vocabulary context ---\n"
        + (vocab_context or "(none)")
        + "\n\n--- Current user message ---\n<<<\n"
        + user_text.strip()
        + "\n>>>\n"
    )


def _match_text(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _word_appears(word: str, haystack: str) -> bool:
    needle = _match_text(word).strip(" \t\r\n.,;:!?\"'()[]{}«»“”‘’")
    if not needle:
        return False
    pattern = r"(?<!\w)" + re.escape(needle) + r"(?!\w)"
    return re.search(pattern, haystack) is not None


def parse_agent_response(raw: str, user_text: str = "") -> AgentResult:
    data = extract_json(raw)
    reply = _clean_str(data.get("reply"))
    if not reply:
        raise ValueError("agent response has no reply")
    haystack = _match_text(user_text + "\n" + reply)

    save: list[AgentSaveItem] = []
    seen: set[str] = set()
    raw_save = data.get("save")
    if isinstance(raw_save, list):
        for raw_item in raw_save:
            if not isinstance(raw_item, dict):
                continue
            word = _clean_str(raw_item.get("word"))
            meaning = _clean_str(raw_item.get("meaning_fa") or raw_item.get("meaning"))
            if not word or not meaning:
                continue
            key = normalize_word(word)
            if not key or key in seen:
                continue
            if not _word_appears(word, haystack):
                continue
            seen.add(key)
            save.append(
                AgentSaveItem(
                    word=word,
                    meaning_fa=meaning,
                    example_en=_clean_str(raw_item.get("example_en") or raw_item.get("example")),
                    reason=_clean_str(raw_item.get("reason")),
                )
            )
            if len(save) >= AGENT_MAX_SAVE:
                break

    followups: list[str] = []
    raw_followups = data.get("followups")
    if isinstance(raw_followups, list):
        for raw_label in raw_followups:
            label = _clean_str(raw_label)[:60]
            if label and label not in followups:
                followups.append(label)
            if len(followups) >= AGENT_MAX_FOLLOWUPS:
                break

    remember: list[str] = []
    raw_remember = data.get("remember")
    if isinstance(raw_remember, list):
        for raw_note in raw_remember:
            note = _clean_str(raw_note)[:200]
            if note and note not in remember:
                remember.append(note)
            if len(remember) >= AGENT_MAX_REMEMBER:
                break

    forget: list[int] = []
    raw_forget = data.get("forget")
    if isinstance(raw_forget, list):
        for raw_id in raw_forget:
            try:
                note_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if note_id > 0 and note_id not in forget:
                forget.append(note_id)
            if len(forget) >= AGENT_MAX_FORGET:
                break

    return AgentResult(
        reply=reply,
        save=save,
        followups=followups,
        remember=remember,
        forget=forget,
        quiz_request=bool(data.get("quiz_request")),
    )


class GeminiClient:
    def __init__(self, api_key: str, model: str, timeout_seconds: float = 30.0):
        from google import genai
        from google.genai import types

        self.timeout_seconds = float(timeout_seconds)
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=int(round(self.timeout_seconds * 1000))),
        )
        self.model = model

    def generate(self, prompt: str) -> str:
        response = self._client.models.generate_content(
            model=self.model,
            contents=prompt,
            config={"response_mime_type": "application/json"},
        )
        text = getattr(response, "text", None)
        if not text:
            raise AIError("empty response from Gemini")
        return text


class VocabularyAI:
    def __init__(self, client: Any, model: str = ""):
        self.client = client
        self.model = model

    def analyze(self, text: str) -> AIResult:
        text = (text or "").strip()
        if not text:
            raise AIError("empty input")
        prompt = build_prompt(text)
        last_error: Exception | None = None
        for attempt in range(2):
            started = time.monotonic()
            try:
                raw = self.client.generate(prompt if attempt == 0 else prompt + RETRY_SUFFIX)
                result = parse_response(raw)
                logger.info("Gemini call ok in %.1fs", time.monotonic() - started)
                return result
            except Exception as exc:
                last_error = exc
                logger.info(
                    "Gemini call failed in %.1fs: %s: %s",
                    time.monotonic() - started,
                    type(exc).__name__,
                    str(exc)[:300],
                )
                if attempt == 0:
                    # Brief backoff so the retry does not immediately hammer a
                    # rate-limited or recovering API.
                    time.sleep(1.0)
        raise AIError(f"AI request failed after retry: {last_error}") from last_error

    def agent_reply(
        self,
        user_text: str,
        *,
        memory_text: str = "",
        vocab_context: str = "",
        history: str = "",
    ) -> AgentResult:
        user_text = (user_text or "").strip()
        if not user_text:
            raise AIError("empty input")
        prompt = build_agent_prompt(
            user_text,
            memory_text=memory_text,
            vocab_context=vocab_context,
            history=history,
        )
        started = time.monotonic()
        try:
            raw = self.client.generate(prompt)
            result = parse_agent_response(raw, user_text)
            logger.info("Gemini call ok in %.1fs", time.monotonic() - started)
            return result
        except Exception as exc:
            logger.info(
                "Gemini call failed in %.1fs: %s: %s",
                time.monotonic() - started,
                type(exc).__name__,
                str(exc)[:300],
            )
            raise AIError(f"AI agent request failed: {exc}") from exc
