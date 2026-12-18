# Working in this repository

For coding agents and anyone new to the code. Read this before changing anything; [CONTRIBUTING.md](CONTRIBUTING.md) has the rules and [GLOSSARY.md](GLOSSARY.md) the vocabulary.

## What this is

Freefall operates a Mac for its user: a planner model looks at the screen and writes command lines, a safety gate judges each one, and a client posts the input. It runs with the user's screen, keyboard and API keys. A bug here clicks the wrong thing on someone's real computer, so the safety properties come first and are tested.

## Layout

```
src/freefall/            the brain (Python)
  commands.py            the line grammar: parse, validate, canonical lines
  safety/gate.py         every command passes here before it runs
  safety/killswitch.py   Esc twice
  brain/loop.py          the planner loop: turns, dispatch, how a run ends
  decide/                small typed questions (risk, done, addressed to me)
  providers/             one thin HTTP adapter per model vendor
  server/                the WebSocket the app connects to; link.py is the handshake
  mcp/                   the MCP server other agents use
  act/                   commands to OS events (events.py is pure; quartz.py posts)
  live/                  Live mode (realtime voice and screen), a preview
  audio/                 speech in: voice activity, speech to text (whisper.py runs whisper.cpp here)
  craft/                 FilmCraft and SoundCraft through their own commands (MCP); policy.py is the craft rule
  cli.py                 `freefall run | serve | doctor | mcp | bench | craft`
app/                     the Mac client (Swift)
  Sources/FreefallCore   pure: grammar, protocol, handshake, event planning. Builds on Linux
  Sources/FreefallClient capture, input, session. macOS only
  Sources/FreefallApp    the menu-bar app
  Sources/freefall-client  the headless client
contract/                what both halves must agree on; both test suites run these files
tests/                   Python tests. conftest.py keeps them offline and off your settings
docs/adr/                why the safety decisions are what they are
```

## Commands

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest          # about 1000 tests, under a minute, offline
.venv/bin/python -m ruff check .
.venv/bin/python -m mypy
app/scripts/test.sh                 # Swift tests, on a Mac
```

Run one area: `pytest tests/test_stop_paths.py`, `pytest -k "confirmation"`.

## Never do these

- **Never call a real model or post real input from a test or a script you run to check something.** Use the fakes. `freefall doctor --ping` and `freefall run --live` are for a person at a Mac.
- **Never let a missing answer count as safe.** No checker, a timeout or an error means the user is asked.
- **Never format text into a command line by hand.** Use `commands.quote()`, `commands.key_word()` or `Command.canonical`.
- **Never change one parser or one side of the handshake alone.** Change `contract/*.json` first; both suites must pass.
- **Never load settings from the working directory**, and never add a way for a caller (MCP, the app, a config in a project) to choose or switch off the safety checker.
- **Never add a dependency without an exact pin.**

## How to know a change is right

1. A test names the behaviour and fails without the change.
2. For anything that guards safety: delete the guard once and confirm a test fails.
3. `ruff`, `mypy` and the whole suite pass.
4. If you touched `FreefallCore`, its tests pass (they build on Linux). If you touched the client or the app and have no Mac, say so plainly: those targets were not compiled.

## Where the sharp edges are

- `--live` on the command line and "Live mode" are different things (see the glossary).
- The client parses each line the brain sends. That is why the brain sends canonical lines and why the contract exists.
- `Brain.run` owns cleanup: held keys are released and timings logged however a run ends. Do not add early returns around it.
- `Session` (server) holds the mode, consent and the running job. A task may ask for a mode for itself; the session's own mode comes back when the task ends.
- The Swift core does structural text work on Unicode scalars, as Python does on code points. A Swift `Character` can be several of them.
- Craft commands do not pass through the safety gate: `craft/policy.py` judges them, because the app says what each one does and undo takes edits back. A new command family the rule does not know runs; if it touches files or settings, add it to the rule with a test (`tests/test_craft.py`). `tests/fake_craft.py` stands in for both apps; `tests/test_craft_real.py` checks the real ones when `FILMCRAFT_CLI` and `SOUNDCRAFT_CLI` are set.
- whisper.cpp runs as a child process (`audio/whisper.py`): it gets a short list of environment variables and no keys, its recording is deleted, and it is killed when slow or no longer wanted. With `live_stt` set, Live mode must not send the user's audio to the model. `tests/fake_whisper.py` stands in for whisper-cli; `tests/test_whisper_real.py` checks the real one when `WHISPER_CLI` and `WHISPER_MODEL` are set.
