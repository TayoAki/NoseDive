"""Live mode with a Craft app: the voice model gets the app's commands instead of the screen.

The model is the scripted fake backend, fed tool calls directly; the app is the
stand-in server in fake_craft.py. What is checked is the session's side: which
tools the model sees, that the session's mode decides whether anything changes,
that saving asks in the app's confirmation pill, and that every way out of Live
mode also ends the app's server.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from fake_craft import ran, wrapper

from freefall.config import Config
from freefall.craft import FILMCRAFT, SOUNDCRAFT, TOOLS
from freefall.live.base import LiveEvent
from freefall.server.dispatch import WireGate
from freefall.server.session import Session


class WS:
    def __init__(self):
        self.sent = []

    async def send(self, message):
        if isinstance(message, str):
            self.sent.append(json.loads(message))

    def data(self, kind):
        return [e["data"] for e in self.sent if e["type"] == kind]


def craft_session(tmp_path, app=SOUNDCRAFT, mode="demo", *extra, cli=None, session_mode="background"):
    path, log = wrapper(tmp_path, app.name, *extra)
    cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:craft",
                 craft_app=app.name, craft_cli=path if cli is None else cli, craft_mode=mode)
    s = Session(cfg, WS())
    s.modes = {"dry-run", "background", "drive"}
    s.mode = session_mode
    return s, log


async def call(s, name, args, timeout_s=10.0):
    """One tool call from the model; returns what the session answered it."""
    backend = s.live.backend
    n = len(backend.results)
    await backend.q.put(LiveEvent("tool_call", call_id=f"call_{n}", name=name, args=args))
    for _ in range(int(timeout_s / 0.02)):
        if len(backend.results) > n:
            return backend.results[n][1]
        await asyncio.sleep(0.02)
    raise AssertionError(f"no answer to {name}")


async def until(predicate, timeout_s=5.0):
    for _ in range(int(timeout_s / 0.02)):
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


def test_the_model_gets_the_apps_commands_and_prompt_not_the_screen_tools(tmp_path):
    async def run():
        s, _ = craft_session(tmp_path, FILMCRAFT)
        await s.live_start()
        backend, client = s.live.backend, s.live.craft.client
        tools, system = list(backend.tools), backend.system
        await s.live_stop()
        after = await client.call("command_list", {})
        return tools, system, after, s.ws.data("live.state")

    tools, system, after, states = asyncio.run(run())
    assert tools == [t.name for t in TOOLS] and "act" not in tools
    assert "FilmCraft" in system and "Never guess an id" in system
    assert not after.ok and "not connected" in after.error  # live_stop ended the app's server
    assert [st["on"] for st in states] == [True, False]


def test_in_dry_run_mode_a_spoken_edit_changes_nothing_and_in_background_it_runs(tmp_path):
    async def run():
        s, log = craft_session(tmp_path, session_mode="dry-run")
        await s.live_start()
        edit = {"id": "mix.volume", "params": {"track": "Kick", "db": -6}}
        dry = await call(s, "run_command", edit)
        nothing = ran(log)
        s.mode = "background"
        done = await call(s, "run_command", edit)
        await s.live_stop()
        return dry, nothing, done, ran(log)

    dry, nothing, done, log = asyncio.run(run())
    assert dry["dry_run"] is True and nothing == []
    assert done == {"ok": True, "result": {"track": "Kick", "volume_db": -6.0}} and log == ["mix.volume"]


def test_saving_asks_in_the_apps_pill_and_only_a_yes_runs_it(tmp_path, monkeypatch):
    async def ask_and_answer(s, answer):
        asked = len(s.ws.data("confirm.request"))
        pending = asyncio.ensure_future(call(s, "run_command", {"id": "session.save", "params": {}}))
        await until(lambda: len(s.ws.data("confirm.request")) > asked)
        request = s.ws.data("confirm.request")[-1]
        if answer is not None:
            await s.receive(json.dumps({"type": "confirm.reply", "data": {"confirm_id": request["confirm_id"], "approved": answer}}))
        return request, await pending

    async def run():
        s, log = craft_session(tmp_path)
        await s.live_start()
        yes_request, yes = await ask_and_answer(s, True)
        after_yes = ran(log)
        _, no = await ask_and_answer(s, False)
        monkeypatch.setattr(WireGate, "confirm_timeout_s", 0.2)
        _, silent = await ask_and_answer(s, None)
        labels = [d["label"] for d in s.ws.data("computer.label.updated")]
        await s.live_stop()
        return yes_request, yes, after_yes, no, silent, ran(log), labels

    yes_request, yes, after_yes, no, silent, log, labels = asyncio.run(run())
    assert yes_request["confirm_id"].startswith("cf_") and yes_request["cmd_id"] is None
    assert yes_request["summary"] == "SoundCraft: Save Session (session.save) {}"
    assert yes["ok"] and after_yes == ["session.save"]
    assert no["declined"] and silent["declined"]  # no, and no answer in time, are both a no
    assert log == ["session.save"]  # only the yes reached the app
    assert "Waiting for you" in labels and labels[-1] == "Listening"


def test_the_model_speaks_through_say(tmp_path):
    async def run():
        s, _ = craft_session(tmp_path)
        await s.live_start()
        said = await call(s, "say", {"text": "Kick is down 6 dB"})
        await s.live_stop()
        return said, s.ws.data("say")

    said, events = asyncio.run(run())
    assert said == {"ok": True} and events == [{"text": "Kick is down 6 dB"}]


def test_esc_twice_ends_live_mode_and_the_apps_server(tmp_path):
    async def run():
        s, _ = craft_session(tmp_path)
        await s.live_start()
        client = s.live.craft.client
        await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape", "cmd_ids": [], "released": []}}))
        return s.live, await client.call("list_commands", {})

    live, after = asyncio.run(run())
    assert live is None and not after.ok


@pytest.mark.parametrize("case", ["missing cli", "window closed to agents", "unknown app"])
def test_a_craft_app_that_cannot_be_reached_stops_live_mode_with_the_reason(tmp_path, case):
    async def run():
        if case == "missing cli":
            s, _ = craft_session(tmp_path, cli=str(tmp_path / "no-such-cli"))
        elif case == "window closed to agents":
            s, _ = craft_session(tmp_path, FILMCRAFT, "window", "--no-window")
        else:
            s, _ = craft_session(tmp_path)
            s.cfg.craft_app = "photocraft"
        with pytest.raises(ValueError) as raised:
            await s.live_start()
        return s.live, str(raised.value), s.ws.data("live.state")

    live, error, states = asyncio.run(run())
    expected = {"missing cli": "not an executable file", "window closed to agents": "Let AI agents use this window",
                "unknown app": "unknown craft app"}[case]
    assert live is None and expected in error
    assert states and states[-1]["on"] is False and expected in states[-1]["error"]


def test_if_the_voice_model_fails_to_start_the_apps_server_is_ended_too(tmp_path, monkeypatch):
    from freefall.live.fake import FakeLiveBackend

    started = []

    async def broken_connect(self, system, tools):
        raise ConnectionError("the realtime model is unreachable")

    async def run():
        s, _ = craft_session(tmp_path)
        real_agent = s.craft_agent

        async def spy(*args):
            agent = await real_agent(*args)
            started.append(agent.craft.client)
            return agent

        s.craft_agent = spy
        monkeypatch.setattr(FakeLiveBackend, "connect", broken_connect)
        with pytest.raises(ValueError):
            await s.live_start()
        return s.live, await started[0].call("list_commands", {})

    live, after = asyncio.run(run())
    assert live is None and not after.ok and "not connected" in after.error


def test_with_whisper_a_spoken_edit_reaches_the_app_as_text_and_the_audio_stays_here(tmp_path, monkeypatch):
    import array
    import math

    from fake_whisper import calls, model, wrapper

    from freefall.live import fake

    made = []

    def create(name, config, silence_ms=300, **kw):
        made.append(fake.FakeLiveBackend(name, script=[[("run_command", {"id": "mix.volume", "params": {"track": "Kick", "db": -6}})]],
                                         silence_ms=silence_ms, text_turns=True))
        return made[-1]

    monkeypatch.setattr(fake, "create", create)
    rate = 24_000
    speech = array.array("h", (int(0.3 * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(1.0 * rate)))).tobytes()

    async def run():
        s, log = craft_session(tmp_path)
        whisper_model = model(tmp_path / "whisper", " Turn the kick down 6 dB.")
        s.cfg.live_stt, s.cfg.whisper_cli = f"whisper:{whisper_model}", wrapper(tmp_path / "whisper")
        await s.live_start()
        for chunk in (speech, b"\0\0" * int(0.8 * rate)):
            for i in range(0, len(chunk), 1920):
                s.media(bytes([2]) + b"\0" * 12 + chunk[i : i + 1920])
            await asyncio.sleep(0.05)
        await until(lambda: ran(log) == ["mix.volume"], timeout_s=10)
        await s.live_stop()
        return made[0], whisper_model, s.ws.data("live.transcript")

    backend, whisper_model, transcripts = asyncio.run(run())
    assert backend.texts == ["Turn the kick down 6 dB."] and backend.audio_bytes == 0
    assert calls(whisper_model)[0]["wav"]["rate"] == 16_000
    assert {"role": "user", "text": "Turn the kick down 6 dB.", "final": True} in transcripts
