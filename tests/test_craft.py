"""Voice control of the Craft apps: command search, the safety rule, the MCP client and the tools.

The apps are played by tests/fake_craft.py, which speaks each app's real MCP
tool names and argument shapes over stdio and logs every command that reaches
it. Nothing here starts FilmCraft, SoundCraft or a model.
"""
import asyncio
import os
import time

import pytest
from fake_craft import ran, wrapper

from freefall.craft import (
    ASK,
    FILMCRAFT,
    REFUSE,
    RUN,
    SOUNDCRAFT,
    Catalog,
    CommandInfo,
    CraftClient,
    CraftError,
    CraftTools,
    get_app,
    judge,
    judge_steps,
    mcp_args,
    open_client,
    resolve_cli,
    words,
)
from freefall.craft.apps import TICKS_PER_SECOND, summarize_sequence, summarize_session
from freefall.craft.catalog import parse_commands
from freefall.craft.tools import MAX_UNDO, compact

QUIET = open(os.devnull, "w")  # noqa: SIM115 - the fake server's stderr, for the whole module


def fake_cli(tmp_path, app, *extra):
    """An executable that starts the stand-in for `app`, and the log of commands that reached it."""
    return wrapper(tmp_path, app, *extra)


async def connect(tmp_path, app=FILMCRAFT, mode="demo", *extra, **kw):
    cli, log = fake_cli(tmp_path, app.name, *extra)
    client = await open_client(app, cli, mode, errlog=QUIET, **kw)
    return client, log


# ------------------------------------------------------------------- search
def test_words_split_ids_labels_and_requests():
    assert words("timeline.rippleDelete") == ["timeline", "ripple", "delete"]
    assert words("file.export_session_text") == ["file", "export", "session", "text"]
    assert words("Speed/Duration...") == ["speed", "duration"]


COMMANDS = [
    CommandInfo("clip.gain", "Clip Gain", ("Clip", "Audio Gain"), params='{"clip":id,"db":number}'),
    CommandInfo("timeline.razor", "Razor", params='{"time":ticks,"track":"V1"|id?,"clip":id?}'),  # as FilmCraft lists it
    CommandInfo("edit.rippleDelete", "Ripple Delete", ("Edit",), params='{"clips":[id]}'),
    CommandInfo("mix.volume", "Volume", ("Track",), params='{"track":name|id,"db":number}'),
    CommandInfo("clip.speed", "Speed/Duration", ("Clip",)),
    CommandInfo("edit.undo", "Undo", ("Edit",), enabled=False, disabled_reason="Nothing to undo"),
    CommandInfo("edit.cut", "Cut", ("Edit",), params="{}"),
    CommandInfo("edit.separate", "At Selection", ("Edit", "Separate Clip"), params="{tracks?, at?|start/end}"),
    CommandInfo("view.shortcutBar", "Shortcut Bar", ("View",)),
]


@pytest.mark.parametrize("request_, first", [
    ("split the clip", "timeline.razor"),
    ("cut the clip here", "timeline.razor"),  # an editor's cut, not the clipboard's
    ("cut to clipboard", "edit.cut"),
    ("ripple delete the second clip", "edit.rippleDelete"),
    ("make the kick louder", "mix.volume"),
    ("slow this clip down", "clip.speed"),
    ("clip gain", "clip.gain"),
])
def test_search_finds_the_action_not_the_object(request_, first):
    assert Catalog(COMMANDS).search(request_)[0].id == first


def test_search_ranks_separate_for_a_cut_when_there_is_no_razor_and_matches_whole_words():
    sound = Catalog([c for c in COMMANDS if c.id != "timeline.razor"])
    assert sound.search("cut the clip here")[0].id == "edit.separate"
    # "cut" inside "shortcut" is not the word cut
    assert Catalog(COMMANDS).search("cut")[0].id != "view.shortcutBar"


def test_search_returns_nothing_for_filler_and_shows_why_a_command_is_disabled():
    catalog = Catalog(COMMANDS)
    assert catalog.search("") == [] and catalog.search("please the a") == []
    assert catalog.search("undo")[0].brief() == {"id": "edit.undo", "label": "Undo", "menu": "Edit", "enabled": False,
                                                 "why_disabled": "Nothing to undo"}


def test_command_lists_from_either_app_are_read_and_junk_is_skipped():
    film = [{"id": "a.b", "label": "B", "menu": ["File"], "enabled": False, "disabledReason": "no"}, {"label": "no id"}, 5]
    sound = {"commands": [{"id": "c.d", "label": "D", "disabled_reason": "busy", "enabled": False}]}
    assert [(c.id, c.disabled_reason) for c in parse_commands(film)] == [("a.b", "no")]
    assert [(c.id, c.disabled_reason) for c in parse_commands(sound)] == [("c.d", "busy")]
    assert parse_commands("not a list") == [] and parse_commands(None) == []


# ------------------------------------------------------------- the safety rule
def info(cid):
    return CommandInfo(cid, cid)


@pytest.mark.parametrize("cid, params", [
    ("timeline.razor", {"time": 5}), ("clip.gain", {"clip": 3, "db": -6}), ("edit.rippleDelete", {"clips": [3]}),
    ("mix.volume", {"track": "Kick", "db": -6}), ("mix.insert", {"track": "Bass", "plugin": "eq_7band"}),
    ("markers.add", {"time": 0}), ("edit.undo", {}), ("transport.play", {}), ("file.newBin", {"name": "Selects"}),
    ("project.delete", {"items": [4]}), ("edit.closeGap", {}),
    # an Out point, a mixer output and a send destination are edits, not files
    ("source.setMarks", {"in": 0, "out": 50}), ("mix.output", {"track": "Kick", "output": "Bus 1"}),
    ("mix.send", {"track": "Vox", "destination": "Reverb"}),
    # the same edit without asking it to delete, and proxies switched on rather than written
    ("media.makeOffline", {"items": [3], "deleteFiles": False}), ("media.toggleProxies", {}),
])
def test_edits_run_because_undo_takes_them_back(cid, params):
    assert judge(cid, params, info(cid)).action == RUN


@pytest.mark.parametrize("cid", ["session.inspect", "sequence.inspect", "track.inspect", "video.list", "transport.status"])
def test_queries_run_and_count_as_read_only(cid):
    ruling = judge(cid, {}, info(cid))
    assert ruling.action == RUN and ruling.read_only


@pytest.mark.parametrize("cid, params", [
    ("file.save", {}), ("file.saveAs", {"path": "/x.fcproj"}), ("file.import", {"paths": ["/a.mov"]}),
    ("file.exportOtio", {"path": "/x.otio"}), ("file.newProject", {}), ("file.discardRecovery", {}),
    ("session.save_as", {"path": "/s.scraft"}), ("session.open", {}), ("session.close", {}), ("session.revert", {}),
    ("file.bounce_mix", {"path": "/m.wav"}), ("file.send_to_sibelius", {}), ("app.quit", {}),
    ("history.clear", {}), ("history.deleteRedoable", {}), ("project.cleanUpBackups", {}), ("transport.record", {}),
    ("mix.record_arm", {"track": 1}), ("track.save_preset", {"track": 1}), ("media.configure", {}),
    ("captions.exportSrt", {}), ("jobs.cancel", {"job": 1}),
    # deleting what lives on disk, and writing new media, undo cannot take back
    ("sequence.deleteRenderFiles", {}), ("mediaCache.clean", {}), ("transcript.removeModel", {}),
    ("presets.deletePreset", {"preset": "Warm"}), ("media.createProxies", {"items": [3]}),
    # an edit asked to delete or overwrite as it goes
    ("media.makeOffline", {"items": [3], "deleteFiles": True}), ("clip.render", {"clip": 3, "overwrite": True}),
    # any command that names a file asks, wherever it sits
    ("clip.replace", {"clip": 3, "path": "/elsewhere.mov"}), ("effects.loadPreset", {"preset": {"file": "/p.json"}}),
])
def test_what_touches_files_or_leaves_the_undo_history_asks(cid, params):
    assert judge(cid, params, info(cid)).action == ASK


@pytest.mark.parametrize("cid", [
    "prefs.set", "prefs.reset", "setup.preferences", "setup.disk_allocation", "options.destructive_record",
    "plugins.add_folder", "test.panic_probe", "ui.click", "integrations.connectAgents",
])
def test_the_apps_own_settings_are_refused(cid):
    assert judge(cid, {}, info(cid)).action == REFUSE


def test_an_unknown_command_or_odd_params_are_refused():
    assert judge("timeline.razr", {}, None, app="FilmCraft").reason.startswith("'timeline.razr' is not a command of FilmCraft")
    assert judge("clip.gain", ["not", "an", "object"], info("clip.gain")).action == REFUSE  # type: ignore[arg-type]


def test_steps_are_refused_if_any_is_asked_about_once_if_any_asks_and_capped():
    catalog = Catalog([info(c) for c in ("clip.gain", "file.saveAs", "prefs.set", "file.save")])
    edit, save, pref, plain_save = ("clip.gain", {"clip": 1, "db": 1}), ("file.saveAs", {"path": "/x"}), ("prefs.set", {}), ("file.save", {})
    assert judge_steps([edit, edit], catalog)[0].action == RUN
    ruling, per_step = judge_steps([edit, save, plain_save], catalog)
    assert ruling.action == ASK and "file.saveAs" in ruling.reason and "file.save " in ruling.reason + " "
    assert [r.action for r in per_step] == [RUN, ASK, ASK]
    assert judge_steps([edit, pref, save], catalog)[0].action == REFUSE
    assert judge_steps([], catalog)[0].action == REFUSE
    assert "too many" in judge_steps([edit] * 51, catalog)[0].reason


def test_apps_and_modes():
    assert get_app("FilmCraft") is FILMCRAFT and get_app(" soundcraft ") is SOUNDCRAFT
    with pytest.raises(ValueError, match="unknown craft app"):
        get_app("premiere")
    assert mcp_args("window") == ["mcp"] and mcp_args("headless") == ["mcp", "--headless"] and mcp_args("demo") == ["mcp", "--demo"]
    with pytest.raises(CraftError):
        mcp_args("everything")
    assert FILMCRAFT.run_args("a.b", {"x": 1}) == {"id": "a.b", "params": {"x": 1}}
    assert SOUNDCRAFT.batch_args([("a.b", {})]) == {"calls": [{"command": "a.b", "params": {}}], "keep_going": False}


def test_the_cli_is_found_on_path_or_given_in_full(tmp_path, monkeypatch):
    cli, _ = fake_cli(tmp_path, "filmcraft")
    assert resolve_cli(FILMCRAFT, cli) == cli
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "filmcraft-cli").write_text("#!/bin/sh\n")
    (tmp_path / "filmcraft-cli").chmod(0o755)
    assert resolve_cli(FILMCRAFT) == str(tmp_path / "filmcraft-cli")
    with pytest.raises(CraftError, match="cargo install --path apps/soundcraft-cli"):
        resolve_cli(SOUNDCRAFT)
    (tmp_path / "plain").write_text("x")
    with pytest.raises(CraftError, match="not an executable"):
        resolve_cli(FILMCRAFT, str(tmp_path / "plain"))


# ------------------------------------------------------------------- the client
@pytest.mark.parametrize("app", [FILMCRAFT, SOUNDCRAFT], ids=lambda a: a.name)
def test_each_apps_server_is_driven_through_its_own_tool_names(tmp_path, app):
    async def run():
        client, log = await connect(tmp_path, app)
        try:
            catalog = await client.catalog()
            edit = ("clip.gain", {"clip": 11, "db": -6}) if app is FILMCRAFT else ("mix.volume", {"track": "Kick", "db": -6})
            one = await client.run(*edit)
            both = await client.batch([edit, edit])
            state = await client.inspect()
            other = await client.inspect("project" if app is FILMCRAFT else "full")
            unknown = await client.inspect("everything")
            failing = await client.run("no.such", {})
            return catalog, one, both, state, other, unknown, failing, ran(log)
        finally:
            await client.close()

    catalog, one, both, state, other, unknown, failing, log = asyncio.run(run())
    assert len(catalog) > 5 and catalog.get("edit.undo") is not None
    assert one.ok and both.ok and state.ok and other.ok
    assert not unknown.ok and "parts:" in unknown.error
    assert not failing.ok and "unknown command no.such" in failing.error
    assert "start_s" in state.data["tracks"][0]["clips"][0]  # the default part is the summary, in seconds
    if app is SOUNDCRAFT:
        assert "pan" in other.data["tracks"][0] and "pan" not in state.data["tracks"][0]  # "full" is the app's own JSON
    assert log == [edit_id for edit_id in log if edit_id in ("clip.gain", "mix.volume", "no.such")] and len(log) == 4


def test_a_server_that_is_not_a_craft_app_is_named_as_such(tmp_path):
    cli, _ = fake_cli(tmp_path, "other")

    async def run():
        await open_client(FILMCRAFT, cli, "demo", errlog=QUIET)

    with pytest.raises(CraftError, match="does not look like FilmCraft's MCP server: it has no command_batch"):
        asyncio.run(run())


def test_a_missing_or_broken_executable_is_an_error_not_a_hang(tmp_path):
    broken = tmp_path / "broken-cli"
    broken.write_text("#!/bin/sh\necho not mcp\nexit 1\n")
    broken.chmod(0o755)

    async def run(path):
        started = time.monotonic()
        with pytest.raises(CraftError):
            await open_client(SOUNDCRAFT, path, "demo", errlog=QUIET)
        return time.monotonic() - started

    assert asyncio.run(run(str(tmp_path / "missing"))) < 10
    assert asyncio.run(run(str(broken))) < 35


def test_model_keys_and_freefall_settings_stay_out_of_the_apps_process(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    monkeypatch.setenv("FREEFALL_PROVIDER", "openai:x")

    async def run():
        client, _ = await connect(tmp_path, SOUNDCRAFT)
        try:
            return await client.run("debug.env", {})
        finally:
            await client.close()

    reply = asyncio.run(run())
    assert reply.ok and "PATH" in reply.data["names"]
    assert not [n for n in reply.data["names"] if n.endswith("_API_KEY") or n.startswith("FREEFALL_")]


def test_when_the_server_will_not_start_its_own_words_are_in_the_error(tmp_path):
    script = tmp_path / "old-filmcraft-cli"
    script.write_text('#!/bin/sh\necho "filmcraft-cli: unknown option --demo (this build is too old)" >&2\nexit 3\n')
    script.chmod(0o755)

    async def run():
        with pytest.raises(CraftError) as raised:
            await open_client(FILMCRAFT, str(script), "demo")  # no errlog: the client keeps the server's stderr
        return str(raised.value)

    assert "It said: filmcraft-cli: unknown option --demo (this build is too old)" in asyncio.run(run())


def test_when_the_apps_server_dies_calls_fail_and_nothing_hangs(tmp_path):
    async def run():
        client, _ = await connect(tmp_path, FILMCRAFT, "demo", "--crash-after", "1")
        try:
            first = await client.run("clip.gain", {"clip": 11, "db": 1})
            second = await client.run("clip.gain", {"clip": 11, "db": 2})  # the server dies on this one
            third = await client.run("clip.gain", {"clip": 11, "db": 3})
            return first, second, third
        finally:
            await client.close()

    first, second, third = asyncio.run(run())
    assert first.ok and not second.ok and not third.ok
    assert "not connected" in third.error or "stopped" in third.error or "did not answer" in third.error


def test_a_command_that_never_answers_times_out(tmp_path):
    async def run():
        cli, _ = fake_cli(tmp_path, "soundcraft")
        client = await open_client(SOUNDCRAFT, cli, "demo", errlog=QUIET, call_timeout_s=0.5)
        try:
            started = time.monotonic()
            reply = await client.run("debug.sleep", {"seconds": 5})
            return reply, time.monotonic() - started
        finally:
            await client.close()

    reply, took = asyncio.run(run())
    assert not reply.ok and took < 4


@pytest.mark.parametrize("app", [FILMCRAFT, SOUNDCRAFT], ids=lambda a: a.name)
def test_window_mode_stops_when_the_app_is_not_letting_agents_in(tmp_path, app):
    """Both apps quietly work without a window when agents are not let in: the user
    would talk to a session nobody can see. That has to stop at the start."""
    async def run(*extra):
        client, _ = await connect(tmp_path, app, "window", *extra)
        await client.close()

    asyncio.run(run())  # the window is there: fine
    with pytest.raises(CraftError, match=f"Open {app.title} and turn on {app.agents_setting}"):
        asyncio.run(run("--no-window"))


# -------------------------------------------------------------------- the tools
NOBODY = object()  # no way to ask the user at all


def tools_for(client, *, live=True, answer=True, asked=None, said=None):
    async def confirm(summary):
        if asked is not None:
            asked.append(summary)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return CraftTools(client, may_change=lambda: live, confirm=None if answer is NOBODY else confirm,
                      say=(said.append if said is not None else None))


def drive(tmp_path, app, calls, **kw):
    """Run tool calls against a fresh fake app; return the results, what ran there, and what was asked."""
    asked: list[str] = []
    said: list[str] = []

    async def run():
        client, log = await connect(tmp_path, app)
        log.unlink(missing_ok=True)  # each drive starts with an empty record of what ran
        tools = tools_for(client, asked=asked, said=said, **kw)
        try:
            results = [await tools.dispatch(name, args) for name, args in calls]
            return results, ran(log), tools.log
        finally:
            await client.close()

    results, log, record = asyncio.run(run())
    return results, log, asked, said, record


def test_in_dry_run_nothing_reaches_the_project_but_reading_does(tmp_path):
    results, log, asked, _, _ = drive(tmp_path, FILMCRAFT, [
        ("run_command", {"id": "clip.gain", "params": {"clip": 11, "db": -6}}),
        ("run_steps", {"steps": [{"id": "clip.gain", "params": {"clip": 11, "db": -3}}]}),
        ("run_command", {"id": "file.saveAs", "params": {"path": "/tmp/x.fcproj"}}),
        ("run_command", {"id": "sequence.inspect"}),
        ("inspect", {}),
        ("undo", {}),
    ], live=False)
    assert [r.get("dry_run") for r in results[:3]] == [True, True, True]
    assert results[0]["would_run"] == {"id": "clip.gain", "params": {"clip": 11, "db": -6}}
    assert results[3]["ok"] and not results[3].get("dry_run") and results[4]["ok"]
    assert results[5]["dry_run"]
    assert log == ["sequence.inspect"] and asked == []  # only the query reached the app, and nobody was asked


def test_an_edit_runs_and_undo_takes_it_back(tmp_path):
    results, log, asked, _, _ = drive(tmp_path, SOUNDCRAFT, [
        ("run_command", {"id": "mix.volume", "params": {"track": "Kick", "db": -6}}),
        ("inspect", {}),
        ("undo", {}),
        ("inspect", {}),
    ])
    volumes = [next(t["volume_db"] for t in r["state"]["tracks"] if t["name"] == "Kick") for r in (results[1], results[3])]
    assert results[0] == {"ok": True, "result": {"track": "Kick", "volume_db": -6.0}}
    assert volumes == [-6.0, 0.0] and results[2] == {"ok": True, "undone": 1}
    assert log == ["mix.volume", "edit.undo"] and asked == []


def test_saving_asks_first_and_runs_only_on_a_yes(tmp_path):
    save = ("run_command", {"id": "session.save_as", "params": {"path": "/tmp/song.scraft"}})
    results, log, asked, _, record = drive(tmp_path, SOUNDCRAFT, [save], answer=True)
    assert results[0]["ok"] and log == ["session.save_as"]
    assert asked == ['SoundCraft: Save Session As... (session.save_as) {"path": "/tmp/song.scraft"}']
    assert record[0]["outcome"] == "ok"
    # no, no answer, something that is not a plain yes, nobody to ask, and an error: none of them runs it
    for answer in (False, None, "yes", 1, NOBODY, RuntimeError("the pill was closed")):
        results, log, asked, _, record = drive(tmp_path, SOUNDCRAFT, [save], answer=answer)
        assert results[0]["declined"] and log == [] and record[0]["outcome"] == "declined"


def test_refused_and_unknown_commands_never_reach_the_app_and_nobody_is_asked(tmp_path):
    results, log, asked, _, _ = drive(tmp_path, SOUNDCRAFT, [
        ("run_command", {"id": "setup.preferences", "params": {"key": "agents", "value": True}}),
        ("run_command", {"id": "options.destructive_record", "params": {"value": True}}),
        ("run_command", {"id": "mix.volumee", "params": {"track": 1, "db": 0}}),
        ("run_command", {"id": "mix.volume", "params": "loud"}),
    ])
    assert [r.get("refused") for r in results[:3]] == [True, True, True]
    assert "use find_commands" in results[2]["error"] and results[3]["error"] == "params must be a JSON object"
    assert log == [] and asked == []


def test_steps_ask_once_stop_at_the_first_failure_and_refuse_as_a_whole(tmp_path):
    gain = {"id": "clip.gain", "params": {"clip": 11, "db": -2}}
    results, log, asked, _, _ = drive(tmp_path, FILMCRAFT, [
        ("run_steps", {"steps": [gain, {"id": "file.saveAs", "params": {"path": "/tmp/a"}}, {"id": "file.save"}]}),
        ("run_steps", {"steps": [gain, {"id": "clip.gain", "params": {"clip": 999, "db": 1}}, gain]}),
        ("run_steps", {"steps": [gain, {"id": "prefs.set", "params": {}}]}),
        ("run_steps", {"steps": "all of them"}),
        ("run_steps", {"steps": [{"params": {}}]}),
    ])
    assert results[0]["ok"] and len(asked) == 1 and "file.saveAs" in asked[0] and "file.save " in asked[0] + " "
    assert not results[1]["ok"] and "no such clip 999" in results[1]["error"]
    assert results[2]["refused"] and "prefs.set" in results[2]["error"]
    assert "non-empty list" in results[3]["error"] and "needs an id" in results[4]["error"]
    # the first batch ran whole, the second stopped at its failing step, the refused one never started
    assert log == ["clip.gain", "file.saveAs", "file.save", "clip.gain", "clip.gain"]


def test_find_say_bad_arguments_and_unknown_tools(tmp_path):
    results, _, _, said, _ = drive(tmp_path, FILMCRAFT, [
        ("find_commands", {"query": "split"}),
        ("find_commands", {"query": "xyzzy"}),
        ("say", {"text": "Done"}),
        ("run_command", {"command": "clip.gain"}),
        ("teleport", {}),
        ("undo", {"times": 500}),
    ])
    assert results[0]["commands"][0]["id"] == "timeline.razor"
    assert results[1]["commands"] == [] and "other words" in results[1]["hint"]
    assert said == ["Done"] and results[2] == {"ok": True}
    assert "bad arguments for run_command" in results[3]["error"]
    assert results[4] == {"ok": False, "error": "unknown tool teleport"}
    assert results[5]["ok"] is False and results[5]["undone"] == 0  # nothing to undo; capped at MAX_UNDO anyway
    assert MAX_UNDO == 20


def test_a_filmcraft_sequence_is_summarized_in_seconds_without_default_settings():
    t = TICKS_PER_SECOND
    raw = {
        "id": 21, "name": "Main Edit", "duration": 10 * t, "playhead": t // 2, "in": None, "out": 8 * t, "selection": [29],
        "settings": {"frameRate": "25"},
        "video": [{"id": 15, "name": "Video 1", "muted": False, "locked": True, "solo": False,
                   "transitions": [{"id": 900001, "effect": "cross_dissolve", "from": 29, "to": 32, "params": {}}],
                   "items": [
                       {"clip": 29, "item": 5, "name": "Ocean.mp4", "start": 0, "end": 5 * t, "gainDb": 0.0, "speed": 1.0,
                        "reverse": False, "enabled": True, "link": 28,
                        "effects": [{"effect": "motion", "params": {"scale": {"Float": 100.0}}}, {"effect": "opacity"}]},
                       {"clip": 32, "item": 6, "name": "Dunes.mp4", "start": 5 * t, "end": 10 * t, "gainDb": -3.5, "speed": 2.0,
                        "reverse": True, "enabled": False, "link": None,
                        "effects": [{"effect": "lumetri", "params": {"x": 1}}, {"effect": "volume"}, {"effect": {"odd": 1}}]},
                   ]}],
        "audio": [{"id": 18, "name": "Audio 1", "muted": True, "items": [], "transitions": []}],
        "markers": [{"id": 800000, "name": "Open", "start": 2 * t, "comment": "", "color": "Green"}],
    }
    s = summarize_sequence(raw)
    assert s["sequence"] == {"id": 21, "name": "Main Edit", "duration_s": 10.0, "playhead_s": 0.5, "in_s": None,
                             "out_s": 8.0, "selection": [29]}
    video, audio = s["tracks"]
    assert video["locked"] is True and "muted" not in video and audio["muted"] is True and audio["clips"] == []
    assert video["clips"][0] == {"clip": 29, "name": "Ocean.mp4", "start_s": 0.0, "end_s": 5.0, "link_group": 28}
    assert video["clips"][1] == {"clip": 32, "name": "Dunes.mp4", "start_s": 5.0, "end_s": 10.0, "gainDb": -3.5,
                                 "speed": 2.0, "reverse": True, "enabled": False, "effects": ["lumetri"]}
    assert video["transitions"] == [{"id": 900001, "effect": "cross_dissolve", "from": 29, "to": 32}]
    assert s["markers"] == [{"id": 800000, "name": "Open", "start_s": 2.0}]


def test_a_soundcraft_session_is_summarized_with_positions_in_seconds():
    raw = {
        "name": "Midnight Groove", "sample_rate": 44_100, "length_samples": 441_000, "tempo": [{"bpm": 104.0, "tick": 0}],
        "selection": {"tracks": [3], "clips": [], "start": 22_050, "end": 44_100},
        "transport": {"playing": True, "recording": False, "position": 88_200},
        "undo": "Volume", "redo": None, "dirty": True, "zoom": {"samples_per_px": 1967.4},
        "busses": [{"id": 1, "name": "Verb", "format": "Stereo"}],
        "tracks": [
            {"id": 3, "name": "Kick", "kind": "audio", "volume_db": -3.0, "mute": False, "solo": True, "record_arm": False,
             "inserts": [{"plugin": "eq_7band", "bypass": False, "slot": 0}], "automation": {"lots": "of points"},
             "sends": [{"target": {"Bus": 1}, "level_db": -10.0, "mute": False}],
             "clips": [{"id": 4, "name": "Kick", "start": 0, "end": 441_000, "gain_db": 0.0}]},
        ],
        "markers": [{"id": 29, "name": "Verse", "start": 220_500, "end": 220_500, "kind": "Marker"}],
    }
    s = summarize_session(raw)
    assert s["session"] == {"name": "Midnight Groove", "sample_rate": 44_100, "length_s": 10.0,
                            "tempo": [{"bpm": 104.0, "tick": 0}],
                            "selection": {"tracks": [3], "clips": [], "start_s": 0.5, "end_s": 1.0},
                            "transport": {"playing": True, "recording": False, "position_s": 2.0},
                            "last_undo": "Volume", "unsaved_changes": True}
    assert s["tracks"] == [{"id": 3, "name": "Kick", "kind": "audio", "volume_db": -3.0, "solo": True,
                            "inserts": ["eq_7band"], "sends": [{"to": "Verb", "level_db": -10.0}],
                            "clips": [{"id": 4, "name": "Kick", "start_s": 0.0, "end_s": 10.0}]}]
    assert s["busses"] == [{"id": 1, "name": "Verb"}] and s["markers"] == [{"id": 29, "name": "Verse", "start_s": 5.0}]


@pytest.mark.parametrize("summarize", [summarize_sequence, summarize_session])
def test_summaries_skip_what_they_do_not_recognise(summarize):
    assert summarize(["not", "a", "project"]) == ["not", "a", "project"]
    assert summarize("text") == "text"
    odd = summarize({"tracks": ["x", None, {"clips": 5, "inserts": "eq"}], "video": [None, {"items": 7}],
                     "markers": [1], "busses": "Verb", "sample_rate": "fast", "selection": [], "transport": None})
    assert isinstance(odd, dict) and not odd["markers"]


def test_long_results_are_cut_and_marked():
    assert compact({"a": 1}, 100) == {"a": 1}
    cut = compact({"a": "x" * 500}, 100)
    assert cut["truncated"] is True and len(cut["json"]) == 100


def test_a_client_left_open_by_a_caller_still_closes(tmp_path):
    async def run():
        cli, _ = fake_cli(tmp_path, "filmcraft")
        client = CraftClient(FILMCRAFT, cli, ["mcp", "--demo"], errlog=QUIET)
        async with client:
            assert (await client.run("clip.gain", {"clip": 11, "db": 0})).ok
        return await client.run("clip.gain", {"clip": 11, "db": 0})

    after = asyncio.run(run())
    assert not after.ok and "not connected" in after.error
