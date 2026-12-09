"""Fix generator agent: returns complete corrected source (never claims tests passed)."""
from __future__ import annotations

import json
from typing import Any, Optional

from app.llm import StructuredLLM, load_prompt
from app.schemas.review import FixResult


def run_fix(llm: StructuredLLM, original_code: str, current_code: str,
            open_findings: list[dict[str, Any]], validation: dict[str, Any],
            previous_feedback: Optional[dict[str, Any]]) -> FixResult:
    message = "\n\n".join([
        f"## ORIGINAL CODE\n{original_code}",
        f"## CURRENT CANDIDATE\n{current_code}",
        f"## OPEN FINDINGS\n{json.dumps(open_findings, indent=1)}",
        f"## LATEST VALIDATION RESULTS\n{json.dumps(validation, indent=1)}",
        f"## PREVIOUS ITERATION FEEDBACK\n{json.dumps(previous_feedback, indent=1) if previous_feedback else 'none (first iteration)'}",
    ])
    return llm.invoke(purpose="fix", schema=FixResult,
                      system_prompt=load_prompt("fix_generator"), user_message=message)
