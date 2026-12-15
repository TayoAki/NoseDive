"""The app-to-brain link: each side proves it holds this user's link token before anything else passes."""
import asyncio
import hashlib
import hmac
import json
import os
import stat
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosed

from freefall.config import Config
from freefall.server import Hub
from freefall.server.link import PROTOCOL, TOKEN_ENV, load_token, new_nonce, proof, valid_nonce

from wire import frame, send, until

CONTRACT = json.loads((Path(__file__).parent.parent / "contract" / "link.json").read_text(encoding="utf-8"))
TOKEN = "5f" * 32


@asynccontextmanager
async def brain(token=TOKEN):
    hub = Hub(Config(provider="fake", decider="local", stt="fake:search"), token=token)
    with TemporaryDirectory(dir="/tmp") as tmp:
        async with unix_serve(hub.websocket, tmp + "/ws"), unix_connect(tmp + "/ws", uri="ws://localhost/v1/session") as ws:
            yield ws, hub


async def closed_with(ws):
    """Wait for the brain to close the connection; return its reason."""
    async with asyncio.timeout(3):
        try:
            while True:
                await ws.recv()
        except ConnectionClosed:
            return ws.close_code, ws.close_reason


async def create(ws, nonce, **extra):
    await send(ws, "session.create", protocol=PROTOCOL, mode="dry-run", modes=["dry-run"], auth={"nonce": nonce}, **extra)
    return await until(ws, "session.created")


def test_both_sides_prove_they_hold_the_token_and_then_the_session_runs():
    async def run():
        async with brain() as (ws, hub):
            mine = new_nonce()
            created = await create(ws, mine)
            theirs = created["auth"]["nonce"]
            # The client can check the brain: only a holder of the token computes this.
            assert valid_nonce(theirs) and theirs != mine
            assert created["auth"]["proof"] == proof(TOKEN, "brain", mine, theirs)
            assert created["protocol"] == PROTOCOL
            assert hub.sessions == set()  # nothing to drive until the client has answered
            await send(ws, "session.auth", proof=proof(TOKEN, "client", mine, theirs))
            await until(ws, "computer.label.updated", label="Listening")
            assert len(hub.sessions) == 1
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            assert await next(iter(hub.sessions)).ring.wait_first() is not None

    asyncio.run(run())


@pytest.mark.parametrize("answer", [
    "nothing: a frame is sent at once",
    "a proof made with another token",
    "the brain's own proof sent back",
    "another kind of event",
    "not JSON",
])
def test_a_client_that_cannot_prove_it_holds_the_token_gets_nothing(answer):
    async def run():
        async with brain() as (ws, hub):
            mine = new_nonce()
            created = await create(ws, mine)
            theirs = created["auth"]["nonce"]
            if answer.startswith("nothing"):
                await ws.send(frame())
            elif answer.startswith("a proof made"):
                await send(ws, "session.auth", proof=proof("0" * 64, "client", mine, theirs))
            elif answer.startswith("the brain's own"):
                await send(ws, "session.auth", proof=created["auth"]["proof"])
            elif answer.startswith("another kind"):
                await send(ws, "input.text.append", text="open the mail app", proof=proof(TOKEN, "client", mine, theirs))
            else:
                await ws.send("][")
            assert await closed_with(ws) == (1008, "link authentication failed")
            assert hub.sessions == set()

    asyncio.run(run())


def test_a_client_that_never_answers_is_dropped():
    async def run():
        async with brain() as (ws, hub):
            hub.link_timeout_s = 0.2
            await create(ws, new_nonce())
            assert await closed_with(ws) == (1008, "link authentication timed out")
            assert hub.sessions == set()

    asyncio.run(run())


@pytest.mark.parametrize("auth", [None, {}, {"nonce": "short"}, {"nonce": "G" * 32}, "0" * 32, {"nonce": 5}])
def test_a_client_that_does_not_start_the_exchange_is_refused(auth):
    async def run():
        async with brain() as (ws, hub):
            extra = {} if auth is None else {"auth": auth}
            await send(ws, "session.create", protocol=PROTOCOL, mode="dry-run", modes=["dry-run"], **extra)
            assert await closed_with(ws) == (1008, "link authentication required")
            assert hub.sessions == set()

    asyncio.run(run())


@pytest.mark.parametrize("protocol", [None, 1, 3, "2"])
def test_an_app_from_another_version_is_told_so(protocol):
    async def run():
        async with brain() as (ws, hub):
            extra = {} if protocol is None else {"protocol": protocol}
            await send(ws, "session.create", mode="dry-run", modes=["dry-run"], auth={"nonce": new_nonce()}, **extra)
            code, reason = await closed_with(ws)
            assert code == 1008 and reason.startswith(f"protocol {PROTOCOL} expected")

    asyncio.run(run())


def test_a_recorded_exchange_cannot_be_replayed():
    """Each connection gets a fresh nonce from the brain, so yesterday's proof is wrong today."""
    async def run():
        mine = new_nonce()
        async with brain() as (ws, _):
            first = await create(ws, mine)
            recorded = proof(TOKEN, "client", mine, first["auth"]["nonce"])
        async with brain() as (ws, hub):
            second = await create(ws, mine)  # the attacker reuses the client nonce it saw
            assert second["auth"]["nonce"] != first["auth"]["nonce"]
            await send(ws, "session.auth", proof=recorded)
            assert await closed_with(ws) == (1008, "link authentication failed")

    asyncio.run(run())


def test_a_listener_without_the_token_cannot_produce_the_brains_proof():
    mine, theirs = new_nonce(), new_nonce()
    real = proof(TOKEN, "brain", mine, theirs)
    assert real != proof("0" * 64, "brain", mine, theirs)        # another token
    assert real != proof(TOKEN, "client", mine, theirs)           # the client's proof sent back
    assert real != proof(TOKEN, "brain", new_nonce(), theirs)     # an answer to someone else's nonce
    assert real != proof(TOKEN, "brain", theirs, mine)            # nonces swapped


def test_the_token_file_is_private_and_reused(tmp_path, monkeypatch):
    home = tmp_path / "data"
    token = load_token(home)
    path = home / "link-token"
    assert len(token) == 64 and int(token, 16) >= 0
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(home.stat().st_mode) == 0o700
    assert load_token(home) == token  # the app and the brain read the same one
    path.chmod(0o644)
    assert load_token(home) == token and stat.S_IMODE(path.stat().st_mode) == 0o600  # tightened, like the directory
    path.write_text("too short\n")
    with pytest.raises(ValueError, match="damaged"):
        load_token(home)

    monkeypatch.setenv(TOKEN_ENV, "x" * 40)
    assert load_token(tmp_path / "unused") == "x" * 40 and not (tmp_path / "unused").exists()
    monkeypatch.setenv(TOKEN_ENV, "short")
    with pytest.raises(ValueError, match="at least 32"):
        load_token(home)


def test_serve_always_has_a_token(monkeypatch):
    """`freefall serve` is the only way a brain listens on a port, and it never runs without one."""
    from freefall import server

    seen = {}

    class Stop(Exception):
        pass

    def listen(handler, host, port, **kw):
        seen["token"] = handler.__self__.token
        raise Stop

    monkeypatch.setattr(server, "listen", listen)
    with pytest.raises(Stop):
        asyncio.run(server.serve("127.0.0.1", 0, Config()))
    assert seen["token"] == load_token() and len(seen["token"]) == 64
    assert stat.S_IMODE((Path.home() / ".freefall" / "link-token").stat().st_mode) == 0o600


def test_this_side_computes_what_the_contract_says():
    assert CONTRACT["protocol"] == PROTOCOL and CONTRACT["token_env"] == TOKEN_ENV
    for case in CONTRACT["sha256"]:
        assert hashlib.sha256(case["text"].encode()).hexdigest() == case["hex"]
    for case in CONTRACT["hmac_sha256"]:
        assert hmac.new(bytes.fromhex(case["key_hex"]), case["message"].encode(), hashlib.sha256).hexdigest() == case["hex"]
    for case in CONTRACT["proofs"]:
        for role in ("brain", "client"):
            assert proof(case["token"], role, case["client_nonce"], case["server_nonce"]) == case[role]
    assert all(valid_nonce(n) for n in CONTRACT["nonces"]["valid"])
    assert not any(valid_nonce(n) for n in CONTRACT["nonces"]["invalid"])
    assert os.path.basename(CONTRACT["token_file"]) == "link-token"
