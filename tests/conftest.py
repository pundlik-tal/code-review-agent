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


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Hard guarantee: any attempt to open a real network connection (even to localhost) fails the test.

    The one exception is `socket.socketpair()`, which on Windows is emulated with a loopback connect
    inside the stdlib `socket` module; asyncio/TestClient need it and it never leaves the process.
    """
    import socket
    import sys

    def blocked_connect(self, *args, **kwargs):
        if sys._getframe(1).f_globals.get("__name__") == "socket":  # stdlib socketpair emulation
            return real_connect(self, *args, **kwargs)
        raise AssertionError("test attempted a real network connection")

    def blocked_create_connection(*args, **kwargs):
        raise AssertionError("test attempted a real network connection")

    real_connect = socket.socket.connect
    monkeypatch.setattr(socket.socket, "connect", blocked_connect)
    monkeypatch.setattr(socket, "create_connection", blocked_create_connection)
