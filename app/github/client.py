"""GitHub REST client (httpx). The API host is fixed by settings; PR URLs are never fetched."""
from __future__ import annotations

import logging
from typing import Any, Optional, Protocol
from urllib.parse import quote

import httpx

from app.github.url import PRRef

logger = logging.getLogger(__name__)
MAX_PAGES = 10  # 1000 changed files; the one-file MVP rule rejects far fewer anyway


class GitHubError(RuntimeError):
    """Base class; messages never contain the token."""


class GitHubAuthError(GitHubError):
    pass


class GitHubNotFound(GitHubError):
    pass


class GitHubRateLimited(GitHubError):
    pass


class GitHubClient(Protocol):
    def get_pr(self, ref: PRRef) -> dict[str, Any]: ...
    def list_pr_files(self, ref: PRRef) -> list[dict[str, Any]]: ...
    def get_file_content(self, ref: PRRef, path: str, sha: str) -> str: ...
    def list_files(self, ref: PRRef, sha: str) -> list[str]: ...
    def compare_commits(self, ref: PRRef, base_sha: str, head_sha: str) -> dict[str, Any]: ...
    def create_review(self, ref: PRRef, *, head_sha: str, body: str,
                      comments: list[dict[str, Any]]) -> dict[str, Any]: ...


class HttpGitHubClient:
    def __init__(self, token: str = "", *, base_url: str = "https://api.github.com",
                 timeout_s: float = 20.0, transport: Optional[httpx.BaseTransport] = None) -> None:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "pr-review-agent"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._has_token = bool(token)
        self._http = httpx.Client(base_url=base_url, headers=headers, timeout=timeout_s,
                                  transport=transport, follow_redirects=False)

    # ------------------------------------------------------------------ plumbing
    def _request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        try:
            resp = self._http.request(method, url, **kw)
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub request failed: {type(exc).__name__}") from exc
        if resp.status_code < 400:
            return resp
        remaining = resp.headers.get("x-ratelimit-remaining")
        if resp.status_code in (403, 429) and (remaining == "0" or resp.status_code == 429):
            raise GitHubRateLimited("GitHub API rate limit exceeded; try again later"
                                    + ("" if self._has_token else " or set GITHUB_TOKEN"))
        if resp.status_code == 401:
            raise GitHubAuthError("GitHub rejected the token (401). Check GITHUB_TOKEN.")
        if resp.status_code == 403:
            raise GitHubAuthError("GitHub denied access (403). The token lacks the required permission.")
        if resp.status_code == 404:
            hint = "" if self._has_token else " Private repositories need GITHUB_TOKEN."
            raise GitHubNotFound(f"GitHub returned 404: pull request or file not found.{hint}")
        raise GitHubError(f"GitHub returned HTTP {resp.status_code}")

    @staticmethod
    def _repo(ref: PRRef) -> str:
        return f"/repos/{quote(ref.owner)}/{quote(ref.repo)}"

    # ------------------------------------------------------------------ API
    def get_pr(self, ref: PRRef) -> dict[str, Any]:
        return self._request("GET", f"{self._repo(ref)}/pulls/{ref.number}").json()

    def list_pr_files(self, ref: PRRef) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            batch = self._request("GET", f"{self._repo(ref)}/pulls/{ref.number}/files",
                                  params={"per_page": 100, "page": page}).json()
            files.extend(batch)
            if len(batch) < 100:
                break
        return files

    def get_file_content(self, ref: PRRef, path: str, sha: str) -> str:
        resp = self._request("GET", f"{self._repo(ref)}/contents/{quote(path)}", params={"ref": sha},
                             headers={"Accept": "application/vnd.github.raw+json"})
        return resp.text

    def list_files(self, ref: PRRef, sha: str) -> list[str]:
        """Paths of all files at `sha`. GitHub truncates very large trees."""
        tree = self._request("GET", f"{self._repo(ref)}/git/trees/{quote(sha, safe='')}",
                             params={"recursive": "1"}).json()
        return [entry["path"] for entry in tree.get("tree", []) if entry.get("type") == "blob"]

    def compare_commits(self, ref: PRRef, base_sha: str, head_sha: str) -> dict[str, Any]:
        """`status` ("ahead", "diverged", ...) and the changed `files` (GitHub lists at most 300)."""
        span = f"{quote(base_sha, safe='')}...{quote(head_sha, safe='')}"
        return self._request("GET", f"{self._repo(ref)}/compare/{span}").json()

    def create_review(self, ref: PRRef, *, head_sha: str, body: str,
                      comments: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {"commit_id": head_sha, "body": body, "event": "COMMENT", "comments": comments}
        return self._request("POST", f"{self._repo(ref)}/pulls/{ref.number}/reviews", json=payload).json()
