"""The autouse guard in conftest.py makes any real connection fail, so no test can reach an API."""

import httpx
import pytest


def test_real_http_call_is_blocked():
    with pytest.raises(RuntimeError, match="not allowed"):
        httpx.get("http://127.0.0.1:9/")


def test_llm_settings_from_the_shell_are_cleared():
    import os

    assert "LLM_PROVIDER" not in os.environ and "OPENAI_API_KEY" not in os.environ
