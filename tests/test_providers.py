import builtins

import pytest

from app.config import ConfigError, load_settings
from app.llm import LangChainStructuredLLM
from app.providers import PROVIDERS, build_chat_model, resolve_provider
from langchain_core.runnables import RunnableLambda
from app.schemas.pr_review import ReviewPass
from tests.helpers import make_settings, pr_finding, review_pass


class FakeChat:
    """Stands in for a chat model: with_structured_output(...) returns a runnable."""
    def __init__(self, fn):
        self.fn, self.calls = fn, 0

    def with_structured_output(self, schema, **kw):
        def call(_messages):
            self.calls += 1
            return self.fn()
        return RunnableLambda(call)


@pytest.mark.parametrize("alias,canonical", [("ChatGPT", "openai"), ("claude", "anthropic"),
                                              ("Gemini", "google"), ("anthropic", "anthropic"),
                                              ("mistralai", "mistral"), ("open-router", "openrouter")])
def test_aliases_resolve(alias, canonical):
    assert resolve_provider(alias).name == canonical


def test_unknown_provider_lists_supported_ones():
    with pytest.raises(ConfigError, match="Supported: .*anthropic.*openai"):
        load_settings({"LLM_PROVIDER": "skynet"})


@pytest.mark.parametrize("name,key_env", [("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY"),
                                           ("gemini", "GOOGLE_API_KEY"), ("mistral", "MISTRAL_API_KEY"),
                                           ("openrouter", "OPENROUTER_API_KEY")])
def test_missing_key_names_the_selected_providers_variable(name, key_env):
    # a key for a *different* provider must not satisfy the check
    other = {"OPENAI_API_KEY": "x"} if name != "openai" else {"ANTHROPIC_API_KEY": "x"}
    with pytest.raises(ConfigError, match=key_env):
        load_settings({"LLM_PROVIDER": name, **other})


def test_ollama_needs_no_key():
    s = load_settings({"LLM_PROVIDER": "ollama"})
    assert s.llm_provider == "ollama" and s.llm_api_key == "" and s.llm_model == "llama3.1"


def test_selected_provider_key_and_model_are_used():
    s = load_settings({"LLM_PROVIDER": "claude", "ANTHROPIC_API_KEY": "k", "LLM_MODEL": "my-model",
                       "OPENAI_API_KEY": "other"})
    assert (s.llm_provider, s.llm_api_key, s.llm_model) == ("anthropic", "k", "my-model")


def test_model_precedence_and_legacy_openai_model():
    env = {"OPENAI_API_KEY": "k", "OPENAI_MODEL": "legacy"}
    assert load_settings(env).llm_model == "legacy"
    assert load_settings({**env, "LLM_MODEL": "new"}).llm_model == "new"
    assert load_settings({"OPENAI_API_KEY": "k"}).llm_model == PROVIDERS["openai"].default_model
    # OPENAI_MODEL must not leak into another provider
    s = load_settings({"LLM_PROVIDER": "google", "GOOGLE_API_KEY": "k", "OPENAI_MODEL": "gpt-x"})
    assert s.llm_model == PROVIDERS["google"].default_model


@pytest.mark.parametrize("name", sorted(PROVIDERS))
def test_every_provider_builds_a_chat_model_without_network(name):
    spec = PROVIDERS[name]
    pytest.importorskip(spec.module)
    model = build_chat_model(name, spec.default_model, "fake-key" if spec.key_env else None, 30)
    assert type(model).__name__ == spec.class_name
    model.with_structured_output(ReviewPass, include_raw=True, **spec.structured_kwargs)


def test_missing_provider_package_gives_install_hint(monkeypatch):
    real = __import__("importlib").import_module

    def fake_import(name, *a, **k):
        if name == "langchain_anthropic":
            raise ImportError("nope")
        return real(name, *a, **k)

    monkeypatch.setattr("app.providers.importlib.import_module", fake_import)
    with pytest.raises(ImportError, match="pip install langchain-anthropic"):
        build_chat_model("anthropic", "m", "k", 10)


@pytest.mark.parametrize("name,expected", [("openai", {"method": "function_calling"}),
                                            ("anthropic", {"method": "json_schema"}), ("google", {})])
def test_client_passes_provider_specific_structured_output_kwargs(name, expected):
    seen = {}

    class Chat(FakeChat):
        def with_structured_output(self, schema, **kw):
            seen.update(kw)
            return super().with_structured_output(schema, **kw)

    chat = Chat(lambda: {"raw": None, "parsed": review_pass(pr_finding()), "parsing_error": None})
    llm = LangChainStructuredLLM(make_settings(llm_provider=name), chat_model=chat)
    llm.invoke(purpose="review", schema=ReviewPass, system_prompt="s", user_message="u")
    assert seen == {"include_raw": True, **expected}


def test_client_builds_the_selected_providers_model(monkeypatch):
    built = {}

    def fake_build(provider, model, key, timeout, **extra):
        built.update(provider=provider, model=model, key=key, timeout=timeout, **extra)
        return FakeChat(lambda: None)

    monkeypatch.setattr("app.llm.build_chat_model", fake_build)
    LangChainStructuredLLM(make_settings(llm_provider="google", llm_model="g", llm_api_key="k"))
    assert built == {"provider": "google", "model": "g", "key": "k", "timeout": 60.0, "thinking": "", "effort": ""}


def test_thinking_and_effort_are_off_by_default_and_reach_the_anthropic_model():
    pytest.importorskip("langchain_anthropic")
    plain = build_chat_model("anthropic", "claude-sonnet-5-5", "k", 30)
    assert plain.thinking is None
    model = build_chat_model("anthropic", "claude-sonnet-5-5", "k", 30, thinking="summarized", effort="medium")
    assert model.thinking == {"type": "adaptive", "display": "summarized"}
    payload = model._get_request_payload([("user", "hi")])
    assert payload["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert payload["output_config"]["effort"] == "medium"


@pytest.mark.parametrize("env", [
    {"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "k", "LLM_THINKING": "summarized"},
    {"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "k", "LLM_EFFORT": "low"},
    {"LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "k", "LLM_EFFORT": "extreme"},
    {"LLM_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "k", "LLM_THINKING": "on"},
])
def test_bad_thinking_settings_are_rejected(env):
    with pytest.raises(ConfigError):
        load_settings(env)


def test_thinking_settings_are_read_for_anthropic():
    s = load_settings({"LLM_PROVIDER": "claude", "ANTHROPIC_API_KEY": "k",
                       "LLM_THINKING": "Summarized", "LLM_EFFORT": "HIGH"})
    assert (s.llm_thinking, s.llm_effort) == ("summarized", "high")
    assert load_settings({"ANTHROPIC_API_KEY": "k", "LLM_PROVIDER": "anthropic"}).llm_thinking == ""


def test_thinking_summaries_are_logged_per_call(caplog):
    from langchain_core.messages import AIMessage
    raw = AIMessage(content=[{"type": "thinking", "thinking": "the signature\nchanged"},
                             {"type": "text", "text": "{}"}])
    chat = FakeChat(lambda: {"raw": raw, "parsed": review_pass(pr_finding()), "parsing_error": None})
    llm = LangChainStructuredLLM(make_settings(), chat_model=chat)
    with caplog.at_level("INFO", logger="app.llm"):
        llm.invoke(purpose="review", schema=ReviewPass, system_prompt="s", user_message="u")
    assert "LLM review thinking: the signature changed" in caplog.text
