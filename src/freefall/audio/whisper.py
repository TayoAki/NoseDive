"""Speech recognition on this machine with whisper.cpp: the audio never leaves it.

Spec `whisper:<model file>`, e.g. `whisper:~/models/ggml-base.en.bin`. Each
utterance is written as a 16 kHz WAV into a private temporary folder, run
through whisper.cpp's command line (`whisper-cli`, as `brew install
whisper-cpp` installs it), and the folder is deleted. The flags used have been
in whisper.cpp since 2023: -m, -f, -l, -nt (no timestamps), -np (no prints),
-otxt with -of (the text into a file).

The child process gets a short list of environment variables (home, path,
locale, whisper.cpp's own), never API keys. A transcription that runs past its
time, or whose caller gives up, is killed.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .sources import resample
from .stt import pcm_to_wav

if TYPE_CHECKING:
    from ..config import Config

WHISPER_RATE = 16_000  # what whisper.cpp reads
BINARY = "whisper-cli"
# Where Homebrew puts it. An app started from the Dock does not have these on PATH.
FALLBACK_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")
TIMEOUT_S = 60.0
MODELS_URL = "https://huggingface.co/ggerganov/whisper.cpp/tree/main"
# Variables the child may see: nothing that could hold a key.
ENV_NAMES = frozenset({"HOME", "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TMP", "TEMP", "LANG"})
ENV_PREFIXES = ("LC_", "GGML_", "WHISPER_")
# What whisper writes for sounds that are not words: [BLANK_AUDIO], [MUSIC], (wind blowing), *laughs*.
NOT_WORDS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*")
# What Whisper says, by itself, for silence or a noise: none of it is a request.
SILENCE = frozenset({"you", "thank you", "thanks", "thank you so much", "thank you for watching", "thanks for watching",
                     "please subscribe", "bye", "bye bye"})


class WhisperError(RuntimeError):
    """whisper.cpp is missing, misconfigured or failed."""


def find_binary(configured: str = "") -> str:
    """The absolute path of whisper-cli: the configured one, else on PATH, else where Homebrew puts it."""
    given = configured.strip()
    if given:
        path = Path(given).expanduser()
        found = str(path) if path.is_absolute() else shutil.which(given)
        if not found or not Path(found).is_file() or not os.access(found, os.X_OK):
            raise WhisperError(f"whisper_cli {given!r} is not an executable file")
        return found
    found = shutil.which(BINARY) or next(
        (str(Path(d) / BINARY) for d in FALLBACK_DIRS if os.access(Path(d) / BINARY, os.X_OK)), None
    )
    if not found:
        raise WhisperError(
            f"{BINARY} was not found. Install whisper.cpp (brew install whisper-cpp) or set whisper_cli "
            "to the executable's full path"
        )
    return found


def find_model(spec_model: str) -> str:
    if not spec_model.strip():
        raise WhisperError("name the model file: whisper:~/models/ggml-base.en.bin")
    path = Path(spec_model.strip()).expanduser()
    if not path.is_file():
        raise WhisperError(f"whisper model {path} not found. Download a ggml model file (e.g. ggml-base.en.bin) from {MODELS_URL}")
    return str(path.resolve())


def child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k in ENV_NAMES or k.startswith(ENV_PREFIXES)}


def clean(text: str) -> str:
    """The words said: no sound notes, and nothing for a transcript of silence."""
    words = " ".join(NOT_WORDS.sub(" ", text).split())
    return "" if " ".join(re.sub(r"[^a-z]+", " ", words.lower()).split()) in SILENCE else words


class WhisperCpp:
    def __init__(self, model: str, binary: str, *, language: str = "en", timeout_s: float = TIMEOUT_S):
        self.model = model
        self.binary = binary
        self.language = language.strip().lower() or "en"
        if not re.fullmatch(r"auto|[a-z]{2,3}", self.language):
            raise WhisperError(f"whisper_language {language!r}: use a language code such as en or fr, or auto")
        self.timeout_s = timeout_s
        self.name = f"whisper:{Path(model).name}"
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="freefall-stt-") as folder:
            wav = Path(folder) / "speech.wav"
            wav.write_bytes(pcm_to_wav(resample(pcm, rate, WHISPER_RATE), WHISPER_RATE))
            out_base = Path(folder) / "speech"
            proc = await asyncio.create_subprocess_exec(
                self.binary, "-m", self.model, "-f", str(wav), "-l", self.language,
                "-nt", "-np", "-otxt", "-of", str(out_base),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=folder, env=child_env(),
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), self.timeout_s)
            except BaseException as exc:  # too slow, or the caller gave up: do not leave it running
                if proc.returncode is None:
                    proc.kill()
                    await asyncio.shield(proc.wait())
                if isinstance(exc, TimeoutError):
                    raise WhisperError(f"{self.name} took longer than {self.timeout_s:g} s") from None
                raise
            if proc.returncode != 0:
                said = " ".join(stderr.decode(errors="replace").split())[-300:]
                raise WhisperError(f"{self.name} failed (exit {proc.returncode}): {said}")
            txt = out_base.with_suffix(".txt")
            text = txt.read_text(encoding="utf-8", errors="replace") if txt.is_file() else stdout.decode(errors="replace")
        self.last_ms = (time.perf_counter() - t0) * 1000
        return clean(text)


def create(model: str, config: Config) -> WhisperCpp:
    return WhisperCpp(find_model(model), find_binary(config.whisper_cli), language=config.whisper_language)
