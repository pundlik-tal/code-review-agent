"""Eval metrics: recall on known issues, false positives, and line accuracy."""
from __future__ import annotations

from typing import Any

from evals.cases import Case, Expected


def _matches(finding: dict[str, Any], exp: Expected) -> bool:
    line = finding.get("line")
    return (finding["category"] in exp.categories and line is not None
            and exp.lines[0] <= line <= exp.lines[1])


def score_case(case: Case, findings: list[dict[str, Any]]) -> dict[str, Any]:
    found = [e for e in case.expected if any(_matches(f, e) for f in findings)]
    false_positives = [f for f in findings if not any(_matches(f, e) for e in case.expected)]
    return {"case": case.name, "expected": len(case.expected), "found": len(found),
            "false_positives": len(false_positives), "findings": len(findings)}


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    expected = sum(r["expected"] for r in rows)
    findings = sum(r["findings"] for r in rows)
    return {"cases": len(rows),
            "recall": sum(r["found"] for r in rows) / expected if expected else None,
            "false_positive_rate": sum(r["false_positives"] for r in rows) / findings if findings else 0.0,
            "false_positives": sum(r["false_positives"] for r in rows)}
