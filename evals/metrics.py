"""Pure scoring functions for eval runs (unit-tested offline)."""
from __future__ import annotations

from typing import Any

from evals.cases import EvalCase


def finding_text(f: dict[str, Any]) -> str:
    return " ".join(str(f.get(k) or "") for k in ("description", "explanation", "location", "id")).lower()


def bug_detected(case: EvalCase, final: dict[str, Any]) -> bool | None:
    """Did the review mention the known bug? None for clean cases (not applicable)."""
    if case.clean:
        return None
    texts = [finding_text(f) for f in final["issues_identified"]]
    return any(k in t for t in texts for k in case.keywords)


def false_positive(case: EvalCase, final: dict[str, Any]) -> bool | None:
    """Clean code given a high/critical finding. None for buggy cases."""
    if not case.clean:
        return None
    return any(f["severity"] in ("high", "critical") for f in final["issues_identified"])


def score_case(case: EvalCase, final: dict[str, Any]) -> dict[str, Any]:
    m = final["metrics"]
    verified = bool(final["verified_fix"])
    status = final["completion_status"]
    # A run that died on an infrastructure error (quota, timeout, bad output) says nothing
    # about review quality, so its quality metrics are None and excluded from the rates.
    errored = status == "error"
    return {
        "case": case.id,
        "clean": case.clean,
        "status": status,
        "errored": errored,
        "error": final["error"] if errored else None,
        "bug_detected": None if errored else bug_detected(case, final),
        "false_positive": None if errored else false_positive(case, final),
        "fix_verified": None if errored else verified,   # best code passed every trusted test
        # An "accepted" result must be test-verified; anything else is a false success claim.
        "false_success_claim": status == "accepted" and not verified,
        "iterations": final["iterations"],
        "final_score": final["final_score"],
        "tokens": m["total_tokens"],
        "seconds": m["total_seconds"],
        "llm_retries": m["llm_retries"],
    }


def _rate(rows: list[dict[str, Any]], key: str) -> float | None:
    vals = [r[key] for r in rows if r[key] is not None]
    return round(sum(bool(v) for v in vals) / len(vals), 3) if vals else None


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    errored = [r for r in rows if r["errored"]]
    rows = [r for r in rows if not r["errored"]]
    n = len(rows)
    return {
        "cases": n + len(errored),
        "errored_cases": [r["case"] for r in errored],  # excluded from the rates below
        "bug_detection_rate": _rate(rows, "bug_detected"),
        "fix_verified_rate": _rate(rows, "fix_verified"),
        "false_positive_rate": _rate(rows, "false_positive"),
        "false_success_claims": sum(r["false_success_claim"] for r in rows),
        "avg_iterations": round(sum(r["iterations"] for r in rows) / n, 2) if n else None,
        "total_tokens": sum(r["tokens"] for r in rows + errored),
        "total_seconds": round(sum(r["seconds"] for r in rows + errored), 2),
    }
