"""What the voice model can do in a Craft app: find a command, run it, check the
result, take it back.

    find_commands(query)      the best matching commands, with their parameter notes
    run_command(id, params)   one command
    run_steps(steps)          several commands in order, stopping at the first failure
    inspect(part)             a summary of the project or session, to resolve "the second clip"
    undo(times)               take back the last edits
    say(text)                 a short message for the user

Every run goes through the rule in policy.py: refused, asked about (the user
answers in the app or the terminal, never the model), or run. In Dry-run
nothing that changes the project runs; the model is told what would have.
"""
from __future__ import annotations

import inspect as _inspect
import json
import time
from typing import Any, Awaitable, Callable, Mapping

from ..types import ToolSpec
from .client import CraftClient, CraftError
from .policy import ASK, REFUSE, RUN, judge, judge_steps

Confirm = Callable[[str], Awaitable[bool]]
Say = Callable[[str], Any]

DRY_RUN_NOTE = (
    "Dry-run: nothing in the project changed. Tell the user what you would do; "
    "it runs once they switch Freefall to Background or Drive (or pass --live)."
)
CATALOG_MAX_AGE_S = 2.0  # what is enabled changes with the selection
MAX_UNDO = 20

TOOLS = [
    ToolSpec(
        "find_commands",
        "Find the app's commands for a few words, e.g. 'ripple delete', 'fade out', 'track volume'. "
        "Returns ids, labels, menu paths and parameter notes. Always find a command before running it.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A few words for what to do."},
                "limit": {"type": "integer", "description": "At most this many matches (default 8)."},
            },
            "required": ["query"],
        },
    ),
    ToolSpec(
        "run_command",
        "Run one command by id with JSON params as its parameter notes describe. Edits can be undone.",
        {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "A command id from find_commands."},
                "params": {"type": "object", "description": "Parameters, as the command's notes describe."},
            },
            "required": ["id"],
        },
    ),
    ToolSpec(
        "run_steps",
        "Run several commands in order; stops at the first failure. Each edit is its own undo step.",
        {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "params": {"type": "object"}},
                        "required": ["id"],
                    },
                }
            },
            "required": ["steps"],
        },
    ),
    ToolSpec(
        "inspect",
        "A summary of the project or session as JSON: tracks, clips and their ids, times in seconds, "
        "markers, selection. Use it to find what 'the second clip' or 'the vocals' is, and to check that "
        "a change did what was asked. Part 'full' gives every setting, and is long.",
        {
            "type": "object",
            "properties": {"part": {"type": "string", "description": "Optional part (see the instructions)."}},
        },
    ),
    ToolSpec(
        "undo",
        "Take back the last edits ('undo that').",
        {"type": "object", "properties": {"times": {"type": "integer", "description": "How many edits (default 1)."}}},
    ),
    ToolSpec(
        "say",
        "Show a short message to the user.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    ),
]


def compact(data: Any, limit: int) -> Any:
    """`data` as is when its JSON is short enough, else the start of its JSON, marked truncated."""
    text = json.dumps(data, separators=(",", ":"), ensure_ascii=False, default=str)
    if len(text) <= limit:
        return data
    return {"truncated": True, "json": text[:limit]}


class CraftTools:
    def __init__(
        self,
        client: CraftClient,
        *,
        may_change: Callable[[], bool],
        confirm: Confirm | None,
        say: Say | None = None,
        result_chars: int = 6000,
        inspect_chars: int = 16000,
    ):
        self.client = client
        self.app = client.app
        self.may_change = may_change
        self.confirm = confirm
        self._say = say
        self.result_chars = result_chars
        self.inspect_chars = inspect_chars
        self.log: list[dict[str, Any]] = []
        self._listed_at = 0.0

    def handlers(self) -> dict[str, Callable[..., Awaitable[dict[str, Any]]]]:
        return {
            "find_commands": self.find_commands,
            "run_command": self.run_command,
            "run_steps": self.run_steps,
            "inspect": self.inspect,
            "undo": self.undo,
            "say": self.say,
        }

    async def dispatch(self, name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        """One tool call from the model. Never raises: failures are results the model can read."""
        handler = self.handlers().get(name)
        if handler is None:
            return {"ok": False, "error": f"unknown tool {name}"}
        try:
            return await handler(**dict(args))
        except TypeError as exc:
            return {"ok": False, "error": f"bad arguments for {name}: {exc}"[:300]}
        except CraftError as exc:
            return {"ok": False, "error": str(exc)[:500]}

    # ------------------------------------------------------------------ tools
    async def _catalog(self):
        fresh = time.monotonic() - self._listed_at > CATALOG_MAX_AGE_S
        catalog = await self.client.catalog(refresh=fresh)
        if fresh:
            self._listed_at = time.monotonic()
        return catalog

    async def find_commands(self, query: str = "", limit: int = 8) -> dict[str, Any]:
        catalog = await self._catalog()
        n = max(1, min(int(limit), 20))
        found = []
        for c in catalog.search(str(query), limit=n * 3):
            ruling = judge(c.id, {}, c, app=self.app.title)
            if ruling.action == REFUSE:
                continue  # it could not run anyway: the user does it themselves
            found.append(c.brief() | ({"asks_first": True} if ruling.action == ASK else {}))
            if len(found) == n:
                break
        if not found:
            return {"ok": True, "commands": [], "hint": "No match. Try other words, or a menu name."}
        return {"ok": True, "commands": found}

    async def run_command(self, id: str = "", params: Any = None) -> dict[str, Any]:  # noqa: A002 - the model's word
        command = str(id).strip()
        params = {} if params is None else params
        if not isinstance(params, Mapping):
            return {"ok": False, "error": "params must be a JSON object"}
        catalog = await self._catalog()
        info = catalog.get(command)
        if info is None:  # added since it was listed?
            catalog = await self.client.catalog(refresh=True)
            info = catalog.get(command)
        ruling = judge(command, params, info, app=self.app.title)
        entry: dict[str, Any] = {"id": command, "params": dict(params), "ruling": ruling.action}
        self.log.append(entry)
        if ruling.action == REFUSE:
            entry["outcome"] = "refused"
            return {"ok": False, "refused": True, "error": ruling.reason}
        if not ruling.read_only and not self.may_change():
            entry["outcome"] = "dry-run"
            return {"ok": True, "dry_run": True, "would_run": {"id": command, "params": dict(params)}, "note": DRY_RUN_NOTE}
        if ruling.action == ASK:
            label = info.label if info and info.label else command
            if not await self._approved(f"{self.app.title}: {label} ({command}) {json.dumps(dict(params), ensure_ascii=False)}"):
                entry["outcome"] = "declined"
                return {"ok": False, "declined": True, "error": "the user said no, or did not answer; it did not run"}
        reply = await self.client.run(command, params)
        entry["outcome"] = "ok" if reply.ok else "failed"
        if not reply.ok:
            return {"ok": False, "error": reply.error}
        return {"ok": True, "result": compact(reply.data, self.result_chars)}

    async def run_steps(self, steps: Any = None) -> dict[str, Any]:
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "steps must be a non-empty list of {id, params}"}
        calls: list[tuple[str, Mapping[str, Any]]] = []
        for n, step in enumerate(steps, 1):
            if not isinstance(step, Mapping):
                return {"ok": False, "error": f"step {n} is not an object"}
            command = str(step.get("id") or step.get("command") or "").strip()
            params = step.get("params") or {}
            if not command or not isinstance(params, Mapping):
                return {"ok": False, "error": f"step {n} needs an id and object params"}
            calls.append((command, params))
        catalog = await self._catalog()
        if any(catalog.get(c) is None for c, _ in calls):
            catalog = await self.client.catalog(refresh=True)
        ruling, _ = judge_steps(calls, catalog, app=self.app.title)
        entry: dict[str, Any] = {"steps": [{"id": c, "params": dict(p)} for c, p in calls], "ruling": ruling.action}
        self.log.append(entry)
        if ruling.action == REFUSE:
            entry["outcome"] = "refused"
            return {"ok": False, "refused": True, "error": ruling.reason}
        if not ruling.read_only and not self.may_change():
            entry["outcome"] = "dry-run"
            return {"ok": True, "dry_run": True, "would_run": entry["steps"], "note": DRY_RUN_NOTE}
        if ruling.action == ASK and not await self._approved(f"{self.app.title}: {len(calls)} steps, including {ruling.reason}"):
            entry["outcome"] = "declined"
            return {"ok": False, "declined": True, "error": "the user said no, or did not answer; nothing ran"}
        reply = await self.client.batch(calls)
        entry["outcome"] = "ok" if reply.ok else "failed"
        if not reply.ok:
            return {"ok": False, "error": reply.error, "result": compact(reply.data, self.result_chars)}
        return {"ok": True, "result": compact(reply.data, self.result_chars)}

    async def inspect(self, part: str = "") -> dict[str, Any]:
        reply = await self.client.inspect(str(part or ""))
        if not reply.ok:
            return {"ok": False, "error": reply.error}
        return {"ok": True, "state": compact(reply.data, self.inspect_chars)}

    async def undo(self, times: int = 1) -> dict[str, Any]:
        n = max(1, min(int(times), MAX_UNDO))
        entry: dict[str, Any] = {"id": self.app.undo, "times": n, "ruling": RUN}
        self.log.append(entry)
        if not self.may_change():
            entry["outcome"] = "dry-run"
            return {"ok": True, "dry_run": True, "note": "Dry-run: nothing ran, so there is nothing to undo."}
        undone = 0
        for _ in range(n):
            reply = await self.client.run(self.app.undo, {})
            if not reply.ok:
                entry["outcome"] = f"undid {undone} of {n}"
                return {"ok": undone > 0, "undone": undone, "error": reply.error}
            undone += 1
        entry["outcome"] = "ok"
        return {"ok": True, "undone": undone}

    async def say(self, text: str = "") -> dict[str, Any]:
        if self._say is not None:
            result = self._say(str(text)[:300])
            if _inspect.isawaitable(result):
                await result
        return {"ok": True}

    async def _approved(self, summary: str) -> bool:
        """The user's answer, from the app or the terminal. No way to ask, an error, or
        anything but an explicit yes means no."""
        if self.confirm is None:
            return False
        try:
            return await self.confirm(summary) is True
        except Exception:
            return False
