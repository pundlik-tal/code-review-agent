"""Pydantic schemas for the PR review agent (structured LLM output and final findings)."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

Severity = Literal["critical", "high", "medium", "low"]
Category = Literal[
    "functional_bug", "security", "performance", "error_handling",
    "edge_case", "maintainability", "testing",
]
Verdict = Literal["confirmed", "rejected", "adjusted"]

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


class PRFinding(BaseModel):
    """One review finding. `line` is a line number in the NEW (head) version of `file`."""

    file: str
    line: Optional[int] = None  # None = file-level (cannot be anchored to a line)
    severity: Severity
    category: Category
    title: str
    description: str
    suggested_fix: str
    confidence: float

    @field_validator("confidence")
    @classmethod
    def _confidence(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"confidence must be between 0 and 1, got {v}")
        return v

    @field_validator("line")
    @classmethod
    def _line(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v < 1:
            raise ValueError(f"line must be >= 1, got {v}")
        return v


class ReviewPass(BaseModel):
    summary: str
    findings: list[PRFinding]


class ContextAction(BaseModel):
    """One step of the context-gathering ReAct loop: why, which tool, and its argument."""

    thought: str
    action: Literal["search_callers", "read_file", "finish"]
    argument: str = ""  # function name for search_callers, file path for read_file


class FindingVerdict(BaseModel):
    index: int  # position of the finding in the list that was sent for verification
    verdict: Verdict
    reason: str
    # only used when verdict == "adjusted"
    line: Optional[int] = None
    severity: Optional[Severity] = None
    confidence: Optional[float] = Field(default=None, ge=0, le=1)


class VerificationResult(BaseModel):
    verdicts: list[FindingVerdict]


class FollowUpVerdict(BaseModel):
    index: int  # position of the earlier finding in the list that was sent
    status: Literal["still_open", "resolved"]
    reason: str
    line: Optional[int] = None  # where a still-open issue is now


class FollowUpResult(BaseModel):
    verdicts: list[FollowUpVerdict]


class ReviewEvaluation(BaseModel):
    completeness: float = Field(ge=0, le=1)
    accuracy: float = Field(ge=0, le=1)
    false_positive_risk: float = Field(ge=0, le=1)
    gaps: list[str]  # areas of the change not yet examined; used as focus for the next pass
    needs_another_pass: bool
