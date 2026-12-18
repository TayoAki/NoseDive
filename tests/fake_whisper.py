"""A stand-in for whisper.cpp's `whisper-cli`, for tests.

It takes the flags Freefall passes, the way whisper-cli reads them (an
unknown flag is an error), checks the WAV it is given, and writes the text
named in the "model" file, which here is a small JSON file:

    {"text": "...", "sleep": 0, "exit": 0, "stderr": ""}

Every call is appended to <model>.calls (JSON lines: the arguments, the WAV's
format, the names of the environment variables it saw, its pid), so a test
can tell what reached it.

    python tests/fake_whisper.py -m MODEL -f WAV -l LANG -nt -np -otxt -of BASE
"""
from __future__ import annotations

import json
import os
import stat
import sys
import time
import wave
from pathlib import Path

FLAGS_WITH_VALUES = {"-m", "-f", "-l", "-of"}
SWITCHES = {"-nt", "-np", "-otxt"}


def wrapper(folder: Path) -> str:
    """An executable named whisper-cli that runs this stand-in."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "whisper-cli"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{Path(__file__).resolve()}" "$@"\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


def model(folder: Path, text: str = "", *, sleep: float = 0, exit: int = 0, stderr: str = "") -> str:  # noqa: A002
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "ggml-fake.bin"
    path.write_text(json.dumps({"text": text, "sleep": sleep, "exit": exit, "stderr": stderr}))
    return str(path)


def calls(model_path: str) -> list[dict]:
    log = Path(model_path + ".calls")
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def main(argv: list[str]) -> int:
    args: dict[str, str] = {}
    switches: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in FLAGS_WITH_VALUES and i + 1 < len(argv):
            args[arg] = argv[i + 1]
            i += 2
        elif arg in SWITCHES:
            switches.append(arg)
            i += 1
        else:
            print(f"error: unknown argument: {arg}", file=sys.stderr)
            return 1
    spec = json.loads(Path(args["-m"]).read_text())
    with wave.open(args["-f"], "rb") as w:
        audio = {"rate": w.getframerate(), "channels": w.getnchannels(), "width": w.getsampwidth(),
                 "seconds": round(w.getnframes() / w.getframerate(), 2)}
    with open(args["-m"] + ".calls", "a", encoding="utf-8") as log:
        log.write(json.dumps({"args": argv, "wav": audio, "wav_path": args["-f"], "cwd": os.getcwd(),
                              "env": sorted(os.environ), "pid": os.getpid()}) + "\n")
    time.sleep(float(spec.get("sleep") or 0))
    if spec.get("exit"):
        print(spec.get("stderr", ""), file=sys.stderr)
        return int(spec["exit"])
    if audio["rate"] != 16_000 or audio["channels"] != 1 or audio["width"] != 2:
        print("error: WAV file must be 16 kHz mono 16-bit", file=sys.stderr)
        return 2
    text = spec.get("text", "")
    if "-otxt" in switches and "-of" in args:
        Path(args["-of"] + ".txt").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
