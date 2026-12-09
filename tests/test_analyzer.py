from app.samples import AVERAGE, MULTI_ISSUE
from app.tools.code_analyzer import analyze_python_code
from app.tools.code_comparator import compare_code_versions


def analyze(code):
    return analyze_python_code.invoke({"code": code})


def test_valid_code_structure():
    r = analyze('class A:\n    def m(self): pass\n\ndef f(a, b=1):\n    """doc"""\n    return a\n')
    assert r["syntax_ok"] and r["syntax_error"] is None
    assert [f["name"] for f in r["functions"]] == ["m", "f"]
    assert r["classes"][0]["name"] == "A" and r["classes"][0]["methods"] == ["m"]
    assert r["security_flags"] == []


def test_syntax_error_reported_clearly():
    r = analyze("def broken(:\n    pass\n")
    assert not r["syntax_ok"]
    assert r["syntax_error"]["lineno"] == 1 and r["syntax_error"]["message"]
    assert r["functions"] == []


def test_division_sample_parses_without_flags():
    r = analyze(AVERAGE.code)
    assert r["syntax_ok"] and r["functions"][0]["name"] == "calculate_average"
    assert r["security_flags"] == []


def test_multiple_issues_detected():
    r = analyze(MULTI_ISSUE.code)
    assert r["functions"][0]["mutable_default_args"] is True
    assert [f["call"] for f in r["security_flags"]] == ["eval"]
    assert r["security_flags"][0]["severity"] == "critical"


def test_compare_versions():
    r = compare_code_versions.invoke({"original": AVERAGE.code, "modified": AVERAGE.code + "\n"})
    assert r["changed"] is False  # whitespace-only
    r = compare_code_versions.invoke({"original": AVERAGE.code,
                                      "modified": AVERAGE.code.replace("return total", "return 0 if not numbers else total")})
    assert r["changed"] and r["functions_modified"] == ["calculate_average"] and r["lines_added"] == 1
