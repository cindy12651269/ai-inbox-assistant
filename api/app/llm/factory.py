"""Pick the LLM provider from settings (environment only, never a file)."""

from __future__ import annotations

from app.config import Settings
from app.llm.base import LLMConfigError, LLMProvider
from app.llm.keyword import KeywordLLM


def make_llm(settings: Settings) -> LLMProvider:
    """`LLM_PROVIDER=openai|ollama|baseline`. Unset means the offline keyword baseline.

    A chosen provider with missing settings is an error, never a silent fall back to the baseline:
    otherwise a misconfigured deployment would quietly produce baseline drafts.
    """
    provider = settings.llm_provider
    if provider in (None, "baseline"):
        return KeywordLLM()
    if provider == "openai":
        if not settings.openai_api_key or not settings.openai_model:
            raise LLMConfigError("LLM_PROVIDER=openai needs OPENAI_API_KEY and OPENAI_MODEL")
        from app.llm.openai_provider import OpenAIProvider

        return OpenAIProvider(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            base_url=settings.openai_base_url,
            timeout_s=settings.llm_timeout_s,
            input_usd_per_mtok=settings.openai_input_usd_per_mtok,
            output_usd_per_mtok=settings.openai_output_usd_per_mtok,
        )
    if provider == "ollama":
        if not settings.ollama_model:
            raise LLMConfigError("LLM_PROVIDER=ollama needs OLLAMA_MODEL")
        from app.llm.ollama_provider import OllamaProvider

        return OllamaProvider(
            base_url=settings.ollama_base_url, model=settings.ollama_model, timeout_s=settings.llm_timeout_s
        )
    raise LLMConfigError("LLM_PROVIDER must be openai, ollama or baseline")


def describe(llm: LLMProvider) -> str:
    if llm.is_baseline:
        return f"llm={llm.model} (offline keyword baseline, not a model)"
    return f"llm={llm.model}"
