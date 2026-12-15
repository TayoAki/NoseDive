"""The guards in conftest.py hold: tests are offline, away from the developer's settings, and timed."""
import asyncio
import os
import socket
import time
from pathlib import Path

import pytest

import freefall.config as config


def test_no_test_can_reach_the_network():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(RuntimeError, match="tests run offline"):
            sock.connect(("203.0.113.7", 443))  # TEST-NET-3: never a real host
        with pytest.raises(RuntimeError, match="tests run offline"):
            sock.connect_ex(("203.0.113.7", 443))

    async def through_asyncio():
        await asyncio.open_connection("203.0.113.7", 443)

    with pytest.raises(RuntimeError, match="tests run offline"):
        asyncio.run(through_asyncio())


def test_loopback_still_connects():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.socket() as client:
            client.connect(server.getsockname())


def test_no_proxy_keys_or_freefall_settings_leak_in_from_the_shell():
    leaked = [
        name for name in os.environ
        if name.startswith("FREEFALL_") or name.endswith("_API_KEY") or name.lower() in ("http_proxy", "https_proxy", "all_proxy")
    ]
    assert leaked == []
    cfg = config.load_config()
    assert all(cfg.api_key(vendor) is None for vendor in cfg.key_envs)


def test_home_is_a_throwaway_directory():
    home = Path.home()
    assert "freefall-tests-home-" in home.name
    assert Path(config.Config().data_dir).parent == home
    assert all(home in path.parents for path in config.CONFIG_PATHS)


@pytest.mark.time_limit(0.2)
def test_a_test_that_hangs_is_stopped():
    with pytest.raises(TimeoutError, match="ran longer than 0.2 s"):
        time.sleep(5)
