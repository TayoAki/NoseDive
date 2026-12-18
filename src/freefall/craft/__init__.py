"""Voice control for the Craft apps (FilmCraft, SoundCraft) through their own commands.

Freefall's screen agent clicks pixels. The Craft apps do not need that: every
action in them is a named command served over MCP. This package connects to
that server and gives a voice model a handful of tools over it, with a safety
rule of its own (policy.py): edits run and "undo" is the net; anything that
touches files or leaves the undo history asks the user first.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import TextIO

from .apps import APPS, FILMCRAFT, SOUNDCRAFT, CraftApp, get_app
from .catalog import Catalog, CommandInfo, words
from .client import CraftClient, CraftError, Reply
from .policy import ASK, REFUSE, RUN, Ruling, judge, judge_steps
from .prompt import craft_prompt
from .tools import TOOLS, CraftTools

__all__ = [
    "APPS", "ASK", "FILMCRAFT", "REFUSE", "RUN", "SOUNDCRAFT", "TOOLS", "Catalog", "CommandInfo", "CraftApp",
    "CraftClient", "CraftError", "CraftTools", "MODES", "Reply", "Ruling", "craft_prompt", "get_app", "judge",
    "judge_steps", "mcp_args", "open_client", "resolve_cli", "words",
]

# window: the open app, once the user lets agents into it. headless: an engine of its
# own with no window (an empty project). demo: headless, starting from the app's demo.
MODES = ("window", "headless", "demo")
WINDOW_TOOL = "ui_inspect"


def resolve_cli(app: CraftApp, configured: str = "") -> str:
    """The absolute path of the app's MCP executable: the configured one, else the app's CLI on PATH."""
    given = configured.strip()
    found = str(Path(given).expanduser()) if given else shutil.which(app.cli)
    if not found:
        raise CraftError(
            f"{app.cli} was not found on PATH. In a {app.title} checkout run: cargo install --path apps/{app.cli} --locked "
            f"(or set craft_cli to the executable's full path)"
        )
    path = Path(found)
    if not path.is_absolute():
        on_path = shutil.which(found)
        if on_path is None:
            raise CraftError(f"{found} is not a full path and is not on PATH")
        path = Path(on_path)
    if not path.is_file() or not os.access(path, os.X_OK):
        raise CraftError(f"{path} is not an executable file")
    return str(path)


def mcp_args(mode: str) -> list[str]:
    if mode not in MODES:
        raise CraftError(f"unknown craft mode {mode!r}; use one of {', '.join(MODES)}")
    return ["mcp"] + ({"window": [], "headless": ["--headless"], "demo": ["--demo"]}[mode])


async def open_client(
    app: CraftApp, cli: str, mode: str, *, call_timeout_s: float = 60.0, errlog: TextIO | None = None
) -> CraftClient:
    """Start the app's MCP server and check it is the session the user expects.

    In window mode both apps quietly fall back to a session without a window when
    the user has not let agents in. Edits would then land somewhere nobody can see,
    so a window-only tool is tried first and its failure stops here."""
    client = CraftClient(app, cli, mcp_args(mode), call_timeout_s=call_timeout_s, errlog=errlog)
    await client.start()
    if mode == "window":
        reply = await client.call(WINDOW_TOOL, {}) if WINDOW_TOOL in client.tools else None
        if reply is None or not reply.ok:
            await client.close()
            raise CraftError(
                f"{app.title} is not letting agents use its window, so changes would go to a session nobody can see. "
                f"Open {app.title} and turn on {app.agents_setting}, or use the headless or demo mode."
            )
    return client
