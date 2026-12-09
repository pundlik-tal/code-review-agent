"""Deterministic routing. No LLM is involved in any stop/continue decision."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.graph.state import AgentState

REFINE = "generate_fix"
FINISH = "finalize"


@dataclass(frozen=True)
class Decision:
    next_step: str
    reason: str  # accepted | accepted_unverified | max_iterations_reached | no_progress
                 # | no_actionable_improvement | continue


def _no_progress(state: AgentState) -> bool:
    history = state.get("history", [])
    current = history[-1]
    if not state.get("comparison", {}).get("changed", True):
        return True  # generator returned the same code
    earlier = history[:-1]
    if any(h["code_hash"] == current["code_hash"] for h in earlier):
        return True  # cycled back to an earlier candidate
    if earlier:
        prev = earlier[-1]
        same_open = set(prev["open_ids"]) == set(current["open_ids"])
        return same_open and current["score"] <= prev["score"]
    return False


def decide(state: AgentState) -> Decision:
    evaluation: dict[str, Any] = state["evaluation"]
    gates = evaluation["gates"]
    mandatory_ok = gates["syntax_ok"] and gates["tests_ok"]
    no_critical = gates["no_critical"]
    meets_target = evaluation["score"] >= state["target_score"]

    if mandatory_ok and no_critical and meets_target:
        return Decision(FINISH, "accepted" if gates["tests_verified"] else "accepted_unverified")
    if state["iteration"] >= state["max_iterations"]:
        return Decision(FINISH, "max_iterations_reached")
    actionable = bool(evaluation["open_ids"]) or not mandatory_ok
    if not actionable:
        return Decision(FINISH, "no_actionable_improvement")
    if _no_progress(state):
        return Decision(FINISH, "no_progress")
    return Decision(REFINE, "continue")


def next_after_decision(state: AgentState) -> str:
    """Conditional-edge function. Re-checks the budget as a second, independent guard."""
    if state["next_step"] == REFINE and state["iteration"] < state["max_iterations"]:
        return REFINE
    return FINISH


def next_after_analysis(state: AgentState) -> str:
    return FINISH if state.get("status") == "invalid_input" else "review_code"


def next_unless_error(next_node: str):
    def edge(state: AgentState) -> str:
        return FINISH if state.get("status") == "error" else next_node
    return edge
