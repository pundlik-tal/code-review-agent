"""Shared LangGraph state for the PR review workflow. Nodes return only the keys they update."""
from __future__ import annotations

import time
from typing import Any, Optional, TypedDict


class PRReviewState(TypedDict, total=False):
    pr_url: str
    ref: dict[str, Any]            # {"owner","repo","number"}
    pr_meta: dict[str, Any]        # title, body, author, state, base_sha, head_sha, html_url
    target_file: str
    skipped_files: list[str]
    source: str                    # full head-sha content of the reviewed file
    patch: str                     # GitHub patch text for that file
    analysis: dict[str, Any]       # AST analysis of `source`
    seeded_findings: list[dict[str, Any]]    # deterministic findings (secret scan, syntax error)
    previous: Optional[dict[str, Any]]       # baseline from `ReviewStore.baseline`; None = first review
    scope: str                               # follow-up only: "incremental" | "full"
    fallback_reason: Optional[str]           # why a follow-up had to look at the full diff
    delta_patch: str                         # changes to the file since the last reviewed commit
    still_open: list[dict[str, Any]]         # earlier findings that still apply
    resolved: list[dict[str, Any]]           # earlier findings that no longer apply
    related_context: str                     # code looked up by gather_context; "" if off or nothing found
    candidate_findings: list[dict[str, Any]] # latest pass, not yet verified
    verified_findings: list[dict[str, Any]]  # accumulated across passes
    findings: list[dict[str, Any]]           # deduplicated + sorted (aggregate_findings)
    review_summary: str
    evaluation: dict[str, Any]
    gaps: list[str]
    pass_no: int
    max_passes: int
    new_in_last_pass: int
    next_step: str
    stop_reason: str
    status: str
    error: Optional[str]
    tool_log: list[dict[str, Any]]
    trace: list[dict[str, Any]]    # one event per node run: step, node, kind, ms, pass, detail
    metrics: dict[str, Any]
    final_response: dict[str, Any]


def initial_state(pr_url: str, *, max_passes: int,
                  previous: Optional[dict[str, Any]] = None) -> PRReviewState:
    return PRReviewState(
        pr_url=pr_url, previous=previous, delta_patch="", still_open=[], resolved=[], pass_no=0, max_passes=max_passes, status="initialized", error=None,
        skipped_files=[], seeded_findings=[], candidate_findings=[], verified_findings=[],
        findings=[], gaps=[], new_in_last_pass=0, tool_log=[], trace=[], stop_reason="",
        metrics={"started_at": time.perf_counter(), "node_latency_ms": {},
                 "candidates": 0, "dropped_anchor": 0, "dropped_rejected": 0, "dropped_low_confidence": 0,
                 "dropped_unchanged": 0, "dropped_already_reported": 0},
    )
