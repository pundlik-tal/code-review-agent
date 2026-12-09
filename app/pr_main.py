"""PR review CLI:  python -m app.pr_main --pr owner/repo#123 [--post]

Dry run by default. Nothing is written to GitHub unless --post is given.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from app.agents.pr_reviewer import run_pr_review
from app.config import ConfigError, configure_tracing, load_settings
from app.llm import LangChainStructuredLLM, LLMError
from app.pr_report import build_review_payload, format_pr_report
from app.tools.github_pr import GitHubError, fetch_pr, post_review


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="LLM pull-request review assistant (uses the gh CLI).")
    p.add_argument("--pr", help="owner/repo#123 or a github.com pull request URL (prompted if omitted)")
    p.add_argument("--post", action="store_true",
                   help="submit the review to GitHub as a COMMENT review (default: print only)")
    p.add_argument("--json", action="store_true", help="print the review payload as JSON")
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
    ref = args.pr
    if not ref:
        if not sys.stdin.isatty():
            print("Error: --pr is required when input is not interactive", file=sys.stderr)
            return 2
        ref = input("PR to review (owner/repo#123 or URL): ").strip()
    try:
        pr = fetch_pr(ref)
        outcome = run_pr_review(LangChainStructuredLLM(settings), pr)
    except (GitHubError, LLMError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    payload = build_review_payload(pr, outcome)
    print(json.dumps(payload, indent=2) if args.json else format_pr_report(pr, outcome))
    if args.post:
        try:
            url = post_review(pr, payload)
        except GitHubError as exc:
            print(f"Posting failed: {exc}", file=sys.stderr)
            return 1
        print(f"\nPosted review: {url or '(no url returned)'}", file=sys.stderr)
    else:
        print("\n(dry run: pass --post to submit this review to GitHub)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
