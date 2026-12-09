import pytest

from app.graph.pr_workflow import run_pr_review
from app.tools.diff_parser import parse_patch
from evals.cases import CASES, Case, Expected
from evals.fixtures import InMemoryGitHub, make_patch
from evals.metrics import aggregate, score_case
from tests.helpers import FakeLLM, evaluation, make_settings, pr_finding, review_pass, verification


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_every_expected_line_is_visible_in_the_fixture_diff(case):
    """If an expected line is not in the diff, the agent could never be scored correctly on it."""
    visible = parse_patch(make_patch(case.before, case.after)).visible_lines
    for exp in case.expected:
        assert any(n in visible for n in range(exp.lines[0], exp.lines[1] + 1)), case.name


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_fixtures_run_through_the_graph_with_in_memory_github(case):
    gh = InMemoryGitHub(case.path, case.before, case.after)
    llm = FakeLLM(review=[review_pass()], evaluate=[evaluation()])
    state = run_pr_review("https://github.com/eval/eval/pull/1", make_settings(), llm, gh)
    assert state["final_response"]["completion_status"] == "completed"
    assert state["final_response"]["reviewed_file"] == case.path


def test_metrics_count_recall_and_false_positives():
    case = Case("c", "a.py", "", "", [Expected(("security",), (2, 2)), Expected(("edge_case",), (5, 6))])
    findings = [pr_finding(2, category="security").model_dump(),
                pr_finding(9, category="performance").model_dump(),          # false positive
                pr_finding(5, category="security").model_dump()]             # right line, wrong category
    row = score_case(case, findings)
    assert (row["expected"], row["found"], row["false_positives"]) == (2, 1, 2)
    agg = aggregate([row, score_case(Case("clean", "b.py", "", ""), [])])
    assert agg["recall"] == 0.5 and agg["false_positive_rate"] == pytest.approx(2 / 3)
