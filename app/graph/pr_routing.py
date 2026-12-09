"""Deterministic routing. No LLM is involved in any stop/continue decision."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from app.graph.pr_state import PRReviewState

REVIEW_AGAIN = "review_changes"
AGGREGATE = "aggregate_findings"
FINISH = "finalize_review"


@dataclass(frozen=True)
class Decision:
    next_step: str
    reason: str  # complete | max_passes_reached | no_new_findings | review_complete


def decide(state: PRReviewState) -> Decision:
    evaluation = state.get("evaluation", {})
    wants_more = bool(evaluation.get("needs_another_pass")) and bool(state.get("gaps"))
    if not wants_more:
        return Decision(AGGREGATE, "review_complete")
    if state["pass_no"] >= state["max_passes"]:
        return Decision(AGGREGATE, "max_passes_reached")
    if state.get("new_in_last_pass", 0) == 0:
        return Decision(AGGREGATE, "no_new_findings")
    return Decision(REVIEW_AGAIN, "continue")


def next_after_decision(state: PRReviewState) -> str:
    """Conditional-edge function. Re-checks the budget as a second, independent guard."""
    if state["next_step"] == REVIEW_AGAIN and state["pass_no"] < state["max_passes"]:
        return REVIEW_AGAIN
    return AGGREGATE


def next_unless_error(next_node: str) -> Callable[[PRReviewState], str]:
    def route(state: PRReviewState) -> str:
        return FINISH if state.get("status") in ("error", "invalid_input") else next_node
    return route
