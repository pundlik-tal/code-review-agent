"""Offline tests for the eval harness: dataset integrity, metrics, and plumbing.
(The live LLM eval run itself is `python -m evals.run_evals` and is opt-in.)"""
import pytest

from app.graph.workflow import run_agent
from app.tools.code_validator import run_code_checks
from evals import run_evals
from evals.cases import CASES
from evals.metrics import aggregate, bug_detected, false_positive, score_case
from tests.helpers import FakeLLM, evaluation, finding, fix, make_settings, review


def checks(code, case):
    return run_code_checks.invoke({"code": code, "function_name": case.function_name, "tests": case.tests})


def test_case_ids_unique_and_mix_of_buggy_and_clean():
    ids = [c.id for c in CASES]
    assert len(ids) == len(set(ids))
    assert any(c.clean for c in CASES) and any(not c.clean for c in CASES)
    assert all(c.keywords for c in CASES if not c.clean)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_dataset_is_self_consistent(case):
    """Buggy code must fail its trusted tests, and the reference fix (or clean code) must pass."""
    assert checks(case.reference_fix, case)["verified"], "reference fix must pass every test"
    baseline = checks(case.code, case)["verified"]
    assert baseline is case.clean, "buggy cases must fail baseline; clean cases must pass"


def final_for(case, findings, fixed_code, total):
    ids = tuple(f.id for f in findings)
    llm = FakeLLM(review=[review(*findings)], fix=[fix(fixed_code)],
                  evaluate=[evaluation(total, resolved=ids)])
    return run_agent(case.code, make_settings(), llm, function_name=case.function_name,
                     test_cases=case.tests)["final_response"]


def test_metrics_detection_and_fix_for_buggy_case():
    case = CASES[0]
    good = final_for(case, [finding("F1")], case.reference_fix, 95)
    row = score_case(case, good)
    assert row["fix_verified"] and not row["false_success_claim"] and row["false_positive"] is None
    good["issues_identified"][0]["description"] = "ZeroDivisionError when the list is empty"
    assert bug_detected(case, good) is True
    good["issues_identified"][0]["description"] = "naming style"
    good["issues_identified"][0]["explanation"] = good["issues_identified"][0]["id"] = "x"
    assert bug_detected(case, good) is False


def test_metrics_false_positive_on_clean_case():
    case = next(c for c in CASES if c.clean)
    final = final_for(case, [finding("F1", "high")], case.code, 90)
    assert false_positive(case, final) is True and bug_detected(case, final) is None
    final = final_for(case, [finding("F1", "low")], case.code, 95)
    assert false_positive(case, final) is False


def test_false_success_claim_is_detected():
    case = CASES[0]
    final = final_for(case, [finding("F1")], case.reference_fix, 95)
    final.update(verified_fix=False)  # simulate an accepted-but-unverified result
    assert score_case(case, final)["false_success_claim"] is True


def test_errored_runs_are_excluded_from_rates_not_counted_as_misses():
    a, b = CASES[0], next(c for c in CASES if c.clean)
    ok = final_for(a, [finding("F1", description="empty list zero division")], a.reference_fix, 95)
    dead = dict(ok, completion_status="error", error="429 quota", verified_fix=False, issues_identified=[])
    rows = [score_case(a, ok), score_case(b, dead), score_case(a, dead)]
    s = aggregate(rows)
    assert rows[1]["false_positive"] is None and rows[2]["bug_detected"] is None
    assert s["cases"] == 3 and len(s["errored_cases"]) == 2
    assert s["bug_detection_rate"] == 1.0 and s["fix_verified_rate"] == 1.0
    assert s["false_positive_rate"] is None  # no clean case actually ran


def test_aggregate_rates():
    a, b = CASES[0], next(c for c in CASES if c.clean)
    rows = [score_case(a, final_for(a, [finding("F1", description="empty list zero division")], a.reference_fix, 95)),
            score_case(b, final_for(b, [finding("F1", "high")], b.code, 90))]
    s = aggregate(rows)
    assert s["cases"] == 2 and s["bug_detection_rate"] == 1.0 and s["false_positive_rate"] == 1.0
    assert s["fix_verified_rate"] == 1.0 and s["false_success_claims"] == 0


def test_run_all_uses_fresh_llm_per_case_and_the_injected_factory():
    made = []

    def factory():
        llm = FakeLLM(review=[review(finding("F1"))], fix=[fix(CASES[0].reference_fix)],
                      evaluate=[evaluation(95, resolved=("F1",))])
        made.append(llm)
        return llm

    rows, summary = run_evals.run_all([CASES[0], CASES[0]], make_settings(), factory)
    assert len(made) == 2 and all(m.calls for m in made)  # patch/injection really took effect
    assert summary["cases"] == 2 and rows[0]["fix_verified"]


def test_langsmith_experiment_plumbing_runs_offline():
    """Exercises target + evaluators through langsmith.evaluate without uploading anything."""
    def factory():
        return FakeLLM(review=[review(finding("F1"))], fix=[fix(CASES[0].reference_fix)],
                       evaluate=[evaluation(95, resolved=("F1",))])
    results = run_evals.run_langsmith([CASES[0]], make_settings(), factory, upload=False)
    rows = list(results)
    assert len(rows) == 1
    scores = {r.key: r.score for r in rows[0]["evaluation_results"]["results"]}
    assert scores == {"fix_verified": 1.0, "detection_or_no_false_positive": 0.0, "no_false_success_claim": 1.0}
