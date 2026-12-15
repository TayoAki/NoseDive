"""`freefall run --live`: what the command line says and refuses before it touches the Mac.

No test in this file can start a live run: `_run_async` is replaced for all of
them. If a refusal stops refusing, a test fails here; nothing moves the mouse.
"""
import pytest

from freefall import cli


@pytest.fixture(autouse=True)
def started(monkeypatch):
    """Runs that got past the checks, in place of the real run."""
    runs = []

    async def record(args, cfg):
        runs.append(cfg)
        return 0

    monkeypatch.setattr(cli, "_run_async", record)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test-not-a-real-key")
    return runs


LIVE = ["run", "--live", "--provider", "openrouter:test/model", "--text", "hi"]


def test_a_scripted_model_is_refused_for_live(started, capsys):
    assert cli.main(["run", "--live", "--yes-live", "--provider", "fake:demo", "--text", "hi", "--no-tap"]) == 2
    assert "dry-run only" in capsys.readouterr().out
    assert started == []


def test_live_starts_only_after_the_word_live_is_typed(started, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    assert cli.main(LIVE) == 2
    assert started == [] and "aborted" in capsys.readouterr().out

    monkeypatch.setattr("builtins.input", lambda prompt="": "live")
    assert cli.main(LIVE) == 0
    assert len(started) == 1 and started[0].dry_run is False
    assert "Esc twice stops it." in capsys.readouterr().out


def test_without_live_nothing_is_asked_and_the_run_is_a_dry_run(started, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("a dry run must not ask anything"))
    assert cli.main(["run", "--provider", "openrouter:test/model", "--text", "hi"]) == 0
    assert [cfg.dry_run for cfg in started] == [True]


def test_no_tap_says_plainly_that_the_kill_switch_is_off(started, monkeypatch, capsys):
    """--no-tap removes the listener behind Esc twice. The prompt used to promise
    "Esc twice stops it" anyway, and --yes-live printed nothing at all."""
    monkeypatch.setattr("builtins.input", lambda prompt="": "nope")
    assert cli.main([*LIVE, "--no-tap"]) == 2
    out = capsys.readouterr().out
    assert "WARNING: --no-tap turns the kill switch off" in out and "Esc twice will NOT stop the agent" in out
    assert "Ctrl+C in this terminal is the only way to stop it." in out
    assert "Esc twice stops it." not in out

    assert cli.main([*LIVE, "--no-tap", "--yes-live"]) == 0  # no question asked: the warning must still print
    assert "WARNING: --no-tap turns the kill switch off" in capsys.readouterr().out
    assert len(started) == 1
