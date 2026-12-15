"""Every test runs offline, away from the developer's own settings, and against a clock.

Freefall drives a real Mac and talks to paid model providers, so a test that
slips its fakes must fail here, not move the mouse or spend a key:

- Home and environment. `$HOME` is a throwaway directory and every FREEFALL_*
  variable and API key is removed before `freefall` is imported, so no test
  reads the developer's config, keys or `~/.freefall`. A test that needs a key
  sets a made-up one with `monkeypatch.setenv`.
- Network. Only unix sockets and loopback connect. Proxy variables are
  removed as well: a local proxy is a loopback address that leads anywhere.
- Time. A test that runs longer than its limit fails instead of hanging the
  suite. Stop and cancel paths are where a deadlock would hide.
"""
import atexit
import os
import shutil
import signal
import socket
import tempfile
import threading

import pytest

# Before any `import freefall`: config paths and the data directory are read from $HOME at import.
_HOME = tempfile.mkdtemp(prefix="freefall-tests-home-")
atexit.register(shutil.rmtree, _HOME, ignore_errors=True)
os.environ["HOME"] = _HOME
os.environ.pop("XDG_CONFIG_HOME", None)
for _name in list(os.environ):
    if (
        _name.startswith("FREEFALL_")
        or _name.endswith(("_API_KEY", "_BASE_URL"))
        or _name.lower() in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    ):
        del os.environ[_name]

LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_connect, _connect_ex = socket.socket.connect, socket.socket.connect_ex


def _offline(sock: socket.socket, address) -> None:
    if sock.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in LOOPBACK:
        raise RuntimeError(f"a test tried to connect to {address[0]}:{address[1]}; tests run offline with fakes")


def _guarded_connect(self, address, *args):
    _offline(self, address)
    return _connect(self, address, *args)


def _guarded_connect_ex(self, address, *args):
    _offline(self, address)
    return _connect_ex(self, address, *args)


socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]

DEFAULT_TIME_LIMIT_S = 30.0


def pytest_configure(config):
    config.addinivalue_line("markers", "time_limit(seconds): fail the test if it runs longer than this (default 30)")


@pytest.fixture(autouse=True)
def time_limit(request):
    marker = request.node.get_closest_marker("time_limit")
    limit = float(marker.args[0]) if marker else DEFAULT_TIME_LIMIT_S
    if not hasattr(signal, "SIGALRM") or threading.current_thread() is not threading.main_thread():
        yield
        return

    def expired(signum, frame):
        raise TimeoutError(f"{request.node.nodeid} ran longer than {limit:g} s")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, limit)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
