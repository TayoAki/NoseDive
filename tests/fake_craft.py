"""A stand-in for `filmcraft-cli mcp` and `soundcraft-cli mcp`, for tests.

It speaks MCP over stdio with each app's real tool names and argument shapes
(strictly: an unknown argument is an error, as in FilmCraft), keeps a tiny
project with an undo history, and appends every command it runs to --log, so a
test can tell what reached the app and what the safety rule kept away.

    python tests/fake_craft.py filmcraft|soundcraft [--no-window] [--log FILE] [--crash-after N]
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any, Callable

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

TICKS = 254_016_000_000


def wrapper(folder: Path, app: str, *extra: str) -> tuple[str, Path]:
    """An executable that starts this stand-in for `app`, as filmcraft-cli / soundcraft-cli would,
    and the log it writes each command that reached the app to."""
    log = folder / f"{app}.log"
    script = folder / f"{app}-cli"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).resolve()}" {app} "$@" {" ".join(extra)} --log "{log}"\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script), log


def ran(log: Path) -> list[str]:
    """The commands that reached the app, in order."""
    return [json.loads(line)["id"] for line in log.read_text().splitlines()] if log.exists() else []


class EngineError(Exception):
    pass


RATE = 48_000  # SoundCraft's positions are samples


def new_state(app: str) -> dict[str, Any]:
    if app == "filmcraft":
        tracks = [
            {"id": 1, "short": "V1", "name": "Video 1", "kind": "video",
             "clips": [{"id": 11, "name": "Launch", "start": 0, "duration": 5 * TICKS, "gainDb": 0.0},
                       {"id": 12, "name": "Landing", "start": 5 * TICKS, "duration": 4 * TICKS, "gainDb": 0.0}]},
            {"id": 2, "short": "A1", "name": "Audio 1", "kind": "audio",
             "clips": [{"id": 21, "name": "Score", "start": 0, "duration": 9 * TICKS, "gainDb": 0.0}]},
        ]
    else:
        tracks = [
            {"id": 1, "name": "Kick", "volume_db": 0.0, "mute": False, "inserts": [],
             "clips": [{"id": 101, "name": "Kick 1", "start": 0, "end": 4 * RATE}]},
            {"id": 2, "name": "Vocals", "volume_db": -3.0, "mute": False, "inserts": [],
             "clips": [{"id": 201, "name": "Verse", "start": 2 * RATE, "end": 6 * RATE}]},
        ]
    return {"tracks": tracks, "markers": [], "bins": [], "files": [], "prefs": {}, "playing": False}


class Engine:
    def __init__(self, app: str):
        self.app = app
        self.state = new_state(app)
        self.undo: list[tuple[str, dict[str, Any]]] = []
        self.redo: list[tuple[str, dict[str, Any]]] = []
        Spec = tuple[str, str, list[str], str, bool, Callable[[dict[str, Any]], Any]]
        film: list[Spec] = [
            ("timeline.razor", "Razor", [], '{"time":ticks,"track":"V1"|id?}', True, self.razor),
            ("clip.gain", "Clip Gain", ["Clip", "Audio Gain"], '{"clip":id,"db":number}', True, self.clip_gain),
            ("edit.rippleDelete", "Ripple Delete", ["Edit"], '{"clips":[id]}', True, self.ripple_delete),
            ("markers.add", "Add Marker", ["Markers"], '{"time":ticks,"name":string?}', True, self.add_marker),
            ("file.newBin", "New Bin", ["File", "New"], '{"name":string}', True, self.new_bin),
            ("file.save", "Save", ["File"], "{}", False, lambda p: self.write("project.fcproj")),
            ("file.saveAs", "Save As...", ["File"], '{"path":string}', False, lambda p: self.write(p["path"])),
            ("file.exportOtio", "Export OTIO...", ["File", "Export"], '{"path":string}', False, lambda p: self.write(p["path"])),
            ("prefs.set", "Set Preferences", [], '{"key":string,"value":any}', False, self.set_pref),
            ("history.clear", "Clear History", ["Edit", "History"], "{}", False, self.clear_history),
            ("sequence.inspect", "Inspect Sequence", [], "{}", False, lambda p: self.inspect()),
        ]
        sound: list[Spec] = [
            ("mix.volume", "Volume", ["Track"], '{"track":name|id,"db":number}', True, self.volume),
            ("mix.mute", "Mute", ["Track"], '{"track":name|id}', True, self.mute),
            ("mix.insert", "Insert Plug-in", ["Track"], '{"track":name|id,"plugin":string}', True, self.insert),
            ("markers.add", "Add Marker", ["Event"], '{"at":samples|{"seconds":x}|"bars_beats:..","name":string?}', True, self.add_marker),
            ("transport.play", "Play", ["Transport"], "{}", False, self.play),
            ("session.save", "Save Session", ["File"], "{}", False, lambda p: self.write("session.scraft")),
            ("session.save_as", "Save Session As...", ["File"], '{"path":string}', False, lambda p: self.write(p["path"])),
            ("file.bounce_mix", "Bounce Mix...", ["File", "Bounce to"], '{"path":string,"format":"wav"|"aiff"|"flac"?}', False, lambda p: self.write(p["path"])),
            ("setup.preferences", "Preferences...", ["Setup"], '{"key":string,"value":any}', False, self.set_pref),
            ("options.destructive_record", "Destructive Record", ["Options"], "{value?: bool}", False, self.set_pref),
            ("session.inspect", "Inspect Session", [], "{detail?: summary|full}", False, lambda p: self.inspect()),
        ]
        common: list[Spec] = [
            ("edit.undo", "Undo", ["Edit"], "{}", False, lambda p: self.step(self.undo, self.redo)),
            ("edit.redo", "Redo", ["Edit"], "{}", False, lambda p: self.step(self.redo, self.undo)),
            ("debug.sleep", "Sleep", [], '{"seconds":number}', False, lambda p: time.sleep(float(p.get("seconds", 0))) or {"slept": True}),
            ("debug.env", "Environment", [], "{}", False, lambda p: {"names": sorted(os.environ)}),
        ]
        self.specs = {s[0]: s for s in (film if app == "filmcraft" else sound) + common}

    # ------------------------------------------------------------- commands
    def command_list(self) -> list[dict[str, Any]]:
        out = []
        for cid, label, menu, params, _, _ in self.specs.values():
            entry: dict[str, Any] = {"id": cid, "label": label, "menu": menu, "shortcut": None, "params": params, "enabled": True}
            if cid == "edit.undo" and not self.undo or cid == "edit.redo" and not self.redo:
                entry["enabled"] = False
                reason = "Nothing to undo" if cid == "edit.undo" else "Nothing to redo"
                entry["disabled_reason" if self.app == "soundcraft" else "disabledReason"] = reason
            out.append(entry)
        return out

    def execute(self, cid: str, params: dict[str, Any]) -> Any:
        spec = self.specs.get(cid)
        if spec is None:
            raise EngineError(f"unknown command {cid}")
        _, label, _, _, undoable, run = spec
        before = copy.deepcopy(self.state)
        result = run(params)
        if undoable:
            self.undo.append((label, before))
            self.redo.clear()
        return result if result is not None else {"ok": True}

    def step(self, source: list, target: list) -> dict[str, Any]:
        if not source:
            raise EngineError("nothing to undo" if source is self.undo else "nothing to redo")
        label, state = source.pop()
        target.append((label, copy.deepcopy(self.state)))
        self.state = state
        return {"undone" if target is self.redo else "redone": label}

    def track(self, ref: Any) -> dict[str, Any]:
        for t in self.state["tracks"]:
            if ref in (t["id"], t["name"], t.get("short")):
                return t
        raise EngineError(f"no such track {ref!r}")

    def clip(self, ref: Any) -> dict[str, Any]:
        for t in self.state["tracks"]:
            for c in t["clips"]:
                if c["id"] == ref:
                    return c
        raise EngineError(f"no such clip {ref!r}")

    def razor(self, p: dict[str, Any]) -> dict[str, Any]:
        t = self.track(p.get("track", "V1"))
        at = int(p["time"])
        for i, c in enumerate(t["clips"]):
            if c["start"] < at < c["start"] + c["duration"]:
                new = dict(c, id=max(x["id"] for tr in self.state["tracks"] for x in tr["clips"]) + 1,
                           start=at, duration=c["start"] + c["duration"] - at)
                c["duration"] = at - c["start"]
                t["clips"].insert(i + 1, new)
                return {"split": [c["id"], new["id"]]}
        raise EngineError("no clip under that time on that track")

    def clip_gain(self, p: dict[str, Any]) -> dict[str, Any]:
        c = self.clip(p["clip"])
        c["gainDb"] = float(p["db"])
        return {"clip": c["id"], "gainDb": c["gainDb"]}

    def ripple_delete(self, p: dict[str, Any]) -> dict[str, Any]:
        gone = set(p.get("clips") or [])
        for t in self.state["tracks"]:
            t["clips"] = [c for c in t["clips"] if c["id"] not in gone]
        return {"deleted": sorted(gone)}

    def add_marker(self, p: dict[str, Any]) -> dict[str, Any]:
        at = p.get("time", p.get("at", 0))
        if isinstance(at, dict) and "seconds" in at:
            at = round(float(at["seconds"]) * (TICKS if self.app == "filmcraft" else RATE))
        marker = {"id": 900 + len(self.state["markers"]), "name": p.get("name", ""), "start": at}
        self.state["markers"].append(marker)
        return {"marker": marker["id"]}

    def new_bin(self, p: dict[str, Any]) -> dict[str, Any]:
        self.state["bins"].append(p.get("name", "Bin"))
        return {"bins": list(self.state["bins"])}

    def volume(self, p: dict[str, Any]) -> dict[str, Any]:
        t = self.track(p["track"])
        t["volume_db"] = float(p["db"])
        return {"track": t["name"], "volume_db": t["volume_db"]}

    def mute(self, p: dict[str, Any]) -> dict[str, Any]:
        t = self.track(p["track"])
        t["mute"] = not t["mute"]
        return {"track": t["name"], "mute": t["mute"]}

    def insert(self, p: dict[str, Any]) -> dict[str, Any]:
        t = self.track(p["track"])
        t["inserts"].append(p["plugin"])
        return {"track": t["name"], "inserts": t["inserts"]}

    def play(self, p: dict[str, Any]) -> dict[str, Any]:
        self.state["playing"] = True
        return {"playing": True}

    def write(self, path: str) -> dict[str, Any]:
        self.state["files"].append(path)
        return {"written": path}

    def set_pref(self, p: dict[str, Any]) -> dict[str, Any]:
        self.state["prefs"].update(p)
        return {"prefs": self.state["prefs"]}

    def clear_history(self, p: dict[str, Any]) -> dict[str, Any]:
        self.undo.clear()
        self.redo.clear()
        return {"cleared": True}

    def inspect(self) -> dict[str, Any]:
        """The state in the shape the real app's inspection has (only the fields Freefall reads, and a few more)."""
        undo = self.undo[-1][0] if self.undo else None
        if self.app == "filmcraft":
            def track(t: dict[str, Any]) -> dict[str, Any]:
                items = [{"item": i, "clip": c["id"], "name": c["name"], "start": c["start"], "end": c["start"] + c["duration"],
                          "duration": c["duration"], "gainDb": c["gainDb"], "speed": 1.0, "reverse": False, "enabled": True,
                          "link": None, "effects": [{"effect": "motion", "enabled": True, "params": {"scale": {"Float": 100.0}}},
                                                    {"effect": "opacity", "enabled": True, "params": {}}]}
                         for i, c in enumerate(t["clips"])]
                return {"id": t["id"], "name": t["name"], "muted": False, "locked": False, "solo": False, "items": items, "transitions": []}
            end = max((c["start"] + c["duration"] for t in self.state["tracks"] for c in t["clips"]), default=0)
            return {"id": 7, "name": "Main Edit", "duration": end, "playhead": 0, "in": None, "out": None, "selection": [],
                    "settings": {"frameRate": "25"}, "undo": undo,
                    "video": [track(t) for t in self.state["tracks"] if t["kind"] == "video"],
                    "audio": [track(t) for t in self.state["tracks"] if t["kind"] == "audio"],
                    "markers": [dict(m, duration=0, kind="Comment") for m in self.state["markers"]]}
        end = max((c["end"] for t in self.state["tracks"] for c in t["clips"]), default=0)
        return {"name": "Fake Song", "sample_rate": RATE, "length_samples": end, "tempo": [{"bpm": 120.0, "tick": 0}],
                "selection": {"tracks": [], "clips": [], "start": 0, "end": 0},
                "transport": {"playing": self.state["playing"], "recording": False, "position": 0},
                "undo": undo, "redo": None, "dirty": bool(self.undo), "busses": [],
                "tracks": [{"id": t["id"], "name": t["name"], "kind": "audio", "volume_db": t["volume_db"], "pan": 0.0,
                            "mute": t["mute"], "solo": False, "record_arm": False, "sends": [], "output": "Main",
                            "inserts": [{"plugin": name, "bypass": False, "slot": i} for i, name in enumerate(t["inserts"])],
                            "clips": [dict(c) for c in t["clips"]]} for t in self.state["tracks"]],
                "markers": [dict(m, end=m["start"], kind="Marker") for m in self.state["markers"]]}


def tool(name: str, props: dict[str, Any], required: tuple[str, ...] = ()) -> types.Tool:
    return types.Tool(name=name, inputSchema={"type": "object", "properties": props, "required": list(required)})


def build(app: str, window: bool, log: str | None, crash_after: int | None) -> Server:
    engine = Engine(app)
    server: Server = Server(app)
    calls = {"n": 0}
    if app == "filmcraft":
        tools = [
            tool("command_list", {"filter": {"type": "string"}, "enabled_only": {"type": "boolean"}}),
            tool("command_run", {"id": {"type": "string"}, "params": {"type": "object"}}, ("id",)),
            tool("command_batch", {"steps": {"type": "array"}, "stop_on_error": {"type": "boolean"}}, ("steps",)),
            tool("doc_inspect", {}), tool("project_inspect", {}), tool("sequence_inspect", {}), tool("ui_inspect", {}),
        ]
    else:
        tools = [
            tool("list_commands", {"filter": {"type": "string"}}),
            tool("execute", {"command": {"type": "string"}, "params": {"type": "object"}}, ("command",)),
            tool("batch", {"calls": {"type": "array"}, "keep_going": {"type": "boolean"}}, ("calls",)),
            tool("inspect_session", {"detail": {"type": "string"}}),
        ] + ([tool("ui_inspect", {})] if window else [])
    allowed = {t.name: set(t.inputSchema["properties"]) for t in tools}

    def record(cid: str, params: dict[str, Any]) -> None:
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"id": cid, "params": params}) + "\n")

    def run(cid: str, params: dict[str, Any]) -> Any:
        record(cid, params)
        return engine.execute(cid, params)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return tools

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        calls["n"] += 1
        if crash_after is not None and calls["n"] > crash_after:
            os._exit(3)  # the app's server dies mid-session
        if name not in allowed:
            raise EngineError(f"unknown tool {name}")
        unknown = set(arguments or {}) - allowed[name]
        if unknown:
            raise EngineError(f"unknown argument {', '.join(sorted(unknown))} for {name}")
        a = arguments or {}
        if name in ("command_list", "list_commands"):
            out: Any = engine.command_list()
        elif name in ("command_run", "execute"):
            cid = a["id"] if name == "command_run" else a["command"]
            out = run(cid, a.get("params") or {})
        elif name == "command_batch":
            results, failed = [], 0
            for st in a["steps"]:
                try:
                    results.append({"ok": True, "result": run(st["id"], st.get("params") or {})})
                except EngineError as exc:
                    failed += 1
                    results.append({"ok": False, "error": str(exc)})
                    if a.get("stop_on_error", True):
                        break
            out = {"completed": len(results) - failed, "failed": failed, "results": results}
            if failed:
                raise EngineError(json.dumps(out))
        elif name == "batch":
            results, failed = [], 0
            for c in a["calls"]:
                try:
                    results.append({"command": c["command"], "ok": True, "result": run(c["command"], c.get("params") or {})})
                except EngineError as exc:
                    failed += 1
                    results.append({"command": c["command"], "ok": False, "error": str(exc)})
                    if not a.get("keep_going", False):
                        break
            out = results
            if failed:
                raise EngineError(json.dumps(out))
        elif name in ("sequence_inspect", "inspect_session"):
            out = engine.inspect()
        elif name == "project_inspect":
            out = {"bins": engine.state["bins"]}
        elif name == "doc_inspect":
            out = {"project": {"bins": engine.state["bins"]}, "sequence": engine.inspect()}
        elif name == "ui_inspect":
            if not window:
                raise EngineError("this tool needs the open FilmCraft window, and this MCP session works without one")
            out = {"workspace": "Editing"}
        else:
            raise EngineError(f"unknown tool {name}")
        return [types.TextContent(type="text", text=json.dumps(out, indent=2))]

    return server


async def main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("app", choices=["filmcraft", "soundcraft", "other"])
    ap.add_argument("mcp", nargs="?")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--no-window", action="store_true")
    ap.add_argument("--log")
    ap.add_argument("--crash-after", type=int)
    args = ap.parse_args(argv)
    window = not (args.no_window or args.headless or args.demo)
    server = build("filmcraft" if args.app == "other" else args.app, window, args.log, args.crash_after)
    if args.app == "other":  # a server that is not a Craft app: no command tools at all
        @server.list_tools()
        async def nothing() -> list[types.Tool]:
            return [tool("hello", {})]
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
