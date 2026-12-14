"""LLM provider registry. Adding a provider = adding one entry here.

Each provider is a LangChain chat-model class (imported lazily, so you only need the
package for the provider you actually use). The agent only relies on the common
`with_structured_output(...)` interface, so nothing else in the app is provider specific.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class Provider:
    name: str
    module: str
    class_name: str
    pip_package: str
    key_env: Optional[str]          # None = no API key needed (e.g. local Ollama)
    default_model: str
    # (model, api_key, timeout_s) -> constructor kwargs. Retries are disabled where the
    # class supports it: the app does its own counted retries.
    build_kwargs: Callable[[str, Optional[str], float], dict[str, Any]]
    # extra kwargs for `with_structured_output`
    structured_kwargs: dict[str, Any] = field(default_factory=dict)


PROVIDERS: dict[str, Provider] = {p.name: p for p in [
    Provider(
        "openai", "langchain_openai", "ChatOpenAI", "langchain-openai", "OPENAI_API_KEY", "gpt-4o-mini",
        lambda m, k, t: dict(model=m, api_key=k, timeout=t, max_retries=0, temperature=0),
        structured_kwargs={"method": "function_calling"},
    ),
    Provider(
        "anthropic", "langchain_anthropic", "ChatAnthropic", "langchain-anthropic", "ANTHROPIC_API_KEY",
        "claude-sonnet-5-5",
        # no temperature: current Claude models reject non-default sampling parameters
        lambda m, k, t: dict(model=m, api_key=k, timeout=t, max_retries=0),
        # forced tool calling is unsupported on newer Claude models; native JSON schema works
        structured_kwargs={"method": "json_schema"},
    ),
    Provider(
        "google", "langchain_google_genai", "ChatGoogleGenerativeAI", "langchain-google-genai",
        "GOOGLE_API_KEY", "gemini-3.5-flash-lite",
        lambda m, k, t: dict(model=m, api_key=k, request_timeout=t, retries=0, temperature=0),
    ),
    Provider(
        "mistral", "langchain_mistralai", "ChatMistralAI", "langchain-mistralai", "MISTRAL_API_KEY",
        "mistral-small-latest",
        lambda m, k, t: dict(model=m, api_key=k, timeout=int(t), max_retries=0, temperature=0),
    ),
    Provider(
        # OpenRouter speaks the OpenAI API, so it reuses ChatOpenAI with a different base URL.
        "openrouter", "langchain_openai", "ChatOpenAI", "langchain-openai", "OPENROUTER_API_KEY",
        "meta-llama/llama-3.3-70b-instruct:free",
        lambda m, k, t: dict(model=m, api_key=k, base_url="https://openrouter.ai/api/v1",
                             timeout=t, max_retries=0, temperature=0),
        structured_kwargs={"method": "function_calling"},
    ),
    Provider(
        "ollama", "langchain_ollama", "ChatOllama", "langchain-ollama", None, "llama3.1",
        lambda m, k, t: dict(model=m, client_kwargs={"timeout": t}, temperature=0),
    ),
]}

ALIASES = {
    "chatgpt": "openai", "gpt": "openai",
    "claude": "anthropic",
    "gemini": "google", "google_genai": "google", "google-genai": "google",
    "mistralai": "mistral",
    "open-router": "openrouter", "open_router": "openrouter",
}


def resolve_provider(name: str) -> Provider:
    key = (name or "").strip().lower()
    key = ALIASES.get(key, key)
    if key not in PROVIDERS:
        supported = ", ".join(sorted(PROVIDERS))
        raise ValueError(f"unknown LLM_PROVIDER '{name}'. Supported: {supported} "
                         f"(aliases: {', '.join(sorted(ALIASES))})")
    return PROVIDERS[key]


def build_chat_model(provider: str, model: str, api_key: Optional[str], timeout_s: float,
                     *, thinking: str = "", effort: str = "") -> Any:
    """Instantiate the LangChain chat model for `provider`. Makes no network call.

    `thinking` / `effort` are Anthropic-only and opt-in; settings validation rejects them elsewhere."""
    spec = resolve_provider(provider)
    try:
        cls = getattr(importlib.import_module(spec.module), spec.class_name)
    except ImportError as exc:
        raise ImportError(
            f"provider '{spec.name}' needs the '{spec.pip_package}' package: "
            f"pip install {spec.pip_package}"
        ) from exc
    kwargs = spec.build_kwargs(model, api_key, timeout_s)
    if thinking or effort:
        if spec.name != "anthropic":
            raise ValueError(f"thinking and effort settings are not supported for provider '{spec.name}'")
        if thinking:  # adaptive: the model decides when and how much to think; summaries make it visible
            kwargs["thinking"] = {"type": "adaptive", "display": thinking}
        if effort:
            kwargs["effort"] = effort
    return cls(**kwargs)
