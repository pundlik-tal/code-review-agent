"""Pick the single file to review (MVP rule: exactly one changed Python file per PR)."""
from __future__ import annotations

from typing import Any


class ReviewInputError(ValueError):
    """The PR cannot be reviewed under the MVP rules (reported as `invalid_input`)."""


def _is_candidate(f: dict[str, Any]) -> bool:
    return (f.get("filename", "").endswith(".py") and f.get("status") != "removed"
            and bool(f.get("patch")))


def select_review_file(files: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """Return (file to review, names of the other changed files that are skipped)."""
    candidates = [f for f in files if _is_candidate(f)]
    if not candidates:
        raise ReviewInputError(
            "This PR changes no reviewable Python file. The MVP reviews exactly one changed .py file.")
    if len(candidates) > 1:
        names = ", ".join(f["filename"] for f in candidates[:10])
        more = f" (+{len(candidates) - 10} more)" if len(candidates) > 10 else ""
        raise ReviewInputError(
            f"This PR changes {len(candidates)} Python files ({names}{more}). "
            "The MVP reviews exactly one changed .py file per PR.")
    chosen = candidates[0]
    skipped = [f["filename"] for f in files if f is not chosen]
    return chosen, skipped
