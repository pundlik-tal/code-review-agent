"""Structured-output LLM wrapper: validation, bounded retries, token accounting."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional, Protocol, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from app.config import PROMPT_VERSION, Settings
from app.providers import build_chat_model, resolve_provider

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
PROMPT_DIR = Path(__file__).parent / "prompts"


class LLMError(RuntimeError):
    """The LLM call failed (timeout, API error, or invalid structured output)."""


class StructuredLLM(Protocol):
    usage: dict[str, int]
    retries: int

    def invoke(self, *, purpose: str, schema: type[T], system_prompt: str, user_message: str) -> T:
        ...


def load_prompt(name: str) -> str:
    """Load a version-controlled prompt file and check its declared version."""
    text = (PROMPT_DIR / f"{name}.txt").read_text(encoding="utf-8")
    first = text.splitlines()[0].strip()
    if first != f"# version: {PROMPT_VERSION}":
        raise ValueError(f"prompt {name}.txt declares '{first}', expected version {PROMPT_VERSION}")
    return text


class LangChainStructuredLLM:
    """Calls any LangChain chat model (provider chosen in settings) and returns a validated
    Pydantic object."""

    def __init__(self, settings: Settings, chat_model: Optional[Any] = None) -> None:
        provider = resolve_provider(settings.llm_provider)
        if chat_model is None:
            chat_model = build_chat_model(
                provider.name, settings.llm_model, settings.llm_api_key or None, settings.llm_timeout_s,
                thinking=settings.llm_thinking, effort=settings.llm_effort,
            )
        self._model = chat_model
        self._structured_kwargs = provider.structured_kwargs
        self._attempts = 1 + max(0, settings.llm_retries)
        self.usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        self.retries = 0

    def _add_usage(self, raw: Any) -> None:
        meta = getattr(raw, "usage_metadata", None) or {}
        for key in self.usage:
            self.usage[key] += int(meta.get(key, 0) or 0)

    @staticmethod
    def _log_thinking(purpose: str, raw: Any) -> None:
        """Log the model's thinking summaries (only present when LLM_THINKING is on)."""
        content = getattr(raw, "content", None)
        if not isinstance(content, list):
            return
        for block in content:
            if isinstance(block, dict) and block.get("type") == "thinking" and block.get("thinking"):
                logger.info("LLM %s thinking: %s", purpose, " ".join(str(block["thinking"]).split()))

    def invoke(self, *, purpose: str, schema: type[T], system_prompt: str, user_message: str) -> T:
        runnable = self._model.with_structured_output(
            schema, include_raw=True, **self._structured_kwargs
        )
        messages = [SystemMessage(content=system_prompt), HumanMessage(content=user_message)]
        last_error: Exception | None = None
        for attempt in range(self._attempts):
            if attempt:
                self.retries += 1
                logger.warning("Retrying LLM call '%s' (attempt %d): %s", purpose, attempt + 1, last_error)
            try:
                out = runnable.invoke(messages, config={"run_name": f"llm:{purpose}"})
                self._add_usage(out.get("raw"))
                self._log_thinking(purpose, out.get("raw"))
                if out.get("parsing_error") is not None:
                    raise out["parsing_error"]
                parsed = out.get("parsed")
                if parsed is None:
                    raise ValueError("model returned no structured output")
                return schema.model_validate(parsed)  # re-validate (also accepts dicts)
            except Exception as exc:  # noqa: BLE001 - every failure mode is retried then surfaced
                last_error = exc
        kind = "invalid structured output" if isinstance(last_error, (ValidationError, ValueError)) else "call failed"
        raise LLMError(f"LLM {purpose} {kind} after {self._attempts} attempt(s): {last_error}") from last_error
