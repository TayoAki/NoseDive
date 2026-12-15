"""Shared helpers for tests that speak the brain's wire protocol as a client would.

`client()` starts a real hub on a unix socket, connects, completes `session.create`
and sends one frame, so a test begins where an app session begins.
"""
import asyncio
import json
from contextlib import asynccontextmanager
from io import BytesIO
from tempfile import TemporaryDirectory

from PIL import Image
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve

from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.server import Hub
from freefall.server.link import PROTOCOL
from freefall.server.session import HEADER


def frame(seq=17, color="white"):
    buf = BytesIO()
    Image.new("RGB", (128, 96), color).save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def until(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            assert event["session"] and event["id"] and event["ts"] >= 0
            data = event["data"]
            if event["type"] == kind and fields.items() <= data.items():
                return data
            assert event["type"] != "computer.commands", event


@asynccontextmanager
async def client(mode="dry-run", *, config=None, deciders="fake", modes=("dry-run", "background", "drive"), **create):
    """An app session. By default the checker is a scripted double injected in code (no
    config value can select one outside dry-run); pass deciders=None to use the config's."""
    if deciders == "fake":
        deciders = lambda spec, cfg: FakeDecider()  # noqa: E731
    hub = Hub(config or Config(provider="fake", decider="local", stt="fake:search"), deciders=deciders)
    with TemporaryDirectory(dir="/tmp") as tmp:
        path = tmp + "/ws"
        async with (
            unix_serve(hub.websocket, path),
            unix_connect(path, uri="ws://localhost/v1/session") as ws,
        ):
            await send(ws, "session.create", protocol=PROTOCOL, mode=mode, modes=list(modes), **create)
            await until(ws, "session.created", brain="freefall/0.2")
            await until(ws, "computer.label.updated", label="Listening")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def ack(ws, c, ok=True):
    await send(
        ws,
        "computer.command.results",
        results=[
            dict(cmd_id=c["cmd_id"], at=1, ok=ok, error="" if ok else "stale_target")
        ],
    )
