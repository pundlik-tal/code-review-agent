"""Environment configuration, loaded and validated once at startup."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Mapping

from dotenv import load_dotenv

from app.providers import resolve_provider

logger = logging.getLogger(__name__)

AGENT_NAME = "code-review-agent"
AGENT_VERSION = "1.0.0"
PROMPT_VERSION = "1.0.0"  # must match the `# version:` header in every prompt file

MAX_ITERATIONS = 3
TARGET_SCORE = 85


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    llm_provider: str   # canonical name, e.g. "openai", "anthropic", "google"
    llm_model: str
    llm_api_key: str    # empty for keyless providers (ollama)
    langsmith_tracing: bool
    langsmith_api_key: str
    langsmith_project: str
    environment: str = "local"
    max_iterations: int = MAX_ITERATIONS
    target_score: int = TARGET_SCORE
    llm_timeout_s: float = 60.0
    llm_retries: int = 1  # extra attempts after a timeout / invalid structured output
    sandbox_timeout_s: float = 5.0


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def load_settings(
    env: Mapping[str, str] | None = None, *, require_llm: bool = True
) -> Settings:
    """Build Settings from the environment (loading `.env` first unless `env` is given)."""
    if env is None:
        load_dotenv(override=False)
        env = os.environ

    try:
        provider = resolve_provider(env.get("LLM_PROVIDER") or "openai")
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    api_key = (env.get(provider.key_env) or "").strip() if provider.key_env else ""
    if require_llm and provider.key_env and not api_key:
        raise ConfigError(
            f"{provider.key_env} is not set (LLM_PROVIDER={provider.name}). "
            "Copy .env.example to .env and add your key."
        )
    model = (env.get("LLM_MODEL") or "").strip()
    if not model and provider.name == "openai":  # legacy variable
        model = (env.get("OPENAI_MODEL") or "").strip()
    model = model or provider.default_model

    tracing = _truthy(env.get("LANGSMITH_TRACING"))
    ls_key = (env.get("LANGSMITH_API_KEY") or "").strip()
    if tracing and not ls_key:
        logger.warning("LANGSMITH_TRACING is true but LANGSMITH_API_KEY is empty; tracing disabled.")
        tracing = False

    return Settings(
        llm_provider=provider.name,
        llm_model=model,
        llm_api_key=api_key,
        langsmith_tracing=tracing,
        langsmith_api_key=ls_key,
        langsmith_project=(env.get("LANGSMITH_PROJECT") or "").strip() or "code-review-agent-demo",
        environment=(env.get("APP_ENV") or "local").strip(),
    )


def configure_tracing(settings: Settings) -> None:
    """Export the effective LangSmith settings so LangChain/LangGraph pick them up."""
    os.environ["LANGSMITH_TRACING"] = "true" if settings.langsmith_tracing else "false"
    os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project
    if settings.langsmith_tracing:
        os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key
    try:  # langsmith caches env lookups; refresh so changes take effect
        from langsmith import utils

        utils.get_env_var.cache_clear()
    except Exception:  # pragma: no cover - best effort only
        logger.debug("Could not clear langsmith env cache", exc_info=True)
