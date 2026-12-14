"""Final report assembly and text formatting (pure functions; no LLM)."""
from __future__ import annotations

import time
from collections import Counter
from typing import Any

from app.graph.pr_state import PRReviewState
from app.schemas.pr_review import SEVERITY_ORDER

SEVERITIES = list(SEVERITY_ORDER)  # critical, high, medium, low


def verdict_for(findings: list[dict[str, Any]]) -> str:
    if any(f["severity"] in ("critical", "high") for f in findings):
        return "changes_requested"
    return "comment" if findings else "no_issues"


def build_final_response(state: PRReviewState, *, llm_usage: dict[str, int], llm_retries: int) -> dict[str, Any]:
    status = state.get("status", "error")
    completion = status if status in ("invalid_input", "error") else "completed"
    findings = state.get("findings", []) if completion == "completed" else []
    still_open = state.get("still_open", []) if completion == "completed" else []
    resolved = state.get("resolved", []) if completion == "completed" else []
    outstanding = [*findings, *still_open]
    previous = state.get("previous")
    metrics = dict(state.get("metrics", {}))
    started = metrics.pop("started_at", None)
    metrics["total_ms"] = int((time.perf_counter() - started) * 1000) if started else None
    metrics.update(llm_usage=llm_usage, llm_retries=llm_retries, passes=state.get("pass_no", 0))
    by_sev = Counter(f["severity"] for f in findings)
    meta = state.get("pr_meta", {})
    return {
        "completion_status": completion,
        "error": state.get("error"),
        "pr": {"url": state.get("pr_url"), "ref": state.get("ref"), "title": meta.get("title"),
               "author": meta.get("author"), "state": meta.get("state"), "head_sha": meta.get("head_sha"),
               "base_ref": meta.get("base_ref")},
        "reviewed_file": state.get("target_file"),
        "skipped_files": state.get("skipped_files", []),
        "verdict": verdict_for(outstanding) if completion == "completed" else None,
        "summary": {
            "total": len(findings),
            "changes_requested": sum(f["severity"] in ("critical", "high") for f in outstanding),
            "still_open": len(still_open),
            "resolved": len(resolved),
            "by_severity": {s: by_sev.get(s, 0) for s in SEVERITIES},
            "by_category": dict(Counter(f["category"] for f in findings)),
        },
        "review_summary": state.get("review_summary", ""),
        "findings": findings,  # new in this review
        "still_open": still_open,
        "resolved": resolved,
        "follow_up": {"previous_review_id": previous["review_id"], "previous_head_sha": previous["head_sha"],
                      "scope": state.get("scope"), "fallback_reason": state.get("fallback_reason")}
                     if previous else None,
        "stop_reason": state.get("stop_reason", ""),
        "trace": state.get("trace", []),
        "metrics": metrics,
    }


def format_report(final: dict[str, Any]) -> str:
    if final["completion_status"] != "completed":
        return f"Review could not be completed ({final['completion_status']}): {final['error']}"
    s, pr = final["summary"], final["pr"]
    sev = s["by_severity"]
    lines = [f"PR: {pr['title']} ({pr['ref']['owner']}/{pr['ref']['repo']}#{pr['ref']['number']})",
             f"File reviewed: {final['reviewed_file']}", "",
             f"Changes requested: {s['changes_requested']}" if s["changes_requested"]
             else f"Verdict: {final['verdict'].replace('_', ' ')}",
             "Review summary:",
             f"  Critical findings: {sev['critical']}",
             f"  High severity: {sev['high']}",
             f"  Medium severity: {sev['medium']}",
             f"  Low severity: {sev['low']}"]
    if final["review_summary"]:
        lines += ["", final["review_summary"]]
    for f in final["findings"]:
        loc = f"{f['file']}:{f['line']}" if f.get("line") else f"{f['file']} (file-level)"
        lines += ["", f"[{f['severity'].upper()}] {f['title']}  ({f['category']}, confidence {f['confidence']:.2f})",
                  f"  {loc}", f"  {f['description']}", f"  Suggested fix: {f['suggested_fix']}"]
    if final["skipped_files"]:
        lines += ["", f"Skipped (not reviewed): {', '.join(final['skipped_files'])}"]
    for step in final["trace"]:
        if step["node"] == "gather_context":
            lines += ["", f"Context gathering: {step['detail']}"]
    return "\n".join(lines)
