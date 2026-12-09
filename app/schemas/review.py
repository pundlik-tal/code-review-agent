"""Pydantic schemas for structured LLM output.

Numeric ranges are enforced with validators (not JSON-schema keywords) so an
out-of-range answer is rejected as an invalid structured response.
"""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, field_validator

Severity = Literal["critical", "high", "medium", "low"]
Category = Literal[
    "functional", "edge_case", "security", "performance", "quality", "readability"
]
Recommendation = Literal["accept", "improve", "reject"]

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _in_range(value: int, low: int, high: int, name: str) -> int:
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}, got {value}")
    return value


class Finding(BaseModel):
    id: str
    severity: Severity
    category: Category
    description: str
    location: Optional[str]  # e.g. "line 5" or "function foo"; null when not identifiable
    explanation: str
    recommended_fix: str


class ReviewResult(BaseModel):
    overall_score: int
    summary: str
    findings: list[Finding]
    unresolved_critical_issues: list[str]  # ids of critical findings

    @field_validator("overall_score")
    @classmethod
    def _score(cls, v: int) -> int:
        return _in_range(v, 0, 100, "overall_score")


_FENCE = re.compile(r"^```[a-zA-Z0-9_]*\s*\n(.*?)\n?```\s*$", re.DOTALL)


class FixResult(BaseModel):
    fixed_code: str
    explanation: str
    addressed_finding_ids: list[str]

    @field_validator("fixed_code")
    @classmethod
    def _code(cls, v: str) -> str:
        v = v.strip("\n")
        match = _FENCE.match(v.strip())
        if match:  # models sometimes wrap code in markdown fences
            v = match.group(1)
        if not v.strip():
            raise ValueError("fixed_code must not be empty")
        return v + "\n"


class RubricScores(BaseModel):
    """Weights: correctness 30, bug prevention 25, quality 15, security 15, readability 15."""

    correctness: int
    bug_prevention: int
    code_quality: int
    security: int
    readability: int

    @field_validator("correctness")
    @classmethod
    def _c(cls, v: int) -> int:
        return _in_range(v, 0, 30, "correctness")

    @field_validator("bug_prevention")
    @classmethod
    def _b(cls, v: int) -> int:
        return _in_range(v, 0, 25, "bug_prevention")

    @field_validator("code_quality", "security", "readability")
    @classmethod
    def _15(cls, v: int) -> int:
        return _in_range(v, 0, 15, "rubric score")

    @property
    def total(self) -> int:
        return (
            self.correctness + self.bug_prevention + self.code_quality
            + self.security + self.readability
        )


class FindingStatus(BaseModel):
    id: str
    note: str


class EvaluationResult(BaseModel):
    rubric: RubricScores
    resolved_findings: list[FindingStatus]
    unresolved_findings: list[FindingStatus]
    new_findings: list[Finding]
    test_assessment: str
    recommendation: Recommendation
