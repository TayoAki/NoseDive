"""Rules a session keeps whoever is driving it: an app, an MCP caller or Live mode."""
import asyncio
import json
import os
import stat
from io import BytesIO

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from freefall.config import Config
from freefall.live.base import LiveEvent
from freefall.mcp import build
from freefall.providers.fake import FakeProvider
from freefall.server import private_dir
from freefall.server.dispatch import DryRunOnly
from freefall.server.session import Session
from freefall.tasks import TaskStore
from freefall.types import Frame

from waiting import eventually
from wire import ack, client, send, until


async def run_to_end(ws):
    """Acknowledge every command until the task reports an end state; return that state and any errors seen."""
    errors = []
    async with asyncio.timeout(5):
        while True:
            event = json.loads(await ws.recv())
            data = event["data"]
            if event["type"] == "computer.commands":
                await ack(ws, data["cmds"][0])
            elif event["type"] == "error":
                errors.append(data)
            elif event["type"] == "task.updated" and data["state"] in ("done", "stopped"):
                return data["state"], errors


def planner(script='click 4 6\ndone "ok"\n', **kw):
    return lambda *_: FakeProvider(script=script, **kw)


# ------------------------------------------------------------ who judges a task
def test_whoever_starts_a_task_cannot_choose_its_safety_checker():
    async def run():
        async with client() as (_, s):
            with pytest.raises(ValueError, match="decider"):
                await s.call("run_task", text="tidy up", mode="dry-run", decider="fake")
        async with create_connected_server_and_client_session(build(), raise_exceptions=True) as mcp:
            tools = {t.name: t for t in (await mcp.list_tools()).tools}
            assert set(tools["freefall_run_task"].inputSchema["properties"]) == {"text", "mode", "provider"}

    asyncio.run(run())


def test_a_scripted_checker_named_in_config_only_runs_in_dry_run(monkeypatch):
    monkeypatch.setattr("freefall.server.session.get_provider", planner())
    config = Config(provider="openrouter:some/model", decider="fake", stt="fake:x")

    async def run():
        async with client("background", config=config, deciders=None) as (_, s):
            with pytest.raises(DryRunOnly, match="dry-run only"):
                await s.call("act", lines=["click 4 6"])
            with pytest.raises(DryRunOnly):
                await s.call("run_task", text="tidy up", mode="background")
        async with client("dry-run", config=config, deciders=None) as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["click 4 6"]))
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            assert "click 4 6 (ok" in (await work)[0]

    asyncio.run(run())


# ------------------------------------------------------------- one task's mode
def test_the_mode_a_task_asks_for_ends_with_that_task(monkeypatch):
    monkeypatch.setattr("freefall.server.session.get_provider", planner())

    async def run():
        async with client("background") as (ws, s):
            await s.call("run_task", text="look around", mode="dry-run")
            assert s.mode == "dry-run"
            state, errors = await run_to_end(ws)
            assert state == "done" and errors == []
            assert s.mode == "background"

    asyncio.run(run())


def test_the_mode_also_returns_when_the_task_is_stopped(monkeypatch):
    monkeypatch.setattr("freefall.server.session.get_provider", planner("click 4 6\n" * 3, delay_s=0.05))

    async def run():
        async with client("background") as (ws, s):
            await s.call("run_task", text="look around", mode="dry-run")
            await until(ws, "computer.commands")
            await s.call("stop")
            assert s.mode == "background" and s.restore_mode is None

    asyncio.run(run())


# --------------------------------------------------------------- one actor only
def test_while_lines_are_running_nothing_else_may_act(monkeypatch):
    monkeypatch.setattr("freefall.server.session.get_provider", planner())

    async def run():
        async with client("background") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["click 4 6"]))
            command = (await until(ws, "computer.commands"))["cmds"][0]  # in flight, not yet acknowledged
            with pytest.raises(ValueError, match="busy"):
                await s.call("run_task", text="another", mode="background")
            with pytest.raises(ValueError, match="busy"):
                await s.call("set_mode", mode="dry-run")
            refused = (await s.live_act(["click 9 9"]))[0]
            assert not refused.ok and "busy" in refused.detail
            await ack(ws, command)
            assert "click 4 6 (ok)" in (await work)[0]

    asyncio.run(run())


def test_a_reply_only_answers_its_own_kind_of_request():
    async def run():
        async with client("background") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["press cmd+q"]))
            ask = await until(ws, "confirm.request")
            # An accessibility result and a command result that borrow the confirmation's id must not answer it.
            await send(ws, "ax.result", query_id=ask["confirm_id"], elements=[], approved=True)
            await send(ws, "computer.command.results", results=[dict(cmd_id=ask["confirm_id"], ok=True)])
            await asyncio.sleep(0.05)
            assert not work.done()
            await send(ws, "confirm.reply", confirm_id=ask["confirm_id"], approved=False)
            assert "denied" in (await work)[0]

    asyncio.run(run())


# ------------------------------------------------------------------ held input
def test_a_held_mouse_button_reported_by_the_client_does_not_fail_the_task(monkeypatch):
    monkeypatch.setattr("freefall.server.session.get_provider", planner())
    # A planner task outside dry-run needs a spec that is not a scripted one.
    config = Config(provider="openrouter:test/planner", decider="local", stt="fake:x")

    async def run():
        async with client("background", config=config) as (ws, s):
            await send(ws, "client.state", held=["shift", "mouse_left"])  # the Swift client's spelling
            await send(ws, "input.text.append", text="carry on")
            state, errors = await run_to_end(ws)
            assert state == "done" and errors == []
            sink = s.brain().executor
            assert sink.held.keys == ["shift"] and sink.held.button == "left"

    asyncio.run(run())


# ------------------------------------------------------------------- live mode
def test_the_client_is_sent_the_command_that_was_judged_not_its_spelling():
    """The client parses each line again and runs what it reads. It is sent a line
    built from the command the gate judged, so decoration and odd spelling stop here."""
    written = ["- click(10, 20)", "type “it’s here”", "press cmd + ,", "`hold mouse`", "release mouse right"]

    async def run():
        async with client("background") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=written))
            sent, asked = [], []
            async with asyncio.timeout(5):
                while not work.done():
                    try:
                        event = json.loads(await asyncio.wait_for(ws.recv(), 0.2))
                    except TimeoutError:
                        continue
                    data = event["data"]
                    if event["type"] == "confirm.request":
                        asked.append(data["summary"])
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif event["type"] == "computer.commands":
                        sent.append(data["cmds"][0]["line"])
                        await ack(ws, data["cmds"][0])
            return await work, sent, asked

    outcomes, sent, asked = asyncio.run(run())
    assert sent == ["click 10 20 left", 'type "it’s here"', "press cmd+comma", "hold mouse left", "release mouse"]
    assert len(outcomes) == len(written)
    # A person asked to confirm is shown the same line the client will run.
    assert asked and all(summary.split(" (held")[0] in sent for summary in asked)


def jpeg(w=1280, h=831):
    b = BytesIO()
    Image.new("RGB", (w, h), "black").save(b, "JPEG")
    return b.getvalue()


def live_session():
    s = Session(Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture"))
    s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
    return s


def test_a_stop_asked_for_by_a_live_tool_leaves_the_session_usable(monkeypatch):
    monkeypatch.setattr("freefall.server.session.get_provider", planner("wait 10\n" * 40, chunk=4, delay_s=0.05))

    async def run():
        s = live_session()
        await s.live_start()
        model = s.live.backend  # the test plays the realtime model: tool calls in, tool results out
        await model.q.put(LiveEvent("tool_call", call_id="c1", name="task", args={"op": "delegate", "text": "long job"}))
        await eventually(lambda: s.job is not None and not s.job.done())
        await model.q.put(LiveEvent("tool_call", call_id="c2", name="task", args={"op": "stop"}))
        await eventually(lambda: ("task", {"ok": True}) in model.results)  # the stop itself was not cancelled
        await eventually(lambda: s.job.done() and not s.stopping and s.current is None)
        s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
        assert (await s.start("another task"))["state"] == "active"  # was: "busy" until some other stop
        await s.stop(False)
        await s.live_stop()

    asyncio.run(run())


def test_a_live_session_that_closes_on_its_own_can_be_started_again():
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, m):
            self.sent.append(m)

    async def run():
        s = live_session()
        s.ws, s.local = WS(), False
        await s.live_start()
        first = s.live
        await first.backend.q.put(LiveEvent("closed"))  # what a dropped realtime socket yields
        await eventually(lambda: s.live is None)
        await s.receive(json.dumps({"type": "live.start", "data": {}}))
        assert s.live is not None and s.live is not first
        states = [json.loads(m)["data"]["on"] for m in s.ws.sent if isinstance(m, str) and '"live.state"' in m]
        assert states == [True, False, True]
        await s.live_stop()

    asyncio.run(run())


# ------------------------------------------------------------ private directory
def test_the_data_directory_is_private_however_it_gets_created(tmp_path):
    def mode(path):
        return stat.S_IMODE(os.stat(path).st_mode)

    TaskStore(tmp_path / "a" / "tasks.sqlite").close()  # what `freefall run` does first
    assert mode(tmp_path / "a") == 0o700
    loose = tmp_path / "b"
    loose.mkdir(mode=0o755)  # left behind by an older version
    assert private_dir(loose) == loose and mode(loose) == 0o700
    assert mode(private_dir(tmp_path / "c")) == 0o700
