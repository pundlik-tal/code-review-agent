"""Guards the demo data: each sample must keep demonstrating the path it claims to."""
import pytest

from app.graph.pr_workflow import run_pr_review
from samples.prs import SAMPLES
from tests.helpers import make_settings


class Spy:
    def __init__(self, inner):
        self.inner, self.purposes = inner, []
        self.usage, self.retries = inner.usage, inner.retries

    def invoke(self, **kw):
        self.purposes.append(kw["purpose"])
        return self.inner.invoke(**kw)


def run(key):
    s = SAMPLES[key]
    llm = Spy(s.llm())
    final = run_pr_review(s.url, make_settings(), llm, s.github())["final_response"]
    return final, llm.purposes


def test_security_sample_secret_found_without_llm_and_candidates_filtered():
    final, calls = run("security")
    assert calls == ["review", "verify", "evaluate"]
    m = final["metrics"]
    assert (m["candidates"], m["dropped_anchor"], m["dropped_rejected"]) == (4, 1, 1)
    assert [(f["severity"], f["category"]) for f in final["findings"]] == [("critical", "security")] * 2
    assert final["trace"][3]["node"] == "analyze_changes" and "1 deterministic" in final["trace"][3]["detail"]


def test_two_pass_sample_loops_exactly_once_because_of_the_gap():
    final, calls = run("two_pass")
    assert calls == ["review", "verify", "evaluate"] * 2 and final["metrics"]["passes"] == 2
    assert [f["category"] for f in final["findings"]] == ["performance", "error_handling"]
    decisions = [e["detail"] for e in final["trace"] if e["node"] == "route_decision"]
    assert decisions[0].startswith("-> review_changes") and decisions[1].startswith("-> aggregate_findings")


def test_clean_sample_ends_with_no_findings_after_one_pass():
    final, calls = run("clean")
    assert final["verdict"] == "no_issues" and final["metrics"]["passes"] == 1
    assert (final["metrics"]["dropped_rejected"], final["metrics"]["dropped_low_confidence"]) == (1, 1)


def test_rejected_sample_never_calls_the_llm():
    final, calls = run("rejected")
    assert calls == [] and final["completion_status"] == "invalid_input"
    assert [e["node"] for e in final["trace"]] == ["validate_pr_url", "fetch_pr_details", "fetch_pr_diff"]


def test_sample_github_refuses_to_publish():
    with pytest.raises(AssertionError):
        SAMPLES["clean"].github().create_review()
