"""Four sample pull requests that each exercise a different path through the agent.

Each sample has (a) a PR served from memory (no GitHub, no network) and (b) a scripted LLM, so the
offline demo is fully reproducible. With `--live` the same PRs go to a real LLM instead.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from app.github.url import PRRef
from app.schemas.pr_review import (
    FindingVerdict, PRFinding, ReviewEvaluation, ReviewPass, VerificationResult,
)
from evals.fixtures import make_patch

PR_URL = "https://github.com/acme/shop/pull/{n}"


# --------------------------------------------------------------------------- in-memory GitHub
class SamplePRGitHub:
    """Serves one PR (any number of files). Never touches the network; refuses to publish."""

    def __init__(self, title: str, body: str, files: dict[str, tuple[str, str]]) -> None:
        self.files = files                      # path -> (before, after); also used to publish the samples
        self._after = {p: after for p, (_, after) in files.items()}
        self._files = [{"filename": p, "status": "modified", "patch": make_patch(b, a)}
                       for p, (b, a) in files.items()]
        self._pr = {"title": title, "body": body, "user": {"login": "dev-alex"}, "state": "open",
                    "head": {"sha": "9f3c2ab1d0e"}, "base": {"sha": "1a2b3c4d5e6"}}

    def get_pr(self, ref: PRRef) -> dict[str, Any]:
        return self._pr

    def list_pr_files(self, ref: PRRef) -> list[dict[str, Any]]:
        return self._files

    def get_file_content(self, ref: PRRef, path: str, sha: str) -> str:
        return self._after[path]

    def list_files(self, ref: PRRef, sha: str) -> list[str]:
        return list(self._after)

    def create_review(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("sample PRs must never be published")


# --------------------------------------------------------------------------- scripted LLM
class ScriptedLLM:
    """Implements the StructuredLLM protocol with canned answers. Each purpose has a queue; the last
    item repeats. Items may be a model or a callable(user_message) -> model. An empty queue means the
    sample expects that LLM step NOT to run, so calling it is an error."""

    def __init__(self, review=(), verify=(), evaluate=()) -> None:
        self._q = {"review": list(review), "verify": list(verify), "evaluate": list(evaluate)}
        self.usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        self.retries = 0

    def invoke(self, *, purpose: str, schema: type, system_prompt: str, user_message: str):
        queue = self._q[purpose]
        if not queue:
            raise AssertionError(f"scripted sample did not expect an LLM '{purpose}' call")
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        return item(user_message) if callable(item) else item


def line_of(source: str, needle: str) -> int:
    for i, line in enumerate(source.splitlines(), 1):
        if needle in line:
            return i
    raise ValueError(f"{needle!r} not found")


def finding(path: str, line: int | None, severity: str, category: str, title: str,
            confidence: float, fix: str = "See description.") -> PRFinding:
    return PRFinding(file=path, line=line, severity=severity, category=category, title=title,
                     description=f"{title}.", suggested_fix=fix, confidence=confidence)


def verdicts(*pairs: tuple[int, str]) -> VerificationResult:
    return VerificationResult(verdicts=[FindingVerdict(index=i, verdict=v, reason=f"scripted: {v}") for i, v in pairs])


def evaluation(more: bool = False, gaps: list[str] | None = None) -> ReviewEvaluation:
    return ReviewEvaluation(completeness=0.6 if more else 0.9, accuracy=0.9, false_positive_risk=0.1,
                            gaps=gaps or [], needs_another_pass=more)


# --------------------------------------------------------------------------- the samples
@dataclass(frozen=True)
class Sample:
    key: str
    pr_number: int
    title: str
    teaches: str                      # what this sample is meant to demonstrate
    github: Callable[[], SamplePRGitHub]
    llm: Callable[[], ScriptedLLM]

    @property
    def url(self) -> str:
        return PR_URL.format(n=self.pr_number)


def _sample_security() -> Sample:
    path = "sample_app/db.py"
    before = ('import sqlite3\n\nDB = "app.db"\n\n\ndef get_user(name):\n    conn = sqlite3.connect(DB)\n'
              '    cur = conn.execute("SELECT id, email FROM users WHERE name = ?", (name,))\n    return cur.fetchone()\n')
    after = ('import sqlite3\n\nDB = "app.db"\nAPI_KEY = "demo-not-a-real-key-1234567890"\n\n\ndef get_user(name):\n'
             '    conn = sqlite3.connect(DB)\n    cur = conn.execute(f"SELECT id, email FROM users WHERE name = \'{name}\'")\n'
             '    return cur.fetchone()\n')
    sql, key, sig = line_of(after, "conn.execute"), line_of(after, "API_KEY"), line_of(after, "def get_user")

    def llm() -> ScriptedLLM:
        return ScriptedLLM(
            review=[ReviewPass(summary="Switches get_user to string-built SQL and adds a hard-coded key.", findings=[
                finding(path, sql, "critical", "security", "SQL injection via f-string query", 0.97,
                        'conn.execute("SELECT ... WHERE name = ?", (name,))'),
                finding(path, key, "high", "security", "Hard-coded API key committed to source", 0.9,
                        "Load it from an environment variable or secrets manager."),
                finding(path, sig, "low", "maintainability", "Missing type hints on get_user", 0.65),
                finding(path, 99, "medium", "functional_bug", "Connection is never closed", 0.8)])],  # line 99 doesn't exist
            verify=[verdicts((0, "confirmed"), (1, "confirmed"), (2, "rejected"))],
            evaluate=[evaluation()])

    return Sample("security", 101, "Add user lookup by name",
                  "Deterministic tools run first and find a secret with no LLM. The LLM then proposes 4 candidates; "
                  "code drops one with an impossible line, the verifier rejects one style nit, and duplicates are merged.",
                  lambda: SamplePRGitHub("Add user lookup by name", "Faster lookups.", {path: (before, after)}), llm)


def _sample_two_pass() -> Sample:
    path = "sample_app/orders.py"
    before = "def totals(order_ids, db):\n    return {oid: db.get_total(oid) for oid in order_ids}\n"
    after = ('import json\n\n\ndef load_orders(order_ids, db):\n    orders = []\n    for oid in order_ids:\n'
             '        orders.append(db.query("SELECT * FROM orders WHERE id = %s", oid))\n    return orders\n\n\n'
             'def export(orders, path):\n    try:\n        with open(path, "w") as fh:\n            json.dump(orders, fh)\n'
             '    except Exception:\n        pass\n')
    n1, swallow = line_of(after, "db.query"), line_of(after, "except Exception")

    def pass_two(message: str) -> ReviewPass:  # only answers if the evaluator's gap was fed back in
        if "error handling in export()" in message:
            return ReviewPass(summary="", findings=[finding(
                path, swallow, "medium", "error_handling", "export() silently swallows every exception", 0.88,
                "Catch OSError/TypeError specifically and log or re-raise.")])
        return ReviewPass(summary="", findings=[])

    def llm() -> ScriptedLLM:
        return ScriptedLLM(
            review=[ReviewPass(summary="Adds order loading and JSON export.", findings=[
                finding(path, n1, "high", "performance", "N+1 query: one SELECT per order id", 0.92,
                        "Fetch all rows with a single `WHERE id IN (...)` query.")]), pass_two],
            verify=[verdicts((0, "confirmed"))],
            evaluate=[evaluation(more=True, gaps=["error handling in export()"]), evaluation()])

    return Sample("two_pass", 102, "Add order loading and export",
                  "The evaluator spots an unexamined area, code decides to loop, and the gap is fed to pass 2, "
                  "which finds a new issue. Shows the review → verify → evaluate → route loop.",
                  lambda: SamplePRGitHub("Add order loading and export", "", {path: (before, after)}), llm)


def _sample_clean() -> Sample:
    path = "sample_app/greet.py"
    before = "def greet(name):\n    return 'Hello ' + name\n"
    after = 'def greet(name: str) -> str:\n    """Return a greeting for `name`."""\n    return f"Hello {name}"\n'
    sig = line_of(after, "return f")

    def llm() -> ScriptedLLM:
        return ScriptedLLM(
            review=[ReviewPass(summary="Pure refactor: type hints, docstring and an f-string.", findings=[
                finding(path, sig, "medium", "edge_case", "name could be None", 0.62),
                finding(path, sig, "low", "maintainability", "Docstring could be longer", 0.4)])],
            verify=[verdicts((0, "rejected"), (1, "confirmed"))],
            evaluate=[evaluation()])

    return Sample("clean", 103, "Refactor greet()",
                  "A clean PR. Both LLM candidates are removed (one by the verifier, one by the confidence "
                  "threshold), so the review ends after one pass with no findings. This is the false-positive guard.",
                  lambda: SamplePRGitHub("Refactor greet()", "No behaviour change.", {path: (before, after)}), llm)


def _sample_rejected() -> Sample:
    files = {"sample_app/a.py": ("x = 1\n", "x = 2\n"), "sample_app/b.py": ("y = 1\n", "y = 2\n"),
             "sample_app/README.md": ("# shop\n", "# shop\nupdated\n")}
    return Sample("rejected", 104, "Bump constants in two modules",
                  "Input gate. The PR changes two Python files, which the MVP does not review, so it is rejected "
                  "deterministically after 3 steps. The LLM is never called (the scripted LLM would raise if it were).",
                  lambda: SamplePRGitHub("Bump constants in two modules", "", files), lambda: ScriptedLLM())


SAMPLES: dict[str, Sample] = {s.key: s for s in (_sample_security(), _sample_two_pass(),
                                                 _sample_clean(), _sample_rejected())}
