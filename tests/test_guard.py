import socket

import pytest


def test_network_guard_is_active_and_blocks_even_localhost():
    """The autouse fixture really patched socket (not just assumed): real connects must fail."""
    with pytest.raises(AssertionError, match="real network connection"):
        socket.create_connection(("127.0.0.1", 9), timeout=1)
    with pytest.raises(AssertionError, match="real network connection"):
        socket.socket().connect(("127.0.0.1", 9))
