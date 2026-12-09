"""Shared LangGraph state. Nodes return only the keys they update."""
from __future__ import annotations

import time
from typing import Any, Optional, TypedDict


class AgentState(TypedDict, total=False):
    # --- required by the spec ---
    original_code: str          # never overwritten
    current_code: str           # latest accepted working candidate
    review_feedback: dict[str, Any]   # structured ReviewResult
    fixed_code: str             # latest generated candidate
    test_results: dict[str, Any]      # latest syntax + test results
    review_score: int           # latest evaluation score (0-100)
    iteration: int
    max_iterations: int
    best_code: Optional[str]    # best candidate that passed mandatory validation
    best_score: int
    best_evaluation: Optional[dict[str, Any]]  # evaluation of best_code
    status: str
    history: list[dict[str, Any]]
    final_response: dict[str, Any]
    # --- supporting fields ---
    function_name: Optional[str]
    test_cases: list[dict[str, Any]]    # trusted tests
    target_score: int
    analysis: dict[str, Any]
    baseline_results: dict[str, Any]    # validation of the original code
    open_findings: list[dict[str, Any]] # findings still to be fixed
    fix_explanation: str
    comparison: dict[str, Any]
    evaluation: dict[str, Any]
    next_step: str              # set by route_decision
    stop_reason: str
    error: Optional[str]
    tool_log: list[dict[str, Any]]
    metrics: dict[str, Any]


def initial_state(
    code: str,
    *,
    function_name: Optional[str],
    test_cases: list[dict[str, Any]],
    max_iterations: int,
    target_score: int,
) -> AgentState:
    return AgentState(
        original_code=code, current_code=code, fixed_code=code,
        review_feedback={}, test_results={}, review_score=0,
        iteration=0, max_iterations=max_iterations,
        best_code=None, best_score=-1, best_evaluation=None, status="initialized",
        history=[], final_response={},
        function_name=function_name, test_cases=test_cases, target_score=target_score,
        open_findings=[], error=None, tool_log=[],
        metrics={"started_at": time.perf_counter(), "node_latency_ms": {},
                 "validation_failures": 0, "initial_score": None},
    )
