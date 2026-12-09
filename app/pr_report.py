"""PR review output: terminal report and the GitHub review payload (pure functions)."""
from __future__ import annotations

from typing import Any

from app.agents.pr_reviewer import PRReviewOutcome
from app.schemas.pr_review import PRComment
from app.tools.github_pr import PullRequest

_VERDICT_TEXT = {"approve": "Looks good", "request_changes": "Changes requested", "comment": "Comments"}


def _comment_body(c: PRComment) -> str:
    body = f"**[{c.severity}/{c.category}]** {c.comment}"
    if c.suggestion is not None:
        body += f"\n\n```suggestion\n{c.suggestion}\n```"
    return body


def build_review_payload(pr: PullRequest, outcome: PRReviewOutcome) -> dict[str, Any]:
    """GitHub 'create a review' payload. Always event=COMMENT: the bot never approves or blocks."""
    body = [f"**AI review: {_VERDICT_TEXT[outcome.verdict]}**", "", outcome.summary]
    if outcome.unanchored:
        body += ["", "**Other comments**"]
        body += [f"- `{c.path}:{c.line}` [{c.severity}] {c.comment}" for c in outcome.unanchored]
    if outcome.not_reviewed:
        body += ["", "Not reviewed: " + ", ".join(f"`{p}`" for p in outcome.not_reviewed)]
    return {
        "commit_id": pr.head_sha,
        "event": "COMMENT",
        "body": "\n".join(body),
        "comments": [{"path": c.path, "line": c.line, "side": "RIGHT", "body": _comment_body(c)}
                     for c in outcome.anchored],
    }


def format_pr_report(pr: PullRequest, outcome: PRReviewOutcome) -> str:
    out = ["=" * 70,
           f"PR REVIEW  {pr.repo}#{pr.number}  {pr.title}",
           f"verdict: {outcome.verdict}   inline comments: {len(outcome.anchored)}   "
           f"other: {len(outcome.unanchored)}",
           "=" * 70, f"\n{outcome.summary}\n"]
    for c in outcome.anchored:
        out.append(f"[{c.severity}] {c.path}:{c.line} ({c.category})\n    {c.comment}")
        if c.suggestion is not None:
            out.append(f"    suggestion: {c.suggestion}")
    if outcome.unanchored:
        out.append("\nNot attached to a changed line (would go in the review body):")
        out += [f"[{c.severity}] {c.path}:{c.line}\n    {c.comment}" for c in outcome.unanchored]
    if outcome.not_reviewed:
        out.append("\nNot reviewed: " + ", ".join(outcome.not_reviewed))
    return "\n".join(out)
