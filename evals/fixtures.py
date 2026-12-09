"""Eval fixtures: build GitHub-style patches from before/after sources and serve them in memory."""
from __future__ import annotations

import difflib
from typing import Any

from app.github.url import PRRef


def make_patch(before: str, after: str) -> str:
    """Unified diff hunks only (no ---/+++ headers), like the `patch` field of the GitHub files API."""
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=3))
    return "\n".join(lines[2:]) + "\n"


class InMemoryGitHub:
    """Serves one PR with one changed file. Used by evals; never touches the network."""

    def __init__(self, path: str, before: str, after: str, title: str = "eval PR") -> None:
        self._path, self._after = path, after
        self._file = {"filename": path, "status": "modified", "patch": make_patch(before, after)}
        self._pr = {"title": title, "body": "", "user": {"login": "eval"}, "state": "open",
                    "head": {"sha": "evalsha"}, "base": {"sha": "basesha"}}

    def get_pr(self, ref: PRRef) -> dict[str, Any]:
        return self._pr

    def list_pr_files(self, ref: PRRef) -> list[dict[str, Any]]:
        return [self._file]

    def get_file_content(self, ref: PRRef, path: str, sha: str) -> str:
        return self._after

    def list_files(self, ref: PRRef, sha: str) -> list[str]:
        return [self._path]

    def create_review(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("evals must never publish")
