import pytest
from langchain_core.runnables import RunnableLambda
from pydantic import ValidationError

import app.graph.workflow as workflow
from app.config import ConfigError, load_settings
from app.graph.workflow import build_graph, run_agent
from app.llm import LLMError, LangChainStructuredLLM
from app.report import format_report
from app.samples import AVERAGE
from app.schemas.review import ReviewResult
from tests.helpers import (
    GOOD_AVG, FakeLLM, evaluation, finding, fix, make_settings, review,
)


def run(llm, settings, sample=AVERAGE, **kw):
    return run_agent(sample.code, settings, llm, function_name=sample.function_name,
                     test_cases=sample.tests, **kw)


def happy_llm():
    return FakeLLM(review=[review(finding("F1"))], fix=[fix(GOOD_AVG, ["F1"])],
                   evaluate=[evaluation(100, resolved=("F1",))])


def test_graph_compiles_with_all_nodes(settings):
    nodes = set(build_graph(happy_llm(), settings).get_graph().nodes)
    assert {"analyze_code", "review_code", "generate_fix", "validate_code",
            "evaluate_fix", "route_decision", "finalize"} <= nodes


def test_happy_path_single_iteration(settings):
    llm = happy_llm()
    state = run(llm, settings)
    final = state["final_response"]
    assert llm.calls == ["review", "fix", "evaluate"]
    assert final["completion_status"] == "accepted" and final["verified_fix"]
    assert final["best_validated_code"] == GOOD_AVG
    assert state["original_code"] == AVERAGE.code == final["original_code"]
    assert [i["id"] for i in final["issues_resolved"]] == ["F1"] and final["issues_remaining"] == []
    assert final["tests_verified"] == {"passed": 4, "total": 4}
    tools = [t["tool"] for t in state["tool_log"]]
    assert tools == ["analyze_python_code", "run_code_checks", "compare_code_versions",
                     "run_code_checks", "analyze_python_code"]
    assert {"analyze_code", "evaluate_fix"} <= set(final["metrics"]["node_latency_ms"])
    assert "finalize" in state["metrics"]["node_latency_ms"]
    assert "BEST VALIDATED CODE" in format_report(final)


def test_baseline_failure_visible_to_reviewer(settings):
    seen = {}
    def capture(msg):
        seen["msg"] = msg
        return review(finding("F1"))
    llm = FakeLLM(review=[capture], fix=[fix(GOOD_AVG)], evaluate=[evaluation(100, resolved=("F1",))])
    run(llm, settings)
    assert "ZeroDivisionError" in seen["msg"]  # baseline test failure is ground truth for the LLM


def test_syntax_error_skips_llm_and_loop(settings):
    llm = FakeLLM()
    state = run_agent("def f(:\n", settings, llm)
    final = state["final_response"]
    assert llm.calls == [] and state["iteration"] == 0
    assert final["completion_status"] == "invalid_input" and not final["verified_fix"]
    assert final["syntax_error"]["lineno"] == 1
    assert "syntax error" in format_report(final).lower()


def test_valid_code_without_findings_makes_no_fix_call(settings):
    llm = FakeLLM(review=[review(score=98)], fix=[], evaluate=[evaluation(97)])
    state = run(llm, settings, sample=type(AVERAGE)(GOOD_AVG, "calculate_average", AVERAGE.tests))
    assert llm.calls == ["review", "evaluate"]
    assert state["final_response"]["completion_status"] == "accepted"
    assert state["final_response"]["best_validated_code"] == GOOD_AVG


def test_no_candidate_passing_validation_is_never_called_verified(settings):
    llm = FakeLLM(review=[review(finding("F1"))],
                  fix=[fix(AVERAGE.code)],  # "fix" that changes nothing
                  evaluate=[evaluation(100, resolved=("F1",))])
    final = run(llm, settings)["final_response"]
    assert not final["verified_fix"] and final["best_validated_code"] is None
    assert final["completion_status"] != "accepted"
    assert "NO candidate is verified" in format_report(final)


# ---- structured-output and timeout handling -------------------------------------
class FakeChat:
    """Stands in for ChatOpenAI: with_structured_output(...) returns a runnable."""
    def __init__(self, fn):
        self.fn, self.calls = fn, 0

    def with_structured_output(self, schema, **kw):
        def call(_messages):
            self.calls += 1
            return self.fn()
        return RunnableLambda(call)


def invalid_review_output():
    try:
        ReviewResult.model_validate({"overall_score": 500})
    except ValidationError as exc:
        return {"raw": None, "parsed": None, "parsing_error": exc}


def test_invalid_structured_response_is_retried_then_raises(settings):
    chat = FakeChat(invalid_review_output)
    llm = LangChainStructuredLLM(settings, chat_model=chat)
    with pytest.raises(LLMError, match="invalid structured output"):
        llm.invoke(purpose="review", schema=ReviewResult, system_prompt="s", user_message="u")
    assert chat.calls == 2 and llm.retries == 1


def test_out_of_range_score_rejected():
    with pytest.raises(ValidationError):
        review(score=150)


def test_llm_timeout_is_retried_then_raises(settings):
    def boom():
        raise TimeoutError("timed out")
    chat = FakeChat(boom)
    llm = LangChainStructuredLLM(settings, chat_model=chat)
    with pytest.raises(LLMError, match="call failed"):
        llm.invoke(purpose="review", schema=ReviewResult, system_prompt="s", user_message="u")
    assert chat.calls == 2


def test_valid_structured_response_records_usage(settings):
    class Raw:
        usage_metadata = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    chat = FakeChat(lambda: {"raw": Raw(), "parsed": review(finding("F1")), "parsing_error": None})
    llm = LangChainStructuredLLM(settings, chat_model=chat)
    out = llm.invoke(purpose="review", schema=ReviewResult, system_prompt="s", user_message="u")
    assert out.findings[0].id == "F1" and llm.usage["total_tokens"] == 15


@pytest.mark.parametrize("stage", ["review", "fix", "evaluate"])
def test_llm_failure_ends_run_cleanly_without_false_success(settings, stage):
    script = dict(review=[review(finding("F1"))], fix=[fix(GOOD_AVG)],
                  evaluate=[evaluation(100, resolved=("F1",))])
    script[stage] = [LLMError(f"{stage} boom")]
    state = run(FakeLLM(**script), settings)
    final = state["final_response"]
    assert final["completion_status"] == "error" and "boom" in final["error"]
    assert not final["verified_fix"] and final["best_validated_code"] is None
    assert state["original_code"] == AVERAGE.code


def test_recursion_limit_is_an_extra_backstop(settings, monkeypatch):
    monkeypatch.setattr(workflow, "recursion_limit", lambda n: 4)
    state = run(happy_llm(), settings)
    assert state["final_response"]["completion_status"] == "error"
    assert "recursion limit" in state["final_response"]["error"]


# ---- LangSmith ---------------------------------------------------------------------
def test_tracing_disabled_works(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    state = run(happy_llm(), make_settings(langsmith_tracing=False))
    assert state["final_response"]["completion_status"] == "accepted"


def test_tracing_unavailable_does_not_break_agent(monkeypatch):
    from langsmith import run_trees
    from app.config import configure_tracing
    # configure_tracing writes os.environ directly, so register every key with monkeypatch
    # first; that way teardown restores them and nothing leaks into later tests.
    for key in ("LANGSMITH_TRACING", "LANGSMITH_API_KEY", "LANGSMITH_PROJECT"):
        monkeypatch.setenv(key, "x")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "http://127.0.0.1:9")  # nothing listens here
    s = make_settings(langsmith_tracing=True, langsmith_api_key="fake-key")
    configure_tracing(s)
    state = run(happy_llm(), s)
    assert state["final_response"]["completion_status"] == "accepted"
    client = run_trees._CLIENT  # prove traces were really attempted, and only at the dead port
    assert client is not None and client.api_url == "http://127.0.0.1:9"
    client.flush()


# ---- config ------------------------------------------------------------------------
def test_missing_llm_key_gives_clear_error():
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        load_settings({})


def test_tracing_without_langsmith_key_is_disabled():
    s = load_settings({"OPENAI_API_KEY": "k", "LANGSMITH_TRACING": "true"})
    assert s.langsmith_tracing is False and s.llm_model == "gpt-4o-mini"
