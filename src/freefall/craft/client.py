"""A connection to a Craft app's MCP server (`filmcraft-cli mcp`, `soundcraft-cli mcp`).

The server is a child process spoken to over stdio. One background task owns
the connection for its whole life: the MCP library opens and closes it inside
task-scoped contexts, and Live mode starts and stops from different tasks.
Calls are queued to that task and answered in order.

The child gets the MCP library's minimal default environment (HOME, PATH,
USER and the like), not Freefall's: model keys stay out of the app's process.
Its stderr goes to a private temporary file unless the caller gives one, and
the end of it is quoted when the server will not start.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Mapping, Sequence, TextIO

from .apps import CraftApp
from .catalog import Catalog, parse_commands

START_TIMEOUT_S = 30.0


class CraftError(RuntimeError):
    """The app's MCP server could not be reached, or is not the app we expected."""


def _cause(exc: BaseException) -> BaseException:
    """The first real error inside the exception groups the MCP library's task groups raise."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


@dataclass
class Reply:
    """One tool call's outcome. `data` is the parsed JSON (or text) the tool returned."""

    ok: bool
    data: Any = None
    error: str = ""


def _parse(result: Any) -> Reply:
    """A CallToolResult as a Reply: structured content when given, else the first text, as JSON when it is."""
    texts = [getattr(c, "text", "") for c in getattr(result, "content", []) or [] if getattr(c, "type", "") == "text"]
    data: Any = getattr(result, "structuredContent", None)
    if data is None and texts:
        try:
            data = json.loads(texts[0])
        except (ValueError, TypeError):
            data = "\n".join(texts)
    if getattr(result, "isError", False):
        message = data if isinstance(data, str) else json.dumps(data) if data is not None else "the command failed"
        if isinstance(data, Mapping) and isinstance(data.get("error"), str):
            message = data["error"]
        return Reply(False, data, str(message)[:2000])
    return Reply(True, data)


class CraftClient:
    def __init__(
        self,
        app: CraftApp,
        command: str,
        args: Sequence[str] = ("mcp",),
        *,
        call_timeout_s: float = 60.0,
        errlog: TextIO | None = None,
        env: Mapping[str, str] | None = None,
    ):
        self.app = app
        self.command = command
        self.args = list(args)
        self.call_timeout_s = call_timeout_s
        self.errlog = errlog
        self._errfile: TextIO | None = None  # ours when the caller gave no errlog
        self.env = dict(env) if env is not None else None
        self.tools: set[str] = set()
        self._requests: asyncio.Queue[tuple[str, dict[str, Any], asyncio.Future[Any]] | None] = asyncio.Queue()
        self._owner: asyncio.Task[None] | None = None
        self._closed = False
        self._catalog: Catalog | None = None

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        if self._owner is not None:
            return
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._owner = asyncio.create_task(self._own(ready), name=f"craft-mcp-{self.app.name}")
        try:
            await asyncio.wait_for(asyncio.shield(ready), START_TIMEOUT_S)
        except TimeoutError:
            said = self._said()
            await self.close()
            raise CraftError(
                f"{self.app.title}'s MCP server ({self.command}) did not answer within {START_TIMEOUT_S:.0f} s{said}"
            ) from None
        except CraftError:
            await self.close()
            raise

    async def close(self) -> None:
        self._closed = True
        owner, self._owner = self._owner, None
        if owner is not None:
            await self._requests.put(None)
            try:
                await asyncio.wait_for(asyncio.shield(owner), 5.0)
            except (TimeoutError, Exception):
                owner.cancel()
                await asyncio.gather(owner, return_exceptions=True)
        errfile, self._errfile = self._errfile, None
        if errfile is not None:
            errfile.close()

    def _said(self) -> str:
        """The end of what the server wrote to stderr, when it is ours to read."""
        if self._errfile is None:
            return ""
        try:
            self._errfile.flush()
            self._errfile.seek(0)
            text = " ".join(self._errfile.read().split())
        except (OSError, ValueError):
            return ""
        return f". It said: {text[-300:]}" if text else ""

    async def __aenter__(self) -> "CraftClient":
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def _own(self, ready: asyncio.Future[None]) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=self.command, args=self.args, env=self.env)
        errlog = self.errlog
        if errlog is None:
            errlog = self._errfile = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")
        try:
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    self.tools = {t.name for t in listed.tools}
                    missing = self.app.required_tools() - self.tools
                    if missing:
                        raise CraftError(
                            f"{self.command} does not look like {self.app.title}'s MCP server: it has no "
                            f"{', '.join(sorted(missing))} tool"
                        )
                    ready.set_result(None)
                    while True:
                        item = await self._requests.get()
                        if item is None:
                            return
                        tool, arguments, answer = item
                        try:
                            result = await session.call_tool(tool, arguments, read_timeout_seconds=timedelta(seconds=self.call_timeout_s))
                        except Exception as exc:  # a timeout or a broken pipe: report it to that caller
                            if not answer.done():
                                answer.set_exception(CraftError(f"{self.app.title} did not answer {tool}: {type(exc).__name__}: {exc}"[:400]))
                            continue
                        if not answer.done():
                            answer.set_result(result)
        except Exception as exc:
            cause = _cause(exc)
            error = cause if isinstance(cause, CraftError) else CraftError(
                f"could not run {self.app.title}'s MCP server ({self.command}): {type(cause).__name__}: {cause}"[:300]
                + self._said()
            )
            if not ready.done():
                ready.set_exception(error)
        finally:
            self._closed = True
            while not self._requests.empty():  # nobody will answer these now
                item = self._requests.get_nowait()
                if item is not None and not item[2].done():
                    item[2].set_exception(CraftError(f"{self.app.title}'s MCP server stopped"))

    # ------------------------------------------------------------------ calls
    async def call(self, tool: str, arguments: Mapping[str, Any]) -> Reply:
        """Call one tool of the app's server. Never raises for the tool's own failure: that is a Reply."""
        if self._closed or self._owner is None or self._owner.done():
            return Reply(False, None, f"{self.app.title} is not connected")
        answer: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        await self._requests.put((tool, dict(arguments), answer))
        try:
            result = await asyncio.wait_for(answer, self.call_timeout_s + 5)
        except TimeoutError:
            return Reply(False, None, f"{self.app.title} did not answer {tool} within {self.call_timeout_s:.0f} s")
        except CraftError as exc:
            return Reply(False, None, str(exc))
        return _parse(result)

    async def catalog(self, refresh: bool = False) -> Catalog:
        """The app's commands. Listed once, and again when asked to (what is enabled changes with the selection)."""
        if self._catalog is None or refresh:
            reply = await self.call(self.app.list_tool, {})
            if not reply.ok:
                if self._catalog is not None:
                    return self._catalog
                raise CraftError(f"{self.app.title} would not list its commands: {reply.error}")
            self._catalog = Catalog(parse_commands(reply.data))
        return self._catalog

    async def run(self, command: str, params: Mapping[str, Any]) -> Reply:
        return await self.call(self.app.run_tool, self.app.run_args(command, params))

    async def batch(self, steps: Sequence[tuple[str, Mapping[str, Any]]]) -> Reply:
        return await self.call(self.app.batch_tool, self.app.batch_args(steps))

    async def inspect(self, part: str = "") -> Reply:
        spec = self.app.inspect.get(part)
        if spec is None:
            known = ", ".join(sorted(p for p in self.app.inspect if p)) or "none"
            return Reply(False, None, f"unknown part {part!r}; parts: {known}")
        tool, arguments = spec
        reply = await self.call(tool, arguments)
        summary = self.app.summaries.get(part)
        if reply.ok and summary is not None:
            try:
                reply.data = summary(reply.data)
            except Exception:  # an app version this summary does not know: send the app's own JSON instead
                pass
        return reply
