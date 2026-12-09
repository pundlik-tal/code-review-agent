"""Final report assembly (pure functions; no LLM)."""
from __future__ import annotations

import time
from typing import Any

from app.graph.state import AgentState
from app.tools.code_comparator import compare_sources

COMPLETION_STATUS = {
    "accepted", "accepted_unverified", "max_iterations_reached", "no_progress",
    "no_actionable_improvement", "invalid_input", "error",
}


def _completion_status(state: AgentState) -> str:
    status = state.get("status", "")
    if status in ("invalid_input", "error"):
        return status
    reason = state.get("stop_reason", "")
    return reason if reason in COMPLETION_STATUS else "error"


def build_final_response(state: AgentState, *, llm_usage: dict[str, int], llm_retries: int) -> dict[str, Any]:
    status = _completion_status(state)
    history = state.get("history", [])
    review = state.get("review_feedback", {})
    initial = review.get("findings", [])
    best_code, best_eval = state.get("best_code"), state.get("best_evaluation")
    last_eval = state.get("evaluation") or {}
    basis_eval = best_eval or last_eval

    # Issues known as of the best candidate (or all, if nothing was verified).
    cutoff = best_eval["iteration"] if best_eval else len(history)
    identified = list(initial)
    for entry in history:
        if entry["iteration"] <= cutoff:
            identified += [f for f in entry["new_findings"] if f["id"] not in {i["id"] for i in identified}]
    remaining = basis_eval.get("open_findings", initial if not history else [])
    remaining_ids = {f["id"] for f in remaining}
    resolved = [f for f in identified if f["id"] not in remaining_ids] if best_code is not None else []

    verified = best_code is not None and bool(best_eval["gates"]["tests_verified"])

    final_score = best_eval["score"] if best_eval else last_eval.get("score")
    last_candidate = state.get("fixed_code")
    unverified_candidate = (
        last_candidate if last_candidate and last_candidate != best_code
        and last_candidate != state["original_code"] else None
    )
    comparison = compare_sources(state["original_code"], best_code) if best_code else None

    started = state["metrics"]["started_at"]
    metrics = {
        "total_seconds": round(time.perf_counter() - started, 3),
        "iterations": state.get("iteration", 0),
        "initial_score": state["metrics"].get("initial_score"),
        "final_score": final_score,
        "validation_failures": state["metrics"]["validation_failures"],
        "llm_retries": llm_retries,
        "input_tokens": llm_usage["input_tokens"],
        "output_tokens": llm_usage["output_tokens"],
        "total_tokens": llm_usage["total_tokens"],
        "node_latency_ms": state["metrics"]["node_latency_ms"],
    }
    return {
        "completion_status": status,
        "verified_fix": verified,
        "original_code": state["original_code"],
        "best_validated_code": best_code,
        "unverified_candidate_code": unverified_candidate,
        "review_summary": review.get("summary", ""),
        "issues_identified": identified,
        "issues_resolved": resolved,          # evaluator-assessed; see tests_verified below
        "issues_remaining": remaining,
        "tests_verified": basis_eval.get("tests") if verified else None,
        "test_results": state.get("test_results"),
        "final_score": final_score,
        "final_score_basis": "best validated candidate" if best_code is not None else
                             "latest candidate (failed mandatory validation or not evaluated)",
        "iterations": state.get("iteration", 0),
        "stop_reason": state.get("stop_reason"),
        "error": state.get("error"),
        "syntax_error": (state.get("analysis") or {}).get("syntax_error"),
        "unverified_recommendations": [
            {"id": f["id"], "recommended_fix": f["recommended_fix"]} for f in remaining
        ],
        "changes_vs_original": comparison,
        "history": [{k: v for k, v in h.items() if k != "new_findings"} for h in history],
        "tool_log": state.get("tool_log", []),
        "metrics": metrics,
    }


def format_report(final: dict[str, Any]) -> str:
    """Human-readable report. Keeps verified facts and unverified claims visibly apart."""
    out: list[str] = []
    add = out.append
    add("=" * 70)
    add(f"CODE REVIEW REPORT   status: {final['completion_status']}   "
        f"iterations: {final['iterations']}   final score: {final['final_score']}")
    add("=" * 70)
    if final["completion_status"] == "invalid_input":
        err = final["syntax_error"] or {}
        add(f"The submitted code has a syntax error: {err.get('message')} (line {err.get('lineno')}).")
        add("No review or fix was attempted. Fix the syntax and resubmit.")
        return "\n".join(out)
    if final["error"]:
        add(f"ERROR: {final['error']}")
    add(f"\nSummary: {final['review_summary']}")
    add("\nVERIFIED (by the validation tool):")
    if final["verified_fix"]:
        t = final["tests_verified"]
        add(f"  [x] best candidate passed syntax check and {t['passed']}/{t['total']} trusted tests")
    else:
        add("  [ ] NO candidate is verified. Treat any code below as an unverified suggestion.")
    add(f"\nIssues identified ({len(final['issues_identified'])}):")
    for f in final["issues_identified"]:
        add(f"  - [{f['severity']}] {f['id']}: {f['description']}")
    add(f"\nIssues resolved, as assessed by the LLM evaluator ({len(final['issues_resolved'])}):")
    for f in final["issues_resolved"]:
        add(f"  - {f['id']}: {f['description']}")
    add(f"\nIssues remaining ({len(final['issues_remaining'])}):")
    for f in final["issues_remaining"]:
        add(f"  - [{f['severity']}] {f['id']}: {f['description']}")
    if final["unverified_recommendations"]:
        add("\nUNVERIFIED recommendations for remaining issues:")
        for r in final["unverified_recommendations"]:
            add(f"  - {r['id']}: {r['recommended_fix']}")
    add("\nIteration history:")
    for h in final["history"]:
        d = h["decision"] or {}
        add(f"  #{h['iteration']}: score {h['score']}, tests {h['tests_passed']}/{h['tests_total']}, "
            f"open {len(h['open_ids'])}, -> {d.get('next_step')} ({d.get('reason')})")
    add("\n--- ORIGINAL CODE ---\n" + final["original_code"].rstrip())
    if final["best_validated_code"]:
        add("\n--- BEST VALIDATED CODE ---\n" + final["best_validated_code"].rstrip())
    else:
        add("\n--- BEST VALIDATED CODE ---\n(none: no candidate passed mandatory validation)")
        if final["unverified_candidate_code"]:
            add("\n--- LATEST CANDIDATE (UNVERIFIED) ---\n" + final["unverified_candidate_code"].rstrip())
    m = final["metrics"]
    add(f"\nMetrics: {m['total_seconds']}s, tokens {m['total_tokens']}, "
        f"validation failures {m['validation_failures']}, llm retries {m['llm_retries']}, "
        f"score {m['initial_score']} -> {m['final_score']}")
    return "\n".join(out)
