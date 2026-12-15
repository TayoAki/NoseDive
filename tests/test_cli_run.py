"""`freefall run` as a whole, on any machine.

These run the real composition in `cli._run_async`: the planner loop, the
safety gate, the executor and the kill switch, wired the way the command line
wires them. Only what needs a Mac is replaced: the screen, the input tap and
the backend that posts events (a recorder stands in for it, so "live" here
never touches anything).
"""
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall import cli
from freefall.act.quartz import DryRunBackend
from freefall.capture.capturer import Capturer
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.types import DisplayGeometry, Frame

LIVE = ["--live", "--yes-live"]


@pytest.fixture
def mac(monkeypatch, tmp_path):
    """Stand-ins for the Mac-only parts. Returns what they saw, and knobs to turn."""
    seen = SimpleNamespace(posting_backends=[], monitors=[], asked=[], tap_error=None, user_moves_at_start=False,
                           script='done "ok"\n', risk=0, answer=False, provider=None)
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)
    buf = BytesIO()
    Image.new("RGB", (128, 96), "white").save(buf, "JPEG")

    def start(self):
        self.ring.push(Frame(buf.getvalue(), 128, 96, 0, display=display))
        return self

    monkeypatch.setattr("freefall.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("freefall.capture.backends.make_backend", lambda *a: SimpleNamespace(name="stand-in"))
    monkeypatch.setattr("freefall.capture.displays.cursor_position", lambda: (0.0, 0.0))
    monkeypatch.setattr("freefall.act.ax.element_chain", lambda *a, **kw: [])
    monkeypatch.setattr(Capturer, "start", start)
    monkeypatch.setattr(Capturer, "stop", lambda self: None)

    class PostingBackend(DryRunBackend):
        """In place of QuartzBackend: records what would have been posted to the Mac."""

        def __init__(self):
            super().__init__()
            seen.posting_backends.append(self)

    class Monitor:
        def __init__(self, killswitch, on_user_input=None, on_kill=None):
            self.killswitch, self.on_user_input, self.on_kill = killswitch, on_user_input, on_kill
            self.error = seen.tap_error
            seen.monitors.append(self)

        def start(self):
            if seen.user_moves_at_start and self.on_user_input:
                self.on_user_input("mouse_move")
            return self

        def stop(self):
            pass

        def idle_for(self):
            return float("inf")

    async def confirm(cmd, verdict):
        seen.asked.append(cmd.canonical)
        return seen.answer

    def provider(spec, cfg):
        seen.provider = FakeProvider(script=seen.script)
        return seen.provider

    monkeypatch.setattr("freefall.act.quartz.QuartzBackend", PostingBackend)
    monkeypatch.setattr("freefall.act.interrupt.UserInputMonitor", Monitor)
    monkeypatch.setattr("freefall.safety.terminal_confirm", confirm)
    monkeypatch.setattr("freefall.providers.get_provider", provider)
    monkeypatch.setattr("freefall.decide.get_decider", lambda spec, cfg: FakeDecider({"risk": seen.risk, "step_done": 0.9}))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test-not-a-real-key")
    seen.args = ["run", "--provider", "openrouter:test/model", "--text", "do it", "--runs-dir", str(tmp_path / "runs"), "--quiet"]
    return seen


def posted(mac):
    return [e.kind for backend in mac.posting_backends for e in backend.posted]


def test_a_dry_run_never_builds_the_backend_that_posts_events(mac, capsys):
    mac.script = 'click 10 10\ntype "hello"\ndone "ok"\n'
    assert cli.main(mac.args) == 0
    assert mac.posting_backends == []
    out = capsys.readouterr().out
    assert "dry-run (nothing is injected)" in out and "result: done" in out


def test_live_posts_through_the_posting_backend(mac):
    mac.script = 'click 10 10\ndone "ok"\n'
    assert cli.main(mac.args + LIVE) == 0
    assert len(mac.posting_backends) == 1 and posted(mac)[:3] == ["mouse_move", "mouse_down", "mouse_up"]


def test_live_refuses_to_start_when_the_input_tap_cannot_be_installed(mac, capsys):
    mac.tap_error = "could not create event tap (grant Input Monitoring to your terminal app)"
    mac.script = 'click 10 10\ndone "ok"\n'
    assert cli.main(mac.args + LIVE) == 2
    assert "refusing --live without the input tap" in capsys.readouterr().out
    assert posted(mac) == [] and mac.provider.calls == []  # nothing ran: Esc twice could not have stopped it

    assert cli.main(mac.args) == 0  # a dry run injects nothing, so it only warns
    assert "Esc x2 and user-input interruption are OFF" in capsys.readouterr().out


def test_in_live_mode_a_risky_command_is_asked_about_in_the_terminal_and_no_means_no(mac):
    mac.script = 'press cmd+q\ndone "ok"\n'
    assert cli.main(mac.args + LIVE) in (0, 1)
    assert mac.asked == ["press cmd+q"]
    assert "key_down" not in posted(mac)

    mac.asked.clear()
    mac.answer = True
    cli.main(mac.args + LIVE)
    assert mac.asked == ["press cmd+q"] and "key_down" in posted(mac)


def test_in_a_dry_run_nobody_is_asked_because_nothing_would_happen(mac):
    mac.script = 'press cmd+q\ndone "ok"\n'
    assert cli.main(mac.args) == 0
    assert mac.asked == []


def test_in_live_mode_the_users_own_input_pauses_the_agent(mac):
    mac.user_moves_at_start = True
    mac.script = 'done "ok"\n'
    cli.main(mac.args + LIVE)
    assert "The user interrupted" in mac.provider.calls[0]["messages"][1].content

    cli.main(mac.args)  # in a dry run the user's input is theirs alone: nothing is being injected
    assert "The user interrupted" not in mac.provider.calls[0]["messages"][1].content


def test_esc_twice_reaches_the_run_through_the_same_kill_switch(mac, capsys):
    mac.script = "click 10 10\n" * 30
    original_start = mac.monitors.append

    def trip_on_start(monitor):
        original_start(monitor)
        monitor.killswitch.trigger("Esc pressed twice")

    mac.monitors = SimpleNamespace(append=trip_on_start)
    assert cli.main(mac.args + LIVE) == 1
    assert posted(mac) == [] and "result: stopped" in capsys.readouterr().out
