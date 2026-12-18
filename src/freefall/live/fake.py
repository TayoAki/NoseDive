"""Scripted live backend for tests and offline benches (no network).

It behaves like a realtime model from the outside: it listens to the audio
it is sent (energy VAD), and when an utterance ends (`silence_ms` of quiet
after speech) it waits `think_s` and calls the next scripted tool. Everything
around it is real: audio path, frame pacing, tools, AX resolver, safety gate,
client execution. Use it to measure Freefall's own overhead; model latency
must come from a real backend.

Spec: `fake:fixture` (the FixtureApp request: search for Jev, then open the
second result) or `fake:<anything>` with a script passed in code. With
`text_turns`, a typed turn (send_text) also takes the next step of the script,
and once every tool call of a step has its result the fake answers "done" and
completes the turn, as a real model's follow-up would.
"""
from __future__ import annotations

import asyncio
from typing import AsyncIterator, Sequence

from ..types import Frame, ToolSpec
from .agent import voiced
from .base import LiveEvent, Usage

FIXTURE_SCRIPT: list[list[tuple[str, dict]]] = [
    [("act", {"lines": ['click @"search field"', 'type "Jev"', "press enter"]})],
    [("act", {"lines": ['click @"second result"']}), ("check", {"question": "Is the second result opened?"})],
]


class FakeLiveBackend:
    max_fps = 1.0
    audio_rate = 24_000
    prefers_crops = False

    def __init__(self, model: str = "fixture", *, script=None, silence_ms: int = 300, think_s: float = 0.0,
                 text_turns: bool = False):
        self.model = model or "fixture"
        self.name = f"fake:{self.model}"
        self.script = list(script if script is not None else FIXTURE_SCRIPT)
        self.silence_s = silence_ms / 1000
        self.think_s = think_s
        self.q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self.frames_sent = 0
        self.reconnects = 0
        self.results: list[tuple[str, dict]] = []
        self.system = ""
        self.tools: list[str] = []
        self._speaking = False
        self._quiet_s = 0.0
        self._utterance = 0
        self._calls = 0
        self.text_turns = text_turns
        self.texts: list[str] = []
        self.audio_bytes = 0  # what reached the "model" as sound
        self._awaiting = 0  # tool results still to come for the current step

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        self.system = system
        self.tools = [t.name for t in tools]

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        self.audio_bytes += len(pcm)
        dur = len(pcm) / 2 / rate
        if voiced(pcm):
            if not self._speaking:
                self._speaking = True
                await self.q.put(LiveEvent("activity", active=True))
            self._quiet_s = 0.0
            return
        if not self._speaking:
            return
        self._quiet_s += dur
        if self._quiet_s >= self.silence_s:
            self._speaking = False
            await self.q.put(LiveEvent("activity", active=False))
            await self.q.put(LiveEvent("transcript_in", text=f"(utterance {self._utterance + 1})", final=True))
            if self._utterance < len(self.script):
                asyncio.get_running_loop().create_task(self._respond(self.script[self._utterance]))
            self._utterance += 1

    async def _respond(self, calls) -> None:
        if self.think_s:
            await asyncio.sleep(self.think_s)
        self._awaiting += len(calls)
        for name, args in calls:
            self._calls += 1
            await self.q.put(LiveEvent("tool_call", call_id=f"call_{self._calls}", name=name, args=dict(args)))
        await self.q.put(LiveEvent("turn_complete"))

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        self.frames_sent += 1
        return True

    async def send_text(self, text: str) -> None:
        self.texts.append(text)
        if self.text_turns and self._utterance < len(self.script):
            step = self.script[self._utterance]  # typed text is not transcribed back, as with the real models
            self._utterance += 1
            await self._respond(step)
            if step:
                return  # the turn completes once the results are back
        await self.q.put(LiveEvent("transcript_out", text="ok"))
        await self.q.put(LiveEvent("turn_complete"))

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        self.results.append((name, result))
        await self.q.put(LiveEvent("usage", usage=Usage()))
        if self.text_turns and self._awaiting > 0:
            self._awaiting -= 1
            if self._awaiting == 0:  # the model's follow-up to its tool results
                await self.q.put(LiveEvent("transcript_out", text="done"))
                await self.q.put(LiveEvent("turn_complete"))

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            ev = await self.q.get()
            yield ev
            if ev.kind == "closed":
                return

    async def close(self) -> None:
        await self.q.put(LiveEvent("closed"))


def create(model: str, config, silence_ms: int = 300, **kw) -> FakeLiveBackend:
    return FakeLiveBackend(model or "fixture", silence_ms=silence_ms, **kw)
