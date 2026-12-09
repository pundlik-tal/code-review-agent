"""Strict GitHub pull-request URL parsing. The URL is only parsed, never fetched."""
from __future__ import annotations

import re
from dataclasses import dataclass

_PR_URL = re.compile(
    r"^https://(?:www\.)?github\.com/(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))"
    r"/(?P<repo>[A-Za-z0-9._-]{1,100})/pull/(?P<number>[1-9][0-9]{0,8})"
    r"(?:/(?:files|commits|checks)?)?/?(?:[?#].*)?$"
)


class InvalidPRUrl(ValueError):
    """The input is not a GitHub pull request URL."""


@dataclass(frozen=True)
class PRRef:
    owner: str
    repo: str
    number: int

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"

    @property
    def key(self) -> str:
        """Identity of the PR: GitHub owner and repo names are case-insensitive."""
        return self.slug.lower()


def parse_pr_url(url: str) -> PRRef:
    match = _PR_URL.match((url or "").strip())
    if not match or match["repo"] in {".", ".."}:
        raise InvalidPRUrl(
            "Not a valid GitHub pull request URL. Expected https://github.com/<owner>/<repo>/pull/<number>")
    return PRRef(match["owner"], match["repo"], int(match["number"]))
