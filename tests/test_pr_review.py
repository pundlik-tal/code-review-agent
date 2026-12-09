import json

import pytest

import app.pr_main as cli
from app.agents.pr_reviewer import run_pr_review
from app.pr_report import build_review_payload
from app.schemas.pr_review import PRComment, PRReview
from app.tools.diff_parser import parse_diff
from app.tools.github_pr import GitHubError, PullRequest, fetch_pr, parse_pr_ref, post_review

DIFF = """diff --git a/app/calc.py b/app/calc.py
index 111..222 100644
--- a/app/calc.py
+++ b/app/calc.py
@@ -1,4 +1,5 @@
 def avg(xs):
-    return sum(xs) / len(xs)
+    total = sum(xs)
+    return total / len(xs)
 
 def other():
@@ -20,2 +21,3 @@ def other():
     pass
+    eval("1")
 # end
diff --git a/logo.png b/logo.png
Binary files a/logo.png and b/logo.png differ
diff --git a/old.py b/old.py
deleted file mode 100644
--- a/old.py
+++ /dev/null
@@ -1,1 +0,0 @@
-x = 1
"""


def make_pr(diff=DIFF):
    return PullRequest(repo="o/r", number=7, title="t", body="b", base_ref="main",
                       head_sha="abc123", diff=diff)


class FakePRLLM:
    usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    retries = 0

    def __init__(self, review):
        self.review, self.messages = review, []

    def invoke(self, *, purpose, schema, system_prompt, user_message):
        assert purpose == "pr_review" and schema is PRReview
        self.messages.append(user_message)
        return self.review


def c(path="app/calc.py", line=3, severity="medium", comment="x", suggestion=None):
    return PRComment(path=path, line=line, severity=severity, category="edge_case",
                     comment=comment, suggestion=suggestion)


# ---- diff parsing ---------------------------------------------------------------
def test_parse_diff_line_numbers_and_commentable():
    files = {f.path: f for f in parse_diff(DIFF)}
    calc = files["app/calc.py"]
    assert calc.commentable == {1, 2, 3, 4, 5, 21, 22, 23}  # new-file numbering, '-' lines excluded
    assert "    3 +     return total / len(xs)" in calc.annotated()
    assert files["logo.png"].binary and files["old.py"].status == "deleted"


# ---- PR reference parsing ---------------------------------------------------------
@pytest.mark.parametrize("ref", ["o/r#7", "https://github.com/o/r/pull/7", "https://github.com/o/r/pull/7/files"])
def test_parse_pr_ref_ok(ref):
    assert parse_pr_ref(ref) == ("o/r", 7)


@pytest.mark.parametrize("ref", ["", "7", "o/r", "--flag/x#1", "o/r#1; rm -rf", "http://github.com/o/r/pull/1"])
def test_parse_pr_ref_rejects(ref):
    with pytest.raises(GitHubError):
        parse_pr_ref(ref)


# ---- gh adapter (fake runner: no real gh) -----------------------------------------
def test_fetch_and_post_use_runner():
    calls = []

    def runner(args, stdin):
        calls.append((args, stdin))
        if args[:2] == ["pr", "view"]:
            return json.dumps({"title": "T", "body": None, "baseRefName": "main", "headRefOid": "sha1"})
        if args[:2] == ["pr", "diff"]:
            return DIFF
        return json.dumps({"html_url": "http://x/review"})

    pr = fetch_pr("o/r#7", runner)
    assert (pr.head_sha, pr.body, pr.diff) == ("sha1", "", DIFF)
    assert post_review(pr, {"event": "COMMENT"}, runner) == "http://x/review"
    args, stdin = calls[-1]
    assert args[:3] == ["api", "-X", "POST"] and "repos/o/r/pulls/7/reviews" in args
    assert json.loads(stdin) == {"event": "COMMENT"}


# ---- reviewer: comments are checked against the real diff -------------------------
def test_unanchored_and_skipped_comments_are_not_inline():
    llm = FakePRLLM(PRReview(summary="s", verdict="comment", comments=[
        c(line=3), c(line=99, comment="bad line"), c(path="logo.png", line=1, comment="binary"),
        c(path="nope.py", line=1, comment="unknown file"), c(line=3)]))  # last is a duplicate
    out = run_pr_review(llm, make_pr())
    assert [(x.path, x.line) for x in out.anchored] == [("app/calc.py", 3)]
    assert len(out.unanchored) == 3
    assert set(out.not_reviewed) == {"logo.png", "old.py"}
    assert "### FILE: app/calc.py" in llm.messages[0] and "logo.png" not in llm.messages[0].split("## DIFF")[1]


def test_verdict_cannot_be_softer_than_findings():
    out = run_pr_review(FakePRLLM(PRReview(summary="s", verdict="approve",
                                           comments=[c(severity="high")])), make_pr())
    assert out.verdict == "request_changes"
    out = run_pr_review(FakePRLLM(PRReview(summary="s", verdict="approve",
                                           comments=[c(severity="medium")])), make_pr())
    assert out.verdict == "comment"


def test_empty_diff_makes_no_llm_call():
    class Boom:
        def invoke(self, **_):
            raise AssertionError("LLM must not be called")

    out = run_pr_review(Boom(), make_pr(diff=""))
    assert out.verdict == "comment" and not out.anchored


# ---- payload ----------------------------------------------------------------------
def test_payload_is_comment_event_with_inline_suggestion():
    out = run_pr_review(FakePRLLM(PRReview(summary="sum", verdict="comment", comments=[
        c(severity="high", suggestion="    return total / max(len(xs), 1)"), c(line=99)])), make_pr())
    payload = build_review_payload(make_pr(), out)
    assert payload["event"] == "COMMENT" and payload["commit_id"] == "abc123"  # never approve/request_changes
    assert payload["comments"][0]["side"] == "RIGHT" and "```suggestion" in payload["comments"][0]["body"]
    assert "app/calc.py:99" in payload["body"] and "Changes requested" in payload["body"]


# ---- CLI: dry run by default, --post posts ----------------------------------------
@pytest.fixture
def wired(monkeypatch):
    posted = []
    monkeypatch.setattr(cli, "load_settings", lambda: None)
    monkeypatch.setattr(cli, "configure_tracing", lambda s: None)
    monkeypatch.setattr(cli, "LangChainStructuredLLM", lambda s: FakePRLLM(
        PRReview(summary="s", verdict="comment", comments=[c()])))
    monkeypatch.setattr(cli, "fetch_pr", lambda ref: make_pr())
    monkeypatch.setattr(cli, "post_review", lambda pr, payload: posted.append(payload) or "http://x")
    return posted


def test_cli_dry_run_does_not_post(wired, capsys):
    assert cli.main(["--pr", "o/r#7"]) == 0
    assert wired == [] and "dry run" in capsys.readouterr().err


def test_cli_post_flag_posts(wired):
    assert cli.main(["--pr", "o/r#7", "--post"]) == 0
    assert len(wired) == 1 and wired[0]["event"] == "COMMENT"


# ---- large PRs are reviewed in batches, not skipped ------------------------------
def multi_file_diff(n=3):
    return "".join(
        f"diff --git a/f{i}.py b/f{i}.py\n--- a/f{i}.py\n+++ b/f{i}.py\n@@ -1,1 +1,2 @@\n x = 1\n+y{i} = {i}\n"
        for i in range(n))


def test_large_pr_is_split_into_batches(monkeypatch):
    import app.agents.pr_reviewer as mod
    from app.tools.diff_parser import render_chunks

    monkeypatch.setattr(mod, "render_chunks", lambda files: render_chunks(files, budget_chars=100))
    llm = FakePRLLM(PRReview(summary="s", verdict="comment", comments=[c(path="f0.py", line=2)]))
    out = run_pr_review(llm, make_pr(diff=multi_file_diff()))
    assert len(llm.messages) == 3 and "batch 1 of 3" in llm.messages[0]
    assert [x.path for x in out.anchored] == ["f0.py"]  # same comment from every batch, deduped
    assert out.not_reviewed == []


def test_oversized_file_and_batch_cap_are_reported_not_reviewed():
    from app.tools.diff_parser import render_chunks

    files = parse_diff(multi_file_diff())
    chunks, skipped = render_chunks(files, budget_chars=10)
    assert chunks == [] and skipped == ["f0.py", "f1.py", "f2.py"]
    chunks, skipped = render_chunks(files, budget_chars=100, max_chunks=1)
    assert len(chunks) == 1 and skipped == ["f1.py", "f2.py"]
