"""Run the sample PRs through the real graph and print how the agent behaved, step by step.

    python -m samples.run_demo                  # all four, offline, scripted LLM, deterministic
    python -m samples.run_demo security         # one sample
    python -m samples.run_demo --live clean     # same PR, real LLM (needs a provider key; never publishes)
    python -m samples.run_demo --json two_pass  # the full report incl. trace as JSON
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter

from app.config import load_settings
from app.graph.pr_workflow import run_pr_review
from samples.prs import SAMPLES, Sample


class CountingLLM:
    """Wraps any StructuredLLM and records every call (purpose + size), so the demo can show
    exactly when the model is invoked."""

    def __init__(self, inner) -> None:
        self._inner, self.calls = inner, []

    @property
    def usage(self):
        return self._inner.usage

    @property
    def retries(self):
        return self._inner.retries

    def invoke(self, *, purpose, schema, system_prompt, user_message):
        out = self._inner.invoke(purpose=purpose, schema=schema, system_prompt=system_prompt,
                                 user_message=user_message)
        self.calls.append({"purpose": purpose, "prompt_chars": len(user_message)})
        return out


def build_llm(live: bool, sample: Sample):
    if not live:
        return sample.llm(), load_settings({"OPENAI_API_KEY": "unused"}, require_llm=False)
    from app.config import configure_tracing
    from app.llm import LangChainStructuredLLM
    settings = load_settings()
    configure_tracing(settings)
    return LangChainStructuredLLM(settings), settings


def show(sample: Sample, live: bool) -> dict:
    inner, settings = build_llm(live, sample)
    llm = CountingLLM(inner)
    state = run_pr_review(sample.url, settings, llm, sample.github())
    final = state["final_response"]

    print("=" * 100)
    print(f"SAMPLE: {sample.key}   PR #{sample.pr_number}: {sample.title}   [{'LIVE LLM' if live else 'scripted LLM'}]")
    print(f"Demonstrates: {sample.teaches}\n")
    print(f"{'#':>2}  {'pass':>4}  {'node':<19} {'how':<12} {'ms':>5}  what happened")
    for e in final["trace"]:
        print(f"{e['step']:>2}  {e['pass']:>4}  {e['node']:<19} {e['kind']:<12} {e['ms']:>5}  {e['detail']}")

    purposes = Counter(c["purpose"] for c in llm.calls)
    code_steps = sum(1 for e in final["trace"] if e["kind"] in ("code", "tool:github"))
    print(f"\nLLM calls: {len(llm.calls)} {dict(purposes) or ''}   |  code/tool steps: {code_steps}"
          f"   |  review passes: {final['metrics']['passes']}   |  stop: {final['stop_reason'] or final['completion_status']}")
    m = final["metrics"]
    print(f"Filters: {m.get('dropped_anchor', 0)} dropped for bad line, {m.get('dropped_rejected', 0)} rejected by verifier, "
          f"{m.get('dropped_low_confidence', 0)} dropped for low confidence, of {m.get('candidates', 0)} LLM candidates")
    if final["completion_status"] == "completed":
        print(f"Result: {final['verdict']}  " + str(final["summary"]["by_severity"]))
        for f in final["findings"]:
            print(f"   [{f['severity']:<8}] {f['file']}:{f['line']}  {f['title']}  ({f['category']}, {f['confidence']:.2f})")
    else:
        print(f"Result: {final['completion_status']}: {final['error']}")
    print()
    return final


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):  # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description="Show how the PR review agent behaves on sample PRs.")
    p.add_argument("samples", nargs="*", help=f"any of: {', '.join(SAMPLES)} (default: all)")
    p.add_argument("--live", action="store_true", help="use the real LLM provider from .env instead of the script")
    p.add_argument("--json", action="store_true", help="print full reports as JSON")
    args = p.parse_args(argv)
    logging.disable(logging.CRITICAL)  # the trace already shows errors; keep the output clean
    unknown = [s for s in args.samples if s not in SAMPLES]
    if unknown:
        print(f"unknown sample(s): {', '.join(unknown)}. Choose from: {', '.join(SAMPLES)}", file=sys.stderr)
        return 2
    chosen = [SAMPLES[k] for k in (args.samples or SAMPLES)]
    reports = [show(s, args.live) for s in chosen] if not args.json else []
    if args.json:
        for s in chosen:
            inner, settings = build_llm(args.live, s)
            reports.append(run_pr_review(s.url, settings, inner, s.github())["final_response"])
        print(json.dumps(reports, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
