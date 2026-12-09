"""Hash of the backend settings that shape a review. A stored review is reused only while it matches."""
from __future__ import annotations

import hashlib
import json

from app.config import AGENT_VERSION, PROMPT_VERSION, Settings
from app.llm import load_prompt

PROMPTS = ("pr_reviewer", "pr_verifier", "pr_evaluator", "pr_followup", "pr_context")


def review_fingerprint(settings: Settings) -> str:
    """Keys, tokens, timeouts and tracing are left out: they don't change what a review says.
    Changes to review logic in code are covered only by bumping AGENT_VERSION."""
    inputs = {
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model,
        "max_review_passes": settings.max_review_passes,
        "confidence_threshold": settings.confidence_threshold,
        "max_file_chars": settings.max_file_chars,
        "gather_context": settings.gather_context,
        "agent_version": AGENT_VERSION,
        "prompt_version": PROMPT_VERSION,
        "prompts": {name: load_prompt(name) for name in PROMPTS},
    }
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode("utf-8")).hexdigest()
