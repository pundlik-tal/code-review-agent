"""Follow-up reviews: only new changes are reviewed and earlier findings are not repeated."""
import json

import httpx
import pytest

from app.github.client import GitHubError, HttpGitHubClient
from app.github.url import PRRef
from app.schemas.pr_review import ContextAction, FollowUpResult, FollowUpVerdict
from app.store import ReviewStore
from app.tools.diff_parser import changed_lines, map_line, parse_patch
from app.tools.history import open_findings
from tests.helpers import (
    FakeLLM, evaluation, pr_finding, py_file, review_pass, verification,
)
from tests.test_delivery import Server

PATH = "app/pay.py"

# The second commit adds two imports (shifting everything by 2), fixes the VAT rate and adds `first`.
SOURCE_2 = '''import os
import math
import sys


def charge(amount, user):
    if amount < 0:
        raise ValueError("negative")
    total = amount * VAT
    return total


def avg(xs):
    return sum(xs) / len(xs)


def first(xs):
    return xs[0]
'''
PATCH_2 = """@@ -1,1 +1,3 @@
 import os
+import math
+import sys
@@ -4,4 +6,5 @@ import os
 def charge(amount, user):
     if amount < 0:
         raise ValueError("negative")
-    return amount
+    total = amount * VAT
+    return total
@@ -9,0 +12,7 @@ def charge(amount, user):
+
+def avg(xs):
+    return sum(xs) / len(xs)
+
+
+def first(xs):
+    return xs[0]
"""
DELTA = """@@ -1,1 +1,3 @@
 import os
+import math
+import sys
@@ -7,1 +9,1 @@ def charge(amount, user):
-    total = amount * 1.2
+    total = amount * VAT
@@ -12,0 +15,4 @@ def avg(xs):
+
+
+def first(xs):
+    return xs[0]
"""

DIVISION = pr_finding(12, title="Division by zero on empty input")
VAT = pr_finding(7, category="functional_bug", title="VAT rate is hard coded")
DIVISION_AGAIN = pr_finding(14, title="Empty list raises ZeroDivisionError")
FIRST = pr_finding(18, severity="medium", title="first() crashes when the list is empty")


def judge(**status_by_title_word):
    """A follow-up reply that picks each verdict by a word in the earlier finding's title."""
    def reply(message):
        listing = json.loads(message.split("EARLIER FINDINGS:\n")[1])
        return FollowUpResult(verdicts=[
            FollowUpVerdict(index=item["index"], status=status, reason="because")
            for item in listing
            for word, status in status_by_title_word.items() if word in item["title"]])
    return reply


def llm_for(*findings, **extra):
    return FakeLLM(review=[review_pass(*findings)],
                   verify=[verification(*[(i, "confirmed") for i in range(len(findings))])],
                   evaluate=[evaluation()], **extra)


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "r.db")


def report_of(server, submitted):
    row = server.client.get(f"/api/reviews/{submitted['id']}").json()
    assert row["status"] == "completed", row["error"]
    return row["report"]


def push(server, sha="def456", *, source=SOURCE_2, patch=PATCH_2, delta=DELTA, status="ahead"):
    server.gh.pr["head"] = {"sha": sha}
    server.gh.source = source
    server.gh.files = [py_file(PATH, patch)]
    server.gh.compare = {"status": status, "files": [py_file(PATH, delta)] if delta else []}


def first_review(db):
    server = Server(db, llm=llm_for(DIVISION, VAT))
    return server, server.submit()


def titles(findings):
    return [f["title"] for f in findings]


def test_follow_up_reports_new_still_open_and_resolved(db):
    server, first = first_review(db)
    assert report_of(server, first)["follow_up"] is None
    push(server)
    prompts = []
    llm = llm_for(DIVISION_AGAIN, FIRST, followup=[judge(Division="still_open", VAT="resolved")])
    review = llm.script["review"][0]
    llm.script["review"] = [lambda message: prompts.append(message) or review]
    server.llm = llm

    report = report_of(server, server.submit())

    assert server.gh.compared == [("abc123", "def456")]
    assert titles(report["findings"]) == [FIRST.title]
    assert titles(report["still_open"]) == [DIVISION.title]
    assert titles(report["resolved"]) == [VAT.title]
    assert report["still_open"][0]["line"] == 14                    # moved down with the two new imports
    assert report["follow_up"] == {"previous_review_id": first["id"], "previous_head_sha": "abc123",
                                   "scope": "incremental", "fallback_reason": None}
    assert report["verdict"] == "changes_requested"                 # the old high finding is still open
    assert report["metrics"]["dropped_already_reported"] == 1
    assert "<new_changes>" in prompts[0]
    assert DIVISION.title in prompts[0].split("ALREADY REPORTED:")[1]
    assert VAT.title not in prompts[0].split("ALREADY REPORTED:")[1]


def test_untouched_file_carries_findings_forward_without_llm_calls(db):
    server, first = first_review(db)
    before = report_of(server, first)
    server.gh.pr["head"] = {"sha": "def456"}                        # new commit, file not in the compare
    server.llm = FakeLLM()                                          # any call would fail

    report = report_of(server, server.submit())

    assert server.llm.calls == []
    assert report["findings"] == [] and report["resolved"] == []
    assert report["still_open"] == before["findings"]               # same ids and lines
    assert report["verdict"] == "changes_requested" and report["stop_reason"] == "no_new_changes"


def test_findings_away_from_the_new_changes_are_dropped(db):
    server = Server(db, llm=llm_for())
    server.submit()
    appended = "@@ -12,0 +13,2 @@\n+\n+LIMIT = 1\n"
    source = server.gh.source + "\nLIMIT = 1\n"
    push(server, source=source, patch=server.gh.files[0]["patch"] + appended, delta=appended)
    server.llm = llm_for(pr_finding(7, title="Old code nobody changed"), pr_finding(14, title="New constant"))

    report = report_of(server, server.submit())

    assert titles(report["findings"]) == ["New constant"]
    assert report["metrics"]["dropped_unchanged"] == 1


def test_missing_follow_up_verdict_means_still_open(db):
    server, _ = first_review(db)
    push(server)
    server.llm = llm_for(followup=[FollowUpResult(verdicts=[])])
    report = report_of(server, server.submit())
    assert sorted(titles(report["still_open"])) == sorted([DIVISION.title, VAT.title])
    assert report["resolved"] == []


def test_history_survives_several_runs(db):
    server, _ = first_review(db)
    push(server)
    server.llm = llm_for(FIRST, followup=[judge(Division="still_open", VAT="resolved")])
    server.submit()
    server.gh.pr["head"] = {"sha": "ghi789"}
    server.gh.compare = {"status": "ahead", "files": []}
    server.llm = FakeLLM()

    report = report_of(server, server.submit())

    assert sorted(titles(report["still_open"])) == sorted([DIVISION.title, FIRST.title])
    assert server.gh.compared[-1] == ("def456", "ghi789")
    assert server.client.get("/api/pulls").json()[0]["finding_count"] == 2


def test_forced_review_of_the_same_commit_repeats_nothing(db):
    server, _ = first_review(db)
    server.llm = llm_for(DIVISION, VAT)                             # no follow-up call: same code
    report = report_of(server, server.submit(force=True))
    assert report["findings"] == [] and len(report["still_open"]) == 2
    assert report["follow_up"]["scope"] == "full"
    assert server.gh.compared == []


@pytest.mark.parametrize("compare, reason", [
    ({"status": "diverged", "files": []}, "rewritten"),
    (GitHubError("boom"), "could not be fetched"),
    ({"status": "ahead", "files": [py_file(f"f{i}.py") for i in range(300)]}, "too many files"),
    ({"status": "ahead", "files": [{"filename": PATH, "status": "modified"}]}, "no diff"),
])
def test_falls_back_to_the_full_diff_and_still_repeats_nothing(db, compare, reason):
    server, _ = first_review(db)
    push(server)
    server.gh.compare = compare
    # Without a diff since the last review, the model says where the open issue is now.
    server.llm = llm_for(DIVISION_AGAIN, followup=[FollowUpResult(verdicts=[
        FollowUpVerdict(index=0, status="resolved", reason="fixed"),
        FollowUpVerdict(index=1, status="still_open", reason="moved", line=14)])])

    report = report_of(server, server.submit())

    assert report["follow_up"]["scope"] == "full" and reason in report["follow_up"]["fallback_reason"]
    assert report["findings"] == [] and titles(report["still_open"]) == [DIVISION.title]
    assert report["still_open"][0]["line"] == 14


def test_changed_base_branch_uses_the_full_diff(db):
    server, _ = first_review(db)
    server.gh.pr["base"] = {"sha": "base1", "ref": "release"}
    previous = ReviewStore(db).baseline("acme/shop#7")
    ReviewStore(db)._write("UPDATE reviews SET base_ref='main' WHERE id=?", (previous["review_id"],))
    server.llm = llm_for(followup=[FollowUpResult(verdicts=[])])
    report = report_of(server, server.submit())
    assert report["follow_up"]["fallback_reason"] == "the base branch changed"


def test_failed_review_does_not_become_the_baseline(db):
    server, first = first_review(db)
    push(server)
    server.llm = FakeLLM(followup=[RuntimeError("llm down")])
    server.submit()
    assert ReviewStore(db).baseline("acme/shop#7")["review_id"] == first["id"]


def test_publish_never_posts_a_finding_twice(db):
    server, first = first_review(db)
    assert server.client.post(f"/api/reviews/{first['id']}/publish").status_code == 200
    push(server)
    server.llm = llm_for(FIRST, followup=[judge(Division="still_open", VAT="resolved")])
    second = server.submit()

    assert server.client.post(f"/api/reviews/{second['id']}/publish").status_code == 200

    posted = server.gh.reviews[-1]
    assert len(posted["comments"]) == 1 and FIRST.title in posted["comments"][0]["body"]
    assert "1 finding(s)" in posted["body"] and DIVISION.title not in posted["body"]


def test_publish_includes_open_findings_that_were_never_posted(db):
    server, _ = first_review(db)                                    # not published
    push(server)
    server.llm = llm_for(FIRST, followup=[judge(Division="still_open", VAT="resolved")])
    second = server.submit()

    server.client.post(f"/api/reviews/{second['id']}/publish")

    assert sorted(c["line"] for c in server.gh.reviews[-1]["comments"]) == [14, 18]


def test_publish_with_nothing_new_is_refused(db):
    server, first = first_review(db)
    server.client.post(f"/api/reviews/{first['id']}/publish")
    server.gh.pr["head"] = {"sha": "def456"}
    second = server.submit()
    response = server.client.post(f"/api/reviews/{second['id']}/publish")
    assert response.status_code == 409 and "already posted" in response.json()["detail"]
    assert len(server.gh.reviews) == 1


def test_reports_without_follow_up_data_are_merged():
    a, b = DIVISION.model_dump(), VAT.model_dump()
    history = [("r1", {"findings": [a, b]}, False), ("r2", {"findings": [a]}, True)]
    ledger = open_findings(history)
    assert titles(ledger) == [DIVISION.title, VAT.title]
    assert [f["id"] for f in ledger] == ["r2:0", "r1:1"]            # the published copy wins


def test_map_line_follows_insertions_replacements_and_deletions():
    delta = parse_patch(DELTA)
    assert [map_line(delta, n) for n in (1, 4, 7, 8, 12)] == [1, 6, None, 10, 14]
    removal = parse_patch("@@ -3,2 +2,0 @@\n-a\n-b\n")
    assert [map_line(removal, n) for n in (2, 3, 4, 5)] == [2, None, None, 3]


def test_changed_lines_include_where_code_was_removed():
    assert changed_lines(parse_patch(DELTA)) >= {2, 3, 9, 15, 16, 17, 18}
    assert changed_lines(parse_patch("@@ -1,3 +1,2 @@\n a\n-b\n c\n")) == {2}


def test_compare_commits_calls_the_compare_endpoint():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"status": "ahead", "files": []})

    client = HttpGitHubClient(transport=httpx.MockTransport(handler))
    assert client.compare_commits(PRRef("acme", "shop", 7), "abc", "def")["status"] == "ahead"
    assert seen == ["/repos/acme/shop/compare/abc...def"]


def test_no_context_is_gathered_when_there_is_nothing_new(db):
    finish = ContextAction(thought="t", action="finish")
    server = Server(db, llm=llm_for(DIVISION, VAT, context=[finish]), gather_context=True)
    server.submit()
    server.gh.pr["head"] = {"sha": "def456"}                        # new commit, file not in the compare
    server.llm = FakeLLM()                                          # any call would fail

    report_of(server, server.submit())

    assert server.llm.calls == []
