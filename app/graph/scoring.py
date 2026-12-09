"""Scoring (how good is the candidate?). Deliberately separate from routing (should we stop?)."""
from __future__ import annotations

from typing import Any

from app.schemas.review import RubricScores

CAP_TESTS_FAILED = 59      # failed mandatory validation can never look "acceptable"
CAP_CRITICAL_OPEN = 69
CAP_HIGH_OPEN = 84         # one below the default target of 85


def compute_score(
    rubric: RubricScores, validation: dict[str, Any], open_findings: list[dict[str, Any]]
) -> tuple[int, list[str]]:
    """Rubric total (max 100) with deterministic caps. Returns (score, caps_applied)."""
    score = rubric.total
    caps: list[str] = []

    def cap(limit: int, reason: str) -> None:
        nonlocal score
        if score > limit:
            score = limit
            caps.append(f"{reason} (capped at {limit})")

    if not validation.get("syntax_ok", False):
        score = 0
        caps.append("syntax error (score 0)")
    elif not validation.get("mandatory_passed", False):
        cap(CAP_TESTS_FAILED, "mandatory validation failed")
    severities = {f["severity"] for f in open_findings}
    if "critical" in severities:
        cap(CAP_CRITICAL_OPEN, "unresolved critical finding")
    if "high" in severities:
        cap(CAP_HIGH_OPEN, "unresolved high-severity finding")
    return score, caps
