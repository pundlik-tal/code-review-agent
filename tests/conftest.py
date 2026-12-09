import pytest

from tests.helpers import make_settings


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Default: no real credentials, no tracing, so nothing can reach the network."""
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY",
                "LANGSMITH_API_KEY", "LLM_PROVIDER", "LLM_MODEL", "OPENAI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")


def _reset_langsmith_state():
    """LangSmith caches a global client and env lookups; never let one test's config leak."""
    from langsmith import run_trees, utils

    run_trees._CLIENT = None
    utils.get_env_var.cache_clear()


@pytest.fixture(autouse=True)
def _isolated_langsmith(_isolated_env):
    _reset_langsmith_state()
    yield
    _reset_langsmith_state()


@pytest.fixture
def settings():
    return make_settings()
