"""The key of a cached step (task 2.6): everything the model call depends on is in it."""

from __future__ import annotations

import re

import pytest

from app.cli.eval_pacing import PacedLLM
from app.domain import step_key as keys
from app.llm.keyword import KeywordLLM
from app.llm.ollama_provider import OllamaProvider
from app.llm.openai_provider import OpenAIProvider

CALL = {
    "step": "classify",
    "model": "m-1",
    "identity": {"provider": "openai", "base_url": None, "reasoning_effort": "low"},
    "system": "sys",
    "prompt": "text",
    "schema": {"type": "object"},
    "max_output_tokens": 100,
    "think": None,
}


def test_the_same_call_has_the_same_key_however_its_settings_are_ordered():
    reordered = {**CALL, "identity": dict(reversed(CALL["identity"].items()))}
    assert keys.step_key(**CALL) == keys.step_key(**reordered)
    assert re.fullmatch(r"[0-9a-f]{64}", keys.step_key(**CALL))


@pytest.mark.parametrize(
    "change",
    [
        {"step": "urgency"},
        {"model": "m-2"},
        {"identity": {**CALL["identity"], "provider": "ollama"}},
        {"identity": {**CALL["identity"], "base_url": "http://other"}},
        {"identity": {**CALL["identity"], "reasoning_effort": "high"}},
        {"system": "sys!"},
        {"prompt": "text!"},
        {"schema": {"type": "array"}},
        {"max_output_tokens": None},
        {"think": False},
    ],
)
def test_any_change_to_the_call_changes_the_key(change):
    assert keys.step_key(**{**CALL, **change}) != keys.step_key(**CALL)


def test_text_cannot_move_between_fields():
    moved = {**CALL, "system": "syste", "prompt": "xt"}
    assert keys.step_key(**{**CALL, "system": "sys", "prompt": "text"}) != keys.step_key(**moved)


def test_a_new_format_version_changes_every_key(monkeypatch):
    before = keys.step_key(**CALL)
    monkeypatch.setattr(keys, "KEY_VERSION", keys.KEY_VERSION + 1)
    assert keys.step_key(**CALL) != before


def test_every_provider_says_what_it_is():
    openai = OpenAIProvider(api_key="test", model="m", timeout_s=1, reasoning_effort="low")
    ollama = OllamaProvider(base_url="http://localhost:11434", model="m", timeout_s=1)
    assert openai.identity == {
        "provider": "openai",
        "base_url": None,
        "reasoning_effort": "low",
        "strict_schema": "True",
    }
    assert ollama.identity == {"provider": "ollama", "base_url": "http://localhost:11434", "temperature": "0"}
    assert PacedLLM(ollama, pacer=None, on_refused=None).identity == ollama.identity
    assert KeywordLLM().identity == {"provider": "baseline"}
