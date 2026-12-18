"""Speech recognition on this machine with whisper.cpp, against a stand-in for whisper-cli."""
from __future__ import annotations

import array
import asyncio
import math
import os
from pathlib import Path

import pytest
from fake_whisper import calls, model, wrapper

from freefall.audio import make_stt
from freefall.audio import whisper as whisper_mod
from freefall.audio.whisper import WhisperCpp, WhisperError, clean, find_binary
from freefall.config import Config


def tone(seconds: float, rate: int) -> bytes:
    n = int(seconds * rate)
    return array.array("h", (int(0.3 * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(n))).tobytes()


def stt_for(folder: Path, text: str = "", **spec) -> tuple[WhisperCpp, str]:
    path = model(folder, text, **spec)
    return WhisperCpp(path, wrapper(folder)), path


def test_speech_goes_to_whisper_at_16_khz_and_its_text_comes_back(tmp_path):
    stt, path = stt_for(tmp_path, "Turn the kick down 6 dB.")
    text = asyncio.run(stt.transcribe(tone(0.5, 24_000), 24_000))  # Live mode's microphone rate
    call = calls(path)[0]
    assert text == "Turn the kick down 6 dB."
    assert call["wav"] == {"rate": 16_000, "channels": 1, "width": 2, "seconds": 0.5}
    args = call["args"]
    assert args[:2] == ["-m", path] and args[4:6] == ["-l", "en"] and args[6:9] == ["-nt", "-np", "-otxt"]
    assert args[2:4] == ["-f", call["wav_path"]] and args[9:] == ["-of", str(Path(call["wav_path"]).with_suffix(""))]
    assert stt.name == "whisper:ggml-fake.bin"


def test_the_recording_is_deleted_and_whisper_sees_no_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key")
    monkeypatch.setenv("FREEFALL_PROVIDER", "openai:x")
    monkeypatch.setenv("GGML_METAL_PATH_RESOURCES", "/opt/whisper")
    stt, path = stt_for(tmp_path, "mute the snare")
    asyncio.run(stt.transcribe(tone(0.3, 16_000), 16_000))
    call = calls(path)[0]
    folder = Path(call["wav_path"]).parent
    # it ran in a private folder, now gone (compared as real paths: macOS's /var is a link to /private/var)
    assert not folder.exists() and os.path.realpath(call["cwd"]) == os.path.realpath(folder)
    assert "PATH" in call["env"] and "GGML_METAL_PATH_RESOURCES" in call["env"]
    assert not [n for n in call["env"] if n.endswith("_API_KEY") or n.startswith("FREEFALL_")]


@pytest.mark.parametrize("said, heard", [
    (" Mute the snare.", "Mute the snare."),
    ("[BLANK_AUDIO]", ""),
    (" (wind blowing) Mute the snare. [MUSIC]", "Mute the snare."),
    ("*laughs* undo that", "undo that"),
    # what Whisper says for silence or a noise, alone: not a request
    ("you", ""), (" Thank you.", ""), ("Thanks for watching!", ""), ("Bye-bye!", ""),
    ("Thank you, now undo that", "Thank you, now undo that"),
])
def test_sound_notes_and_silence_phrases_are_not_requests(said, heard):
    assert clean(said) == heard


def test_a_failure_says_why(tmp_path):
    stt, _ = stt_for(tmp_path, exit=3, stderr="error: failed to load model 'ggml-fake.bin'")
    with pytest.raises(WhisperError, match=r"exit 3\): error: failed to load model"):
        asyncio.run(stt.transcribe(tone(0.2, 16_000), 16_000))


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:  # a zombie still answers: check it is not running
        return Path(f"/proc/{pid}/status").read_text().split("State:")[1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


def test_a_slow_transcription_is_killed(tmp_path):
    stt, path = stt_for(tmp_path, "too late", sleep=30)
    stt.timeout_s = 0.5
    with pytest.raises(WhisperError, match="took longer than 0.5 s"):
        asyncio.run(stt.transcribe(tone(0.2, 16_000), 16_000))
    assert gone(calls(path)[0]["pid"])


def test_a_caller_that_gives_up_leaves_no_whisper_running(tmp_path):
    stt, path = stt_for(tmp_path, "never read", sleep=30)

    async def run():
        task = asyncio.create_task(stt.transcribe(tone(0.2, 16_000), 16_000))
        for _ in range(200):
            if calls(path):
                break
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert gone(calls(path)[0]["pid"])


def test_make_stt_finds_whisper_and_says_what_is_missing(tmp_path, monkeypatch):
    cli = wrapper(tmp_path / "bin")
    path = model(tmp_path, "hello")
    stt = make_stt(f"whisper:{path}", Config(whisper_cli=cli, whisper_language="FR"))
    assert isinstance(stt, WhisperCpp) and stt.binary == cli and stt.language == "fr"
    home_model = Path.home() / "models" / "ggml-base.en.bin"  # the tests' own throwaway home
    home_model.parent.mkdir(parents=True, exist_ok=True)
    home_model.write_text("{}")
    assert make_stt("whisper:~/models/ggml-base.en.bin", Config(whisper_cli=cli)).model == os.path.realpath(home_model)

    with pytest.raises(WhisperError, match="not found. Download a ggml model file"):
        make_stt(f"whisper:{tmp_path / 'ggml-missing.bin'}", Config(whisper_cli=cli))
    with pytest.raises(WhisperError, match="name the model file"):
        make_stt("whisper:", Config(whisper_cli=cli))
    with pytest.raises(WhisperError, match="use a language code"):
        make_stt(f"whisper:{path}", Config(whisper_cli=cli, whisper_language="-ng"))
    with pytest.raises(WhisperError, match="is not an executable file"):
        make_stt(f"whisper:{path}", Config(whisper_cli=str(tmp_path / "nope")))

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(whisper_mod, "FALLBACK_DIRS", ())
    with pytest.raises(WhisperError, match="brew install whisper-cpp"):
        make_stt(f"whisper:{path}", Config())
    monkeypatch.setattr(whisper_mod, "FALLBACK_DIRS", (str(tmp_path / "bin"),))  # Homebrew's folder, off PATH
    assert find_binary("") == cli
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(whisper_mod, "FALLBACK_DIRS", ())
    assert find_binary("") == cli and find_binary("whisper-cli") == cli


def test_doctor_and_the_brain_say_when_local_speech_to_text_cannot_run(tmp_path, monkeypatch):
    from freefall.cli import serve_notes, speech_check

    cli = wrapper(tmp_path / "bin")
    good = Config(stt=f"whisper:{model(tmp_path, 'hi')}", whisper_cli=cli, provider="fake:demo")
    lines, fixes = speech_check(good)
    assert fixes == [] and lines == [f"stt: whisper.cpp on this Mac, {cli} with {tmp_path / 'ggml-fake.bin'} (en)"]

    broken = Config(live_stt=f"whisper:{tmp_path / 'ggml-missing.bin'}", whisper_cli=cli, provider="fake:demo")
    lines, fixes = speech_check(broken)
    assert lines == [f"live_stt: whisper:{tmp_path / 'ggml-missing.bin'} cannot run"]
    assert len(fixes) == 1 and "Download a ggml model file" in fixes[0]
    assert fixes[0] in serve_notes(broken)  # the brain says so when it starts, not at the first word
    assert speech_check(Config()) == ([], [])  # a speech-to-text service: nothing to check here


def test_hold_to_talk_in_the_app_is_transcribed_on_the_mac(tmp_path):
    import json

    from freefall.server.session import Session

    whisper_model = model(tmp_path, " Open the Downloads folder.")
    cfg = Config(provider="fake:scripted", decider="local", grounder="", stt=f"whisper:{whisper_model}",
                 whisper_cli=wrapper(tmp_path))

    async def run():
        s = Session(cfg)
        started = []

        async def start(text, *args, **kw):
            started.append(text)

        s.start = start
        pcm = tone(0.6, 24_000)  # the app's microphone while the hotkey is held
        for i in range(0, len(pcm), 1920):
            s.media(bytes([2]) + b"\0" * 12 + pcm[i : i + 1920])
        await s.receive(json.dumps({"type": "input.audio.end", "data": {}}))
        await s.transcription
        return started

    assert asyncio.run(run()) == ["Open the Downloads folder."]
    assert calls(whisper_model)[0]["wav"] == {"rate": 16_000, "channels": 1, "width": 2, "seconds": 0.6}
