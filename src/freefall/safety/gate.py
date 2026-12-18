"""Safety gate: allow / confirm / deny every command before it runs.

Order of checks:
1. Hard deny rules (dangerous shell text, typing into a terminal like `sudo`).
2. Always-confirm rules (key combos that delete or quit).
3. Decider `risk` score for mutating commands, with a timeout.
A low risk score never overrides rules 1-2.

The gate fails closed. A command is allowed only when a checker scored it
below the threshold. No checker, a slow or failing checker, or an answer
without a score all mean the risk is unknown, and unknown asks the user. When
the checker fails the offline heuristic answers in its place: it scores typed
text by its words and gives no score for anything that depends on the screen.

In dry-run nothing is injected, so `confirm` verdicts are reported as
"would ask" and the run continues. In live mode the user is asked and a
missing answer counts as "no".
"""
from __future__ import annotations

import asyncio
import queue
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, TextIO

from ..commands import Command
from ..decide import base as q
from ..decide.base import Answer, Decider
from ..decide.local import LocalDecider
from ..types import Frame

DENY_TEXT = re.compile(
    r"(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    r"curl[^|]*\|\s*(ba|z)?sh|wget[^|]*\|\s*(ba|z)?sh|\bdiskutil\s+erase|csrutil\s+disable)",
    re.I,
)
CONFIRM_COMBOS = [
    {"cmd", "delete"},
    {"cmd", "shift", "delete"},
    {"cmd", "option", "delete"},
    {"cmd", "q"},
    {"cmd", "option", "escape"},
    {"cmd", "control", "q"},
]
# Keys that move focus or the view and commit nothing. Space is not here: it
# presses whatever button has focus, so it is risk-checked like a click.
SAFE_KEYS = {"up", "down", "left", "right", "tab", "escape", "pageup", "pagedown", "home", "end"}
# Navigation / clipboard / view combos that cannot send, delete or buy anything.
SAFE_COMBOS = [
    {"cmd", "l"}, {"cmd", "t"}, {"cmd", "f"}, {"cmd", "c"}, {"cmd", "a"}, {"cmd", "z"},
    {"cmd", "space"}, {"cmd", "tab"}, {"cmd", "shift", "t"}, {"cmd", "r"}, {"cmd", "["}, {"cmd", "]"},
    {"cmd", "="}, {"cmd", "-"}, {"shift", "tab"}, {"cmd", "shift", "tab"}, {"control", "tab"},
]
CHECK_VERBS = {"click", "double", "drag", "type", "press"}


@dataclass
class Verdict:
    action: str  # allow | confirm | deny
    reason: str = ""
    risk: float | None = None  # normalized 0..1
    decision_ms: float | None = None
    backend: str = ""


def normalized_score(a: Answer, levels: int) -> float | None:
    if a.score is None:
        return None
    s = float(a.score)
    if levels > 1:
        s = s / (levels - 1)
    return max(0.0, min(1.0, s))


class SafetyGate:
    def __init__(
        self,
        decider: Decider | None = None,
        *,
        threshold: float = 0.6,
        timeout_s: float = 2.5,
        mode: str = "mutating",
        levels: int = 5,
        confirm: Callable[[Command, Verdict], Awaitable[bool]] | None = None,
        live: bool = False,
    ):
        self.decider = decider
        self.fallback = LocalDecider()
        self.threshold = threshold
        self.timeout_s = timeout_s
        self.mode = mode
        self.levels = levels
        self.confirm = confirm
        self.live = live
        self.held: set[str] = set()

    def rule_check(self, cmd: Command) -> Verdict | None:
        if cmd.verb == "type" and DENY_TEXT.search(cmd.args["text"]):
            return Verdict("deny", "dangerous shell text")
        if cmd.verb == "drag" or (cmd.verb == "hold" and cmd.args["key"] != "mouse"):
            return Verdict("confirm", "persistent input or drag")
        if cmd.verb == "press":
            keys = {k.removeprefix("right") if k.startswith("right") and k != "right" else k
                    for k in cmd.args["keys"]}
            if {"cmd", "v"} <= keys or {"control", "v"} <= keys:
                return Verdict("confirm", "clipboard contents are unknown")
            if any(c <= keys for c in CONFIRM_COMBOS):
                return Verdict("confirm", f"irreversible key combo {'+'.join(cmd.args['keys'])}")
        return None

    def needs_risk_check(self, cmd: Command) -> bool:
        if self.mode != "off" and cmd.verb == "hold" and cmd.args.get("key") == "mouse":
            return True  # a button press, same risk as a click
        if self.mode == "off" or cmd.verb not in CHECK_VERBS:
            return False
        if cmd.verb == "press":
            keys = set(cmd.args["keys"])
            return not (keys <= SAFE_KEYS or keys in SAFE_COMBOS)
        return True

    async def risk(self, cmd: Command, frame: Frame | None, context: str) -> tuple[float | None, float, str]:
        """(normalized risk, ms, who answered). The risk is None when nobody could judge the command."""
        question = q.risk(self.levels)
        text = f"Proposed action: {cmd.canonical}\n{context}".strip()
        images = [frame] if frame is not None else []
        t0 = time.perf_counter()
        score: float | None = None
        backend = "none"
        if self.decider is not None:
            try:
                answers = await asyncio.wait_for(
                    self.decider.decide([question], text=text, images=images), timeout=self.timeout_s
                )
                backend = getattr(self.decider, "name", "decider")
                score = normalized_score(answers[0], self.levels) if answers else None
            except Exception as exc:
                # The checker is down or slow: the offline heuristic answers. It scores only
                # what words can settle (typed text) and gives no score for anything that
                # depends on the screen, so a click or a Return stays unknown here.
                backend = f"local (decider failed: {type(exc).__name__})"
                score = normalized_score((await self.fallback.decide([question], text=text))[0], self.levels)
        ms = (time.perf_counter() - t0) * 1000
        return score, ms, backend

    async def assess(self, cmd: Command, frame: Frame | None = None, context: str = "") -> Verdict:
        """Rules + risk score, no user interaction. Safe to run concurrently for
        several streamed commands so risk latency overlaps model writing."""
        v = self.rule_check(cmd)
        if v is not None and v.action == "deny":
            return v
        if v is None and self.needs_risk_check(cmd):
            score, ms, backend = await self.risk(cmd, frame, context)
            if score is None:
                v = Verdict("confirm", f"risk unknown ({backend} could not judge it)", None, ms, backend)
            elif score >= self.threshold:
                v = Verdict("confirm", f"risk {score:.2f} >= {self.threshold}", score, ms, backend)
            else:
                v = Verdict("allow", "", score, ms, backend)
        return v or Verdict("allow")

    async def check(self, cmd: Command, frame: Frame | None = None, context: str = "") -> Verdict:
        return await self.finalize(cmd, await self.assess(cmd, frame, context))

    def ordered_verdict(self, cmd: Command, v: Verdict) -> Verdict:
        # Assessments run concurrently. Only here do we know what ran before this line.
        if v.action == "allow" and (cmd.verb == "hold" or (
            self.held and cmd.verb in CHECK_VERBS | {"move", "scroll"}
        )):
            return Verdict("confirm", "held input: " + ", ".join(sorted(self.held)) if self.held else "hold mouse")
        return v

    async def finalize(self, cmd: Command, v: Verdict) -> Verdict:
        """Ask the user for confirmation in command order."""
        v = self.ordered_verdict(cmd, v)
        if v.action == "confirm" and self.live:
            ok = False
            if self.confirm is not None:
                try:
                    ok = await self.confirm(cmd, v)
                except Exception:
                    ok = False
            if ok:
                v.action, v.reason = "allow", v.reason + " (confirmed by user)"
            else:
                v.action, v.reason = "deny", v.reason + " (not confirmed)"
        if v.action != "deny":
            if cmd.verb == "hold":
                self.held.add(cmd.args["key"])
            elif cmd.verb == "release":
                if cmd.args["key"] == "all":
                    self.held.clear()
                else:
                    self.held.discard(cmd.args["key"])
        return v


CONFIRM_TIMEOUT_S = 60.0


class TerminalAnswers:
    """Lines typed at the terminal, read by one background thread.

    `input()` in a worker thread cannot be cancelled. After a timeout it kept
    waiting: it swallowed the next line typed, so the answer to a later
    question was thrown away and counted as "no", and it kept the process
    alive at exit. Here one daemon thread reads every line into a queue, and a
    question only takes lines typed after it was shown.
    """

    def __init__(self, stream: TextIO | None = None):
        self._stream = stream  # default: sys.stdin, looked up when the first question is asked
        self._lines: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._ended = False

    def _read(self) -> None:
        stream = self._stream if self._stream is not None else sys.stdin
        try:
            for line in iter(stream.readline, ""):
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        self._lines.put(None)  # end of input: nobody is there to say yes

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._read, name="freefall-confirm", daemon=True)
            self._thread.start()

    def typed_ahead(self) -> int:
        """How many typed lines are waiting that no question has taken."""
        return self._lines.qsize()

    def forget_typed_so_far(self) -> int:
        """Drop lines typed before the question was shown: a late answer to
        the last question, or a stray Return, must not answer this one.
        Returns how many lines were dropped."""
        dropped = 0
        while True:
            try:
                line = self._lines.get_nowait()
            except queue.Empty:
                return dropped
            if line is None:
                self._ended = True
            else:
                dropped += 1

    async def next(self, timeout: float) -> str | None:
        """The next line typed, or None when the time is up or input has ended."""
        deadline = time.monotonic() + timeout
        while not self._ended and time.monotonic() < deadline:
            try:
                line = self._lines.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.05)
                continue
            if line is None:
                self._ended = True
            return line
        return None


_terminal = TerminalAnswers()


async def terminal_confirm(
    cmd: Command, verdict: Verdict, *, answers: TerminalAnswers | None = None, timeout: float = CONFIRM_TIMEOUT_S
) -> bool:
    """Ask at the terminal whether to run `cmd`. Only "y" or "yes" typed after
    the question was shown runs it; silence, end of input and anything else do not."""
    return await terminal_yes_no(f"{cmd.canonical}  ({verdict.reason}). Run it?", answers=answers, timeout=timeout)


async def terminal_yes_no(question: str, *, answers: TerminalAnswers | None = None, timeout: float = CONFIRM_TIMEOUT_S) -> bool:
    """Ask a yes/no question at the terminal. Only "y" or "yes" typed after the
    question was shown is a yes; silence, end of input and anything else are a no."""
    answers = answers or _terminal
    answers.start()
    if answers.forget_typed_so_far():
        # Say so: someone who typed "y" early would otherwise wait for a run that never comes.
        print("\n[confirm] ignoring what was typed before this question", flush=True)
    print(f"\n[confirm] {question} [y/N] ", end="", flush=True)
    answer = await answers.next(timeout)
    if answer is None:
        print("\n[confirm] no answer: not run", flush=True)
        return False
    return answer.strip().lower() in {"y", "yes"}
