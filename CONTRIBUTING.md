# Contributing

Thanks for helping. Freefall runs on people's own machines with their screen, keyboard and API keys, so a few rules are not negotiable. The checks below enforce most of them.

## Setup

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

## Before you send a change

```bash
make check        # ruff and mypy, as CI runs them
make test         # Python tests, then Swift tests
```

CI runs lint, types and the Python tests on Linux for Python 3.11, 3.12 and 3.13, and the full install, both test suites and the app build on macOS.

Without a Mac you can still run everything Python. The Swift core (`app/Sources/FreefallCore`) has no platform frameworks and its tests build on Linux with a Swift toolchain; the client and app targets need macOS.

## Rules

1. **Tests stay offline and off your own settings.** `tests/conftest.py` gives every test a throwaway home, removes API keys, `FREEFALL_*` and proxy variables, refuses any connection beyond loopback and stops a test that hangs. Use `providers/fake.py`, `decide/fake.py`, `httpx.MockTransport` and synthetic frames. A test that needs a key sets a made-up one with `monkeypatch.setenv`.
2. **No test may be able to reach real input.** If a test exercises a refusal ("this must not start a live run"), replace the thing being refused, so that a broken refusal fails the test instead of moving the mouse. `tests/test_cli_live.py` and `tests/test_cli_run.py` show how.
3. **Dry-run stays the default.** Anything that injects input goes through `act/executor.py`, the safety gate and the kill switch.
4. **The gate fails closed.** A command runs unasked only when a checker scored it low. Do not add a path where a missing answer counts as safe. See [docs/adr/0001](docs/adr/0001-the-safety-gate-fails-closed.md).
5. **Change a contract first.** `contract/commands.json` and `contract/link.json` pin what the Python brain and the Swift client must agree on. To change the grammar or the handshake, change the contract, then make both sides pass. See [docs/adr/0002](docs/adr/0002-canonical-lines-and-one-contract.md).
6. **Generated lines use the grammar's own quoting.** Build a line with `commands.quote()` and `commands.key_word()`, or from a parsed `Command` with `.canonical`. Never format text into a line by hand.
7. **No vendor SDKs.** Provider adapters use httpx directly and follow `providers/base.py` (`create(model, config)`, set `self.timing`, never put keys in errors).
8. **No remote telemetry or analytics,** ever. Local JSONL only.
9. **Pin exact versions** for any new dependency, runtime or development, and say why it is needed.
10. **No secrets in code, tests, fixtures or git history.**

## Tests that earn their place

Test behaviour through an interface a caller uses: the command line, the planner loop, the gate, the wire protocol, an MCP tool. Name a test for what must be true ("a confirmation nobody answers is a no"), not for the function it calls.

The tests in `tests/test_stop_paths.py` and `tests/test_server_trust.py` were chosen by mutation: each fails when the check it names is deleted. When you add a check that matters for safety, delete it once and make sure a test notices.

## Types and lint

`pyproject.toml` lists the modules mypy checks, strictly. The rest still has errors: `live/`, `cli.py`, `bench_live.py` and the modules that import macOS frameworks. Add a module to the list in the change that makes it pass. ruff runs the rules that find defects; widen them one rule at a time, with the fixes in the same change.

## Adding a provider

1. Add `src/freefall/providers/<vendor>.py` with `create(model, config) -> Provider`.
2. Register the vendor alias in `providers/__init__.py` (`VENDORS`) and say which key it needs in `specs.py`.
3. Add a key env var default in `config.py` (`DEFAULT_KEY_ENVS`) and a base URL if needed.
4. Add a mocked streaming test in `tests/test_providers.py`.

## Adding a decider

Implement `decide/base.py`'s `Decider` protocol in `decide/<name>.py` with `create(spec_rest, config)`, register it in `decide/__init__.py` and `specs.py`, and test it with a mocked transport. A decider that cannot judge something returns no score for it; the gate turns that into a question for the user.

## Style

Python 3.11+, type hints, small modules, plain docstrings that say why. Swift follows the surrounding code. Words mean one thing: see [GLOSSARY.md](GLOSSARY.md).
