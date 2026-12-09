import json

import pytest

import app.config
import app.main as cli
from app.agents.reviewer import run_review
from app.graph.routing import decide
from app.llm import LLMError
from app.samples import AVERAGE
from app.tools.code_analyzer import analyze_python_code
from app.tools.code_validator import run_code_checks
from tests.helpers import (
    GOOD_AVG, FakeLLM, evaluation, finding, fix, make_settings, review,
)
from tests.test_workflow import run
from app.graph.workflow import run_agent


# ---- workflow outcomes that had no test --------------------------------------------
def test_accepted_unverified_when_no_tests_supplied(settings):
    llm = FakeLLM(review=[review(score=95)], evaluate=[evaluation(95)])
    final = run_agent(GOOD_AVG, settings, llm)["final_response"]
    assert final["completion_status"] == "accepted_unverified"
    assert final["verified_fix"] is False and final["tests_verified"] is None
    assert "NO candidate is verified" in __import__("app.report", fromlist=["x"]).format_report(final)


def test_no_actionable_improvement_when_score_low_but_nothing_open(settings):
    llm = FakeLLM(review=[review(score=70)], evaluate=[evaluation(70, recommendation="improve")])
    state = run(llm, settings, sample=type(AVERAGE)(GOOD_AVG, "calculate_average", AVERAGE.tests))
    assert state["final_response"]["completion_status"] == "no_actionable_improvement"
    assert llm.calls == ["review", "evaluate"] and state["iteration"] == 1


def test_whitespace_only_code_does_not_crash(settings):
    state = run_agent("   \n\n", settings, FakeLLM(review=[review(score=0)], evaluate=[evaluation(10)]))
    assert state["final_response"]["verified_fix"] is False
    assert state["original_code"] == "   \n\n"


def test_empty_fix_is_rejected_by_schema():
    with pytest.raises(Exception, match="empty"):
        fix("")


def test_empty_code_with_function_under_test_is_not_verified(settings):
    llm = FakeLLM(review=[review(finding("F1"))], fix=[LLMError("empty fix")])
    state = run_agent("", settings, llm, function_name="calculate_average", test_cases=AVERAGE.tests)
    assert state["final_response"]["verified_fix"] is False
    assert state["final_response"]["completion_status"] == "error"


def test_code_without_functions_is_analyzed():
    r = analyze_python_code.invoke({"code": "x = 1\nprint(x)\n"})
    assert r["syntax_ok"] and r["functions"] == [] and r["classes"] == []


def test_function_under_test_does_not_exist(settings):
    llm = FakeLLM(review=[review(finding("F1"))], fix=[fix(GOOD_AVG)], evaluate=[evaluation(100, resolved=("F1",))])
    state = run_agent(AVERAGE.code, settings, llm, function_name="nope", test_cases=AVERAGE.tests)
    final = state["final_response"]
    assert not final["verified_fix"] and final["completion_status"] != "accepted"
    assert "not found" in state["baseline_results"]["cases"][0]["detail"]


# ---- reviewer / evaluator output reconciliation --------------------------------------
def test_duplicate_finding_ids_are_rejected():
    llm = FakeLLM(review=[review(finding("F1"), finding("F1", "low"))])
    with pytest.raises(LLMError, match="duplicate"):
        run_review(llm, "x", {}, {})


def test_evaluator_claiming_unknown_ids_does_not_resolve_real_findings(settings):
    llm = FakeLLM(review=[review(finding("F1", "high"))], fix=[fix(GOOD_AVG)],
                  evaluate=[evaluation(100, resolved=("ZZ-unknown",))])
    final = run(llm, settings, max_iterations=1)["final_response"]
    assert [f["id"] for f in final["issues_remaining"]] == ["F1"]  # unmentioned => still open
    assert final["history"][0]["score"] <= 84  # open high finding caps the score


def test_new_finding_id_collision_is_renamed(settings):
    llm = FakeLLM(review=[review(finding("F1", "low"))], fix=[fix(GOOD_AVG)],
                  evaluate=[evaluation(90, resolved=("F1",), new=(finding("F1", "medium"),))])
    final = run(llm, settings, max_iterations=1)["final_response"]
    assert [f["id"] for f in final["issues_remaining"]] == ["N1-F1"]


# ---- router edge cases -----------------------------------------------------------------
def _state(**over):
    ev = {"score": 90, "open_ids": [], "gates": {"syntax_ok": True, "tests_ok": True,
                                                  "tests_verified": True, "no_critical": True}}
    base = {"iteration": 1, "max_iterations": 3, "target_score": 85, "comparison": {"changed": True},
            "history": [{"code_hash": "a", "open_ids": [], "score": 90}], "evaluation": ev}
    base.update(over)
    return base


def test_router_never_accepts_with_critical_even_at_100():
    s = _state()
    s["evaluation"].update(score=100, open_ids=["S1"])
    s["evaluation"]["gates"]["no_critical"] = False
    assert decide(s).next_step == "generate_fix"


def test_router_stops_at_budget_even_if_work_remains():
    s = _state(iteration=3)
    s["evaluation"].update(score=10, open_ids=["F1"])
    s["evaluation"]["gates"]["tests_ok"] = False
    d = decide(s)
    assert (d.next_step, d.reason) == ("finalize", "max_iterations_reached")


def test_router_detects_cycle_back_to_earlier_candidate():
    s = _state(history=[{"code_hash": "a", "open_ids": ["F1"], "score": 50},
                        {"code_hash": "b", "open_ids": ["F1", "F2"], "score": 40},
                        {"code_hash": "a", "open_ids": ["F1"], "score": 55}])
    s["evaluation"].update(score=55, open_ids=["F1"])
    s["evaluation"]["gates"]["tests_ok"] = False
    assert decide(s).reason == "no_progress"


# ---- sandbox / validator edge cases ------------------------------------------------------
def check(code, tests, fn="f", **kw):
    return run_code_checks.invoke({"code": code, "function_name": fn, "tests": tests, **kw})


def case(**expect):
    return [{"name": "t", "args": [], "expect": expect}]


def test_non_json_serializable_tests_fail_cleanly():
    r = check("def f(x):\n    return x\n", [{"name": "t", "args": [{1, 2}], "expect": {"returns": 1}}])
    assert not r["mandatory_passed"] and "JSON" in r["error"]


def test_candidate_printing_does_not_corrupt_result():
    r = check("def f():\n    print('x' * 100000)\n    return 1\n", case(returns=1))
    assert r["mandatory_passed"]


def test_huge_return_value_is_truncated_not_fatal():
    r = check("def f():\n    return 'x' * 5_000_000\n", case(returns="y"))
    assert not r["mandatory_passed"] and len(r["cases"][0]["detail"]) <= 300


def test_non_serializable_return_value_is_fine():
    r = check("def f():\n    return {1, 2}\n", case(returns=[1, 2]))
    assert not r["mandatory_passed"]  # set != list, but the runner did not crash
    assert r["error"] is None


def test_systemexit_in_function_and_at_import_are_contained():
    r = check("def f():\n    raise SystemExit(3)\n", case(returns=1))
    assert not r["mandatory_passed"] and "SystemExit" in r["cases"][0]["detail"]
    r = check("raise SystemExit(3)\n", case(returns=1))
    assert "SystemExit" in r["load_error"]


def test_dangerous_builtins_and_imports_are_blocked():
    for body, needle in [("exec('1')", "NameError"), ("__import__('os')", "ImportError"),
                         ("compile('1','x','eval')", "NameError"), ("open('f')", "NameError")]:
        r = check(f"def f():\n    return {body}\n", case(returns=1))
        assert not r["mandatory_passed"] and needle in r["cases"][0]["detail"], body


def test_runner_does_not_inherit_secrets_from_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    code = "def f():\n    import os\n    return os.environ.get('OPENAI_API_KEY')\n"
    r = check(code, case(returns=None))
    assert not r["mandatory_passed"]  # `os` is not importable at all


def test_recursion_in_candidate_is_contained():
    r = check("def f():\n    return f()\n", case(returns=1))
    assert not r["mandatory_passed"] and "RecursionError" in r["cases"][0]["detail"]


# ---- CLI ---------------------------------------------------------------------------------
@pytest.fixture
def no_dotenv(monkeypatch):
    monkeypatch.setattr(app.config, "load_dotenv", lambda *a, **k: False)  # ignore a real .env


def test_cli_missing_key_exits_2(no_dotenv, capsys):
    assert cli.main(["--sample", "average"]) == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_cli_runs_sample_end_to_end_with_fake_llm(monkeypatch, capsys):
    fake = FakeLLM(review=[review(finding("F1"))], fix=[fix(GOOD_AVG)],
                   evaluate=[evaluation(100, resolved=("F1",))])
    monkeypatch.setattr(cli, "load_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "LangChainStructuredLLM", lambda settings: fake)
    assert cli.main(["--sample", "average", "--json"]) == 0
    assert fake.calls == ["review", "fix", "evaluate"]  # proves the patch took effect
    assert json.loads(capsys.readouterr().out)["completion_status"] == "accepted"


def test_cli_bad_inputs_exit_2(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "load_settings", lambda: make_settings())
    src = tmp_path / "a.py"; src.write_text("def f(): pass\n")
    bad = tmp_path / "t.json"; bad.write_text("{not json")
    obj = tmp_path / "o.json"; obj.write_text('{"a": 1}')
    ok = tmp_path / "ok.json"; ok.write_text("[]")
    assert cli.main(["--file", str(src), "--tests", str(bad), "--function", "f"]) == 2
    assert cli.main(["--file", str(src), "--tests", str(obj), "--function", "f"]) == 2
    assert cli.main(["--file", str(tmp_path / "missing.py")]) == 2
    (tmp_path / "t2.json").write_text('[{"name":"x","args":[],"expect":{"returns":1}}]')
    assert cli.main(["--file", str(src), "--tests", str(tmp_path / "t2.json")]) == 2  # no --function
    assert "--function is required" in capsys.readouterr().err
