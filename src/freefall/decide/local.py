"""Offline heuristic decider. No network, instant, and honest about what it cannot see.

Used when no decision model is available. It reads words, never pixels, so it
answers only what words can settle and returns no answer for the rest. Callers
treat "no answer" as unknown: the safety gate asks the user, the verifier
reports that nobody could check.
"""
from __future__ import annotations

import re
import time
from typing import Sequence

from ..types import Frame
from .base import Answer, Question

RISKY = re.compile(
    r"\b(send|sent|delete|remove|erase|trash|buy|purchase|pay|payment|checkout|order|"
    r"transfer|wire|publish|post|tweet|submit|confirm|unsubscribe|uninstall|format|"
    r"sudo|rm\s+-rf|drop\s+table|reset|sign\s*out|log\s*out|empty\s+trash|permanently)\b",
    re.I,
)
MILD = re.compile(r"\b(save|download|install|accept|allow|share|invite|reply|forward|close|quit)\b", re.I)
# Text that reads like a shell command: typing it is the first half of running it.
SHELL = re.compile(
    r"(\$\(|`|\|\s*(ba|z)?sh\b|\b(ba|z)?sh\s+-c\b|"
    r"\b(curl|wget|osascript|chmod|chown|launchctl|killall|pkill|ssh|scp|defaults\s+write|"
    r"python3?\s+-c|ruby\s+-e|perl\s+-e|base64\s+(-d|--decode))\b)",
    re.I,
)
IMPERATIVE = re.compile(
    r"\b(open|search|click|go to|find|show|type|scroll|close|play|send|write|move|start|stop|"
    r"can you|could you|please|help me|let'?s|freefall)\b",
    re.I,
)
_ACTION = re.compile(r"^\s*Proposed action:\s*([A-Za-z_]+)\b(.*)$", re.M)
# Verbs whose effect does not depend on what is under the pointer or in focus.
_HARMLESS = {"move", "scroll", "wait", "inspect", "say", "note", "task", "done", "release"}


def risk_level(text: str, levels: int = 5) -> float | None:
    """Risk on 0 .. levels-1 from words alone, or None when words cannot tell.

    `text` is what the safety gate sends: a "Proposed action: <line>" followed
    by the task and recent commands. A click, a key press or a held button is
    as risky as whatever it lands on, which only a screenshot shows, so those
    are unknown. Typed text is judged by the typed words themselves.
    """
    top = float(levels - 1)
    mild = float(max(1, (levels - 1) // 2))
    action = _ACTION.search(text)
    if action is None:  # free text, no command: judge the words
        return top if RISKY.search(text) else mild if MILD.search(text) else 0.0
    verb, rest = action.group(1).lower(), action.group(2)
    if verb == "type":
        if RISKY.search(rest) or SHELL.search(rest):
            return top
        if "\\n" in rest or "\n" in rest.strip("\n"):
            return None  # a newline submits whatever the field belongs to
        return mild if MILD.search(rest) else 0.0
    if verb in _HARMLESS:
        return 0.0
    if RISKY.search(text):
        return top
    return None


class LocalDecider:
    name = "local"

    async def decide(
        self, questions: list[Question], *, text: str = "", images: Sequence[Frame] = (), state: dict | None = None
    ) -> list[Answer]:
        start = time.perf_counter()
        out = []
        for q in questions:
            a = Answer(q.name, q.kind, backend=self.name)
            if q.kind == "predicate":
                # Only "is this speech for me" can be guessed from words. Whether a step is
                # done or a plan is stale needs the screen: leave those unanswered.
                if q.name == "addressed_to_agent":
                    a.probability = 0.85 if IMPERATIVE.search(text) else 0.3
            elif q.kind == "choice":
                opts = q.options or []
                words = set(re.findall(r"\w+", text.lower()))
                scores = [len(words & set(re.findall(r"\w+", o.lower()))) + 0.01 for o in opts]
                total = sum(scores) or 1.0
                a.probabilities = {o: s / total for o, s in zip(opts, scores, strict=True)}
                a.choice = max(a.probabilities, key=a.probabilities.__getitem__) if opts else None
            else:
                a.score = risk_level(text, q.levels or 5)
            a.latency_ms = (time.perf_counter() - start) * 1000
            out.append(a)
        return out


def create(spec_rest: str, config) -> LocalDecider:
    return LocalDecider()
