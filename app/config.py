"""Environment configuration, loaded and validated once at startup."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Mapping

from dotenv import load_dotenv

from app.providers import resolve_provider

logger = logging.getLogger(__name__)

AGENT_NAME = "pr-review-agent"
AGENT_VERSION = "2.2.0"
PROMPT_VERSION = "2.2.0"  # must match the `# version:` header in every prompt file

MAX_REVIEW_PASSES = 2
CONFIDENCE_THRESHOLD = 0.6
MAX_FILE_CHARS = 60_000   # reviewed file larger than this -> invalid_input (never silently truncated)
GITHUB_API_URL = "https://api.github.com"
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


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
    github_token: str = ""          # empty = unauthenticated (public repos, low rate limit, no publishing)
    github_api_url: str = GITHUB_API_URL
    review_db_path: str = "reviews.db"
    max_review_passes: int = MAX_REVIEW_PASSES
    confidence_threshold: float = CONFIDENCE_THRESHOLD
    max_file_chars: int = MAX_FILE_CHARS
    llm_timeout_s: float = 60.0
    llm_retries: int = 1  # extra attempts after a timeout / invalid structured output
    github_timeout_s: float = 20.0
    gather_context: bool = False  # ReAct step that reads other repo files before reviewing
    llm_thinking: str = ""  # Anthropic only: "summarized" returns readable thinking summaries; "" = provider default
    llm_effort: str = ""    # Anthropic only: low | medium | high | xhigh | max; "" = model default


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

    thinking = (env.get("LLM_THINKING") or "").strip().lower()
    effort = (env.get("LLM_EFFORT") or "").strip().lower()
    if thinking and thinking != "summarized":
        raise ConfigError("LLM_THINKING must be empty or 'summarized'.")
    if effort and effort not in EFFORT_LEVELS:
        raise ConfigError(f"LLM_EFFORT must be one of {', '.join(EFFORT_LEVELS)} (or empty).")
    if (thinking or effort) and provider.name != "anthropic":
        raise ConfigError("LLM_THINKING and LLM_EFFORT are supported only with LLM_PROVIDER=anthropic.")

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
        langsmith_project=(env.get("LANGSMITH_PROJECT") or "").strip() or "pr-review-agent",
        environment=(env.get("APP_ENV") or "local").strip(),
        github_token=(env.get("GITHUB_TOKEN") or "").strip(),
        review_db_path=(env.get("REVIEW_DB_PATH") or "").strip() or "reviews.db",
        gather_context=_truthy(env.get("GATHER_CONTEXT")),
        llm_thinking=thinking,
        llm_effort=effort,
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
