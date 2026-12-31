"""Chooses the provider named by LLM_PROVIDER.

To add one, write a subclass of LLMProvider, add its name to Settings.llm_provider,
and add it here.
"""

import httpx2

from app.config import Settings
from app.llm.base import LLMProvider


def provider_class(name: str) -> type[LLMProvider]:
    # Imported when needed, so that only the SDK in use is loaded.
    match name:
        case "gemini":
            from app.llm.providers.gemini import GeminiProvider

            return GeminiProvider
        case "openai":
            from app.llm.providers.openai import OpenAIProvider

            return OpenAIProvider
        case "ollama":
            from app.llm.providers.ollama import OllamaProvider

            return OllamaProvider
        case _:
            raise ValueError(f"Unknown LLM provider: {name}")


def create_provider(settings: Settings, client: httpx2.AsyncClient) -> LLMProvider:
    """Raise LLMNotConfiguredError if the provider's settings are incomplete."""
    return provider_class(settings.llm_provider).from_settings(settings, client)
