"""Structured output for PR review."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, field_validator

from app.schemas.review import Category, Severity

Verdict = Literal["approve", "request_changes", "comment"]


class PRComment(BaseModel):
    path: str
    line: int          # line number in the NEW version of the file, as shown in the diff
    severity: Severity
    category: Category
    comment: str
    suggestion: str | None = None  # replacement for exactly the commented line, else null

    @field_validator("line")
    @classmethod
    def _line(cls, v: int) -> int:
        if v < 1:
            raise ValueError("line must be >= 1")
        return v


class PRReview(BaseModel):
    summary: str
    verdict: Verdict
    comments: list[PRComment]
