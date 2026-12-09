"""GitHub access through the `gh` CLI. Fetching is read-only; posting is a separate, explicit call."""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from typing import Callable, Optional

# runner(args, stdin) -> stdout. Injectable so tests never run a real `gh`.
Runner = Callable[[list[str], Optional[str]], str]

_REPO = r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+"
_SHORT = re.compile(rf"^({_REPO})#(\d+)$")
_URL = re.compile(rf"^https://github\.com/({_REPO})/pull/(\d+)(?:[/?#].*)?$")


class GitHubError(RuntimeError):
    pass


@dataclass
class PullRequest:
    repo: str
    number: int
    title: str
    body: str
    base_ref: str
    head_sha: str
    diff: str


def parse_pr_ref(ref: str) -> tuple[str, int]:
    """Accept 'owner/repo#123' or a github.com pull-request URL. Strict, since it reaches argv."""
    ref = ref.strip()
    m = _SHORT.match(ref) or _URL.match(ref)
    if not m:
        raise GitHubError(f"not a PR reference: {ref!r} (use owner/repo#123 or a github.com PR URL)")
    return m.group(1), int(m.group(2))


def gh_runner(args: list[str], stdin: Optional[str] = None) -> str:
    try:
        proc = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
    except FileNotFoundError as exc:
        raise GitHubError("the `gh` CLI is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitHubError("gh timed out") from exc
    if proc.returncode != 0:
        raise GitHubError(f"gh {' '.join(args[:2])} failed: {proc.stderr.strip()}")
    return proc.stdout


def fetch_pr(ref: str, runner: Runner = gh_runner) -> PullRequest:
    repo, number = parse_pr_ref(ref)
    meta_raw = runner(["pr", "view", str(number), "-R", repo,
                       "--json", "title,body,baseRefName,headRefOid"], None)
    try:
        meta = json.loads(meta_raw)
    except json.JSONDecodeError as exc:
        raise GitHubError(f"unexpected gh output: {exc}") from exc
    diff = runner(["pr", "diff", str(number), "-R", repo], None)
    return PullRequest(repo=repo, number=number, title=meta.get("title") or "",
                       body=meta.get("body") or "", base_ref=meta.get("baseRefName") or "",
                       head_sha=meta["headRefOid"], diff=diff)


def post_review(pr: PullRequest, payload: dict, runner: Runner = gh_runner) -> str:
    """Submit a review. Returns the review's URL when GitHub supplies it."""
    out = runner(["api", "-X", "POST", f"repos/{pr.repo}/pulls/{pr.number}/reviews",
                  "--input", "-"], json.dumps(payload))
    try:
        return json.loads(out).get("html_url", "")
    except json.JSONDecodeError:
        return ""
