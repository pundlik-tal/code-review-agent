"""Evaluator agent: LLM assessment only. Final scoring/gating is deterministic
(see app/graph/scoring.py)."""
from __future__ import annotations

import json
from typing import Any

from app.llm import StructuredLLM, load_prompt
from app.schemas.review import EvaluationResult


def run_evaluation(llm: StructuredLLM, original_code: str, candidate_code: str,
                   open_findings: list[dict[str, Any]], validation: dict[str, Any],
                   comparison: dict[str, Any]) -> EvaluationResult:
    brief = {k: v for k, v in comparison.items() if k != "diff"}
    message = "\n\n".join([
        f"## ORIGINAL CODE\n{original_code}",
        f"## CANDIDATE CODE\n{candidate_code}",
        f"## PREVIOUS FINDINGS\n{json.dumps(open_findings, indent=1)}",
        f"## VALIDATION RESULTS\n{json.dumps(validation, indent=1)}",
        f"## CODE COMPARISON\n{json.dumps(brief, indent=1)}\n{comparison.get('diff', '')}",
    ])
    return llm.invoke(purpose="evaluate", schema=EvaluationResult,
                      system_prompt=load_prompt("evaluator"), user_message=message)
