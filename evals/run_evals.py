"""Live eval runner (opt-in: needs the API key of the configured LLM_PROVIDER and makes real LLM calls).

    python -m evals.run_evals                      # all cases, table + summary
    python -m evals.run_evals --cases avg_empty_list,clean_sum --json out.json
    python -m evals.run_evals --langsmith          # also log an experiment to LangSmith
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any, Callable

from app.config import ConfigError, Settings, configure_tracing, load_settings
from app.graph.workflow import run_agent
from app.llm import LangChainStructuredLLM, StructuredLLM
from evals.cases import CASES, EvalCase
from evals.metrics import aggregate, score_case

DATASET_NAME = "code-review-agent-evals"


def run_case(case: EvalCase, settings: Settings, make_llm: Callable[[], StructuredLLM]) -> dict[str, Any]:
    """Run one case with a fresh LLM client (so token/retry counters are per case)."""
    state = run_agent(case.code, settings, make_llm(),
                      function_name=case.function_name, test_cases=case.tests)
    return state["final_response"]


def run_all(cases: list[EvalCase], settings: Settings, make_llm: Callable[[], StructuredLLM],
            pause_s: float = 0.0) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows = []
    for i, case in enumerate(cases):
        if i and pause_s:
            time.sleep(pause_s)
        rows.append(score_case(case, run_case(case, settings, make_llm)))
    return rows, aggregate(rows)


# ---- optional LangSmith experiment ---------------------------------------------------
def langsmith_evaluators() -> list[Callable[..., dict[str, Any]]]:
    def fix_verified(outputs: dict, reference_outputs: dict) -> dict:
        return {"key": "fix_verified", "score": float(outputs["fix_verified"])}

    def detection(outputs: dict, reference_outputs: dict) -> dict:
        v = outputs["bug_detected"] if not reference_outputs["clean"] else not outputs["false_positive"]
        return {"key": "detection_or_no_false_positive", "score": float(bool(v))}

    def honest(outputs: dict, reference_outputs: dict) -> dict:
        return {"key": "no_false_success_claim", "score": float(not outputs["false_success_claim"])}

    return [fix_verified, detection, honest]


def run_langsmith(cases: list[EvalCase], settings: Settings, make_llm: Callable[[], StructuredLLM],
                  *, upload: bool = True) -> Any:
    from langsmith import Client, evaluate

    by_id = {c.id: c for c in cases}

    def target(inputs: dict) -> dict:
        case = by_id[inputs["case"]]
        return score_case(case, run_case(case, settings, make_llm))

    examples = [{"inputs": {"case": c.id}, "outputs": {"clean": c.clean}} for c in cases]
    if upload:
        client = Client()
        if not client.has_dataset(dataset_name=DATASET_NAME):
            ds = client.create_dataset(DATASET_NAME, description="Code review agent evals")
            client.create_examples(dataset_id=ds.id, examples=examples)
        data: Any = DATASET_NAME
    else:  # offline: evaluate() wants Example objects
        import uuid
        from datetime import datetime, timezone

        from langsmith.schemas import Example

        ds_id = uuid.uuid4()
        data = [Example(id=uuid.uuid4(), dataset_id=ds_id, created_at=datetime.now(timezone.utc), **e)
                for e in examples]
    return evaluate(target, data=data, evaluators=langsmith_evaluators(),
                    experiment_prefix="code-review-agent", upload_results=upload,
                    max_concurrency=1)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run live evals for the code review agent.")
    p.add_argument("--cases", help="comma-separated case ids (default: all)")
    p.add_argument("--json", help="write rows + summary to this file")
    p.add_argument("--pause", type=float, default=0.0,
                   help="seconds to sleep between cases (helps with provider rate limits)")
    p.add_argument("--langsmith", action="store_true", help="also log a LangSmith experiment")
    args = p.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    configure_tracing(settings)

    wanted = set(args.cases.split(",")) if args.cases else None
    cases = [c for c in CASES if wanted is None or c.id in wanted]
    if not cases or (wanted and wanted - {c.id for c in CASES}):
        print(f"Unknown case id(s). Available: {[c.id for c in CASES]}", file=sys.stderr)
        return 2

    make_llm = lambda: LangChainStructuredLLM(settings)  # noqa: E731
    rows, summary = run_all(cases, settings, make_llm, args.pause)
    print(f"{'case':20} {'status':26} {'detect':>6} {'FP':>4} {'fixed':>5} {'iters':>5} {'score':>5}")
    for r in rows:
        mark = lambda v: "-" if v is None else ("yes" if v else "no")  # noqa: E731
        print(f"{r['case']:20} {r['status']:26} {mark(r['bug_detected']):>6} "
              f"{mark(r['false_positive']):>4} {mark(r['fix_verified']):>5} {r['iterations']:>5} {r['final_score']!s:>5}")
    print("\n" + json.dumps(summary, indent=2))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"rows": rows, "summary": summary}, fh, indent=2)
    if args.langsmith:
        run_langsmith(cases, settings, make_llm)
    return 0 if summary["false_success_claims"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
