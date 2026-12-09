"""CLI entry point:  python -m app.main --pr-url https://github.com/<owner>/<repo>/pull/<n>"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from app.config import ConfigError, configure_tracing, load_settings
from app.github.client import GitHubError, HttpGitHubClient
from app.graph.pr_workflow import run_pr_review
from app.llm import LangChainStructuredLLM
from app.publisher import PublishError, publish_review
from app.report import format_report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="AI pull request review agent (LangGraph).")
    p.add_argument("--pr-url", required=True, help="https://github.com/<owner>/<repo>/pull/<number>")
    p.add_argument("--publish", action="store_true",
                   help="post the review to the PR as a GitHub review comment (needs a write-scoped GITHUB_TOKEN)")
    p.add_argument("--max-passes", type=int, help="override the default number of review passes")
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
    if args.publish and not settings.github_token:
        print("Configuration error: --publish needs GITHUB_TOKEN with write access", file=sys.stderr)
        return 2

    github = HttpGitHubClient(settings.github_token, base_url=settings.github_api_url,
                              timeout_s=settings.github_timeout_s)
    llm = LangChainStructuredLLM(settings)
    state = run_pr_review(args.pr_url, settings, llm, github, max_passes=args.max_passes)
    final = state["final_response"]
    print(json.dumps(final, indent=2, default=str) if args.json else format_report(final))
    if final["completion_status"] != "completed":
        return 1
    if args.publish:
        try:
            result = publish_review(github, final)
        except (PublishError, GitHubError) as exc:
            print(f"Publish failed: {exc}", file=sys.stderr)
            return 1
        print(f"\nPublished to GitHub: {result['html_url']} ({result['inline_comments']} inline comments)",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
