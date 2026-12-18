"""Talk to a Craft app through a realtime model from the terminal, without the Mac app.

`freefall craft` uses this. The model gets the craft prompt and tools; every
tool call goes through CraftTools, so the safety rule is the same as in the
app, and its result goes back to the model. Turns are typed lines or speech
(a WAV file or the microphone): sent to the model as audio, or transcribed
here first (`dictate`, e.g. with whisper.cpp) so only text leaves the machine.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Callable

from ..audio.stt import STT
from ..audio.vad import EnergyVAD
from ..live.base import LiveEvent
from .prompt import craft_prompt
from .tools import TOOLS, CraftTools

SETTLE_S = 0.8  # quiet after the model's last turn before the next one starts
IDLE_S = 5.0  # quiet after a tool result when the model never completes its turn
TURN_TIMEOUT_S = 90.0


class Conversation:
    def __init__(
        self,
        backend: Any,
        tools: CraftTools,
        *,
        out: Callable[[str], None] = print,
        settle_s: float = SETTLE_S,
        idle_s: float = IDLE_S,
        turn_timeout_s: float = TURN_TIMEOUT_S,
    ):
        self.backend = backend
        self.tools = tools
        self.out = out
        self.settle_s = settle_s
        self.idle_s = idle_s
        self.turn_timeout_s = turn_timeout_s
        self.running: set[asyncio.Task[None]] = set()
        self.errors: list[str] = []
        self.closed = False
        self._seq = 0  # orders events: a turn is over when the model completed one after our last input
        self._last_input = 0
        self._last_turn = 0
        self._last_event_t = 0.0
        self._said = ""
        self._pump: asyncio.Task[None] | None = None

    def _mark(self) -> int:
        self._seq += 1
        self._last_event_t = asyncio.get_running_loop().time()
        return self._seq

    async def start(self, *, spoken: bool = False) -> None:
        await self.backend.connect(craft_prompt(self.tools.app, spoken=spoken), TOOLS)
        self._mark()
        self._pump = asyncio.create_task(self._events())

    async def _events(self) -> None:
        try:
            async for ev in self.backend.events():
                self._mark()
                await self._handle(ev)
                if ev.kind == "closed":
                    break
        finally:
            self.closed = True

    async def _handle(self, ev: LiveEvent) -> None:
        if ev.kind == "tool_call":
            task = asyncio.create_task(self._tool(ev))
            self.running.add(task)
            task.add_done_callback(self.running.discard)
        elif ev.kind == "transcript_in" and ev.final and ev.text.strip():
            self.out(f"you: {ev.text.strip()}")
        elif ev.kind == "transcript_out":
            self._said += ev.text
        elif ev.kind == "turn_complete":
            self._flush()
            self._last_turn = self._seq
        elif ev.kind == "error":
            self.errors.append(ev.text)
            self.out(f"model error: {ev.text}")

    def _flush(self) -> None:
        if self._said.strip():
            self.out(f"freefall: {self._said.strip()}")
        self._said = ""

    async def _tool(self, ev: LiveEvent) -> None:
        result = await self.tools.dispatch(ev.name, dict(ev.args))
        self.out(f"  {ev.name} {json.dumps(ev.args, ensure_ascii=False)[:160]} -> {outcome(result)}")
        try:
            await self.backend.send_tool_result(ev.call_id, ev.name, result)
        finally:
            self._last_input = self._mark()

    async def say(self, text: str) -> bool:
        """One typed turn. True when the model finished it, False on a timeout or a closed session."""
        self._last_input = self._mark()
        await self.backend.send_text(text)
        return await self.settled()

    async def listen(self, chunks: AsyncIterator[tuple[bytes, int]], *, tail_s: float = 1.0) -> bool:
        """Stream speech to the model as it is spoken (PCM16 mono chunks with their rate), then
        a little silence so the model hears the end, and wait for it to finish."""
        rate = 16_000
        async for pcm, rate in chunks:
            if self.closed:
                return False
            await self.backend.send_audio(pcm, rate)
        await self.backend.send_audio(b"\0\0" * int(rate * tail_s), rate)
        self._last_input = self._mark()
        return await self.settled()

    async def dictate(self, chunks: AsyncIterator[tuple[bytes, int]], stt: STT) -> bool:
        """Speech transcribed here, an utterance at a time, each sent to the model as a typed
        turn. The audio never reaches the model. Listening goes on while the model works."""
        utterances: asyncio.Queue[tuple[bytes, int] | None] = asyncio.Queue()

        async def segment() -> None:
            vad: EnergyVAD | None = None
            rate = 16_000
            try:
                async for pcm, rate in chunks:
                    if self.closed:
                        break
                    vad = vad or EnergyVAD(rate=rate)
                    for ev in vad.feed(pcm):
                        if ev.kind == "end":
                            utterances.put_nowait((ev.pcm, rate))
                for ev in vad.flush() if vad is not None else []:
                    utterances.put_nowait((ev.pcm, rate))
            finally:
                utterances.put_nowait(None)

        reader = asyncio.create_task(segment())
        finished = True
        try:
            while (item := await utterances.get()) is not None:
                pcm, rate = item
                try:
                    text = (await stt.transcribe(pcm, rate)).strip()
                except Exception as exc:
                    self.errors.append(f"speech-to-text: {exc}")
                    self.out(f"could not transcribe that: {exc}"[:300])
                    continue
                if text:
                    self.out(f"you: {text}")
                    finished = await self.say(text) and finished
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        return finished

    async def settled(self) -> bool:
        """Wait until the model is done: no tool call running, a turn completed after
        our last input (a line, or a tool result), and quiet for a moment."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.turn_timeout_s
        while not self.closed and loop.time() < deadline:
            quiet = loop.time() - self._last_event_t
            if not self.running and (
                (self._last_turn > self._last_input and quiet >= self.settle_s) or quiet >= self.idle_s
            ):
                self._flush()
                return True
            await asyncio.sleep(0.05)
        self._flush()
        return False

    async def close(self) -> None:
        for task in list(self.running):
            task.cancel()
        try:
            await self.backend.close()
        finally:
            if self._pump is not None:
                self._pump.cancel()
                await asyncio.gather(self._pump, return_exceptions=True)
            await self.tools.client.close()


def outcome(result: dict[str, Any]) -> str:
    """One word or line for a tool result, for the terminal."""
    if result.get("dry_run"):
        return "dry run, not changed"
    if result.get("refused"):
        return f"refused: {result.get('error', '')}"[:200]
    if result.get("declined"):
        return "declined"
    if not result.get("ok"):
        return f"failed: {result.get('error', '')}"[:200]
    return "ok"
