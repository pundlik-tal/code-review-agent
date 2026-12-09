"""Opt-in live eval: runs the real LLM on the fixture PRs (in-memory GitHub, never published).

    RUN_LIVE_EVALS=1 python -m evals.run_evals
"""
from __future__ import annotations

import json
import os
import sys

from app.config import configure_tracing, load_settings
from app.graph.pr_workflow import run_pr_review
from app.llm import LangChainStructuredLLM
from evals.cases import CASES
from evals.fixtures import InMemoryGitHub
from evals.metrics import aggregate, score_case

PR_URL = "https://github.com/eval/eval/pull/1"


def main() -> int:
    if os.environ.get("RUN_LIVE_EVALS") != "1":
        print("Live evals call a real LLM provider. Set RUN_LIVE_EVALS=1 to run them.", file=sys.stderr)
        return 2
    settings = load_settings()
    configure_tracing(settings)
    rows = []
    for case in CASES:
        llm = LangChainStructuredLLM(settings)
        state = run_pr_review(PR_URL, settings, llm, InMemoryGitHub(case.path, case.before, case.after))
        final = state["final_response"]
        if final["completion_status"] != "completed":
            print(f"{case.name}: {final['completion_status']}: {final['error']}", file=sys.stderr)
            return 1
        rows.append(score_case(case, final["findings"]))
        print(json.dumps(rows[-1]))
    print(json.dumps(aggregate(rows), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
