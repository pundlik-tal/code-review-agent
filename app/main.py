"""CLI entry point:  python -m app.main --sample average"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from app.config import ConfigError, configure_tracing, load_settings
from app.graph.workflow import run_agent
from app.llm import LangChainStructuredLLM
from app.report import format_report
from app.samples import SAMPLES


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Iterative Python code review agent (LangGraph).")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--sample", choices=sorted(SAMPLES), help="built-in demo input with trusted tests")
    src.add_argument("--file", type=Path, help="Python file to review")
    p.add_argument("--function", help="function under test (with --file)")
    p.add_argument("--tests", type=Path, help="JSON file with trusted test cases (with --file)")
    p.add_argument("--max-iterations", type=int, help="override the default of 3")
    p.add_argument("--json", action="store_true", help="print the final response as JSON")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    configure_tracing(settings)

    if args.sample:
        sample = SAMPLES[args.sample]
        code, function_name, tests = sample.code, sample.function_name, sample.tests
    else:
        try:
            code = args.file.read_text(encoding="utf-8")
            tests = json.loads(args.tests.read_text(encoding="utf-8")) if args.tests else []
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            print(f"Could not read input: {exc}", file=sys.stderr)
            return 2
        if not isinstance(tests, list):
            print("--tests must contain a JSON list of test cases", file=sys.stderr)
            return 2
        function_name = args.function
        if tests and not function_name:
            print("--function is required when --tests is given", file=sys.stderr)
            return 2
        if not tests:
            print("note: no trusted tests supplied; results can never be marked verified.", file=sys.stderr)

    llm = LangChainStructuredLLM(settings)
    state = run_agent(code, settings, llm, function_name=function_name,
                      test_cases=tests, max_iterations=args.max_iterations)
    final = state["final_response"]
    print(json.dumps(final, indent=2, default=str) if args.json else format_report(final))
    return 0 if final["completion_status"] in ("accepted", "accepted_unverified") else 1


if __name__ == "__main__":
    sys.exit(main())
