"""Checks against the real FilmCraft and SoundCraft programs, not the stand-in.

Skipped unless FILMCRAFT_CLI and SOUNDCRAFT_CLI name the built executables, for
example after `cargo build -p filmcraft-cli` in a FilmCraft checkout:

    FILMCRAFT_CLI=.../target/debug/filmcraft-cli SOUNDCRAFT_CLI=.../target/debug/soundcraft-cli \
        .venv/bin/python -m pytest tests/test_craft_real.py

The servers run in demo mode, on each app's bundled demo project, with $HOME the
tests' throwaway directory: nothing of the user's is opened or changed. No model
is called. These are the claims the stand-in only assumes: that times can be
given in seconds, that undo restores the project exactly, that new project items
are undone, and that window mode is refused while the app keeps agents out.
"""
from __future__ import annotations

import asyncio
import functools
import os
from pathlib import Path
from typing import Any

import pytest

from freefall.craft import (
    ASK,
    FILMCRAFT,
    REFUSE,
    RUN,
    SOUNDCRAFT,
    CommandInfo,
    CraftApp,
    CraftError,
    CraftTools,
    get_app,
    judge,
    open_client,
    words,
)
from freefall.craft.policy import PROJECT_ITEMS

QUIET = open(os.devnull, "w")  # noqa: SIM115 - the servers' stderr, for the whole module


def real_cli(app: CraftApp) -> str:
    path = os.environ.get(f"{app.name.upper()}_CLI", "")
    if not path or not Path(path).is_file() or not os.access(path, os.X_OK):
        pytest.skip(f"set {app.name.upper()}_CLI to a built {app.cli} to check against the real {app.title}")
    return path


def drive(app: CraftApp, steps: list[tuple[str, dict[str, Any]]]) -> list[Any]:
    """Run tool calls (or ("project", {}) for FilmCraft's project tree) against the real demo session."""
    cli = real_cli(app)

    async def run() -> list[Any]:
        client = await open_client(app, cli, "demo", errlog=QUIET)
        tools = CraftTools(client, may_change=lambda: True, confirm=None, say=lambda text: None)
        try:
            out: list[Any] = []
            for name, args in steps:
                if name == "project":
                    reply = await client.inspect("project")
                    project = reply.data if isinstance(reply.data, dict) else {}
                    out.append({k: v for k, v in project.items() if k not in ("dirty", "revision")})
                else:
                    out.append(await tools.dispatch(name, args))
            return out
        finally:
            await client.close()

    return asyncio.run(run())


def catalog(app: CraftApp) -> dict[str, CommandInfo]:
    return _catalog(app.name)


@functools.cache
def _catalog(name: str) -> dict[str, CommandInfo]:
    app = get_app(name)
    cli = real_cli(app)

    async def run() -> dict[str, CommandInfo]:
        client = await open_client(app, cli, "demo", errlog=QUIET)
        try:
            return dict((await client.catalog()).commands)
        finally:
            await client.close()

    return asyncio.run(run())


@pytest.mark.time_limit(90)
@pytest.mark.parametrize("app", [FILMCRAFT, SOUNDCRAFT], ids=lambda a: a.name)
def test_every_real_command_is_judged_and_files_and_settings_never_run_unasked(app):
    commands = list(catalog(app).values())
    assert len(commands) > 300
    rulings = {c.id: judge(c.id, {}, c) for c in commands}
    for c in commands:
        ruling, family = rulings[c.id], c.id.split(".")[0].lower()
        if ruling.read_only:
            continue
        if set(words(c.id)) & {"save", "export", "bounce", "import", "quit", "download"}:
            assert ruling.action != RUN, c.id
        if family in {"prefs", "preferences", "settings", "setup", "shortcuts"}:
            assert ruling.action == REFUSE, c.id
    assert {r.action for r in rulings.values()} == {RUN, ASK, REFUSE}
    assert sum(r.action == RUN for r in rulings.values()) > len(commands) // 2  # most editing just runs


@pytest.mark.time_limit(90)
def test_real_filmcraft_takes_seconds_and_undo_restores_the_sequence():
    first = drive(FILMCRAFT, [("inspect", {})])[0]["state"]
    audio = next(t for t in first["tracks"] if t["kind"] == "audio")["clips"][0]
    v1 = first["tracks"][0]["clips"][0]
    cut_at = round((v1["start_s"] + v1["end_s"]) / 2, 3)
    results = drive(FILMCRAFT, [
        ("inspect", {}),
        ("run_command", {"id": "markers.add", "params": {"seconds": 2.5, "name": "Hit"}}),
        ("run_command", {"id": "timeline.razor", "params": {"seconds": cut_at, "track": "V1"}}),
        ("run_command", {"id": "clip.audioGain", "params": {"clips": [audio["clip"]], "db": -6}}),
        ("inspect", {}),
        ("undo", {"times": 3}),
        ("inspect", {}),
    ])
    before, changed, after = results[0]["state"], results[4]["state"], results[6]["state"]
    assert all(r["ok"] for r in results[1:4]), results[1:4]
    assert {"name": "Hit", "start_s": 2.5} in [{k: m[k] for k in ("name", "start_s")} for m in changed["markers"]]
    assert [c["end_s"] for c in changed["tracks"][0]["clips"][:2]] == [cut_at, v1["end_s"]]  # cut in two at the time asked
    gained = next(c for t in changed["tracks"] for c in t["clips"] if c["clip"] == audio["clip"])
    assert gained["gainDb"] == pytest.approx(audio.get("gainDb", 0.0) - 6)
    assert results[5] == {"ok": True, "undone": 3} and after == before


@pytest.mark.time_limit(90)
def test_real_soundcraft_takes_names_and_seconds_and_undo_restores_the_session():
    results = drive(SOUNDCRAFT, [
        ("inspect", {}),
        ("run_command", {"id": "mix.volume", "params": {"tracks": ["Kick"], "db": -6}}),
        ("run_command", {"id": "markers.add", "params": {"at": {"seconds": 5}, "name": "Drop"}}),
        ("inspect", {}),
        ("undo", {"times": 2}),
        ("inspect", {}),
    ])
    before, changed, after = results[0]["state"], results[3]["state"], results[5]["state"]
    assert results[1]["ok"] and results[2]["ok"], results[1:3]
    assert next(t["volume_db"] for t in changed["tracks"] if t["name"] == "Kick") == -6.0
    assert {"name": "Drop", "start_s": 5.0} in [{k: m[k] for k in ("name", "start_s")} for m in changed["markers"]]
    assert changed["session"]["unsaved_changes"] is True
    assert results[4] == {"ok": True, "undone": 2} and after == before


# Words a model would search with, and the real command they must find among the first three results.
SEARCHES = {
    "filmcraft": [("cut the clip here", "timeline.razor"), ("speed", "clip.speedDuration"), ("audio gain", "clip.audioGain"),
                  ("add marker", "markers.add"), ("apply effect blur", "effects.apply"), ("ripple delete", "edit.rippleDelete"),
                  ("add edit", "sequence.addEdit"), ("undo", "edit.undo")],
    "soundcraft": [("cut the clip here", "edit.separate"), ("volume", "mix.volume"), ("mute track", "mix.mute"),
                   ("insert plugin", "mix.insert"), ("add marker", "markers.add"), ("bounce mix", "file.bounce_mix"),
                   ("pan left", "mix.pan"), ("tempo", "event.tempo")],
}


@pytest.mark.time_limit(90)
@pytest.mark.parametrize("app", [FILMCRAFT, SOUNDCRAFT], ids=lambda a: a.name)
def test_the_words_a_model_searches_with_find_the_real_command_near_the_top(app):
    queries = SEARCHES[app.name]
    results = drive(app, [("find_commands", {"query": q}) for q, _ in queries])
    for (query, want), result in zip(queries, results, strict=True):
        ids = [c["id"] for c in result["commands"]]
        assert want in ids[:3], (query, ids[:5])
    asked = [c for r in results for c in r["commands"] if c.get("asks_first")]
    assert {c["id"] for c in asked} >= ({"file.bounce_mix"} if app is SOUNDCRAFT else set())


# The project items the safety rule lets run unasked, because undo takes them back; each is checked here.
NEW_ITEMS = {
    "file.newBin": {"name": "Voice"},
    "file.newAdjustmentLayer": {},
    "file.newBarsAndTone": {},
    "file.newBlackVideo": {"seconds": 3},
    "file.newColorMatte": {"color": "#ff0000"},
    "file.newCountingLeader": {},
    "file.newTransparentVideo": {},
}


def test_every_item_the_rule_lets_run_is_one_checked_here():
    assert {cid.lower() for cid in NEW_ITEMS} == PROJECT_ITEMS


@pytest.mark.time_limit(90)
@pytest.mark.parametrize("cid", sorted(NEW_ITEMS))
def test_real_filmcraft_new_project_items_are_taken_back_by_undo(cid):
    assert judge(cid, NEW_ITEMS[cid], catalog(FILMCRAFT)[cid]).action == RUN
    before, made, undone, after = drive(FILMCRAFT, [
        ("project", {}),
        ("run_command", {"id": cid, "params": NEW_ITEMS[cid]}),
        ("undo", {}),
        ("project", {}),
    ])
    assert made["ok"], made
    assert undone == {"ok": True, "undone": 1} and after == before


@pytest.mark.time_limit(60)
@pytest.mark.parametrize("app", [FILMCRAFT, SOUNDCRAFT], ids=lambda a: a.name)
def test_real_window_mode_is_refused_while_the_app_keeps_agents_out(app):
    cli = real_cli(app)

    async def run() -> None:
        client = await open_client(app, cli, "window", errlog=QUIET)
        await client.close()

    with pytest.raises(CraftError, match="not letting agents use its window"):
        asyncio.run(run())
