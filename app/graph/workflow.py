"""LangGraph workflow: nodes, edges and the `run_agent` entry point."""
from __future__ import annotations

import logging
import time
from functools import wraps
from typing import Any, Callable, Optional

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from app.agents.evaluator import run_evaluation
from app.agents.fix_generator import run_fix
from app.agents.reviewer import run_review
from app.config import AGENT_NAME, AGENT_VERSION, PROMPT_VERSION, Settings
from app.graph.routing import (
    decide, next_after_analysis, next_after_decision, next_unless_error,
)
from app.graph.scoring import compute_score
from app.graph.state import AgentState, initial_state
from app.llm import LLMError, StructuredLLM
from app.report import build_final_response
from app.tools.code_analyzer import analyze_python_code
from app.tools.code_comparator import code_hash, compare_code_versions
from app.tools.code_validator import run_code_checks

logger = logging.getLogger(__name__)

STEPS_PER_ITERATION = 4  # generate_fix, validate_code, evaluate_fix, route_decision


def recursion_limit(max_iterations: int) -> int:
    """Hard backstop for LangGraph; the explicit iteration counter is the primary control."""
    return 6 + STEPS_PER_ITERATION * max_iterations + 5


def _call_tool(tool: Any, node: str, args: dict[str, Any], tool_log: list[dict[str, Any]]) -> dict[str, Any]:
    started = time.perf_counter()
    result = tool.invoke(args)
    tool_log.append({
        "tool": tool.name, "node": node,
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "ok": result.get("syntax_ok", True) if isinstance(result, dict) else True,
    })
    return result


def _timed(name: str, fn: Callable[[AgentState], dict[str, Any]]) -> Callable[[AgentState], dict[str, Any]]:
    """Record per-node latency into state.metrics (LangSmith also records it natively)."""
    @wraps(fn)
    def wrapper(state: AgentState) -> dict[str, Any]:
        started = time.perf_counter()
        update = fn(state)
        metrics = dict(update.get("metrics", state["metrics"]))
        latency = {k: list(v) for k, v in metrics["node_latency_ms"].items()}
        latency.setdefault(name, []).append(int((time.perf_counter() - started) * 1000))
        metrics["node_latency_ms"] = latency
        return {**update, "metrics": metrics}
    return wrapper


def _security_findings(flags: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for flag in flags:
        entry = seen.setdefault(flag["id"], {
            "id": flag["id"], "severity": "critical", "category": "security",
            "description": f"Dangerous call `{flag['call']}` found by static analysis",
            "location": f"line {flag['lineno']}",
            "explanation": "Calls like eval/exec/os.system can execute attacker-controlled input.",
            "recommended_fix": f"Remove `{flag['call']}` and use a safe, explicit alternative.",
        })
        if f"line {flag['lineno']}" not in entry["location"]:
            entry["location"] += f", line {flag['lineno']}"
    return list(seen.values())


def build_graph(llm: StructuredLLM, settings: Settings):
    # ---------------------------------------------------------------- nodes
    def analyze_code(state: AgentState) -> dict[str, Any]:
        log = list(state["tool_log"])
        analysis = _call_tool(analyze_python_code, "analyze_code", {"code": state["original_code"]}, log)
        if not analysis["syntax_ok"]:
            err = analysis["syntax_error"]
            return {"analysis": analysis, "tool_log": log, "status": "invalid_input",
                    "error": f"Syntax error: {err['message']} (line {err['lineno']})"}
        baseline = _call_tool(run_code_checks, "analyze_code", {
            "code": state["original_code"], "function_name": state["function_name"],
            "tests": state["test_cases"], "timeout_s": settings.sandbox_timeout_s,
        }, log)
        return {"analysis": analysis, "baseline_results": baseline, "test_results": baseline,
                "tool_log": log, "status": "analyzed"}

    def review_code(state: AgentState) -> dict[str, Any]:
        try:
            review = run_review(llm, state["original_code"], state["analysis"], state["baseline_results"])
        except LLMError as exc:
            logger.error("review failed: %s", exc)
            return {"status": "error", "error": str(exc)}
        findings = [f.model_dump() for f in review.findings]
        metrics = {**state["metrics"], "initial_score": review.overall_score}
        return {"review_feedback": review.model_dump(), "open_findings": findings,
                "metrics": metrics, "status": "reviewed"}

    def generate_fix(state: AgentState) -> dict[str, Any]:
        iteration = state["iteration"] + 1
        log = list(state["tool_log"])
        base = state["current_code"]
        findings = state["open_findings"]
        if not findings and state["test_results"].get("mandatory_passed", False):
            fixed, explanation = base, "No open findings and validation already passes; no change made."
        else:
            try:
                fix = run_fix(llm, state["original_code"], base, findings,
                              state["test_results"], state.get("evaluation") or None)
            except LLMError as exc:
                logger.error("fix generation failed: %s", exc)
                return {"iteration": iteration, "status": "error", "error": str(exc)}
            fixed, explanation = fix.fixed_code, fix.explanation
        comparison = _call_tool(compare_code_versions, "generate_fix",
                                {"original": base, "modified": fixed}, log)
        return {"iteration": iteration, "fixed_code": fixed, "fix_explanation": explanation,
                "comparison": comparison, "tool_log": log, "status": "fix_generated"}

    def validate_code(state: AgentState) -> dict[str, Any]:
        log = list(state["tool_log"])
        results = _call_tool(run_code_checks, "validate_code", {
            "code": state["fixed_code"], "function_name": state["function_name"],
            "tests": state["test_cases"], "timeout_s": settings.sandbox_timeout_s,
        }, log)
        analysis = _call_tool(analyze_python_code, "validate_code", {"code": state["fixed_code"]}, log)
        results["security_flags"] = analysis["security_flags"]
        metrics = dict(state["metrics"])
        if not results["mandatory_passed"]:
            metrics["validation_failures"] += 1
        return {"test_results": results, "tool_log": log, "metrics": metrics, "status": "validated"}

    def evaluate_fix(state: AgentState) -> dict[str, Any]:
        results, candidate = state["test_results"], state["fixed_code"]
        prior = state["open_findings"]
        try:
            ev = run_evaluation(llm, state["original_code"], candidate, prior, results, state["comparison"])
        except LLMError as exc:
            logger.error("evaluation failed: %s", exc)
            return {"status": "error", "error": str(exc)}

        flags = _security_findings(results.get("security_flags", []))
        flag_ids = {f["id"] for f in flags}
        prior_ids = {f["id"] for f in prior}
        llm_resolved = {r.id for r in ev.resolved_findings} & prior_ids
        # Conservative: a finding is resolved only if the evaluator says so AND no
        # deterministic signal contradicts it. Unmentioned findings stay open.
        resolved = {i for i in llm_resolved if i not in flag_ids}
        resolved |= {i for i in prior_ids if i.startswith("AST-") and i not in flag_ids}
        still_open = [f for f in prior if f["id"] not in resolved and f["id"] not in flag_ids]

        taken = set(prior_ids) | flag_ids
        new: list[dict[str, Any]] = []
        for finding in ev.new_findings:
            data = finding.model_dump()
            if data["id"] in taken:
                data["id"] = f"N{state['iteration']}-{data['id']}"
            taken.add(data["id"])
            new.append(data)
        new_flags = [f for f in flags if f["id"] not in prior_ids]
        open_findings = still_open + [f for f in flags] + new
        # de-duplicate by id, keeping first occurrence
        open_findings = list({f["id"]: f for f in reversed(open_findings)}.values())[::-1]

        score, caps = compute_score(ev.rubric, results, open_findings)
        gates = {
            "syntax_ok": results["syntax_ok"],
            "tests_ok": results["mandatory_passed"],
            "tests_verified": results["verified"],
            "no_critical": not any(f["severity"] == "critical" for f in open_findings),
        }
        if all(gates[k] for k in ("syntax_ok", "tests_ok", "no_critical")) and score >= state["target_score"]:
            recommendation = "accept"
        else:
            recommendation = "reject" if ev.recommendation == "reject" else "improve"

        evaluation = {
            "iteration": state["iteration"], "score": score, "rubric_total": ev.rubric.total,
            "rubric": ev.rubric.model_dump(), "caps_applied": caps, "gates": gates,
            "recommendation": recommendation, "llm_recommendation": ev.recommendation,
            "resolved_ids": sorted(resolved), "open_ids": [f["id"] for f in open_findings],
            "new_findings": new + new_flags, "open_findings": open_findings,
            "test_assessment": ev.test_assessment,
            "tests": {"passed": results["tests_passed"], "total": results["tests_total"]},
        }

        update: dict[str, Any] = {"evaluation": evaluation, "review_score": score,
                                  "open_findings": open_findings, "status": "evaluated"}
        if results["mandatory_passed"]:
            update["current_code"] = candidate
            if score > state["best_score"]:
                update.update(best_code=candidate, best_score=score, best_evaluation=evaluation)
        elif state["best_code"] is not None:
            update["current_code"] = state["best_code"]  # revert regression
        else:
            update["current_code"] = candidate  # nothing better exists; keep working on it
        entry = {
            "iteration": state["iteration"], "score": score, "code_hash": code_hash(candidate),
            "open_ids": evaluation["open_ids"], "tests_passed": results["tests_passed"],
            "tests_total": results["tests_total"], "mandatory_passed": results["mandatory_passed"],
            "recommendation": recommendation, "changed": state["comparison"]["changed"],
            "new_findings": evaluation["new_findings"], "decision": None,
            "fix_explanation": state.get("fix_explanation", ""),
        }
        update["history"] = [*state["history"], entry]
        return update

    def route_decision(state: AgentState) -> dict[str, Any]:
        decision = decide(state)
        history = [dict(h) for h in state["history"]]
        history[-1]["decision"] = {"next_step": decision.next_step, "reason": decision.reason}
        logger.info("route_decision: %s (%s)", decision.next_step, decision.reason)
        return {"next_step": decision.next_step, "stop_reason": decision.reason,
                "history": history, "status": "refining" if decision.next_step == "generate_fix" else decision.reason}

    def finalize(state: AgentState) -> dict[str, Any]:
        final = build_final_response(state, llm_usage=dict(llm.usage), llm_retries=llm.retries)
        _annotate_trace(final["metrics"])
        return {"final_response": final, "status": final["completion_status"]}

    # ---------------------------------------------------------------- graph
    graph = StateGraph(AgentState)
    for name, fn in [("analyze_code", analyze_code), ("review_code", review_code),
                     ("generate_fix", generate_fix), ("validate_code", validate_code),
                     ("evaluate_fix", evaluate_fix), ("route_decision", route_decision),
                     ("finalize", finalize)]:
        graph.add_node(name, _timed(name, fn))

    graph.add_edge(START, "analyze_code")
    graph.add_conditional_edges("analyze_code", next_after_analysis,
                                {"review_code": "review_code", "finalize": "finalize"})
    graph.add_conditional_edges("review_code", next_unless_error("generate_fix"),
                                {"generate_fix": "generate_fix", "finalize": "finalize"})
    graph.add_conditional_edges("generate_fix", next_unless_error("validate_code"),
                                {"validate_code": "validate_code", "finalize": "finalize"})
    graph.add_edge("validate_code", "evaluate_fix")
    graph.add_conditional_edges("evaluate_fix", next_unless_error("route_decision"),
                                {"route_decision": "route_decision", "finalize": "finalize"})
    graph.add_conditional_edges("route_decision", next_after_decision,
                                {"generate_fix": "generate_fix", "finalize": "finalize"})
    graph.add_edge("finalize", END)
    return graph.compile()


def _annotate_trace(metrics: dict[str, Any]) -> None:
    """Attach numeric run metrics (never code or secrets) to the current LangSmith run."""
    try:
        from langsmith.run_helpers import get_current_run_tree

        run = get_current_run_tree()
        if run is not None:
            run.add_metadata({k: v for k, v in metrics.items() if isinstance(v, (int, float))})
    except Exception:  # tracing must never break the agent
        logger.debug("could not annotate LangSmith run", exc_info=True)


def run_agent(
    code: str,
    settings: Settings,
    llm: StructuredLLM,
    *,
    function_name: Optional[str] = None,
    test_cases: Optional[list[dict[str, Any]]] = None,
    max_iterations: Optional[int] = None,
) -> AgentState:
    """Run the review workflow once and return the final state."""
    max_iter = settings.max_iterations if max_iterations is None else max_iterations
    state = initial_state(code, function_name=function_name, test_cases=test_cases or [],
                          max_iterations=max_iter, target_score=settings.target_score)
    config = {
        "run_name": AGENT_NAME,
        "recursion_limit": recursion_limit(max_iter),
        "tags": [AGENT_NAME, f"v{AGENT_VERSION}"],
        "metadata": {  # no code, no keys
            "agent_name": AGENT_NAME, "agent_version": AGENT_VERSION,
            "prompt_version": PROMPT_VERSION, "environment": settings.environment,
            "language": "python", "max_iterations": max_iter,
            "target_score": settings.target_score, "llm_provider": settings.llm_provider, "model": settings.llm_model,
        },
    }
    graph = build_graph(llm, settings)
    try:
        with tracing_context(enabled=settings.langsmith_tracing):
            return graph.invoke(state, config)
    except GraphRecursionError as exc:
        logger.error("LangGraph recursion limit hit: %s", exc)
        state["error"] = f"recursion limit reached: {exc}"
        state["status"] = "error"
        state["final_response"] = build_final_response(
            state, llm_usage=dict(llm.usage), llm_retries=llm.retries)
        return state
