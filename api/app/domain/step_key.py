"""The key of one cached model step (task 2.6). Pure.

A stored output may be reused only for the very same model call, so the key covers everything the
call depends on. The input and every earlier result are in the user prompt, and the schema's text
is also in the system prompt: a change to any of them changes the key.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

# Raise it when a stored output must no longer be reused for a reason no other field shows.
KEY_VERSION = 1


def step_key(
    *,
    step: str,
    model: str,
    identity: Mapping[str, str | None],
    system: str,
    prompt: str,
    schema: Mapping[str, Any],
    max_output_tokens: int | None,
    think: bool | None,
) -> str:
    """64 hex characters. `identity` is the provider's: its name, endpoint and settings."""
    call = {
        "version": KEY_VERSION,
        "step": step,
        "model": model,
        "identity": dict(identity),
        "system": system,
        "prompt": prompt,
        "schema": schema,
        "max_output_tokens": max_output_tokens,
        "think": think,
    }
    # One JSON document, so that no text can move from one field into the next.
    text = json.dumps(call, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()
