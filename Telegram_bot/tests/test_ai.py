from __future__ import annotations

import json
import logging

import pytest

from ai import AIError, VocabularyAI, build_prompt, extract_json, parse_response


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    def generate(self, prompt):
        self.prompts.append(prompt)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _word_json():
    return json.dumps(
        {
            "kind": "word",
            "translation": "سیب",
            "items": [
                {
                    "word": "apple",
                    "meaning": "سیب",
                    "example": "I ate an apple.",
                    "part_of_speech": "noun",
                    "pronunciation": "/ˈæp.əl/",
                }
            ],
        },
        ensure_ascii=False,
    )


def _paragraph_json():
    return json.dumps(
        {
            "kind": "paragraph",
            "translation": "او هر روز صبح کتاب می‌خواند.",
            "items": [
                {"word": "every", "meaning": "هر", "example": "Every day I walk."},
                {"word": "morning", "meaning": "صبح", "example": "Good morning!"},
                {"word": "every", "meaning": "تکراری", "example": "duplicate"},
                {"word": "", "meaning": "بدون کلمه"},
                {"word": "read", "meaning": "خواندن", "part_of_speech": "verb"},
            ],
        },
        ensure_ascii=False,
    )


def test_build_prompt_includes_user_text():
    prompt = build_prompt("  hello world  ")
    assert "hello world" in prompt
    assert "<<<" in prompt and ">>>" in prompt


def test_parse_single_word_with_code_fence():
    raw = "```json\n" + _word_json() + "\n```"
    result = parse_response(raw)
    assert result.kind == "word"
    assert result.translation == "سیب"
    assert len(result.items) == 1
    item = result.items[0]
    assert item.word == "apple"
    assert item.meaning == "سیب"
    assert item.example == "I ate an apple."
    assert item.part_of_speech == "noun"
    assert item.pronunciation == "/ˈæp.əl/"


def test_parse_paragraph_extraction_dedupes_and_skips_invalid():
    raw = "Here you go:\n" + _paragraph_json() + "\nHope this helps!"
    result = parse_response(raw)
    assert result.kind == "paragraph"
    assert result.translation == "او هر روز صبح کتاب می‌خواند."
    assert [item.word for item in result.items] == ["every", "morning", "read"]
    assert result.items[2].part_of_speech == "verb"
    assert result.items[0].example == "Every day I walk."


def test_extract_json_rejects_non_object():
    with pytest.raises(ValueError):
        extract_json("[1, 2, 3]")
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_analyze_retries_once_on_bad_json_then_succeeds():
    client = FakeClient(["not json at all", _word_json()])
    ai = VocabularyAI(client)
    result = ai.analyze("apple")
    assert result.items[0].meaning == "سیب"
    assert len(client.prompts) == 2
    assert "IMPORTANT" in client.prompts[1]


def test_analyze_retries_once_on_exception_then_succeeds():
    client = FakeClient([RuntimeError("network down"), _word_json()])
    ai = VocabularyAI(client)
    result = ai.analyze("apple")
    assert result.kind == "word"
    assert len(client.prompts) == 2


def test_analyze_fails_after_two_bad_responses():
    client = FakeClient(["bad", "still bad"])
    ai = VocabularyAI(client)
    with pytest.raises(AIError):
        ai.analyze("apple")
    assert len(client.prompts) == 2


def test_analyze_rejects_missing_items():
    client = FakeClient([json.dumps({"kind": "word"}), json.dumps({"kind": "word", "items": []})])
    ai = VocabularyAI(client)
    with pytest.raises(AIError):
        ai.analyze("apple")


def test_analyze_rejects_empty_input():
    ai = VocabularyAI(FakeClient([]))
    with pytest.raises(AIError):
        ai.analyze("   ")


def test_gemini_client_passes_timeout_to_http_options(monkeypatch):
    import google.genai as genai_module

    from ai import GeminiClient

    captured = {}

    class FakeGenaiClient:
        def __init__(self, **kwargs):
            captured.clear()
            captured.update(kwargs)

    monkeypatch.setattr(genai_module, "Client", FakeGenaiClient)

    client = GeminiClient(api_key="test-key", model="gemini-3.8-flash", timeout_seconds=30)
    assert captured["api_key"] == "test-key"
    assert captured["http_options"].timeout == 30000
    assert client.model == "gemini-3.8-flash"
    assert client.timeout_seconds == 30.0

    GeminiClient(api_key="test-key", model="m", timeout_seconds=12.5)
    assert captured["http_options"].timeout == 12500

    GeminiClient(api_key="test-key", model="m")
    assert captured["http_options"].timeout == 30000


def test_analyze_logs_success_and_failure_at_info(caplog):
    client = FakeClient([RuntimeError("timed out"), _word_json()])
    ai = VocabularyAI(client)
    with caplog.at_level(logging.INFO, logger="ai"):
        result = ai.analyze("apple")
    assert result.kind == "word"
    messages = [record.getMessage() for record in caplog.records]
    assert any(m.startswith("Gemini call failed in") and "RuntimeError" in m for m in messages)
    assert any(m.startswith("Gemini call ok in") for m in messages)


def test_analyze_timeout_raises_ai_error_after_retry(caplog):
    client = FakeClient([TimeoutError("request timed out"), TimeoutError("request timed out")])
    ai = VocabularyAI(client)
    with caplog.at_level(logging.INFO, logger="ai"):
        with pytest.raises(AIError):
            ai.analyze("apple")
    assert len(client.prompts) == 2
    failures = [r.getMessage() for r in caplog.records if "Gemini call failed" in r.getMessage()]
    assert len(failures) == 2
    assert all("TimeoutError" in message for message in failures)
