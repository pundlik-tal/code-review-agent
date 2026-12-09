"""Test doubles and builders. No test in this suite makes a network call."""
from __future__ import annotations

from typing import Any, Callable, Optional

from app.config import Settings
from app.github.client import GitHubNotFound
from app.github.url import PRRef
from app.schemas.pr_review import (
    FindingVerdict, PRFinding, ReviewEvaluation, ReviewPass, VerificationResult,
)

PR_URL = "https://github.com/acme/shop/pull/7"

SOURCE = '''import os


def charge(amount, user):
    if amount < 0:
        raise ValueError("negative")
    total = amount * 1.2
    return total


def avg(xs):
    return sum(xs) / len(xs)
'''
# Diff adds lines 7-8 (`total`, `return`) and the whole `avg` function (11-12).
PATCH = """@@ -4,4 +4,5 @@ import os
 def charge(amount, user):
     if amount < 0:
         raise ValueError("negative")
-    return amount
+    total = amount * 1.2
+    return total
@@ -9,0 +10,3 @@ def charge(amount, user):
+
+def avg(xs):
+    return sum(xs) / len(xs)
"""


def make_settings(**overrides: Any) -> Settings:
    base = dict(llm_provider="openai", llm_model="test-model", llm_api_key="test", langsmith_tracing=False,
                langsmith_api_key="", langsmith_project="test", github_token="gh-test")
    base.update(overrides)
    return Settings(**base)


def pr_finding(line: Optional[int] = 12, severity: str = "high", category: str = "edge_case",
               title: str = "Division by zero on empty input", confidence: float = 0.9,
               file: str = "app/pay.py") -> PRFinding:
    return PRFinding(file=file, line=line, severity=severity, category=category, title=title,
                     description=f"{title}: details", suggested_fix="guard it", confidence=confidence)


def review_pass(*findings: PRFinding, summary: str = "Changes charge and adds avg.") -> ReviewPass:
    return ReviewPass(summary=summary, findings=list(findings))


def verification(*verdicts: tuple) -> VerificationResult:
    """verification((0, 'confirmed'), (1, 'rejected'))"""
    return VerificationResult(verdicts=[FindingVerdict(index=i, verdict=v, reason="because") for i, v in verdicts])


def evaluation(*, needs_another_pass: bool = False, gaps: Optional[list[str]] = None) -> ReviewEvaluation:
    return ReviewEvaluation(completeness=0.9, accuracy=0.9, false_positive_risk=0.1,
                            gaps=gaps if gaps is not None else [], needs_another_pass=needs_another_pass)


class FakeLLM:
    """Scripted StructuredLLM. Each purpose has a queue; the last item repeats.
    Items may be a model, an exception (raised), or a callable(user_message) -> model."""

    def __init__(self, *, review=None, verify=None, evaluate=None, followup=None, context=None) -> None:
        self.script = {"review": list(review or []), "verify": list(verify or []),
                       "evaluate": list(evaluate or []), "followup": list(followup or []),
                       "context": list(context or [])}
        self.calls: list[str] = []
        self.usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        self.retries = 0

    def invoke(self, *, purpose: str, schema: type, system_prompt: str, user_message: str):
        self.calls.append(purpose)
        queue = self.script[purpose]
        if not queue:
            raise AssertionError(f"unexpected LLM call: {purpose}")
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, Callable):  # type: ignore[arg-type]
            item = item(user_message)
        assert isinstance(item, schema), f"{purpose} script returned {type(item)}, wanted {schema}"
        return item


class FakeGitHub:
    """In-memory GitHubClient. Records every call; raises configured errors."""

    def __init__(self, *, files: Optional[list[dict[str, Any]]] = None, source: str = SOURCE,
                 pr: Optional[dict[str, Any]] = None, error: Optional[Exception] = None,
                 repo: Optional[dict[str, str]] = None) -> None:
        self.repo = repo or {}  # other files in the repository, path -> content
        self.fetched: list[str] = []
        self.files = files if files is not None else [py_file("app/pay.py")]
        self.source = source
        self.pr = pr or {"title": "Fix pricing", "body": "adds VAT", "user": {"login": "dev"},
                         "state": "open", "head": {"sha": "abc123"}, "base": {"sha": "base1"},
                         "html_url": PR_URL, "changed_files": len(self.files)}
        self.error = error
        self.compare: Any = {"status": "ahead", "files": []}  # or an exception to raise
        self.compared: list[tuple[str, str]] = []
        self.calls: list[str] = []
        self.reviews: list[dict[str, Any]] = []

    def _maybe_fail(self, name: str) -> None:
        self.calls.append(name)
        if self.error is not None:
            raise self.error

    def get_pr(self, ref: PRRef) -> dict[str, Any]:
        self._maybe_fail("get_pr")
        return self.pr

    def list_pr_files(self, ref: PRRef) -> list[dict[str, Any]]:
        self._maybe_fail("list_pr_files")
        return self.files

    def get_file_content(self, ref: PRRef, path: str, sha: str) -> str:
        self._maybe_fail("get_file_content")
        if sha != self.pr["head"]["sha"]:
            raise GitHubNotFound("wrong sha")
        self.fetched.append(path)
        return self.repo.get(path, self.source)

    def list_files(self, ref: PRRef, sha: str) -> list[str]:
        self._maybe_fail("list_files")
        return [*(f["filename"] for f in self.files), *self.repo]

    def compare_commits(self, ref: PRRef, base_sha: str, head_sha: str) -> dict[str, Any]:
        self._maybe_fail("compare_commits")
        self.compared.append((base_sha, head_sha))
        if isinstance(self.compare, Exception):
            raise self.compare
        return self.compare

    def create_review(self, ref: PRRef, *, head_sha: str, body: str, comments: list[dict[str, Any]]):
        self._maybe_fail("create_review")
        self.reviews.append({"head_sha": head_sha, "body": body, "comments": comments})
        return {"id": 1, "html_url": f"{PR_URL}#pullrequestreview-1"}


def py_file(name: str, patch: str = PATCH, status: str = "modified") -> dict[str, Any]:
    return {"filename": name, "status": status, "patch": patch, "additions": 4, "deletions": 1}
