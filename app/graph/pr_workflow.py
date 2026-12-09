"""LangGraph workflow for PR review: nodes, edges and the `run_pr_review` entry point."""
from __future__ import annotations

import json
import logging
import time
from functools import wraps
from typing import Any, Callable, Optional

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from app.config import AGENT_NAME, AGENT_VERSION, PROMPT_VERSION, Settings
from app.github.client import GitHubClient, GitHubError
from app.github.url import InvalidPRUrl, PRRef, parse_pr_url
from app.graph.pr_routing import (
    AGGREGATE, FINISH, REVIEW_AGAIN, decide, next_after_decision, next_unless_error,
)
from app.graph.pr_state import PRReviewState, initial_state
from app.llm import LLMError, StructuredLLM, load_prompt
from app.report import build_final_response
from app.schemas.pr_review import PRFinding, ReviewEvaluation, ReviewPass, VerificationResult
from app.tools.code_analyzer import analyze_source
from app.tools.context import ReviewInputError, select_review_file
from app.tools.diff_parser import parse_patch, render_numbered, render_source
from app.tools.findings import anchor_finding, dedupe, sort_findings
from app.tools.secret_scan import scan_added_lines

logger = logging.getLogger(__name__)

STEPS_PER_PASS = 3  # review_changes, verify_findings, evaluate_review (+ route_decision)
MAX_BODY_CHARS = 2000


def recursion_limit(max_passes: int) -> int:
    """Hard backstop for LangGraph; the explicit pass counter is the primary control."""
    return 10 + (STEPS_PER_PASS + 1) * max_passes + 5


# How each node does its work. Used only for the execution trace shown in reports and demos.
NODE_KIND = {
    "validate_pr_url": "code", "fetch_pr_details": "tool:github", "fetch_pr_diff": "tool:github",
    "analyze_changes": "code", "review_changes": "llm", "verify_findings": "code+llm",
    "evaluate_review": "llm", "route_decision": "code", "aggregate_findings": "code", "finalize_review": "code",
}


def _timed(name: str, fn: Callable[[PRReviewState], dict[str, Any]]) -> Callable[[PRReviewState], dict[str, Any]]:
    """Record per-node latency and one execution-trace event per node run.

    Nodes may return a private `_detail` string (what they did / decided); it is moved into the trace
    and never reaches the graph state."""
    @wraps(fn)
    def wrapper(state: PRReviewState) -> dict[str, Any]:
        started = time.perf_counter()
        update = dict(fn(state))
        ms = int((time.perf_counter() - started) * 1000)
        detail = update.pop("_detail", "")
        if not detail and update.get("status") in ("error", "invalid_input"):
            detail = f"{update['status']}: {update.get('error')}"
        metrics = dict(update.get("metrics", state["metrics"]))
        latency = {k: list(v) for k, v in metrics["node_latency_ms"].items()}
        latency.setdefault(name, []).append(ms)
        metrics["node_latency_ms"] = latency
        event = {"step": len(state["trace"]) + 1, "node": name, "kind": NODE_KIND[name], "ms": ms,
                 "pass": update.get("pass_no", state.get("pass_no", 0)), "detail": detail}
        return {**update, "metrics": metrics, "trace": [*state["trace"], event]}
    return wrapper


def _log(state: PRReviewState, tool: str, node: str, started: float, ok: bool = True) -> list[dict[str, Any]]:
    return [*state["tool_log"], {"tool": tool, "node": node, "ok": ok,
                                 "duration_ms": int((time.perf_counter() - started) * 1000)}]


def _fail(status: str, exc: Exception) -> dict[str, Any]:
    logger.error("%s: %s", status, exc)
    return {"status": status, "error": str(exc)}


def _diff_payload(state: PRReviewState) -> str:
    meta = state["pr_meta"]
    return "\n\n".join([
        f"<pr_title>{meta.get('title', '')}</pr_title>",
        f"<pr_description>{(meta.get('body') or '')[:MAX_BODY_CHARS]}</pr_description>",
        f"FILE: {state['target_file']}",
        f"<diff>\n{render_numbered(parse_patch(state['patch']))}\n</diff>",
        f"<source>\n{render_source(state['source'])}\n</source>",
    ])


def build_graph(llm: StructuredLLM, github: GitHubClient, settings: Settings):
    # ---------------------------------------------------------------- nodes
    def validate_pr_url(state: PRReviewState) -> dict[str, Any]:
        try:
            ref = parse_pr_url(state["pr_url"])
        except InvalidPRUrl as exc:
            return _fail("invalid_input", exc)
        return {"ref": {"owner": ref.owner, "repo": ref.repo, "number": ref.number}, "status": "url_valid",
                "_detail": f"parsed {ref.slug}"}

    def _ref(state: PRReviewState) -> PRRef:
        return PRRef(**state["ref"])

    def fetch_pr_details(state: PRReviewState) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            pr = github.get_pr(_ref(state))
        except GitHubError as exc:
            return _fail("error", exc)
        meta = {"title": pr.get("title", ""), "body": pr.get("body") or "",
                "author": (pr.get("user") or {}).get("login"), "state": pr.get("state"),
                "merged": bool(pr.get("merged")), "base_sha": (pr.get("base") or {}).get("sha"),
                "base_ref": (pr.get("base") or {}).get("ref"),
                "head_sha": (pr.get("head") or {}).get("sha"), "html_url": pr.get("html_url"),
                "changed_files": pr.get("changed_files")}
        if not meta["head_sha"]:
            return _fail("error", RuntimeError("GitHub response had no head commit SHA"))
        return {"pr_meta": meta, "tool_log": _log(state, "github.get_pr", "fetch_pr_details", started),
                "status": "details_fetched", "_detail": f"PR '{meta['title']}' @ {meta['head_sha'][:7]}"}

    def fetch_pr_diff(state: PRReviewState) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            files = github.list_pr_files(_ref(state))
            chosen, skipped = select_review_file(files)
            source = github.get_file_content(_ref(state), chosen["filename"], state["pr_meta"]["head_sha"])
        except GitHubError as exc:
            return _fail("error", exc)
        except ReviewInputError as exc:
            return _fail("invalid_input", exc)
        if len(source) > settings.max_file_chars:
            return _fail("invalid_input", ReviewInputError(
                f"{chosen['filename']} is {len(source):,} characters; the MVP limit is "
                f"{settings.max_file_chars:,}."))
        return {"target_file": chosen["filename"], "skipped_files": skipped, "source": source,
                "patch": chosen["patch"], "tool_log": _log(state, "github.list_pr_files", "fetch_pr_diff", started),
                "status": "diff_fetched",
                "_detail": f"{len(files)} changed file(s); reviewing {chosen['filename']}, skipping {len(skipped)}"}

    def analyze_changes(state: PRReviewState) -> dict[str, Any]:
        started = time.perf_counter()
        parsed = parse_patch(state["patch"])
        analysis = analyze_source(state["source"])
        path = state["target_file"]
        seeded = [f.model_dump() for f in scan_added_lines(path, parsed.added_text())]
        if not analysis["syntax_ok"]:
            err = analysis["syntax_error"]
            line = err["lineno"] if err["lineno"] in parsed.visible_lines else None
            seeded.append(PRFinding(
                file=path, line=line, severity="high", category="functional_bug",
                title="File does not parse (SyntaxError)",
                description=f"{err['message']} at line {err['lineno']}. The changed file cannot be imported.",
                suggested_fix="Fix the syntax error before merging.", confidence=1.0).model_dump())
        return {"analysis": analysis, "seeded_findings": seeded, "verified_findings": list(seeded),
                "tool_log": _log(state, "analyze_source", "analyze_changes", started),
                "status": "analyzed",
                "_detail": f"{len(parsed.hunks)} hunk(s), {len(analysis['security_flags'])} dangerous call(s), "
                           f"{len(seeded)} deterministic finding(s) seeded"}

    def review_changes(state: PRReviewState) -> dict[str, Any]:
        pass_no = state["pass_no"] + 1
        flags = state["analysis"].get("security_flags", [])
        parts = [_diff_payload(state),
                 "DETERMINISTIC SIGNALS:\n" + json.dumps(
                     {"dangerous_calls": flags, "syntax_ok": state["analysis"]["syntax_ok"]}, indent=1)]
        reported = [{"line": f.get("line"), "title": f["title"]} for f in state["verified_findings"]]
        if reported:
            parts.append("ALREADY REPORTED:\n" + json.dumps(reported, indent=1))
        if state["gaps"]:
            parts.append("FOCUS THIS PASS ON THESE GAPS:\n- " + "\n- ".join(state["gaps"]))
        try:
            result = llm.invoke(purpose="review", schema=ReviewPass,
                                system_prompt=load_prompt("pr_reviewer"), user_message="\n\n".join(parts))
        except LLMError as exc:
            return {"pass_no": pass_no, **_fail("error", exc)}
        path = state["target_file"]
        candidates = [{**f.model_dump(), "file": path} for f in result.findings]  # one-file MVP: pin the file
        metrics = {**state["metrics"], "candidates": state["metrics"]["candidates"] + len(candidates)}
        return {"pass_no": pass_no, "candidate_findings": candidates, "metrics": metrics,
                "review_summary": state.get("review_summary") or result.summary, "status": "reviewed",
                "_detail": f"pass {pass_no}: LLM proposed {len(candidates)} candidate finding(s)"
                           + (f" (focus: {'; '.join(state['gaps'])})" if state["gaps"] else "")}

    def verify_findings(state: PRReviewState) -> dict[str, Any]:
        metrics = dict(state["metrics"])
        visible = parse_patch(state["patch"]).visible_lines
        line_count = len(state["source"].splitlines())
        anchored = []
        for f in state["candidate_findings"]:
            kept = anchor_finding(f, visible_lines=visible, line_count=line_count)
            if kept is None:
                metrics["dropped_anchor"] += 1
            else:
                anchored.append(kept)

        survivors = anchored
        if anchored:
            listing = [{"index": i, **{k: f[k] for k in ("line", "severity", "category", "title",
                                                          "description", "suggested_fix", "confidence")}}
                       for i, f in enumerate(anchored)]
            try:
                result = llm.invoke(
                    purpose="verify", schema=VerificationResult, system_prompt=load_prompt("pr_verifier"),
                    user_message=_diff_payload(state) + "\n\nCANDIDATE FINDINGS:\n" + json.dumps(listing, indent=1))
            except LLMError as exc:
                return _fail("error", exc)
            verdicts = {v.index: v for v in result.verdicts}
            survivors = []
            for i, f in enumerate(anchored):
                v = verdicts.get(i)
                if v is not None and v.verdict == "rejected":
                    metrics["dropped_rejected"] += 1
                    continue
                if v is not None and v.verdict == "adjusted":
                    f = {**f, **{k: val for k, val in (("line", v.line), ("severity", v.severity),
                                                       ("confidence", v.confidence)) if val is not None}}
                    f = anchor_finding(f, visible_lines=visible, line_count=line_count)
                    if f is None:
                        metrics["dropped_anchor"] += 1
                        continue
                survivors.append(f)

        confident = []
        for f in survivors:
            if f["confidence"] < settings.confidence_threshold:
                metrics["dropped_low_confidence"] += 1
            else:
                confident.append(f)
        before = len(dedupe(state["verified_findings"]))
        combined = dedupe([*state["verified_findings"], *confident])
        m0 = state["metrics"]
        d = {k: metrics[k] - m0[k] for k in ("dropped_anchor", "dropped_rejected", "dropped_low_confidence")}
        return {"verified_findings": combined, "candidate_findings": [],
                "new_in_last_pass": len(combined) - before, "metrics": metrics, "status": "verified",
                "_detail": f"{len(state['candidate_findings'])} candidate(s): dropped {d['dropped_anchor']} bad line, "
                           f"{d['dropped_rejected']} rejected by verifier, {d['dropped_low_confidence']} low confidence; "
                           f"{len(combined) - before} new verified"}

    def evaluate_review(state: PRReviewState) -> dict[str, Any]:
        shown = [{k: f.get(k) for k in ("line", "severity", "category", "title")} for f in state["verified_findings"]]
        try:
            ev = llm.invoke(
                purpose="evaluate", schema=ReviewEvaluation, system_prompt=load_prompt("pr_evaluator"),
                user_message=_diff_payload(state) + "\n\nVERIFIED FINDINGS SO FAR:\n" + json.dumps(shown, indent=1))
        except LLMError as exc:
            return _fail("error", exc)
        return {"evaluation": ev.model_dump(), "gaps": ev.gaps, "status": "evaluated",
                "_detail": f"completeness {ev.completeness:.2f}, false-positive risk {ev.false_positive_risk:.2f}, "
                           f"needs_another_pass={ev.needs_another_pass}, gaps={ev.gaps or 'none'}"}

    def route_decision(state: PRReviewState) -> dict[str, Any]:
        decision = decide(state)
        logger.info("route_decision: %s (%s)", decision.next_step, decision.reason)
        return {"next_step": decision.next_step, "stop_reason": decision.reason, "status": "routed",
                "_detail": f"-> {decision.next_step} ({decision.reason}); pass {state['pass_no']}/{state['max_passes']}, "
                           f"new findings last pass: {state.get('new_in_last_pass', 0)}"}

    def aggregate_findings(state: PRReviewState) -> dict[str, Any]:
        findings = sort_findings(dedupe(state["verified_findings"]))
        return {"findings": findings, "status": "aggregated", "_detail": f"{len(findings)} final finding(s)"}

    def finalize_review(state: PRReviewState) -> dict[str, Any]:
        final = build_final_response(state, llm_usage=dict(llm.usage), llm_retries=llm.retries)
        _annotate_trace(final["metrics"])
        return {"final_response": final, "status": final["completion_status"]}

    # ---------------------------------------------------------------- graph
    graph = StateGraph(PRReviewState)
    for name, fn in [("validate_pr_url", validate_pr_url), ("fetch_pr_details", fetch_pr_details),
                     ("fetch_pr_diff", fetch_pr_diff), ("analyze_changes", analyze_changes),
                     ("review_changes", review_changes), ("verify_findings", verify_findings),
                     ("evaluate_review", evaluate_review), ("route_decision", route_decision),
                     ("aggregate_findings", aggregate_findings), ("finalize_review", finalize_review)]:
        graph.add_node(name, _timed(name, fn))

    graph.add_edge(START, "validate_pr_url")
    for src, dst in [("validate_pr_url", "fetch_pr_details"), ("fetch_pr_details", "fetch_pr_diff"),
                     ("fetch_pr_diff", "analyze_changes"), ("analyze_changes", "review_changes"),
                     ("review_changes", "verify_findings"), ("verify_findings", "evaluate_review"),
                     ("evaluate_review", "route_decision")]:
        graph.add_conditional_edges(src, next_unless_error(dst), {dst: dst, FINISH: FINISH})
    graph.add_conditional_edges("route_decision", next_after_decision,
                                {REVIEW_AGAIN: REVIEW_AGAIN, AGGREGATE: AGGREGATE})
    graph.add_edge("aggregate_findings", FINISH)
    graph.add_edge(FINISH, END)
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


def run_pr_review(pr_url: str, settings: Settings, llm: StructuredLLM, github: GitHubClient,
                  *, max_passes: Optional[int] = None) -> PRReviewState:
    """Run the PR review workflow once and return the final state."""
    passes = settings.max_review_passes if max_passes is None else max_passes
    state = initial_state(pr_url, max_passes=passes)
    config = {
        "run_name": AGENT_NAME, "recursion_limit": recursion_limit(passes),
        "tags": [AGENT_NAME, f"v{AGENT_VERSION}"],
        "metadata": {  # no code, no keys, no PR content
            "agent_name": AGENT_NAME, "agent_version": AGENT_VERSION, "prompt_version": PROMPT_VERSION,
            "environment": settings.environment, "language": "python", "max_passes": passes,
            "llm_provider": settings.llm_provider, "model": settings.llm_model,
        },
    }
    graph = build_graph(llm, github, settings)
    try:
        with tracing_context(enabled=settings.langsmith_tracing):
            return graph.invoke(state, config)
    except GraphRecursionError as exc:
        logger.error("LangGraph recursion limit hit: %s", exc)
        state["error"], state["status"] = f"recursion limit reached: {exc}", "error"
        state["final_response"] = build_final_response(state, llm_usage=dict(llm.usage), llm_retries=llm.retries)
        return state
