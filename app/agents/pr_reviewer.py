"""PR reviewer agent: LLM review of a diff, with comments checked against the real diff."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.llm import StructuredLLM, load_prompt
from app.schemas.pr_review import PRComment, PRReview
from app.schemas.review import SEVERITY_ORDER
from app.tools.diff_parser import FileDiff, parse_diff, render_chunks
from app.tools.github_pr import PullRequest

MAX_COMMENTS = 25
_PR_TEXT_LIMIT = 4_000


@dataclass
class PRReviewOutcome:
    summary: str
    verdict: str
    anchored: list[PRComment] = field(default_factory=list)    # can be posted inline
    unanchored: list[PRComment] = field(default_factory=list)  # line not in the diff; goes in the body
    not_reviewed: list[str] = field(default_factory=list)


def _trim(text: str) -> str:
    return text if len(text) <= _PR_TEXT_LIMIT else text[:_PR_TEXT_LIMIT] + "\n[truncated]"


def run_pr_review(llm: StructuredLLM, pr: PullRequest) -> PRReviewOutcome:
    files = parse_diff(pr.diff)
    chunks, skipped = render_chunks(files)
    if not chunks:
        return PRReviewOutcome(summary="No reviewable changes in this PR.", verdict="comment",
                               not_reviewed=skipped)
    header = "\n\n".join([
        f"## PR TITLE\n{_trim(pr.title)}",
        f"## PR DESCRIPTION\n{_trim(pr.body) or '(none)'}",
        f"## NOT REVIEWED\n{', '.join(skipped) or '(none)'}",
    ])
    prompt = load_prompt("pr_reviewer")
    results: list[PRReview] = []
    for i, chunk in enumerate(chunks, 1):
        note = f"(batch {i} of {len(chunks)}: other files are reviewed separately)\n" if len(chunks) > 1 else ""
        results.append(llm.invoke(purpose="pr_review", schema=PRReview, system_prompt=prompt,
                                  user_message=f"{header}\n\n## DIFF\n{note}{chunk}"))
    verdicts = {r.verdict for r in results}
    result = PRReview(
        summary=" ".join(r.summary for r in results),
        verdict="request_changes" if "request_changes" in verdicts
        else ("comment" if "comment" in verdicts else "approve"),
        comments=[c for r in results for c in r.comments])
    return _check(result, {f.path: f for f in files}, skipped)


def _check(result: PRReview, by_path: dict[str, FileDiff], skipped: list[str]) -> PRReviewOutcome:
    anchored: list[PRComment] = []
    unanchored: list[PRComment] = []
    seen: set[tuple[str, int, str]] = set()
    ranked = sorted(result.comments, key=lambda c: SEVERITY_ORDER[c.severity])
    for c in ranked:
        key = (c.path, c.line, c.comment)
        if key in seen:
            continue
        seen.add(key)
        f = by_path.get(c.path)
        # Reviewable files only: skipped files were never shown to the model.
        if f is not None and c.path not in skipped and c.line in f.commentable:
            anchored.append(c)
        else:
            unanchored.append(c)
    anchored, overflow = anchored[:MAX_COMMENTS], anchored[MAX_COMMENTS:]
    unanchored += overflow
    # The verdict can never be softer than the findings: enforced here, not left to the model.
    severities = {c.severity for c in anchored + unanchored}
    verdict = result.verdict
    if severities & {"critical", "high"}:
        verdict = "request_changes"
    elif verdict == "approve" and severities & {"medium"}:
        verdict = "comment"
    return PRReviewOutcome(summary=result.summary, verdict=verdict, anchored=anchored,
                           unanchored=unanchored, not_reviewed=skipped)
