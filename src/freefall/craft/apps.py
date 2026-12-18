"""The Craft apps Freefall can drive by voice, and how each one's MCP server names things.

FilmCraft (a video editor) and SoundCraft (a music workstation) expose every
menu item, button and drag as a command with an id and JSON parameters, and
both serve those commands over MCP (`filmcraft-cli mcp`, `soundcraft-cli mcp`).
The two servers name their tools differently; `CraftApp` is the one place that
knows the difference.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

TICKS_PER_SECOND = 254_016_000_000  # FilmCraft's time unit


@dataclass(frozen=True)
class CraftApp:
    name: str  # "filmcraft"
    title: str  # "FilmCraft"
    kind: str  # what it is, for the model: "a video editor"
    cli: str  # the executable that serves MCP
    list_tool: str
    run_tool: str
    batch_tool: str
    # How the app's commands name their own id and parameters in a run or batch call.
    id_key: str
    batch_key: str
    stop_key: str  # the batch option that stops at the first failure ...
    stop_value: bool  # ... and the value that means "stop"
    # inspect parts: name -> (tool, arguments). "" is the default part.
    inspect: Mapping[str, tuple[str, Mapping[str, Any]]] = field(default_factory=dict)
    undo: str = "edit.undo"
    redo: str = "edit.redo"
    # How positions and lengths are written, for the model.
    time_note: str = ""
    # Where the user lets agents into the open window.
    agents_setting: str = ""
    # Shortens an inspect result for the model: part -> function. Parts without one are sent whole.
    summaries: Mapping[str, Callable[[Any], Any]] = field(default_factory=dict)

    def required_tools(self) -> set[str]:
        return {self.list_tool, self.run_tool, self.batch_tool} | {tool for tool, _ in self.inspect.values()}

    def run_args(self, command: str, params: Mapping[str, Any]) -> dict[str, Any]:
        return {self.id_key: command, "params": dict(params)}

    def batch_args(self, steps: Sequence[tuple[str, Mapping[str, Any]]]) -> dict[str, Any]:
        return {self.batch_key: [self.run_args(c, p) for c, p in steps], self.stop_key: self.stop_value}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _seconds(ticks: Any, per_second: float = TICKS_PER_SECOND) -> float | None:
    return round(ticks / per_second, 3) if isinstance(ticks, (int, float)) and not isinstance(ticks, bool) else None


# Effects every FilmCraft clip carries; only the others are worth the model's attention.
_STANDARD_EFFECTS = frozenset({"motion", "opacity", "time_remap", "volume", "channel_volume", "panner"})


def summarize_sequence(data: Any) -> Any:
    """FilmCraft's active sequence in a few lines per clip, times in seconds."""
    if not isinstance(data, Mapping):
        return data
    tracks = []
    for kind in ("video", "audio"):
        for t in _list(data.get(kind)):
            if not isinstance(t, Mapping):
                continue
            clips = []
            for c in _list(t.get("items")):
                if not isinstance(c, Mapping):
                    continue
                clip: dict[str, Any] = {"clip": c.get("clip"), "name": c.get("name"), "start_s": _seconds(c.get("start")), "end_s": _seconds(c.get("end"))}
                if c.get("link") is not None:
                    clip["link_group"] = c["link"]  # shared by a video clip and its own audio
                if c.get("gainDb"):
                    clip["gainDb"] = c["gainDb"]
                if c.get("speed") not in (None, 1, 1.0):
                    clip["speed"] = c["speed"]
                if c.get("reverse"):
                    clip["reverse"] = True
                if c.get("enabled") is False:
                    clip["enabled"] = False
                effects = [e["effect"] for e in _list(c.get("effects"))
                           if isinstance(e, Mapping) and isinstance(e.get("effect"), str) and e["effect"] not in _STANDARD_EFFECTS]
                if effects:
                    clip["effects"] = effects
                clips.append(clip)
            track = {"id": t.get("id"), "name": t.get("name"), "kind": kind, "clips": clips}
            for flag in ("muted", "locked", "solo"):
                if t.get(flag):
                    track[flag] = True
            transitions = [{"id": x.get("id"), "effect": x.get("effect"), "from": x.get("from"), "to": x.get("to")}
                           for x in _list(t.get("transitions")) if isinstance(x, Mapping)]
            if transitions:
                track["transitions"] = transitions
            tracks.append(track)
    return {
        "sequence": {"id": data.get("id"), "name": data.get("name"), "duration_s": _seconds(data.get("duration")),
                     "playhead_s": _seconds(data.get("playhead")), "in_s": _seconds(data.get("in")), "out_s": _seconds(data.get("out")),
                     "selection": data.get("selection")},
        "tracks": tracks,
        "markers": [{"id": m.get("id"), "name": m.get("name"), "start_s": _seconds(m.get("start"))}
                    for m in _list(data.get("markers")) if isinstance(m, Mapping)],
    }


def summarize_session(data: Any) -> Any:
    """SoundCraft's session in a few lines per track, positions also in seconds."""
    if not isinstance(data, Mapping):
        return data
    given = data.get("sample_rate")
    rate: float = given if isinstance(given, (int, float)) and not isinstance(given, bool) and given > 0 else 48_000

    def secs(samples: Any) -> float | None:
        return _seconds(samples, rate)

    busses = [{"id": b.get("id"), "name": b.get("name")} for b in _list(data.get("busses")) if isinstance(b, Mapping)]
    bus_names = {b["id"]: b["name"] for b in busses}

    def send(s: Mapping[str, Any]) -> dict[str, Any]:
        target = s.get("target")
        bus = target.get("Bus") if isinstance(target, Mapping) else target
        return {"to": bus_names.get(bus, bus), "level_db": s.get("level_db")} | ({"mute": True} if s.get("mute") else {})

    tracks = []
    for t in _list(data.get("tracks")):
        if not isinstance(t, Mapping):
            continue
        track: dict[str, Any] = {"id": t.get("id"), "name": t.get("name"), "kind": t.get("kind"), "volume_db": t.get("volume_db")}
        for flag in ("mute", "solo", "record_arm", "inactive"):
            if t.get(flag):
                track[flag] = True
        inserts = [i.get("plugin") for i in _list(t.get("inserts")) if isinstance(i, Mapping)]
        if inserts:
            track["inserts"] = inserts
        sends = [send(x) for x in _list(t.get("sends")) if isinstance(x, Mapping)]
        if sends:
            track["sends"] = sends
        track["clips"] = [{"id": c.get("id"), "name": c.get("name"), "start_s": secs(c.get("start")), "end_s": secs(c.get("end"))}
                          for c in _list(t.get("clips")) if isinstance(c, Mapping)]
        tracks.append(track)
    selection = data.get("selection")
    if isinstance(selection, Mapping):
        selection = {"tracks": selection.get("tracks"), "clips": selection.get("clips"),
                     "start_s": secs(selection.get("start")), "end_s": secs(selection.get("end"))}
    transport = data.get("transport")
    if isinstance(transport, Mapping):
        transport = {"playing": transport.get("playing"), "recording": transport.get("recording"),
                     "position_s": secs(transport.get("position"))}
    return {
        "session": {"name": data.get("name"), "sample_rate": rate, "length_s": secs(data.get("length_samples")),
                    "tempo": data.get("tempo"), "selection": selection, "transport": transport,
                    "last_undo": data.get("undo"), "unsaved_changes": data.get("dirty")},
        "tracks": tracks,
        "busses": busses,
        "markers": [{"id": m.get("id"), "name": m.get("name"), "start_s": secs(m.get("start"))}
                    for m in _list(data.get("markers")) if isinstance(m, Mapping)],
    }


FILMCRAFT = CraftApp(
    name="filmcraft",
    title="FilmCraft",
    kind="a professional non-linear video editor",
    cli="filmcraft-cli",
    list_tool="command_list",
    run_tool="command_run",
    batch_tool="command_batch",
    id_key="id",
    batch_key="steps",
    stop_key="stop_on_error",
    stop_value=True,
    inspect={
        "": ("sequence_inspect", {}),
        "sequence": ("sequence_inspect", {}),
        "project": ("project_inspect", {}),
        "full": ("sequence_inspect", {}),
    },
    time_note=(
        "inspect gives times in seconds. A time parameter documented as `time` (ticks) can be given as "
        '`seconds` instead, e.g. {"seconds": 3.5}; prefixed ones the same way (`inSeconds`). Clips are named '
        "by the clip ids inspect returns, tracks by id or as V1, A2."
    ),
    agents_setting="Settings > AI Integrations > Let AI agents use this window",
    summaries={"": summarize_sequence, "sequence": summarize_sequence},
)

SOUNDCRAFT = CraftApp(
    name="soundcraft",
    title="SoundCraft",
    kind="a digital audio workstation for recording, editing and mixing music",
    cli="soundcraft-cli",
    list_tool="list_commands",
    run_tool="execute",
    batch_tool="batch",
    id_key="command",
    batch_key="calls",
    stop_key="keep_going",
    stop_value=False,
    inspect={
        "": ("inspect_session", {"detail": "summary"}),
        "summary": ("inspect_session", {"detail": "summary"}),
        "full": ("inspect_session", {"detail": "full"}),
    },
    summaries={"": summarize_session, "summary": summarize_session},
    time_note=(
        'inspect gives positions in seconds. A position parameter takes samples, {"seconds": x}, or a '
        '"bars_beats:5|1|000" string. Tracks are named by name or id, clips by id. Empty params act on '
        "the current selection."
    ),
    agents_setting="Preferences > AI Agents > Let AI agents use this window",
)

APPS: dict[str, CraftApp] = {app.name: app for app in (FILMCRAFT, SOUNDCRAFT)}


def get_app(name: str) -> CraftApp:
    app = APPS.get(name.strip().lower())
    if app is None:
        raise ValueError(f"unknown craft app {name!r}; known: {', '.join(sorted(APPS))}")
    return app
