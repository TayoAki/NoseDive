"""`freefall craft`: FilmCraft or SoundCraft from the terminal, by text or a voice file.

The app is the stand-in server (fake_craft.py) and the model is the scripted
fake backend, given its steps in code. Nothing here reaches a real model.
"""
from __future__ import annotations

import array
import math

import pytest
from fake_craft import ran, wrapper
from fake_whisper import wrapper as wrapper_whisper

from freefall.audio import write_wav
from freefall.cli import main
from freefall.live import fake

VOLUME = ("run_command", {"id": "mix.volume", "params": {"track": "Kick", "db": -6}})


def scripted(monkeypatch, *steps):
    """The fake model answers each typed turn (or utterance) with the next step's tool calls."""
    made = []

    def create(model, config, silence_ms=300, **kw):
        backend = fake.FakeLiveBackend(model, script=list(steps), silence_ms=silence_ms, text_turns=True)
        made.append(backend)
        return backend

    monkeypatch.setattr(fake, "create", create)
    return made


def craft(tmp_path, *args, app="soundcraft", mode="demo", extra=()):
    cli, log = wrapper(tmp_path, app, *extra)
    code = main(["craft", "--app", app, "--cli", cli, "--mode", mode, "--live-provider", "fake:test", *args])
    return code, ran(log)


def test_find_and_rules_need_no_model(tmp_path, capsys):
    code, log = craft(tmp_path, "--find", "make the kick louder")
    out = capsys.readouterr().out
    assert code == 0 and log == [] and out.splitlines()[0].split()[:2] == ["run", "mix.volume"]
    code, _ = craft(tmp_path, "--rules")
    out = capsys.readouterr().out
    assert code == 0 and "ask first" in out and "session.save" in out and "setup.preferences" in out
    assert "refused:" in out and out.index("setup.preferences") > out.index("refused:")


def test_a_typed_request_is_a_dry_run_unless_live(tmp_path, monkeypatch, capsys):
    scripted(monkeypatch, [("find_commands", {"query": "volume"}), VOLUME])
    code, log = craft(tmp_path, "--text", "turn the kick down 6 dB")
    out = capsys.readouterr().out
    assert code == 0 and log == [] and "dry run, not changed" in out and "dry run, nothing in the project changes" in out

    models = scripted(monkeypatch, [VOLUME], [("undo", {})])
    code, log = craft(tmp_path, "--live", "--text", "turn the kick down 6 dB", "--text", "undo that")
    out = capsys.readouterr().out
    assert code == 0 and log == ["mix.volume", "edit.undo"]
    assert "run_command" in out and "-> ok" in out and "freefall: done" in out
    assert models[0].texts == ["turn the kick down 6 dB", "undo that"]
    assert "Never guess an id" in models[0].system and models[0].tools[0] == "find_commands"


@pytest.mark.parametrize("answer", [True, False])
def test_saving_asks_at_the_terminal_first(tmp_path, monkeypatch, capsys, answer):
    asked = []

    async def yes_no(question, **kw):
        asked.append(question)
        return answer

    monkeypatch.setattr("freefall.safety.gate.terminal_yes_no", yes_no)
    scripted(monkeypatch, [("run_command", {"id": "session.save", "params": {}})])
    code, log = craft(tmp_path, "--live", "--text", "save the session")
    out = capsys.readouterr().out
    assert asked == ["SoundCraft: Save Session (session.save) {}: run it?"]
    assert log == (["session.save"] if answer else []) and ("-> ok" if answer else "-> declined") in out
    assert code == 0


def test_a_voice_file_is_heard_by_the_model(tmp_path, monkeypatch, capsys):
    rate = 16_000
    speech = array.array("h", (int(0.3 * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(0.6 * rate))))
    wav = tmp_path / "request.wav"
    write_wav(wav, speech.tobytes() + b"\0\0" * int(0.4 * rate), rate)
    scripted(monkeypatch, [VOLUME])
    code, log = craft(tmp_path, "--live", "--voice-file", str(wav))
    out = capsys.readouterr().out
    assert code == 0 and log == ["mix.volume"] and "you: (utterance 1)" in out


def test_a_scripted_model_may_only_edit_the_demo_project(tmp_path, capsys):
    code, log = craft(tmp_path, "--live", "--text", "x", mode="headless")
    assert code == 2 and log == [] and "may only edit the demo project" in capsys.readouterr().err


def test_what_stops_it_before_any_model_is_called(tmp_path, capsys, monkeypatch):
    models = scripted(monkeypatch, [VOLUME])
    code, _ = craft(tmp_path, "--text", "x", app="filmcraft", mode="window", extra=("--no-window",))
    assert code == 2 and "not letting agents use its window" in capsys.readouterr().err
    assert main(["craft", "--app", "soundcraft", "--cli", str(tmp_path / "nope"), "--text", "x"]) == 2
    assert "not an executable file" in capsys.readouterr().err
    assert main(["craft", "--text", "x"]) == 2 and "pick an app" in capsys.readouterr().err
    code, _ = craft(tmp_path)  # no --text or --voice, and the tests' stdin is not a terminal
    assert code == 2 and "nothing to do" in capsys.readouterr().err
    assert models == []


def test_with_stt_speech_is_transcribed_here_and_only_text_reaches_the_model(tmp_path, monkeypatch, capsys):
    from fake_whisper import model

    rate = 16_000
    speech = array.array("h", (int(0.3 * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(0.6 * rate))))
    wav = tmp_path / "request.wav"
    write_wav(wav, speech.tobytes() + b"\0\0" * int(0.6 * rate), rate)
    monkeypatch.setenv("FREEFALL_WHISPER_CLI", wrapper_whisper(tmp_path / "whisper"))
    whisper_model = model(tmp_path / "whisper", " Turn the kick down 6 dB.")
    models = scripted(monkeypatch, [VOLUME])
    code, log = craft(tmp_path, "--live", "--voice-file", str(wav), "--stt", f"whisper:{whisper_model}")
    out = capsys.readouterr().out
    assert code == 0 and log == ["mix.volume"]
    assert models[0].texts == ["Turn the kick down 6 dB."] and models[0].audio_bytes == 0
    assert "transcribes it here and only the text goes to the model" in out and "you: Turn the kick down 6 dB." in out

    code, _ = craft(tmp_path, "--voice-file", str(wav), "--stt", f"whisper:{tmp_path / 'ggml-missing.bin'}")
    assert code == 2 and "not found" in capsys.readouterr().err and len(models) == 1  # no model was started
