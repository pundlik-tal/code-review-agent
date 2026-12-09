"""Publish a finished review to GitHub as ONE review (event=COMMENT). Opt-in only; never approves."""
from __future__ import annotations

from collections import Counter
from typing import AbstractSet, Any

from app.github.client import GitHubClient
from app.github.url import PRRef

FOOTER = "_Automated AI review. Findings can be wrong; please verify before acting._"
BADGE = {"critical": "CRITICAL", "high": "HIGH", "medium": "MEDIUM", "low": "LOW"}


class PublishError(RuntimeError):
    """The review cannot be published (not completed, nothing to say, or no head SHA)."""


def _comment_body(f: dict[str, Any]) -> str:
    return (f"**[{BADGE[f['severity']]}] {f['title']}** · `{f['category']}` · confidence {f['confidence']:.2f}\n\n"
            f"{f['description']}\n\n**Suggested fix:** {f['suggested_fix']}")


def build_review(final: dict[str, Any], already_posted: AbstractSet[str] = frozenset()
                 ) -> tuple[str, list[dict[str, Any]]]:
    """Return (review body, inline comments). Findings without a diff line go into the body.

    New and still-open findings are included, except those whose id is in `already_posted`."""
    if final.get("completion_status") != "completed":
        raise PublishError("Only a completed review can be published.")
    outstanding = [*final["findings"], *(final.get("still_open") or [])]
    if not outstanding:
        raise PublishError("The review has no findings; nothing to publish.")
    findings = [f for f in outstanding if f.get("id") not in already_posted]
    if not findings:
        raise PublishError("Every finding in this review was already posted; nothing new to publish.")
    inline = [{"path": f["file"], "line": f["line"], "side": "RIGHT", "body": _comment_body(f)}
              for f in findings if f.get("line")]
    file_level = [f for f in findings if not f.get("line")]
    s = Counter(f["severity"] for f in findings)
    parts = [f"**Automated review** — {len(findings)} finding(s): "
             f"{s['critical']} critical, {s['high']} high, {s['medium']} medium, {s['low']} low."]
    if final.get("review_summary"):
        parts.append(final["review_summary"])
    if file_level:
        parts.append("**File-level findings**\n\n" + "\n\n".join(f"- `{f['file']}`: " + _comment_body(f)
                                                                  for f in file_level))
    parts.append(FOOTER)
    return "\n\n".join(parts), inline


def publish_review(github: GitHubClient, final: dict[str, Any],
                   already_posted: AbstractSet[str] = frozenset()) -> dict[str, Any]:
    body, comments = build_review(final, already_posted)
    head_sha = final["pr"].get("head_sha")
    if not head_sha:
        raise PublishError("Review has no head commit SHA.")
    result = github.create_review(PRRef(**final["pr"]["ref"]), head_sha=head_sha, body=body, comments=comments)
    return {"html_url": result.get("html_url"), "inline_comments": len(comments)}
