"""Turn a Pydantic model into a JSON schema that structured-output APIs accept.

OpenAI strict mode and Ollama's `format` both want a closed, self-contained object schema:
every property required, no extra keys, no `$ref`. Validation keywords some providers reject
(lengths, bounds, item counts) are dropped here; the flow still enforces all of them with the
full Pydantic model, so dropping them only loosens the hint, never the check.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

_DROP = frozenset(
    {
        "title",
        "default",
        "description",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minItems",
        "maxItems",
        "pattern",
        "format",
    }
)


def _resolve(node: Any, defs: dict[str, Any]) -> Any:
    if isinstance(node, list):
        return [_resolve(n, defs) for n in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return _resolve(defs[node["$ref"].rsplit("/", 1)[-1]], defs)
    out = {
        k: _resolve(v, defs) for k, v in node.items() if k not in _DROP and k not in ("$defs", "properties")
    }
    if "properties" in node:
        # Property names are data, not keywords: never drop one called e.g. "title".
        out["properties"] = {name: _resolve(sub, defs) for name, sub in node["properties"].items()}
    if out.get("type") == "object" and "properties" in out:
        out["required"] = list(out["properties"])
        out["additionalProperties"] = False
    return out


def provider_schema(model: type[BaseModel]) -> dict[str, Any]:
    raw = model.model_json_schema()
    return _resolve(raw, raw.get("$defs", {}))
