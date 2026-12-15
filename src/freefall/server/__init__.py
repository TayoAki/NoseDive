"""WebSocket sessions and an owner-only local control channel."""

import asyncio
import json
import struct
from pathlib import Path

from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed

from .dispatch import DryRunOnly
from .link import Handshake, LinkRefused, load_token, private_dir
from .session import Session

__all__ = ["Hub", "Session", "private_dir", "serve", "socket_path"]


def socket_path(port):
    return private_dir(Path.home() / ".freefall") / f"control-{port}.sock"


class Hub:
    def __init__(self, cfg, *, deciders=None, token=None):
        self.cfg = cfg
        self.deciders = deciders  # test seam, see Session
        # The link token (see link.py). None leaves the link unauthenticated: only
        # code that builds a Hub in-process does that; `serve` always passes one.
        self.token = token
        self.link_timeout_s = 10.0  # how long a client has to answer the brain's proof with its own
        self.sessions = set()

    async def websocket(self, ws):
        if ws.request.path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
            return
        s = Session(self.cfg, ws, deciders=self.deciders)
        try:
            raw = await asyncio.wait_for(ws.recv(), 10)
            if not isinstance(raw, str):
                raise ValueError
            first = json.loads(raw)
            if not isinstance(first["data"], dict):
                raise ValueError
            if first["type"] != "session.create":
                raise ValueError
            link = Handshake(self.token)
            auth = link.answer(first["data"])
            await s.create(first["data"], auth=auth)
            if auth is not None:
                # Nothing else is read, and no session exists for MCP to drive,
                # until the client has shown that it holds the token too.
                try:
                    reply = await asyncio.wait_for(ws.recv(), self.link_timeout_s)
                except TimeoutError:
                    raise LinkRefused("link authentication timed out") from None
                link.verify(reply)
            await s.ready()
            self.sessions.add(s)
            async for msg in ws:
                try:
                    await s.receive(msg)
                except DryRunOnly as exc:
                    await s.emit("error", code="dry_run_only", message=str(exc))
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                    OverflowError,
                    SyntaxError,
                    struct.error,
                    OSError,
                ):
                    await s.emit(
                        "error",
                        code="bad_event",
                        message="Invalid event or busy session",
                    )
        except LinkRefused as exc:
            await ws.close(1008, exc.reason)
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, TimeoutError):
            await ws.close(1008, "invalid session.create or missing consent")
        except ConnectionClosed:
            pass
        finally:
            self.sessions.discard(s)
            await s.close()

    async def control(self, reader, writer):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            result: dict[str, object]
            if not self.sessions:
                result = {"offline": True}
            elif len(self.sessions) > 1:
                raise ValueError("connect only one app for MCP control")
            else:
                result = {"value": await next(iter(self.sessions)).call(**req)}
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception:
            result = {"error": "control request failed"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()


async def serve(host, port, cfg):
    hub = Hub(cfg, token=load_token())
    async with listen(hub.websocket, host, port, max_size=8 << 20, origins=[None]):
        async with await asyncio.start_unix_server(hub.control, socket_path(port)):
            await asyncio.Future()
