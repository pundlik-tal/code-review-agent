"""Pure helpers for anchoring, de-duplicating and ordering findings (no LLM, no I/O)."""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any, Optional

from app.schemas.pr_review import SEVERITY_ORDER

LINE_WINDOW = 3
TITLE_SIMILARITY = 0.8


def anchor_finding(finding: dict[str, Any], *, visible_lines: set[int], line_count: int
                   ) -> Optional[dict[str, Any]]:
    """Return the finding with a valid line, or None if it must be dropped.

    - line inside the diff (added/context)  -> kept as is
    - line elsewhere in the file            -> demoted to file-level (line=None)
    - line past the end of the file         -> dropped (the model invented it)
    """
    line = finding.get("line")
    if line is None or line in visible_lines:
        return finding
    if 1 <= line <= line_count:
        return {**finding, "line": None}
    return None


def _same_issue(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a["file"] != b["file"] or a["category"] != b["category"]:
        return False
    if a.get("line") is not None and b.get("line") is not None:
        if abs(a["line"] - b["line"]) <= LINE_WINDOW:
            return True
    return SequenceMatcher(None, a["title"].lower(), b["title"].lower()).ratio() >= TITLE_SIMILARITY


def _rank(f: dict[str, Any]) -> tuple[int, float]:
    return (SEVERITY_ORDER[f["severity"]], -f["confidence"])  # lower is better


def dedupe(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for f in findings:
        for i, existing in enumerate(kept):
            if _same_issue(existing, f):
                if _rank(f) < _rank(existing):
                    kept[i] = f
                break
        else:
            kept.append(f)
    return kept


def sort_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(findings, key=lambda f: (SEVERITY_ORDER[f["severity"]], f["file"],
                                           f["line"] if f.get("line") is not None else 10**9,
                                           -f["confidence"]))
