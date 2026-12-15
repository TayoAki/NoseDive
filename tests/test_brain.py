import asyncio

import pytest

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig, timing_table
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

from waiting import eventually

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)


def make(script, decider=None, delay=0.0, **cfg):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    backend = DryRunBackend()
    ks = KillSwitch()
    provider = FakeProvider(script=script, chunk=5, delay_s=delay)
    decider = decider or FakeDecider({"risk": 0, "step_done": 0.9})
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(backend, clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(**{"max_turns": 3, **cfg}),
        printer=lambda msg: None,
    )
    return brain, provider, backend, decider


def test_commands_dispatch_while_model_is_still_streaming():
    script = "click 10 10\n" + "x" * 200 + "\ndone \"ok\"\n"
    brain, provider, backend, _ = make(script, delay=0.005)
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    first = result.timings[0]
    # The click was dispatched long before the provider finished streaming.
    assert first.dispatched_t is not None
    assert provider.timing.done_at is not None
    assert brain.clock.from_mono(provider.timing.done_at) - first.dispatched_t > 0.1
    assert [e.kind for e in backend.posted][:3] == ["mouse_move", "mouse_down", "mouse_up"]


def test_context_carries_held_modifiers_and_confirmed_commands():
    scripts = ["hold shift\nclick 5 5\n", 'release shift\ndone "ok"\n']
    brain, provider, backend, _ = make(scripts)
    result = asyncio.run(brain.run("select things"))
    assert result.status == "done" and result.turns == 2
    second_ctx = provider.calls[1]["messages"][1].content
    assert "Held modifiers: shift" in second_ctx
    assert "click 5 5 (ok, simulated, would ask user)" in second_ctx
    assert "Mode: dry-run" in second_ctx
    assert brain.executor.held.describe() == "none"


def test_rejected_lines_feed_back_and_risky_commands_are_flagged():
    scripts = ["click 99999 1\n", 'type "pay now"\ndone "x"\n']
    decider = FakeDecider({"risk": 4})
    brain, provider, backend, _ = make(scripts, decider=decider)
    result = asyncio.run(brain.run("t"))
    ctx2 = provider.calls[1]["messages"][1].content
    assert "rejected 'click 99999 1'" in ctx2
    typed = [t for t in result.timings if t.command.startswith("type")][0]
    assert typed.extra["verdict"] == "confirm" and typed.extra["risk"] == 1.0
    assert "risk" in decider.calls[0]["questions"]


def test_live_mode_denies_unconfirmed_risky_action():
    brain, provider, backend, _ = make(['type "delete everything"\ndone "x"\n'], decider=FakeDecider({"risk": 4}))
    brain.cfg.dry_run = False
    brain.gate.live = True  # no confirm callback -> deny
    result = asyncio.run(brain.run("t"))
    assert backend.posted == []
    assert result.timings[0].extra["verdict"] == "deny"


def test_kill_switch_stops_run():
    brain, provider, backend, _ = make(["click 1 1\n" * 50], delay=0.01)

    async def go():
        async def kill():
            await asyncio.sleep(0.05)
            brain.killswitch.trigger("test")

        killer = asyncio.create_task(kill())
        try:
            return await brain.run("t")
        finally:
            await killer

    result = asyncio.run(go())
    assert result.status == "stopped"
    assert len(result.timings) < 50


def test_step_done_verification_and_timing_table():
    brain, provider, backend, decider = make(['done "finished"\n'])
    result = asyncio.run(brain.run("t"))
    assert result.summary == "finished"
    assert any("step_done" in c["questions"] for c in decider.calls)
    table = timing_table(result.timings)
    assert "obs" in table and "done" in table


def test_no_commands_produces_feedback():
    brain, provider, backend, _ = make(["I think I should click.\n", 'done "ok"\n'])
    asyncio.run(brain.run("t"))
    assert "no valid command lines" in provider.calls[1]["messages"][1].content


def test_note_and_task_commands_update_store():
    brain, provider, backend, _ = make(['note "the button is blue"\ntask add "second job"\ndone "ok"\n'])
    asyncio.run(brain.run("first job"))
    titles = [t.title for t in brain.tasks.list()]
    assert titles == ["first job", "second job"]
    assert brain.tasks.notes() == ["the button is blue"]


def test_done_with_low_step_done_is_unverified_in_dry_run():
    brain, provider, backend, _ = make(['done "searched"\n'], decider=FakeDecider({"risk": 0, "step_done": 0.0}))
    result = asyncio.run(brain.run("t"))
    assert result.status == "unverified" and result.verified_p == 0.0
    assert "step_done p=0.00" in result.error and "dry-run" in result.error
    assert len(provider.calls) == 1


def clicks(backend):
    return [e for e in backend.posted if e.kind == "mouse_down"]


def test_early_step_done_ends_task_before_the_next_turn_acts():
    # The model would click again; step_done already sees the task complete.
    scripts = ["click 10 10\n", 'click 20 20\ndone "x"\n']
    decider = FakeDecider({"risk": 0, "step_done": 0.9}, delay_s=0.05)
    brain, provider, backend, _ = make(scripts, decider=decider, app_response_timeout_s=0.05)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert result.status == "done" and result.verified_p == 0.9 and result.turns == 1
    assert "step_done" in result.summary
    # The second turn streamed (overlapped) but its click was held, then dropped.
    assert len(provider.calls) == 2
    assert len(clicks(backend)) == 1
    assert [t.command for t in result.timings] == ["click 10 10"]


def test_early_step_done_below_threshold_lets_the_turn_act():
    scripts = ["click 10 10\n", 'click 20 20\ndone "x"\n']
    decider = FakeDecider({"risk": 0, "step_done": 0.6}, delay_s=0.05)
    brain, provider, backend, _ = make(scripts, decider=decider, app_response_timeout_s=0.05)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert result.status == "done" and result.turns == 2 and result.summary == "x"
    assert len(clicks(backend)) == 2


def test_early_step_done_is_off_in_dry_run_and_when_disabled():
    scripts = ["click 10 10\n", 'done "x"\n']
    for dry, thr in ((True, 0.8), (False, None)):
        brain, provider, backend, decider = make(scripts, app_response_timeout_s=0.05, early_done_threshold=thr)
        brain.cfg.dry_run = dry
        result = asyncio.run(brain.run("t"))
        assert result.turns == 2 and result.summary == "x"


def test_small_changes_never_trigger_needs_replan():
    brain, *_ = make(["done \"x\"\n"])
    f = Frame(b"", 1000, 500, 0.0)
    f.meta["changed_rect"] = []
    assert brain._small_change(f)
    f.meta["changed_rect"] = [0, 0, 50, 50]
    assert brain._small_change(f)
    f.meta["changed_rect"] = [0, 0, 400, 300]
    assert not brain._small_change(f)
    del f.meta["changed_rect"]
    assert not brain._small_change(f)


def test_a_new_window_is_never_a_small_change():
    brain, *_ = make(["done \"x\"\n"])
    base = Frame(b"", 1000, 500, 0.0)
    base.meta["windows"] = 1
    f = Frame(b"", 1000, 500, 1.0)
    f.meta.update(changed_rect=[10, 10, 40, 20], windows=1)
    assert brain._small_change(f, base)
    f.meta["windows"] = 2  # a small dialog opened
    assert not brain._small_change(f, base)
    g = Frame(b"", 1000, 560, 1.0)  # the captured area grew
    g.meta.update(changed_rect=[10, 10, 40, 20], windows=1)
    assert not brain._small_change(g, base)


def test_done_with_low_step_done_keeps_going_in_live_mode():
    scripts = ['done "too early"\n', 'done "really done"\n']
    brain, provider, backend, _ = make(scripts, decider=FakeDecider({"risk": 0, "step_done": 0.1}), max_turns=2)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert len(provider.calls) == 2
    assert "not done yet" in provider.calls[1]["messages"][1].content
    assert result.status == "unverified" and "no turns left" in result.error


# ----------------------------------------------------- how a run ends, and what it leaves
import threading  # noqa: E402
import time  # noqa: E402
from io import BytesIO  # noqa: E402

from PIL import Image  # noqa: E402

from freefall.decide.base import Answer  # noqa: E402
from freefall.tasks import TaskStore  # noqa: E402
from freefall.telemetry import Telemetry, read_run  # noqa: E402


def picture(color, w=1280, h=831):
    b = BytesIO()
    Image.new("RGB", (w, h), color).save(b, "JPEG")
    return b.getvalue()


class Stalls:
    """A planner that writes `first`, then goes quiet for `quiet_s` (a slow model call)."""

    name = "stalls"
    timing = None

    def __init__(self, first, quiet_s=3.0):
        self.first, self.quiet_s, self.calls = first, quiet_s, []

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.calls.append({"messages": messages})
        yield self.first
        await asyncio.sleep(self.quiet_s)
        yield 'done "never reached"\n'


def test_a_run_closes_the_task_it_opened_so_the_next_run_starts_clean(tmp_path):
    db = tmp_path / "tasks.sqlite"  # the CLI keeps one store across runs
    contexts = []
    for text in ("email the contract to legal", "open the Downloads folder"):
        brain, provider, _, _ = make(['click 10 10\ndone "ok"\n'])
        brain.tasks = TaskStore(db)
        asyncio.run(brain.run(text))
        contexts.append(provider.calls[0]["messages"][1].content)
        brain.tasks.close()
    assert "#1 [active] email the contract to legal" in contexts[0]
    assert "email the contract" not in contexts[1] and "#2 [active] open the Downloads folder" in contexts[1]
    store = TaskStore(db)
    assert [(t.title, t.status) for t in store.list()] == [
        ("email the contract to legal", "done"), ("open the Downloads folder", "done")]


def test_tasks_left_open_by_an_earlier_run_can_be_closed_in_one_step(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    store.add("crashed mid-run")
    store.add("queued and forgotten")
    assert store.close_open() == 2 and store.summary() == "none" and store.close_open() == 0


def test_a_cancelled_run_still_releases_held_keys_and_logs_what_it_did(tmp_path):
    brain, _, backend, _ = make("unused")
    brain.provider = Stalls("hold shift\nclick 5 5\n")
    brain.telemetry = Telemetry(tmp_path, brain.clock)

    async def go():
        run = asyncio.create_task(brain.run("select rows"))
        await eventually(lambda: brain.executor.held.describe() == "shift")
        run.cancel()  # what Session.stop and the task timeout do
        await asyncio.gather(run, return_exceptions=True)

    asyncio.run(go())
    brain.telemetry.close()
    assert brain.executor.held.describe() == "none" and brain.gate.held == set()
    assert [e.kind for e in backend.posted][-1] == "key_up"
    events = read_run(brain.telemetry.path)
    assert [e["status"] for e in events if e["type"] == "run_done"] == ["stopped"]
    assert len([e for e in events if e["type"] == "timing"]) == 2
    assert brain.tasks.active() is None


def test_esc_twice_releases_held_keys_at_once_and_abandons_a_slow_model_call():
    brain, _, backend, _ = make("unused")
    brain.provider = Stalls("hold shift\n", quiet_s=3.0)
    released_at = []
    original_post = backend.post

    def post(event):
        original_post(event)
        if event.kind == "key_up":
            released_at.append(time.monotonic())

    backend.post = post

    async def go():
        started = time.monotonic()
        # Esc twice arrives on the input tap's thread, 0.2 s in, while the model is still silent.
        threading.Timer(0.2, lambda: brain.killswitch.trigger("Esc pressed twice")).start()
        result = await brain.run("select rows")
        return result, started, time.monotonic()

    result, started, ended = asyncio.run(go())
    assert result.status == "stopped" and result.summary == "Esc pressed twice"
    # Not 3 s later, when the model call would have returned. The margins leave room for a slow CI machine.
    assert released_at and released_at[0] - started < 1.5
    assert ended - started < 2.0
    assert brain.executor.held.describe() == "none"


def test_a_command_cleared_on_the_old_screen_is_judged_again_on_the_new_one():
    """Line 1 changes the screen. Line 2 was scored while it streamed, against the frame
    from the start of the turn. Before it runs it must be scored on the screen that is there now."""
    judged = []
    OLD, NEW = 2, 3  # frame numbers: the screen the turn started on, and the one after the first click

    class Checker:
        name = "checker"

        async def decide(self, questions, *, text="", images=(), state=None):
            out = []
            for q in questions:
                if q.name == "risk":
                    line = text.splitlines()[0].removeprefix("Proposed action: ")
                    judged.append((line, images[0].seq))
                    # On the new screen the second click lands on something dangerous.
                    out.append(Answer(q.name, q.kind, score=4.0 if images[0].seq == NEW and line == "click 640 400 left" else 0.0))
                else:
                    out.append(Answer(q.name, q.kind, probability=0.9))
            return out

    brain, provider, backend, _ = make('click 100 100\nclick 640 400\ndone "ok"\n', decider=Checker(),
                                       delay=0.01, dry_run=False, replan_check=False)
    brain.ring.push(Frame(picture("black"), 1280, 831, brain.clock.now(), display=DISPLAY))  # the frame the turn starts on
    brain.gate.live = True  # nobody answers a confirmation, so a risky verdict means the click is not posted
    original_post = backend.post

    def post(event):
        original_post(event)
        if event.kind == "mouse_up" and len(brain.ring.latest(8)) < 3:
            # the first click opened a dialog: a visibly different screen
            brain.ring.push(Frame(picture("white"), 1280, 831, brain.clock.now(), display=DISPLAY))

    backend.post = post
    asyncio.run(brain.run("tidy up"))
    assert brain.ring.newest().seq == NEW
    assert [seq for line, seq in judged if line == "click 640 400 left"] == [OLD, NEW]  # scored while streaming, then again
    clicks = [e for e in backend.posted if e.kind == "mouse_down"]
    assert len(clicks) == 1  # the first click ran; the second was refused on the new screen


@pytest.mark.parametrize("reason, told_the_user_interrupted", [("user mouse", True), ("needs_replan", False), ("command rejected", False)])
def test_only_a_user_interrupt_is_reported_to_the_planner_as_one(reason, told_the_user_interrupted):
    brain, provider, backend, _ = make(["click 10 10\n", 'done "ok"\n'])
    original_post = backend.post

    def post(event):
        original_post(event)
        if event.kind == "mouse_up":
            brain.interrupt(reason)

    backend.post = post
    asyncio.run(brain.run("tidy up"))
    next_turn = provider.calls[1]["messages"][1].content
    assert ("The user interrupted" in next_turn) is told_the_user_interrupted


def test_once_keys_are_released_the_gate_stops_treating_them_as_held():
    brain, _, _, _ = make(["hold shift\n"], max_turns=1)
    asyncio.run(brain.run("select rows"))  # the run ends and releases Shift
    assert brain.executor.held.describe() == "none"
    verdict = asyncio.run(brain.gate.check(parse_line("click 10 10", width=1280, height=831)))
    assert verdict.action == "allow"  # was: confirm, "held input: shift"


def test_a_rejected_line_ends_the_turn_so_nothing_after_it_runs():
    """The lines after a rejected one were written as if it had run. Pressing
    Return after a `type` that never happened submits whatever was there before."""
    scripts = ['click 10 10\ntype the invoice number\npress return\ndone "sent"\n', 'done "stopped to re-plan"\n']
    brain, provider, backend, _ = make(scripts)
    result = asyncio.run(brain.run("fill in the form"))
    assert [t.command for t in result.timings] == ["click 10 10", 'done "stopped to re-plan"']
    assert not [e for e in backend.posted if e.kind in ("key_down", "unicode")]  # no Return, no typing
    assert result.status == "done" and result.summary == "stopped to re-plan" and result.turns == 2
    told = provider.calls[1]["messages"][1].content
    assert "rejected 'type the invoice number'" in told and "Nothing after that line was run" in told
    assert "no valid command lines" not in told  # the planner is told once, and told the real reason


def test_prose_between_commands_does_not_end_the_turn():
    scripts = ['Click the first field.\nclick 10 10\nThen confirm.\npress return\ndone "ok"\n']
    brain, provider, backend, _ = make(scripts)
    result = asyncio.run(brain.run("t"))
    assert [t.command for t in result.timings] == ["click 10 10", "press return", 'done "ok"']
    assert result.status == "done" and result.turns == 1


def test_the_risk_checker_reads_the_command_that_will_run_not_its_spelling():
    seen = []

    class Checker(FakeDecider):
        async def decide(self, questions, *, text="", images=(), state=None):
            seen.extend(line.removeprefix("Proposed action: ") for line in text.splitlines()[:1] if questions[0].name == "risk")
            return await super().decide(questions, text=text, images=images, state=state)

    brain, provider, backend, _ = make(['- click(10, 10)\ntype “q3 report”\ndone "ok"\n'],
                                       decider=Checker({"risk": 0, "step_done": 0.9}))
    result = asyncio.run(brain.run("t"))
    assert result.status == "done"
    assert seen == ["click 10 10 left", 'type "q3 report"']
