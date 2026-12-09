"""What earlier reviews of a PR already reported (pure functions; no LLM, no I/O)."""
from __future__ import annotations

from typing import Any, Iterable

from app.tools.findings import _same_issue


def already_reported(candidate: dict[str, Any], open_prior: Iterable[dict[str, Any]]) -> bool:
    return any(_same_issue(prior, candidate) for prior in open_prior)


def with_ids(review_id: str, report: dict[str, Any]) -> dict[str, Any]:
    """The report with an id on every finding. Reports stored before findings had ids get
    `"{review_id}:{index}"`, which is the same every time they are read."""
    findings = [{**f, "id": f.get("id") or f"{review_id}:{i}"}
                for i, f in enumerate(report.get("findings") or [])]
    return {**report, "findings": findings}


def reported_in(review_id: str, report: dict[str, Any]) -> list[dict[str, Any]]:
    """Every finding a review shows as open: the ones it carried forward plus its new ones."""
    return [*(report.get("still_open") or []), *with_ids(review_id, report)["findings"]]


def open_findings(reviews: Iterable[tuple[str, dict[str, Any], bool]]) -> list[dict[str, Any]]:
    """Findings still open after `(review_id, report, published)` tuples, oldest first.

    A report with a `still_open` key already accounts for everything before it. Older reports
    knew nothing about each other, so they are merged; of two copies of an issue the published
    one is kept, so that it is not posted again."""
    ledger: list[dict[str, Any]] = []
    for review_id, report, published in reviews:
        if "still_open" in report:
            ledger = reported_in(review_id, report)
            continue
        for finding in reported_in(review_id, report):
            match = next((i for i, prior in enumerate(ledger) if _same_issue(prior, finding)), None)
            if match is None:
                ledger.append(finding)
            elif published:
                ledger[match] = finding
    return ledger
