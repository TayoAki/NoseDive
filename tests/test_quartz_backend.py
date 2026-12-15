"""The backend that posts real events to the Mac, driven against a recording
stand-in for the Quartz module, so what it would post is checked on any machine."""
import sys

import pytest

from freefall.act.events import HeldState, plan_events
from freefall.act.interrupt import ESC_KEYCODE, UserInputMonitor
from freefall.act.mapping import Mapping
from freefall.act.quartz import OUR_TAG, QuartzBackend
from freefall.commands import parse_line
from freefall.safety.killswitch import KillSwitch

MAPPING = Mapping(shot_w=1280, shot_h=800, origin_x=0, origin_y=0, width_pt=1280, height_pt=800)


class RecordingQuartz:
    """Just enough of Quartz for QuartzBackend: events are dicts, constants are their own names."""

    def __init__(self):
        self.posted = []

    def __getattr__(self, name):
        if name.startswith("k"):
            return name
        raise AttributeError(name)

    def CGEventSourceCreate(self, state):
        return "source"

    def CGEventSourceSetLocalEventsSuppressionInterval(self, source, seconds):
        pass

    def CGEventCreateMouseEvent(self, source, kind, point, button):
        return {"type": kind, "point": point, "button": button, "fields": {}}

    def CGEventCreateKeyboardEvent(self, source, code, down):
        return {"type": "key_down" if down else "key_up", "code": code, "fields": {}}

    def CGEventCreateScrollWheelEvent(self, source, unit, axes, dy, dx):
        return {"type": "scroll", "dy": dy, "dx": dx, "fields": {}}

    def CGEventSetIntegerValueField(self, event, field, value):
        event["fields"][field] = value

    def CGEventSetFlags(self, event, flags):
        event["flags"] = flags

    def CGEventKeyboardSetUnicodeString(self, event, length, text):
        event["text"], event["utf16_length"] = text, length

    def CGEventPost(self, tap, event):
        self.posted.append(dict(event, fields=dict(event["fields"]), tap=tap))


@pytest.fixture
def quartz(monkeypatch):
    fake = RecordingQuartz()
    monkeypatch.setitem(sys.modules, "Quartz", fake)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    return fake


def post(backend, line):
    for event in plan_events(parse_line(line, width=1280, height=800), MAPPING, HeldState()):
        backend.post(event)


def test_every_event_freefall_posts_carries_its_own_mark(quartz):
    """The input tap tells the agent's events from the user's by this mark. An
    unmarked event would read as the user taking over, and pause the agent on
    its own click; a marked one never counts as an Esc from the user."""
    backend = QuartzBackend()
    for line in ("click 10 20 right x2", "drag 5 5 60 60", "scroll 100 100 0 300", "press return", "hold shift",
                 'type "hello"', "move 3 4"):
        post(backend, line)
    assert len(quartz.posted) >= 20
    assert all(e["fields"].get("kCGEventSourceUserData") == OUR_TAG for e in quartz.posted)
    assert {e["tap"] for e in quartz.posted} == {"kCGHIDEventTap"}

    seen, killed = [], []
    monitor = UserInputMonitor(KillSwitch(), on_user_input=seen.append, on_kill=lambda: killed.append(True))
    for now in (1.0, 1.2):  # two Esc key-downs the agent posted itself
        monitor.handle("key_down", ESC_KEYCODE, tagged=True, now=now)
    assert seen == [] and killed == []


def test_clicks_go_where_the_command_says_with_the_right_button_and_count(quartz):
    backend = QuartzBackend()
    post(backend, "click 10 20 right x2")
    downs = [e for e in quartz.posted if e["type"] == "kCGEventRightMouseDown"]
    assert [e["fields"]["kCGMouseEventClickState"] for e in downs] == [1, 2]
    # the centre of screenshot pixel (10, 20), on a display mapped one to one
    assert all(e["point"] == (10.5, 20.5) and e["button"] == "kCGMouseButtonRight" for e in downs)
    assert not backend.buttons_down  # every press was released


def test_typed_text_is_sent_in_pieces_the_keyboard_event_can_hold(quartz):
    backend = QuartzBackend()
    text = "\U0001F600" * 25  # 50 UTF-16 units
    post(backend, f'type "{text}"')
    downs = [e for e in quartz.posted if e["type"] == "key_down"]
    assert [e["utf16_length"] for e in downs] == [20, 20, 10]
    assert "".join(e["text"] for e in downs) == text
    assert len(quartz.posted) == 6  # a key-down and a key-up for each piece
