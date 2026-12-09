from app.samples import AVERAGE, MULTI_ISSUE
from app.graph.routing import decide
from tests.helpers import (
    BAD_AVG, GOOD_AVG, GOOD_AVG_ALT, FakeLLM, evaluation, finding, fix, review,
)
from tests.test_workflow import run


def variants(n):
    """n distinct failing candidates (comment makes each unique)."""
    return [fix(AVERAGE.code + f"# attempt {i}\n") for i in range(n)]


def test_max_iterations_enforced(settings):
    llm = FakeLLM(review=[review(finding("F1"))], fix=variants(10),
                  evaluate=[evaluation(40, unresolved=("F1",), recommendation="improve"),
                            evaluation(50, unresolved=("F1",), recommendation="improve"),
                            evaluation(60, unresolved=("F1",), recommendation="improve"),
                            evaluation(70, unresolved=("F1",), recommendation="improve")])
    state = run(llm, settings)
    final = state["final_response"]
    assert state["iteration"] == 3 and llm.calls.count("fix") == 3
    assert final["completion_status"] == "max_iterations_reached"
    assert not final["verified_fix"] and final["best_validated_code"] is None
    assert state["original_code"] == AVERAGE.code


def test_max_iterations_configurable(settings):
    llm = FakeLLM(review=[review(finding("F1"))], fix=variants(10),
                  evaluate=[evaluation(40, unresolved=("F1",), recommendation="improve"),
                            evaluation(50, unresolved=("F1",), recommendation="improve")])
    state = run(llm, settings, max_iterations=1)
    assert state["iteration"] == 1
    assert state["final_response"]["completion_status"] == "max_iterations_reached"


def test_no_improvement_stops_loop(settings):
    llm = FakeLLM(review=[review(finding("F1"))], fix=variants(10),
                  evaluate=[evaluation(50, unresolved=("F1",), recommendation="improve")])
    state = run(llm, settings)
    assert state["iteration"] == 2  # second attempt scored the same with the same open issues
    assert state["final_response"]["completion_status"] == "no_progress"


def test_generator_returning_same_code_stops_immediately(settings):
    llm = FakeLLM(review=[review(finding("F1"))], fix=[fix(AVERAGE.code)],
                  evaluate=[evaluation(50, unresolved=("F1",), recommendation="improve")])
    state = run(llm, settings)
    assert state["iteration"] == 1
    assert state["final_response"]["completion_status"] == "no_progress"


def test_second_iteration_genuinely_refines(settings):
    llm = FakeLLM(review=[review(finding("F1"), finding("F2", "medium"))],
                  fix=[fix(BAD_AVG), fix(GOOD_AVG)],
                  evaluate=[evaluation(60, resolved=("F2",), unresolved=("F1",), recommendation="improve"),
                            evaluation(95, resolved=("F1",))])
    state = run(llm, settings)
    final = state["final_response"]
    assert state["iteration"] == 2 and final["completion_status"] == "accepted"
    assert final["best_validated_code"] == GOOD_AVG
    assert [h["decision"]["next_step"] for h in final["history"]] == ["generate_fix", "finalize"]
    assert final["metrics"]["validation_failures"] == 1


def test_regression_does_not_replace_best_validated_code(settings):
    # iter1: good code but score below target. iter2: regression. LLM wrongly says 100.
    llm = FakeLLM(review=[review(finding("F1"), finding("F2", "low"))],
                  fix=[fix(GOOD_AVG), fix(BAD_AVG), fix(GOOD_AVG_ALT)],
                  evaluate=[evaluation(80, resolved=("F1",), unresolved=("F2",), recommendation="improve"),
                            evaluation(100, resolved=("F2",), recommendation="accept"),
                            evaluation(70, unresolved=("F2",), recommendation="improve")])
    state = run(llm, settings)
    final = state["final_response"]
    iter2 = final["history"][1]
    assert iter2["score"] <= 59 and not iter2["mandatory_passed"]  # LLM 100 overridden
    assert iter2["recommendation"] != "accept"
    assert final["best_validated_code"] == GOOD_AVG and state["best_score"] == 80
    assert final["verified_fix"] and final["completion_status"] != "accepted"


def test_best_candidate_preserved_when_later_valid_candidate_scores_lower(settings):
    llm = FakeLLM(review=[review(finding("F1"), finding("F2", "low"))],
                  fix=[fix(GOOD_AVG), fix(GOOD_AVG_ALT)],
                  evaluate=[evaluation(80, resolved=("F1",), unresolved=("F2",), recommendation="improve"),
                            evaluation(72, resolved=("F1",), new=(finding("N", "low"),), recommendation="improve")])
    state = run(llm, settings, max_iterations=2)
    assert state["final_response"]["best_validated_code"] == GOOD_AVG
    assert state["best_score"] == 80 and state["current_code"] == GOOD_AVG_ALT


def test_critical_finding_blocks_acceptance_despite_high_llm_score(settings):
    llm = FakeLLM(review=[review(finding("S1", "critical", "security"))],
                  fix=[fix(GOOD_AVG)],  # passes tests
                  evaluate=[evaluation(100, unresolved=("S1",), recommendation="accept")])
    state = run(llm, settings, max_iterations=1)
    final = state["final_response"]
    assert final["history"][0]["score"] <= 69
    assert final["completion_status"] == "max_iterations_reached"
    assert [f["id"] for f in final["issues_remaining"]] == ["S1"]
    assert final["verified_fix"]  # tests do pass, but the report still lists the critical issue


def test_ast_security_flag_overrides_llm_claim_of_resolution(settings):
    still_eval = MULTI_ISSUE.code.replace("sum(nums) / len(nums)", "sum(nums) / max(len(nums), 1)")
    llm = FakeLLM(review=[review(finding("S1", "critical", "security"))], fix=[fix(still_eval)],
                  evaluate=[evaluation(100, resolved=("S1",), recommendation="accept")])
    state = run(llm, settings, sample=MULTI_ISSUE, max_iterations=1)
    final = state["final_response"]
    assert final["completion_status"] != "accepted"
    assert any(f["id"] == "AST-eval" and f["severity"] == "critical" for f in final["issues_remaining"])
    assert final["history"][0]["score"] <= 69


def test_multi_issue_sample_converges_in_two_iterations(settings):
    good = '''def summarize(values):
    if not values:
        raise ValueError("values must not be empty")
    nums = []
    for v in values:
        try:
            nums.append(float(v) if isinstance(v, str) else v)
        except ValueError:
            raise ValueError(f"not a number: {v!r}")
    return {"total": sum(nums), "mean": sum(nums) / len(nums), "max": max(nums)}
'''
    partial = MULTI_ISSUE.code.replace("cache={}", "cache=None")
    llm = FakeLLM(review=[review(finding("S1", "critical", "security"), finding("F2"), finding("F3", "medium"))],
                  fix=[fix(partial), fix(good)],
                  evaluate=[evaluation(60, unresolved=("S1", "F2"), resolved=("F3",), recommendation="improve"),
                            evaluation(95, resolved=("S1", "F2"))])
    state = run(llm, settings, sample=MULTI_ISSUE)
    final = state["final_response"]
    assert state["iteration"] == 2 and final["completion_status"] == "accepted"
    assert final["best_validated_code"] == good and final["verified_fix"]
    assert {f["id"] for f in final["issues_resolved"]} == {"S1", "F2", "F3", "AST-eval"} and final["issues_remaining"] == []


def test_router_is_pure_python_and_prefers_acceptance():
    state = {"iteration": 1, "max_iterations": 3, "target_score": 85,
             "comparison": {"changed": True},
             "history": [{"code_hash": "a", "open_ids": [], "score": 90}],
             "evaluation": {"score": 90, "open_ids": [],
                            "gates": {"syntax_ok": True, "tests_ok": True,
                                      "tests_verified": True, "no_critical": True}}}
    assert decide(state).reason == "accepted"
    state["evaluation"]["gates"]["tests_ok"] = False
    state["evaluation"]["open_ids"] = ["F1"]
    assert decide(state).next_step == "generate_fix"
