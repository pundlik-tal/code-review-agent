"""Test doubles and builders. No test in this suite makes a network call."""
from __future__ import annotations

from typing import Any, Callable, Optional

from app.config import Settings
from app.schemas.review import (
    EvaluationResult, Finding, FindingStatus, FixResult, ReviewResult, RubricScores,
)

GOOD_AVG = '''def calculate_average(numbers):
    if not numbers:
        raise ValueError("numbers must not be empty")
    return sum(numbers) / len(numbers)
'''
GOOD_AVG_ALT = '''def calculate_average(numbers):
    if len(numbers) == 0:
        return 0.0
    total = 0
    for n in numbers:
        total += n
    return total / len(numbers)
'''
BAD_AVG = '''def calculate_average(numbers):
    if not numbers:
        return 0.0
    return sum(numbers) / (len(numbers) + 1)
'''


def make_settings(**overrides: Any) -> Settings:
    base = dict(llm_provider="openai", llm_model="test-model", llm_api_key="test", langsmith_tracing=False,
                langsmith_api_key="", langsmith_project="test", sandbox_timeout_s=10.0)
    base.update(overrides)
    return Settings(**base)


def finding(fid: str = "F1", severity: str = "high", category: str = "edge_case",
            description: Optional[str] = None) -> Finding:
    return Finding(id=fid, severity=severity, category=category,
                   description=description or f"{fid} description", location="function calculate_average",
                   explanation="because", recommended_fix="guard it")


def review(*findings: Finding, score: int = 50) -> ReviewResult:
    return ReviewResult(overall_score=score, summary="review summary", findings=list(findings),
                        unresolved_critical_issues=[])


def fix(code: str, ids: Optional[list[str]] = None) -> FixResult:
    return FixResult(fixed_code=code, explanation="changed things", addressed_finding_ids=ids or [])


def rubric(total: int) -> RubricScores:
    weights = [30, 25, 15, 15, 15]
    parts = [total * w // 100 for w in weights]
    for i in range(len(parts)):  # hand out the rounding remainder without exceeding any cap
        add = min(total - sum(parts), weights[i] - parts[i])
        parts[i] += add
    return RubricScores(correctness=parts[0], bug_prevention=parts[1], code_quality=parts[2],
                        security=parts[3], readability=parts[4])


def evaluation(total: int = 100, resolved: tuple[str, ...] = (), unresolved: tuple[str, ...] = (),
               new: tuple[Finding, ...] = (), recommendation: str = "accept") -> EvaluationResult:
    return EvaluationResult(
        rubric=rubric(total),
        resolved_findings=[FindingStatus(id=i, note="fixed") for i in resolved],
        unresolved_findings=[FindingStatus(id=i, note="still open") for i in unresolved],
        new_findings=list(new), test_assessment="assessment", recommendation=recommendation)


class FakeLLM:
    """Scripted StructuredLLM. Each purpose has a queue; the last item repeats.
    Items may be a model, an exception (raised), or a callable(user_message) -> model."""

    def __init__(self, *, review=None, fix=None, evaluate=None) -> None:
        self.script = {"review": list(review or []), "fix": list(fix or []),
                       "evaluate": list(evaluate or [])}
        self.calls: list[str] = []
        self.usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        self.retries = 0

    def invoke(self, *, purpose: str, schema: type, system_prompt: str, user_message: str):
        self.calls.append(purpose)
        queue = self.script[purpose]
        if not queue:
            raise AssertionError(f"unexpected LLM call: {purpose}")
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, Callable):  # type: ignore[arg-type]
            item = item(user_message)
        assert isinstance(item, schema), f"{purpose} script returned {type(item)}, wanted {schema}"
        return item
