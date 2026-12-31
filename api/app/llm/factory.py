"""Pick the LLM provider from settings (environment only, never a file)."""

from __future__ import annotations

from app.config import Settings
from app.llm.base import LLMConfigError, LLMProvider
from app.llm.keyword import KeywordLLM


def make_llm(settings: Settings) -> LLMProvider:
    """`LLM_PROVIDER=openai|anthropic|ollama|baseline`.

    Unset means the offline keyword baseline only when no model is configured either. With
    `OPENAI_MODEL`, `ANTHROPIC_MODEL` or `OLLAMA_MODEL` set but no `LLM_PROVIDER`, the intent is clearly
    a real model, so it is an error. A key or base URL alone is not enough to say which provider was meant.

    A chosen provider with missing settings is an error, never a silent fall back to the baseline:
    otherwise a misconfigured deployment would quietly produce baseline drafts.
    """
    provider = settings.llm_provider
    if provider is None:
        if models := _configured_models(settings):
            raise LLMConfigError(
                f"{' and '.join(models)} {'is' if len(models) == 1 else 'are'} set but LLM_PROVIDER "
                "is not: set LLM_PROVIDER=openai, anthropic, ollama or baseline"
            )
        return KeywordLLM()
    if provider == "baseline":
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
            reasoning_effort=settings.llm_reasoning_effort,
        )
    if provider == "anthropic":
        if not settings.anthropic_api_key or not settings.anthropic_model:
            raise LLMConfigError("LLM_PROVIDER=anthropic needs ANTHROPIC_API_KEY and ANTHROPIC_MODEL")
        from app.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(
            api_key=settings.anthropic_api_key,
            model=settings.anthropic_model,
            base_url=settings.anthropic_base_url,
            timeout_s=settings.llm_timeout_s,
            input_usd_per_mtok=settings.anthropic_input_usd_per_mtok,
            output_usd_per_mtok=settings.anthropic_output_usd_per_mtok,
            reasoning_effort=settings.llm_reasoning_effort,
        )
    if provider == "ollama":
        if not settings.ollama_model:
            raise LLMConfigError("LLM_PROVIDER=ollama needs OLLAMA_MODEL")
        from app.llm.ollama_provider import OllamaProvider

        return OllamaProvider(
            base_url=settings.ollama_base_url, model=settings.ollama_model, timeout_s=settings.llm_timeout_s
        )
    raise LLMConfigError("LLM_PROVIDER must be openai, anthropic, ollama or baseline")


def _configured_models(settings: Settings) -> list[str]:
    """Names (never values) of the model settings that are set."""
    models = (
        ("OPENAI_MODEL", settings.openai_model),
        ("ANTHROPIC_MODEL", settings.anthropic_model),
        ("OLLAMA_MODEL", settings.ollama_model),
    )
    return [name for name, value in models if value]


def describe(llm: LLMProvider, settings: Settings) -> str:
    """One line for CLI output: which LLM runs and, for the baseline, why it was chosen."""
    if llm.is_baseline:
        why = "LLM_PROVIDER=baseline" if settings.llm_provider == "baseline" else "no LLM provider configured"
        return f"llm={llm.model} (offline keyword baseline, not a model; {why})"
    return f"llm={llm.model}"
