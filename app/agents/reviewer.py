"""Reviewer agent: LLM code review with Pydantic-validated output."""
from __future__ import annotations

import json
from typing import Any

from app.llm import LLMError, StructuredLLM, load_prompt
from app.schemas.review import ReviewResult


def run_review(llm: StructuredLLM, code: str, analysis: dict[str, Any],
               baseline: dict[str, Any]) -> ReviewResult:
    message = "\n\n".join([
        f"## ORIGINAL CODE\n{code}",
        f"## STATIC ANALYSIS\n{json.dumps(analysis, indent=1)}",
        f"## BASELINE TEST RESULTS\n{json.dumps(baseline, indent=1)}",
    ])
    result = llm.invoke(purpose="review", schema=ReviewResult,
                        system_prompt=load_prompt("reviewer"), user_message=message)
    ids = [f.id for f in result.findings]
    if len(ids) != len(set(ids)):
        raise LLMError(f"reviewer returned duplicate finding ids: {ids}")
    # Derived deterministically so it can never disagree with the findings.
    result.unresolved_critical_issues = [f.id for f in result.findings if f.severity == "critical"]
    return result
