from app.samples import AVERAGE, MULTI_ISSUE
from app.tools.code_validator import run_code_checks
from tests.helpers import BAD_AVG, GOOD_AVG


def check(code, sample=AVERAGE, **kw):
    return run_code_checks.invoke({"code": code, "function_name": sample.function_name,
                                   "tests": sample.tests, **kw})


def test_division_by_zero_fails_mandatory_tests():
    r = check(AVERAGE.code)
    assert not r["mandatory_passed"] and not r["verified"]
    failed = [c for c in r["cases"] if not c["passed"]]
    assert [c["name"] for c in failed] == ["empty list"] and "ZeroDivisionError" in failed[0]["detail"]


def test_corrected_code_passes_and_is_verified():
    r = check(GOOD_AVG)
    assert r["mandatory_passed"] and r["verified"] and r["tests_passed"] == 4


def test_regression_is_detected():
    r = check(BAD_AVG)
    assert not r["mandatory_passed"] and r["tests_failed"] >= 1


def test_syntax_error_fails_without_running():
    r = check("def f(:\n")
    assert not r["syntax_ok"] and not r["mandatory_passed"] and r["tests_failed"] == 4


def test_timeout_is_enforced():
    r = check("while True:\n    pass\n", timeout_s=1.0)
    assert r["timed_out"] and not r["mandatory_passed"]


def test_missing_function_fails():
    r = check("def other():\n    return 1\n")
    assert not r["mandatory_passed"] and "not found" in r["cases"][0]["detail"]


def test_no_tests_means_never_verified():
    r = run_code_checks.invoke({"code": "x = 1\n"})
    assert r["mandatory_passed"] and not r["verified"]


def test_sandbox_blocks_file_and_import_access():
    code = "def f():\n    return open('x.txt').read()\n"
    r = run_code_checks.invoke({"code": code, "function_name": "f",
                                "tests": [{"name": "t", "args": [], "expect": {"returns": 1}}]})
    assert not r["mandatory_passed"] and "NameError" in r["cases"][0]["detail"]
    r = run_code_checks.invoke({"code": "import socket\n", "function_name": "f",
                                "tests": [{"name": "t", "args": [], "expect": {"returns": 1}}]})
    assert "blocked by the sandbox" in r["load_error"]


def test_multi_issue_sample_baseline_fails():
    r = check(MULTI_ISSUE.code, MULTI_ISSUE)
    assert not r["mandatory_passed"] and r["tests_passed"] == 2
