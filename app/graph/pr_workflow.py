"""LangGraph workflow for PR review: nodes, edges and the `run_pr_review` entry point."""
from __future__ import annotations

import json
import logging
import time
import uuid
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
from app.schemas.pr_review import (
    FollowUpResult, PRFinding, ReviewEvaluation, ReviewPass, VerificationResult,
)
from app.tools.code_analyzer import analyze_source
from app.tools.context import ReviewInputError, select_review_file
from app.tools.context_gatherer import RepoTools, gather
from app.tools.diff_parser import changed_lines, map_line, parse_patch, render_numbered, render_source
from app.tools.findings import LINE_WINDOW, anchor_finding, dedupe, sort_findings
from app.tools.history import already_reported
from app.tools.secret_scan import scan_added_lines

logger = logging.getLogger(__name__)

STEPS_PER_PASS = 3  # review_changes, verify_findings, evaluate_review (+ route_decision)
MAX_BODY_CHARS = 2000
MAX_COMPARE_FILES = 300  # GitHub's compare endpoint lists no more than this
CHECK_PREVIOUS = "check_previous"
GATHER_CONTEXT = "gather_context"


def recursion_limit(max_passes: int) -> int:
    """Hard backstop for LangGraph; the explicit pass counter is the primary control."""
    return 10 + (STEPS_PER_PASS + 1) * max_passes + 5


# How each node does its work. Used only for the execution trace shown in reports and demos.
NODE_KIND = {
    "validate_pr_url": "code", "fetch_pr_details": "tool:github", "fetch_pr_diff": "tool:github",
    "analyze_changes": "code", "check_previous": "code+llm", "gather_context": "llm+tool:github",
    "review_changes": "llm", "verify_findings": "code+llm",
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
        logger.info("step %d %s (%s, pass %s, %d ms): %s", event["step"], name, event["kind"], event["pass"],
                    ms, detail or "-")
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
    parts = [
        f"<pr_title>{meta.get('title', '')}</pr_title>",
        f"<pr_description>{(meta.get('body') or '')[:MAX_BODY_CHARS]}</pr_description>",
        f"FILE: {state['target_file']}",
        f"<diff>\n{render_numbered(parse_patch(state['patch']))}\n</diff>",
        f"<source>\n{render_source(state['source'])}\n</source>",
    ]
    if state.get("delta_patch"):
        parts.append(f"<new_changes>\n{render_numbered(parse_patch(state['delta_patch']))}\n</new_changes>")
    if state.get("related_context"):
        parts.append(f"<related_context>\n{state['related_context']}\n</related_context>")
    return "\n\n".join(parts)


def _new_lines(state: PRReviewState) -> set[int]:
    """Lines changed since the last review. Added lines must also be added by the PR itself, so
    that merging the base branch into it does not count as new work."""
    delta = parse_patch(state["delta_patch"])
    merged_in = delta.added_lines - parse_patch(state["patch"]).added_lines
    return changed_lines(delta) - merged_in


def _brief(findings: list[dict[str, Any]], *keys: str) -> list[dict[str, Any]]:
    return [{k: f.get(k) for k in keys} for f in findings]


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

    def _follow_up_scope(state: PRReviewState, path: str) -> dict[str, Any]:
        """Review only what changed since the last review, or say why that is not possible."""
        previous, meta = state["previous"], state["pr_meta"]

        def full(reason: str) -> dict[str, Any]:
            return {"scope": "full", "fallback_reason": reason, "delta_patch": ""}

        if previous.get("base_ref") and previous["base_ref"] != meta["base_ref"]:
            return full("the base branch changed")
        if not previous.get("head_sha"):
            return full("the last reviewed commit is unknown")
        if previous["head_sha"] == meta["head_sha"]:
            return full("there are no new commits since the last review")
        if previous.get("reviewed_file") != path:
            return full("the reviewed file changed")
        try:
            compare = github.compare_commits(_ref(state), previous["head_sha"], meta["head_sha"])
        except GitHubError as exc:
            logger.warning("could not compare with the last reviewed commit: %s", exc)
            return full("the changes since the last review could not be fetched")
        if compare.get("status") != "ahead":
            return full("the branch history was rewritten since the last review")
        files = compare.get("files") or []
        entry = next((f for f in files if f.get("filename") == path), None)
        if entry is None and len(files) >= MAX_COMPARE_FILES:
            return full("too many files changed to compare")
        if entry is not None and not entry.get("patch"):
            return full("GitHub returned no diff for the file")
        return {"scope": "incremental", "fallback_reason": None,
                "delta_patch": entry["patch"] if entry else ""}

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
        detail = f"{len(files)} changed file(s); reviewing {chosen['filename']}, skipping {len(skipped)}"
        follow_up: dict[str, Any] = {}
        if state.get("previous"):
            follow_up = _follow_up_scope(state, chosen["filename"])
            reason = follow_up["fallback_reason"]
            detail += f"; follow-up, {follow_up['scope']} diff" + (f" ({reason})" if reason else "")
        return {"target_file": chosen["filename"], "skipped_files": skipped, "source": source,
                "patch": chosen["patch"], "tool_log": _log(state, "github.list_pr_files", "fetch_pr_diff", started),
                "status": "diff_fetched", "_detail": detail, **follow_up}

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

    def check_previous(state: PRReviewState) -> dict[str, Any]:
        """Decide which earlier findings still apply, and whether there is anything new to review."""
        previous, path, meta = state["previous"], state["target_file"], state["pr_meta"]
        incremental = state["scope"] == "incremental"
        visible = parse_patch(state["patch"]).visible_lines
        line_count = len(state["source"].splitlines())
        delta = parse_patch(state["delta_patch"])

        def place(f: dict[str, Any], line: Optional[int]) -> dict[str, Any]:
            moved = {**f, "line": line}
            return anchor_finding(moved, visible_lines=visible, line_count=line_count) or {**f, "line": None}

        here, elsewhere = [], []
        for f in previous["findings"]:
            if f["file"] != path:
                elsewhere.append({**f, "line": None})  # not reviewed this time, so nothing can be said
            elif incremental and f.get("line"):
                here.append((f, map_line(delta, f["line"])))
            else:
                here.append((f, f.get("line")))

        same_code = (previous.get("head_sha") == meta["head_sha"]
                     and previous.get("base_ref") in (None, meta["base_ref"]))
        unchanged = same_code or (incremental and not state["delta_patch"])
        verdicts = {}
        if here and not unchanged:
            listing = [{"index": i, "line": line,
                        **{k: f[k] for k in ("severity", "category", "title", "description")}}
                       for i, (f, line) in enumerate(here)]
            try:
                result = llm.invoke(
                    purpose="followup", schema=FollowUpResult, system_prompt=load_prompt("pr_followup"),
                    user_message=_diff_payload(state) + "\n\nEARLIER FINDINGS:\n" + json.dumps(listing, indent=1))
            except LLMError as exc:
                return _fail("error", exc)
            verdicts = {v.index: v for v in result.verdicts}

        still_open, resolved = list(elsewhere), []
        for i, (f, line) in enumerate(here):
            v = verdicts.get(i)  # no verdict = still open: never drop an issue by omission
            if v is not None and v.status == "resolved":
                resolved.append(place(f, line))
            else:
                still_open.append(place(f, v.line if v is not None and v.line and v.line > 0 else line))

        # The deterministic checks outrank the model: if they still see it, it is not resolved.
        seeded = state["seeded_findings"]
        still_open += [f for f in resolved if already_reported(f, seeded)]
        resolved = [f for f in resolved if not already_reported(f, seeded)]
        fresh = [f for f in seeded if not already_reported(f, still_open)]

        nothing_new = incremental and not _new_lines(state)
        update = {"still_open": still_open, "resolved": resolved, "verified_findings": fresh,
                  "next_step": AGGREGATE if nothing_new else REVIEW_AGAIN, "status": "history_checked",
                  "_detail": f"{len(still_open)} earlier finding(s) still open, {len(resolved)} resolved"
                             + ("; no new changes to review" if nothing_new else "")}
        if nothing_new:
            update.update(review_summary="No new changes to the reviewed file since the last review.",
                          stop_reason="no_new_changes")
        return update

    def gather_context(state: PRReviewState) -> dict[str, Any]:
        """ReAct step: the LLM chooses what else to read. Runs once, before the first review pass."""
        started = time.perf_counter()
        tools = RepoTools(github, _ref(state), state["pr_meta"]["head_sha"], state["target_file"])
        found = gather(llm, tools, _diff_payload(state))
        log = state["tool_log"]
        for action, _, ok, _ in found.calls:
            log = _log({**state, "tool_log": log}, action, GATHER_CONTEXT, started, ok)
        steps = "".join(f"\n  {a}({arg})" + ("" if ok else " [failed]") + f" - {why}"
                        for a, arg, ok, why in found.calls)
        if found.finish_reason:
            steps += f"\n  finish - {found.finish_reason}"
        detail = f"{len(found.calls)} tool call(s)" + (f":{steps}" if steps else "")
        if found.error:
            detail += f"\n  stopped early: {found.error}"
        return {"related_context": found.context, "tool_log": log, "status": "context_gathered",
                "_detail": detail}

    def review_changes(state: PRReviewState) -> dict[str, Any]:
        pass_no = state["pass_no"] + 1
        flags = state["analysis"].get("security_flags", [])
        parts = [_diff_payload(state),
                 "DETERMINISTIC SIGNALS:\n" + json.dumps(
                     {"dangerous_calls": flags, "syntax_ok": state["analysis"]["syntax_ok"]}, indent=1)]
        reported = _brief([*state["still_open"], *state["verified_findings"]], "line", "title")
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
        new_lines = _new_lines(state) if state.get("scope") == "incremental" else None
        anchored = []
        for f in state["candidate_findings"]:
            line = f.get("line")
            if new_lines is not None and line is not None \
                    and not any(abs(line - n) <= LINE_WINDOW for n in new_lines):
                metrics["dropped_unchanged"] += 1
                continue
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
            elif already_reported(f, state["still_open"]):
                metrics["dropped_already_reported"] += 1
            else:
                confident.append(f)
        before = len(dedupe(state["verified_findings"]))
        combined = dedupe([*state["verified_findings"], *confident])
        m0 = state["metrics"]
        d = {k: metrics[k] - m0[k] for k in ("dropped_anchor", "dropped_rejected", "dropped_low_confidence",
                                            "dropped_unchanged", "dropped_already_reported")}
        follow_up_drops = (f"{d['dropped_unchanged']} outside the new changes, "
                           f"{d['dropped_already_reported']} already reported, ") if state.get("previous") else ""
        return {"verified_findings": combined, "candidate_findings": [],
                "new_in_last_pass": len(combined) - before, "metrics": metrics, "status": "verified",
                "_detail": f"{len(state['candidate_findings'])} candidate(s): dropped {d['dropped_anchor']} bad line, "
                           f"{d['dropped_rejected']} rejected by verifier, {d['dropped_low_confidence']} low confidence, "
                           f"{follow_up_drops}"
                           f"{len(combined) - before} new verified"}

    def evaluate_review(state: PRReviewState) -> dict[str, Any]:
        shown = _brief([*state["still_open"], *state["verified_findings"]], "line", "severity", "category", "title")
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
        findings = [{**f, "id": uuid.uuid4().hex} for f in sort_findings(dedupe(state["verified_findings"]))]
        return {"findings": findings, "still_open": sort_findings(state["still_open"]), "status": "aggregated",
                "_detail": f"{len(findings)} final finding(s)"}

    def finalize_review(state: PRReviewState) -> dict[str, Any]:
        final = build_final_response(state, llm_usage=dict(llm.usage), llm_retries=llm.retries)
        _annotate_trace(final["metrics"])
        return {"final_response": final, "status": final["completion_status"]}

    # ---------------------------------------------------------------- graph
    graph = StateGraph(PRReviewState)
    for name, fn in [("validate_pr_url", validate_pr_url), ("fetch_pr_details", fetch_pr_details),
                     ("fetch_pr_diff", fetch_pr_diff), ("analyze_changes", analyze_changes),
                     (CHECK_PREVIOUS, check_previous),
                     ("review_changes", review_changes), ("verify_findings", verify_findings),
                     ("evaluate_review", evaluate_review), ("route_decision", route_decision),
                     ("aggregate_findings", aggregate_findings), ("finalize_review", finalize_review)]:
        graph.add_node(name, _timed(name, fn))

    graph.add_edge(START, "validate_pr_url")
    for src, dst in [("validate_pr_url", "fetch_pr_details"), ("fetch_pr_details", "fetch_pr_diff"),
                     ("fetch_pr_diff", "analyze_changes"),
                     ("review_changes", "verify_findings"), ("verify_findings", "evaluate_review"),
                     ("evaluate_review", "route_decision")]:
        graph.add_conditional_edges(src, next_unless_error(dst), {dst: dst, FINISH: FINISH})
    # Only the first review goes through gather_context; the reflection loop skips back past it.
    first_review = REVIEW_AGAIN
    if settings.gather_context:
        first_review = GATHER_CONTEXT
        graph.add_node(GATHER_CONTEXT, _timed(GATHER_CONTEXT, gather_context))
        graph.add_edge(GATHER_CONTEXT, REVIEW_AGAIN)
    graph.add_conditional_edges("analyze_changes", next_after_analysis,
                                {CHECK_PREVIOUS: CHECK_PREVIOUS, REVIEW_AGAIN: first_review, FINISH: FINISH})
    graph.add_conditional_edges(CHECK_PREVIOUS, next_after_history,
                                {REVIEW_AGAIN: first_review, AGGREGATE: AGGREGATE, FINISH: FINISH})
    graph.add_conditional_edges("route_decision", next_after_decision,
                                {REVIEW_AGAIN: REVIEW_AGAIN, AGGREGATE: AGGREGATE})
    graph.add_edge("aggregate_findings", FINISH)
    graph.add_edge(FINISH, END)
    return graph.compile()


def next_after_analysis(state: PRReviewState) -> str:
    first = CHECK_PREVIOUS if state.get("previous") else REVIEW_AGAIN
    return next_unless_error(first)(state)


def next_after_history(state: PRReviewState) -> str:
    return next_unless_error(state.get("next_step", REVIEW_AGAIN))(state)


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
                  *, max_passes: Optional[int] = None,
                  previous: Optional[dict[str, Any]] = None) -> PRReviewState:
    """Run the PR review workflow once and return the final state.

    `previous` (from `ReviewStore.baseline`) makes this a follow-up of an earlier review."""
    passes = settings.max_review_passes if max_passes is None else max_passes
    state = initial_state(pr_url, max_passes=passes, previous=previous)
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
