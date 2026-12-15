"""Per-run bridge from the streaming planner to an acknowledging client."""

import uuid
from io import BytesIO
from typing import cast

from PIL import Image
from ..act.quartz import DryRunBackend
from ..act.executor import Executor, ExecResult
from ..brain.loop import Brain, Outcome
from ..clock import ActionTiming
from ..commands import MUTATING, POINTER, Command, parse_line
from ..safety.gate import SafetyGate
from ..specs import scripted

__all__ = ["DryRunOnly", "SessionBrain", "WireGate", "WireSink", "scripted", "stale", "target"]


def target(cmd, frame):
    if cmd.verb not in POINTER:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


def stale(cmd, frame, latest, now):
    point = target(cmd, frame)
    if not point or latest is frame or now - frame.t <= 1.5:
        return False
    if (frame.width, frame.height, frame.meta.get("display")) != (
        latest.width,
        latest.height,
        latest.meta.get("display"),
    ):
        return True
    if frame.jpeg == latest.jpeg:
        return False
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)

    def pixels(f):
        with Image.open(BytesIO(f.jpeg)) as im:
            return im.crop(box).tobytes()

    return pixels(frame) != pixels(latest)


class WireGate(SafetyGate):
    confirm_timeout_s = 60.0  # no answer in this time is a "no"

    def __init__(self, session, decider):
        self.s = session
        cfg = session.cfg
        super().__init__(
            decider,
            live=session.mode != "dry-run",
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            mode=cfg.risk_check,  # the same setting `freefall run` honours
        )

        self.held = session.held

    async def ask(self, cmd, verdict):
        s = self.s
        key = "cf_" + uuid.uuid4().hex  # the prefix keeps other reply kinds from answering a confirmation
        await s.label("Waiting for you")
        approved = await s.request(
            key,
            "confirm.request",
            self.confirm_timeout_s,
            confirm_id=key,
            cmd_id=s.cmd_id,
            summary=cmd.canonical + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
            countdown_s=self.confirm_timeout_s,
        )
        await s.label("Working")
        return approved is True

    async def finalize(self, cmd, v):
        v = self.ordered_verdict(cmd, v)
        s = self.s
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            risk=v.risk,
            reason=v.reason,
        )
        return await super().finalize(cmd, v)


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = ("The Demo model is scripted and runs in dry-run only. "
               "Switch to Dry-run, or pick a real model for Background or Drive.")

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


def held_from_client(sink, names) -> None:
    """Copy the client's held input into the sink. The client reports keys by name and
    a held mouse button as "mouse_<button>" (also accepted: "mouse:<button>")."""
    sink.held.keys = [n for n in names if not n.startswith(("mouse_", "mouse:"))]
    buttons = [n[6:] for n in names if n.startswith(("mouse_", "mouse:"))]
    sink.held.button = buttons[-1] if buttons else None


class WireSink(Executor):
    def __init__(self, session, scripted=False):
        super().__init__(DryRunBackend(), session.clock)
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted

    async def execute(self, cmd, frame):
        s = self.s
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb in ("task", "note"):
            await s.publish_tasks()
        if s.local:
            return await super().execute(cmd, frame)
        s.validate_mode(s.mode)
        if stale(cmd, frame, s.ring.newest(), s.clock.now()):
            return ExecResult(cmd, error="stale_target")
        if cmd.verb == "inspect":
            await s.emit(
                "ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200
            )
        item = dict(
            cmd_id=s.cmd_id,
            # Built from the parsed arguments, never the model's spelling: the client
            # parses this line again, and it must read the command the gate judged.
            line=cmd.canonical,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode=s.mode,
        )
        if point := target(cmd, frame):
            item["target"] = point
        await s.label("Working")
        reply = await s.request(s.cmd_id, "computer.commands", 30, cmds=[item])
        if not reply or reply.get("ok") is not True:
            return ExecResult(
                cmd, error=(reply or {}).get("error") or "no acknowledgement"
            )
        if cmd.verb in MUTATING:
            s.acted.append((s.clock.now(), cmd.verb, cmd.raw))
        return ExecResult(cmd, posted_t=s.clock.now())


class SessionBrain(Brain):
    @property
    def session(self):
        """The session this brain plans for. Its executor is always the wire sink."""
        return cast(WireSink, self.executor).s

    async def _dispatch(self, cmd, timing, frame, assessment=None):
        if cmd.verb == "point":
            # Not sent to the client: the pointer lane returns lines, and each
            # one comes back through this method (cmd id, gate, client ack).
            return await Brain._dispatch(self, cmd, timing, frame, assessment)
        s = self.session
        if self.interrupted.is_set() or self.killswitch.stopped:
            if assessment:
                assessment.cancel()
            return Outcome(cmd.as_written, "skipped", "skipped: interrupted")
        if not s.local:
            held_from_client(self.executor, s.state.get("held", []))
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        await s.emit("computer.safety.started", cmd_id=s.cmd_id)
        outcome = await super()._dispatch(cmd, timing, frame, assessment)
        timing.extra["cmd_id"] = s.cmd_id
        await self.report(timing)
        error = timing.extra.get("error")
        if error or timing.extra.get("verdict") == "deny":
            self._done_summary = None
            self.interrupt("command rejected")
            if error == "stale_target":
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            else:
                self.killswitch.trigger("command failed or denied")
        return outcome

    async def report(self, timing):
        c = timing.clocks()
        await self.session.emit(
            "clock.report",
            cmd_id=timing.extra["cmd_id"],
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _turn(self, turn):
        result = await super()._turn(turn)
        await self.report_updates()
        return result

    async def run(self, task):
        result = await super().run(task)
        await self.report_updates()
        return result

    async def raw(self, lines, intent=None):
        """Run command lines in order and return one Outcome per line that was reached.
        The batch stops at the first line that did not run. `intent` says what the lines
        are for (Live passes the user's words and the label of the target); the safety
        gate reads it in place of a planner task."""
        frame = self.ring.newest()
        if not frame or not lines:
            raise ValueError("need a frame and at least one command")
        parsed = [parse_line(line, width=frame.width, height=frame.height) for line in lines]
        commands = [c for c in parsed if isinstance(c, Command)]
        if len(commands) != len(lines) or any("\n" in line or "\r" in line for line in lines):
            raise ValueError("invalid command batch")
        self.task = intent or "Direct commands"
        outcomes = []
        for i, cmd in enumerate(commands, 1):
            t = self.clock.now()
            outcomes.append(await self._dispatch(
                cmd, ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t), frame
            ))
            if self.interrupted.is_set() or not outcomes[-1].ok:
                break
        return outcomes
