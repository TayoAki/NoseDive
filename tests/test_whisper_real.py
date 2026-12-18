"""whisper.cpp itself, not the stand-in.

Skipped unless WHISPER_CLI names a built whisper-cli and WHISPER_MODEL a ggml
model file, for example after `brew install whisper-cpp` and downloading
ggml-base.en.bin:

    WHISPER_CLI=$(which whisper-cli) WHISPER_MODEL=~/models/ggml-base.en.bin \
        .venv/bin/python -m pytest tests/test_whisper_real.py

On a Mac the speech comes from `say`. Elsewhere set WHISPER_SAMPLE_WAV to a
recording and WHISPER_SAMPLE_TEXT to words in it (whisper.cpp's own
samples/jfk.wav: "ask not what your country can do for you"). It all runs on
this machine; nothing is sent anywhere.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil

import pytest

from freefall.audio import read_wav
from freefall.audio.sources import resample
from freefall.audio.whisper import WhisperCpp, find_binary, find_model


def real() -> WhisperCpp:
    cli, model = os.environ.get("WHISPER_CLI", ""), os.environ.get("WHISPER_MODEL", "")
    if not (cli and model):
        pytest.skip("set WHISPER_CLI and WHISPER_MODEL to check against whisper.cpp itself")
    return WhisperCpp(find_model(model), find_binary(cli))


def sample(tmp_path) -> tuple[bytes, int, str]:
    wav, words = os.environ.get("WHISPER_SAMPLE_WAV", ""), os.environ.get("WHISPER_SAMPLE_TEXT", "")
    if wav and words:
        pcm, rate = read_wav(wav)
        return pcm, rate, words
    if shutil.which("say") and shutil.which("afconvert"):
        from freefall.bench_live import make_wav

        pcm, rate = read_wav(make_wav("Turn the kick down six decibels.", tmp_path / "request.wav"))
        return pcm, rate, "kick down"
    pytest.skip("no speech to transcribe: on a Mac `say` makes it; elsewhere set WHISPER_SAMPLE_WAV and WHISPER_SAMPLE_TEXT")


def plain(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


@pytest.mark.time_limit(120)
def test_real_whisper_hears_what_was_said(tmp_path):
    stt = real()
    pcm, rate, words = sample(tmp_path)
    text = asyncio.run(stt.transcribe(resample(pcm, rate, 24_000), 24_000))  # at Live mode's microphone rate
    assert plain(words) in plain(text), text


@pytest.mark.time_limit(120)
def test_real_whisper_gives_nothing_for_silence():
    assert asyncio.run(real().transcribe(b"\0\0" * 24_000, 24_000)) == ""
