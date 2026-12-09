"""CLI entry point:  python -m app.main --pr-url https://github.com/<owner>/<repo>/pull/<n>"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from app.config import ConfigError, configure_tracing, load_settings
from app.github.client import GitHubError, HttpGitHubClient
from app.github.url import InvalidPRUrl, parse_pr_url
from app.graph.pr_workflow import run_pr_review
from app.llm import LangChainStructuredLLM
from app.publisher import PublishError, publish_review
from app.report import format_report
from app.store import ReviewStore


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="AI pull request review agent (LangGraph).")
    p.add_argument("--pr-url", required=True, help="https://github.com/<owner>/<repo>/pull/<number>")
    p.add_argument("--publish", action="store_true",
                   help="post the review to the PR as a GitHub review comment (needs a write-scoped GITHUB_TOKEN)")
    p.add_argument("--ci", action="store_true",
                   help="follow up on earlier runs stored in REVIEW_DB_PATH, never repost a finding, "
                        "and exit 0 when the PR is unsupported or there is nothing new to post")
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
    store, pr_key = None, ""
    if args.ci:
        try:
            pr_key = parse_pr_url(args.pr_url).key
        except InvalidPRUrl as exc:
            print(f"Configuration error: {exc}", file=sys.stderr)
            return 2
        store = ReviewStore(settings.review_db_path)
    previous = store.baseline(pr_key) if store else None
    state = run_pr_review(args.pr_url, settings, llm, github, max_passes=args.max_passes, previous=previous)
    final = state["final_response"]
    print(json.dumps(final, indent=2, default=str) if args.json else format_report(final))
    if final["completion_status"] != "completed":
        # e.g. a PR with no Python file: not a reason to fail the PR's checks
        return 0 if args.ci and final["completion_status"] == "invalid_input" else 1
    review_id, posted = "", set()
    if store:
        review_id = store.create(args.pr_url)
        store.complete(review_id, final)
        posted = store.published_finding_ids(pr_key)
        outstanding = [*final["findings"], *final["still_open"]]
        if all(f["id"] in posted for f in outstanding):
            print("\nNothing new to post.", file=sys.stderr)
            return 0
    if args.publish:
        try:
            result = publish_review(github, final, posted)
        except (PublishError, GitHubError) as exc:
            print(f"Publish failed: {exc}", file=sys.stderr)
            return 1
        if store:
            store.set_published(review_id, result["html_url"])
        print(f"\nPublished to GitHub: {result['html_url']} ({result['inline_comments']} inline comments)",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
