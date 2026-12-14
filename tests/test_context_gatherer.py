"""The ReAct step that looks up related code before a review. All fakes, no network."""
import pytest

from app.github.client import GitHubRateLimited
from app.github.url import PRRef
from app.graph.pr_workflow import run_pr_review
from app.llm import LLMError
from app.report import format_report
from app.schemas.pr_review import ContextAction
from app.tools.context_gatherer import (
    MAX_FETCHED_FILES, MAX_OBSERVATION_CHARS, MAX_TOOL_CALLS, RepoTools, ToolError, gather,
)
from tests.helpers import (
    PR_URL, FakeGitHub, FakeLLM, evaluation, make_settings, pr_finding, review_pass, verification,
)

CALLER = "from app.pay import charge\n\n\ndef checkout(cart):\n    return charge(cart.total)\n"
CALL_LINE = "app/orders.py:5: return charge(cart.total)"


def act(action, argument="", thought="t"):
    return ContextAction(thought=thought, action=action, argument=argument)


def repo_github(**kw):
    return FakeGitHub(repo={"app/orders.py": CALLER, ".env": "KEY=1"}, **kw)


def repo_tools(github):
    return RepoTools(github, PRRef("acme", "shop", 7), "abc123", "app/pay.py")


def review(llm, github, **settings):
    return run_pr_review(PR_URL, make_settings(gather_context=True, **settings), llm, github)


def context_node(state):
    return next(e for e in state["trace"] if e["node"] == "gather_context")


def llm_with(*actions, **overrides):
    script = dict(context=list(actions), review=[review_pass(pr_finding())],
                  verify=[verification((0, "confirmed"))], evaluate=[evaluation()])
    script.update(overrides)
    return FakeLLM(**script)


def test_callers_found_by_the_model_reach_every_review_prompt():
    prompts = {}

    def capture(name, reply):
        return [lambda message: prompts.setdefault(name, message) and reply]

    llm = llm_with(act("search_callers", "charge", "the signature changed"), act("finish", thought="seen enough"),
                   review=capture("review", review_pass(pr_finding())),
                   verify=capture("verify", verification((0, "confirmed"))),
                   evaluate=capture("evaluate", evaluation()))
    state = review(llm, repo_github())

    assert llm.calls == ["context", "context", "review", "verify", "evaluate"]
    assert state["final_response"]["completion_status"] == "completed"
    for name in ("review", "verify", "evaluate"):
        assert CALL_LINE in prompts[name].split("<related_context>")[1]
    assert context_node(state)["detail"] == (
        "1 tool call(s):\n  search_callers(charge) - the signature changed\n  finish - seen enough")
    assert f"Context gathering: {context_node(state)['detail']}" in format_report(state["final_response"])
    assert [t["tool"] for t in state["tool_log"] if t["node"] == "gather_context"] == ["search_callers"]


def test_off_by_default():
    llm = llm_with()
    github = repo_github()
    state = run_pr_review(PR_URL, make_settings(), llm, github)
    assert llm.calls == ["review", "verify", "evaluate"]
    assert "list_files" not in github.calls
    assert all(e["node"] != "gather_context" for e in state["trace"])


def test_model_that_never_finishes_is_stopped_at_the_call_limit():
    llm = llm_with(act("search_callers", "charge"))  # the last item repeats
    state = review(llm, repo_github())
    assert llm.calls.count("context") == MAX_TOOL_CALLS
    assert state["final_response"]["completion_status"] == "completed"


def test_context_is_gathered_once_even_with_two_review_passes():
    llm = llm_with(act("finish"),
                   review=[review_pass(pr_finding()), review_pass()],
                   evaluate=[evaluation(needs_another_pass=True, gaps=["errors"]), evaluation()])
    state = review(llm, repo_github())
    assert llm.calls.count("review") == 2 and llm.calls.count("context") == 1
    assert state["final_response"]["completion_status"] == "completed"


@pytest.mark.parametrize("path", ["../.env", ".env", "app/missing.py", "/etc/passwd", "app/pay.py"])
def test_read_file_only_fetches_other_python_files_in_the_repository(path):
    github = repo_github()
    with pytest.raises(ToolError):
        repo_tools(github).read_file(path)
    assert github.fetched == []


def test_a_bad_request_is_shown_to_the_model_but_not_to_the_reviewer():
    messages = []

    def then_finish(message):
        messages.append(message)
        return act("finish")

    llm = FakeLLM(context=[act("read_file", "../.env"), then_finish])
    found = gather(llm, repo_tools(repo_github()), "task")
    assert "ERROR: no Python file" in messages[0]
    assert found.context == "" and found.calls == [("read_file", "../.env", False, "t")]


def test_search_stays_within_the_file_budget_and_says_how_much_it_searched():
    github = FakeGitHub(repo={f"lib/m{i:02}.py": "x = 1\n" for i in range(50)})
    result = repo_tools(github).search_callers("charge")
    assert len(github.fetched) == MAX_FETCHED_FILES
    assert f"searched {MAX_FETCHED_FILES} of 51 Python files" in result


def test_long_results_are_truncated():
    github = FakeGitHub(repo={"app/big.py": "x = 1\n" * 5000})
    llm = FakeLLM(context=[act("read_file", "app/big.py"), act("finish")])
    found = gather(llm, repo_tools(github), "task")
    assert found.context.endswith("[truncated]")
    assert len(found.context) < MAX_OBSERVATION_CHARS + 100


def test_secrets_in_related_files_are_redacted():
    token = "ghp_" + "a" * 36
    github = FakeGitHub(repo={"app/keys.py": f'TOKEN = "{token}"\n'})
    result = repo_tools(github).read_file("app/keys.py")
    assert token not in result and "[REDACTED]" in result


def test_llm_failure_while_gathering_does_not_fail_the_review():
    state = review(llm_with(LLMError("boom")), repo_github())
    assert state["final_response"]["completion_status"] == "completed"
    assert "stopped early: boom" in context_node(state)["detail"]


def test_rate_limit_while_gathering_does_not_fail_the_review():
    class Limited(FakeGitHub):
        def list_files(self, ref, sha):
            raise GitHubRateLimited("rate limit")

    state = review(llm_with(act("search_callers", "charge")), Limited())
    assert state["final_response"]["completion_status"] == "completed"
    assert "stopped early: rate limit" in context_node(state)["detail"]


def test_each_react_step_is_logged_with_the_models_thought(caplog):
    llm = FakeLLM(context=[act("search_callers", "charge", "signature changed"), act("finish", thought="enough")])
    with caplog.at_level("INFO", logger="app.tools.context_gatherer"):
        gather(llm, repo_tools(repo_github()), "task")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "thought: signature changed" in text
    assert "action: search_callers(charge) -> ok" in text
    assert "thought: enough" in text and "action: finish" in text
