"""What the brain's server takes on trust from a client, and what it does not.

Like tests/test_stop_paths.py, each test was chosen by mutation: it fails when
the check it names is removed.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from io import BytesIO
from tempfile import TemporaryDirectory

import pytest
from PIL import Image
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosed

from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide.base import Answer
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.server import Hub
from freefall.server.dispatch import WireGate, WireSink, stale
from freefall.server.link import PROTOCOL
from freefall.server.session import HEADER, Session
from freefall.types import Frame

from wire import ack, client, frame, send, until


def jpeg(color, size=(128, 96)):
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


@asynccontextmanager
async def raw_connection(path="/v1/session"):
    """A socket to a brain before any session exists."""
    hub = Hub(Config(provider="fake", decider="local", stt="fake:search"))
    with TemporaryDirectory(dir="/tmp") as tmp:
        async with unix_serve(hub.websocket, tmp + "/ws"), unix_connect(tmp + "/ws", uri="ws://localhost" + path) as ws:
            yield ws, hub


async def closed_with(ws):
    async with asyncio.timeout(3):
        try:
            while True:
                await ws.recv()
        except ConnectionClosed:
            return ws.close_code, ws.close_reason


# ------------------------------------------------------------ the first message
def test_only_the_session_path_is_served():
    async def run():
        async with raw_connection("/v1/other") as (ws, hub):
            return await closed_with(ws), len(hub.sessions)

    assert asyncio.run(run()) == ((1008, "expected /v1/session"), 0)


def test_the_first_message_must_be_session_create():
    async def run():
        async with raw_connection() as (ws, hub):
            await send(ws, "input.text.append", text="open the mail app", protocol=PROTOCOL, modes=["dry-run"])
            return await closed_with(ws), len(hub.sessions)

    (code, _), sessions = asyncio.run(run())
    assert code == 1008 and sessions == 0


@pytest.mark.parametrize("consent", ["yes", "no", 1, "true"])
def test_drive_consent_must_be_literally_true(consent):
    async def run():
        async with raw_connection() as (ws, hub):
            await send(ws, "session.create", protocol=PROTOCOL, mode="drive", modes=["dry-run", "drive"], drive_consent=consent)
            return await closed_with(ws), len(hub.sessions)

    (code, _), sessions = asyncio.run(run())
    assert code == 1008 and sessions == 0


def test_taking_drive_consent_back_drops_the_session_to_a_dry_run():
    async def run():
        async with client("drive", drive_consent=True) as (ws, s):
            assert s.mode == "drive"
            await send(ws, "client.state", drive_consent=False)
            await until(ws, "computer.label.updated", label="Paused")
            return s.mode, s.consent

    assert asyncio.run(run()) == ("dry-run", False)


# ------------------------------------------------------------------- media
def test_a_frame_over_sixteen_megapixels_is_refused():
    async def run():
        async with client() as (ws, s):
            before = s.ring.seq
            await ws.send(HEADER.pack(1, 0.6, 18) + jpeg("white", (4100, 4100)))
            error = await until(ws, "error")
            return error["code"], s.ring.seq == before

    assert asyncio.run(run()) == ("bad_event", True)


def test_buffered_audio_is_capped_at_two_minutes():
    chunk = HEADER.pack(2, 0.6, 1) + b"\x00" * 900_000  # 18.75 s of 24 kHz PCM16

    async def run():
        async with client() as (ws, s):
            for _ in range(6):
                await ws.send(chunk)
            await send(ws, "media.frame.meta", seq=17, display=7)  # an event after the audio: all six were taken
            await asyncio.sleep(0.2)
            held = len(s.audio)
            await ws.send(chunk)  # the seventh would pass 120 s
            error = await until(ws, "error")
            return held, error["code"], len(s.audio)

    held, code, after = asyncio.run(run())
    assert held == 6 * 900_000 and code == "bad_event" and after == 0


def test_speech_starts_no_task_once_the_frame_guard_has_tripped():
    class Tripped:
        tripped = "another app was on screen"

        def __call__(self, payload):
            return True

    async def run():
        async with client() as (ws, s):
            s.frame_guard = Tripped()
            await ws.send(HEADER.pack(2, 0.6, 1) + b"\x00" * 4800)
            await send(ws, "input.audio.end")
            async with asyncio.timeout(3):
                while s.transcription is None:
                    await asyncio.sleep(0.01)
            await s.transcription
            return s.job, [t.title for t in s.tasks.list()]

    assert asyncio.run(run()) == (None, [])


# ------------------------------------------------------------ confirmations
def test_a_confirmation_nobody_answers_is_a_no(monkeypatch):
    monkeypatch.setattr(WireGate, "confirm_timeout_s", 0.2)

    async def run():
        async with client("background") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["press cmd+q"]))
            asked = await until(ws, "confirm.request")
            sent = []
            async with asyncio.timeout(5):
                while not work.done():
                    try:
                        event = json.loads(await asyncio.wait_for(ws.recv(), 0.1))
                    except TimeoutError:
                        continue
                    if event["type"] == "computer.commands":
                        sent.append(event["data"]["cmds"][0]["line"])
            return asked["summary"], await work, sent

    summary, out, sent = asyncio.run(run())
    assert summary == "press cmd+q" and sent == [] and "denied" in out[0] and "not confirmed" in out[0]


# ------------------------------------------------------------ the wire sink
def session_in(mode, *, consent=False, modes=("dry-run", "background", "drive")):
    s = Session(Config(provider="fake", decider="local"))
    s.local = False  # as if an app were connected; nothing is sent because s.ws is None
    s.mode, s.modes, s.consent = mode, set(modes), consent
    s.ring.push(Frame(jpeg("white"), 128, 96, s.clock.now(), meta={"display": 7}))
    return s


def test_no_command_is_sent_in_a_mode_the_session_may_not_use():
    async def run(session):
        try:
            return await WireSink(session).execute(parse_line("press a"), session.ring.newest())
        finally:
            session.tasks.close()

    with pytest.raises(ValueError, match="drive requires explicit app consent"):
        asyncio.run(run(session_in("drive", consent=False)))
    with pytest.raises(ValueError, match="mode unavailable"):
        asyncio.run(run(session_in("background", modes=("dry-run",))))


def test_a_click_planned_on_an_old_frame_is_stale_when_its_target_has_changed():
    old = Frame(jpeg("white"), 128, 96, 0.0, meta={"display": 7})
    same = Frame(jpeg("white"), 128, 96, 5.0, meta={"display": 7})
    changed = Frame(jpeg("black"), 128, 96, 5.0, meta={"display": 7})
    resized = Frame(jpeg("white", (64, 48)), 64, 48, 5.0, meta={"display": 7})
    click, key = parse_line("click 40 40"), parse_line("press a")
    assert stale(click, old, changed, now=5.0) is True
    assert stale(click, old, resized, now=5.0) is True
    assert stale(click, old, same, now=5.0) is False       # the pixels under the click are the same
    assert stale(click, old, changed, now=1.0) is False    # too recent to be stale
    assert stale(click, old, old, now=5.0) is False
    assert stale(key, old, changed, now=5.0) is False      # only pointer commands have a target

    async def run():
        s = session_in("background")
        first = s.ring.newest()
        s.ring.push(Frame(jpeg("black"), 128, 96, first.t + 5, meta={"display": 7}))
        s.clock.now = lambda: first.t + 5
        try:
            return await WireSink(s).execute(click, first)
        finally:
            s.tasks.close()

    assert asyncio.run(run()).error == "stale_target"


def test_a_direct_line_may_not_carry_a_line_break():
    async def run(line):
        async with client() as (_, s):
            return await s.call("act", lines=[line])

    for line in ('type "first\nsecond"', 'type "a\rb"', "press a\n"):
        with pytest.raises(ValueError, match="invalid command batch"):
            asyncio.run(run(line))


def test_lines_skipped_after_a_failure_start_no_safety_check(monkeypatch):
    """After a stale click the rest of the turn is skipped. A skipped line must not
    show up in the app as a safety check that started and never finished."""
    planner = FakeProvider(script=["click 2 3\npress space\npress tab\n", 'done "new"'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="test")
            started, lines, state = [], [], None
            async with asyncio.timeout(5):
                while state not in ("done", "stopped"):
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.safety.started":
                        started.append(data["cmd_id"])
                    elif kind == "computer.commands":
                        c = data["cmds"][0]
                        lines.append(c["line"])
                        if len(lines) == 1:
                            await ws.send(frame(18, "red"))
                        await ack(ws, c, ok=len(lines) > 1)  # the first click comes back stale
                    elif kind == "task.updated":
                        state = data["state"]
            return started, lines, state

    started, lines, state = asyncio.run(run())
    assert lines == ["click 2 3 left", 'done "new"'] and state == "done"
    assert len(started) == 2  # the click and the done; none for the two skipped lines


def test_a_denied_command_ends_the_task_without_asking_the_planner_again(monkeypatch):
    planner = FakeProvider(script=['type "sudo rm -rf /"\n', 'done "carried on"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="clean up")
            async with asyncio.timeout(5):
                while True:
                    event = json.loads(await ws.recv())
                    if event["type"] == "computer.commands":
                        await ack(ws, event["data"]["cmds"][0])
                    elif event["type"] == "task.updated" and event["data"]["state"] in ("done", "stopped"):
                        return event["data"]["state"]

    assert asyncio.run(run()) == "stopped" and len(planner.calls) == 1


# -------------------------------------------------------- the control channel
def test_mcp_control_refuses_to_guess_between_two_connected_apps():
    async def ask(hub, request):
        with TemporaryDirectory(dir="/tmp") as tmp:
            server = await asyncio.start_unix_server(hub.control, tmp + "/control")
            async with server:
                reader, writer = await asyncio.open_unix_connection(tmp + "/control")
                writer.write(json.dumps(request).encode() + b"\n")
                await writer.drain()
                reply = json.loads(await reader.readline())
                writer.close()
                return reply

    async def run():
        hub = Hub(Config(provider="fake", decider="local"))
        none = await ask(hub, {"method": "status"})
        one, two = Session(hub.cfg), Session(hub.cfg)
        hub.sessions.update({one, two})
        try:
            return none, await ask(hub, {"method": "status"})
        finally:
            one.tasks.close()
            two.tasks.close()

    none, both = asyncio.run(run())
    assert none == {"offline": True}
    assert both == {"error": "connect only one app for MCP control"}


# -------------------------------------------------------------- live `check`
def test_the_live_check_tool_says_no_when_the_checker_does():
    class Says(FakeDecider):
        def __init__(self, p):
            super().__init__()
            self.p = p

        async def decide(self, questions, *, text="", images=(), state=None):
            return [Answer(q.name, q.kind, probability=self.p, backend="test") for q in questions]

    async def run(p):
        s = Session(Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture"),
                    deciders=lambda spec, cfg: Says(p))
        s.ring.push(Frame(jpeg("black", (1280, 831)), 1280, 831, s.clock.now()))
        await s.live_start()
        try:
            return await s.live.tool_check("Is the file saved?")
        finally:
            await s.live_stop()
            s.tasks.close()

    assert asyncio.run(run(0.9))["answer"] == "yes"
    assert asyncio.run(run(0.2)) == {"ok": True, "answer": "no", "probability": 0.2}


# ------------------------------------------------------------------- MCP
@pytest.mark.parametrize("token", ["", "short", "x" * 31, "has a space " + "x" * 32, "tab\t" + "x" * 32, "ünïcode" + "x" * 32])
def test_mcp_over_http_needs_a_real_token(monkeypatch, token):
    from freefall.mcp import build

    monkeypatch.setenv("FREEFALL_MCP_TOKEN", token)
    with pytest.raises(ValueError, match="FREEFALL_MCP_TOKEN"):
        build(http=True).streamable_http_app()


def test_the_mcp_bearer_token_must_match_exactly(monkeypatch):
    import httpx

    from freefall.mcp import build

    token = "t" * 40
    monkeypatch.setenv("FREEFALL_MCP_TOKEN", token)

    async def run():
        app = build(http=True).streamable_http_app()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8766") as c,
        ):
            statuses = {}
            for name, value in [("longer", f"Bearer {token}x"), ("shorter", f"Bearer {token[:-1]}"), ("no scheme", token),
                                ("lower-case scheme", f"bearer {token}"), ("exact", f"Bearer {token}")]:
                response = await c.post("/mcp", headers=[("Authorization", value), ("Accept", "application/json, text/event-stream")],
                                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                statuses[name] = response.status_code
            return statuses

    assert asyncio.run(run()) == {"longer": 401, "shorter": 401, "no scheme": 401, "lower-case scheme": 401, "exact": 200}


@pytest.mark.parametrize("address", ["0.0.0.0:8766", "192.168.1.20:8766", "localhost:8766", ":8766"])
def test_mcp_over_http_only_binds_loopback(monkeypatch, address):
    import freefall.mcp as mcp

    def must_not_start(*a, **kw):
        raise AssertionError("the HTTP server was about to start")

    monkeypatch.setattr(mcp, "build", must_not_start)
    with pytest.raises(ValueError, match="127.0.0.1"):
        mcp.run(address)


def test_an_error_from_the_running_brain_reaches_the_mcp_caller(monkeypatch):
    """The app's brain said no (busy, wrong mode). The bridge must report that,
    not quietly run the request in a second, private session instead."""
    from freefall.mcp import Bridge

    async def run():
        with TemporaryDirectory(dir="/tmp") as tmp:
            path = tmp + "/control"

            async def brain(reader, writer):
                await reader.readline()
                writer.write(json.dumps({"error": "busy, stop the active task first"}).encode() + b"\n")
                await writer.drain()
                writer.close()

            monkeypatch.setattr("freefall.mcp.socket_path", lambda port: path)
            server = await asyncio.start_unix_server(brain, path)
            async with server:
                bridge = Bridge()
                with pytest.raises(ValueError, match="busy, stop the active task first"):
                    await bridge.call("act", lines=["press a"])
                return bridge.local

    assert asyncio.run(run()) is None
