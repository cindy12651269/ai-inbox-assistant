"""Text embeddings for the knowledge base: a local Ollama model, or an offline baseline (ADR 0014).

Callers pass masked text only. As with the LLM providers, there are no retries here: every call is
one audited call.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

import httpx

from app.config import Settings
from app.llm.base import LLMConfigError

Kind = Literal["document", "query"]
MAX_MODEL_NAME = 128  # the column that stores it


class EmbeddingError(RuntimeError):
    """The reply was unusable. The message never quotes the input or the reply."""


@dataclass(frozen=True)
class EmbeddingResponse:
    vectors: tuple[tuple[float, ...], ...]  # one per input, same order, same length
    tokens: int | None  # None when not reported
    cost_usd: Decimal | None


class Embedder(Protocol):
    model: str  # stored with every vector: vectors of different models are never compared
    is_baseline: bool
    min_similarity: float  # cosine; a passage below it is not a vector match

    def embed(self, texts: Sequence[str], *, kind: Kind) -> EmbeddingResponse: ...


_WORD = re.compile(r"[a-z0-9]+")


class HashingEmbedder:
    """Offline and deterministic: each word adds to one bucket. **Not a model**: it only measures
    shared words. For tests, CI and a demo without Ollama."""

    model = "hashing-baseline-v1"
    is_baseline = True
    min_similarity = 0.15  # shared words only: unrelated texts score close to 0
    DIMENSIONS = 256

    def embed(self, texts: Sequence[str], *, kind: Kind) -> EmbeddingResponse:
        return EmbeddingResponse(tuple(self._vector(t) for t in texts), None, Decimal("0"))

    def _vector(self, text: str) -> tuple[float, ...]:
        v = [0.0] * self.DIMENSIONS
        v[0] = 1e-3  # never all zero: cosine distance to a zero vector is undefined
        for word in _WORD.findall(text.lower()):
            v[int.from_bytes(hashlib.sha256(word.encode()).digest()[:4]) % self.DIMENSIONS] += 1.0
        norm = math.sqrt(sum(x * x for x in v))
        return tuple(x / norm for x in v)


# nomic models are trained with a task prefix on every input.
_NOMIC_PREFIX = {"document": "search_document: ", "query": "search_query: "}


class OllamaEmbedder:
    is_baseline = False
    min_similarity = 0.5  # a first value; the retrieval eval (#14) tunes it

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_s: float,
        transport: httpx.BaseTransport | None = None,  # tests pass a mock transport
    ) -> None:
        self.model = model
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)

    def embed(self, texts: Sequence[str], *, kind: Kind) -> EmbeddingResponse:
        prefix = _NOMIC_PREFIX[kind] if self.model.startswith("nomic-") else ""
        response = self._client.post(
            "/api/embed",
            # truncate=False: an input over the model's context is an error, not a silent cut.
            json={"model": self.model, "input": [prefix + t for t in texts], "truncate": False},
        )
        response.raise_for_status()
        body = response.json()
        tokens = body.get("prompt_eval_count")
        return EmbeddingResponse(
            _vectors(body.get("embeddings"), len(texts)),
            None if tokens is None else int(tokens),
            Decimal("0"),  # runs on your own hardware
        )


def _vectors(raw: object, expected: int) -> tuple[tuple[float, ...], ...]:
    if not isinstance(raw, list) or len(raw) != expected:
        raise EmbeddingError("the reply does not hold one vector per input")
    try:
        vectors = tuple(tuple(float(x) for x in v) for v in raw)
    except (TypeError, ValueError):
        raise EmbeddingError("a vector is not a list of numbers") from None
    if len({len(v) for v in vectors}) != 1 or not all(
        any(v) and all(math.isfinite(x) for x in v) for v in vectors
    ):
        raise EmbeddingError("vectors must be non-zero, finite and of one length")
    return vectors


def make_embedder(settings: Settings) -> Embedder:
    """`EMBEDDING_PROVIDER=ollama|baseline`. The same rules as `make_llm`: a configured model with no
    provider is an error, and a chosen provider never falls back to the baseline silently."""
    provider, model = settings.embedding_provider, settings.ollama_embedding_model
    if provider is None and model:
        raise LLMConfigError("OLLAMA_EMBEDDING_MODEL is set but EMBEDDING_PROVIDER is not")
    if provider in (None, "baseline"):
        return HashingEmbedder()
    if provider != "ollama":
        raise LLMConfigError("EMBEDDING_PROVIDER must be ollama or baseline")
    if not model or len(model) > MAX_MODEL_NAME:
        raise LLMConfigError("EMBEDDING_PROVIDER=ollama needs OLLAMA_EMBEDDING_MODEL (up to 128 chars)")
    return OllamaEmbedder(base_url=settings.ollama_base_url, model=model, timeout_s=settings.llm_timeout_s)
