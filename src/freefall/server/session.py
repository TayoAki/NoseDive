"""One app, one task store and at most one acting turn at a time."""

import asyncio
import json
import math
import struct
import uuid
from dataclasses import asdict
from io import BytesIO

from PIL import Image

from ..audio.stt import make_stt
from ..brain import BrainConfig
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..decide import Question, get_decider
from ..providers import get_provider
from ..tasks import TaskStore
from ..types import Frame
from ..brain.loop import Outcome
from .dispatch import DryRunOnly, SessionBrain, WireGate, WireSink, held_from_client, scripted
from .link import PROTOCOL

HEADER = struct.Struct(">BdI")
MODES = {"dry-run", "background", "drive"}


class Session:
    def __init__(self, cfg, ws=None, *, deciders=None):
        """`deciders` (spec, cfg) -> Decider replaces the registry lookup. It exists so tests
        and benches can inject a double in code; nothing in config, on the command line or
        on the wire can reach it."""
        self._deciders = deciders
        self.ws = ws
        self.local = ws is None
        self.cfg = cfg
        self.id = "s_" + uuid.uuid4().hex
        self.clock = SessionClock()
        self.ring = FrameRing(cfg.ring_size)
        self.tasks = TaskStore()
        self.mode = "dry-run"
        self.modes = {"dry-run"}
        self.consent = False
        self.serial = 0
        self.cmd_id = None  # id of the command being dispatched, set by SessionBrain
        self.closing_live = None  # shutdown of a live agent whose backend ended on its own
        self.restore_mode = None  # the mode to return to when a task that asked for another one ends
        self.pending = {}
        self.audio = bytearray()
        self.job = None
        self.current = None
        self.stopping = False
        self.stopped = set()
        self.state = {}
        self.held = set()
        self.status = "Listening"
        self.fresh_after = None
        self.capture = None
        self.transcription = None
        self.display = 0
        self.live = None
        # Set from session.create when the client limits itself to one app
        # (frames masked and cropped to its windows). The pointer lane needs
        # it: it must never see the whole display.
        self.target_app = None
        self.last_error = None
        self.capabilities = set()
        self.acted = []  # (t, verb, line) for every acknowledged mutating command
        self.media_seq = 0
        self.frame_guard = None  # optional per-frame privacy check (privacy.FrameGuard)
        self.ax_windows = []  # target window rects from the last ax.result, frame px
        self.ax_frame = None  # [w, h] of the frame those rects belong to
        self.guard_refresh = None
        self.guard_stopped = False
        self.telemetry = None  # also set by the bench for planner runs
        if getattr(cfg, "log_sessions", False):
            from ..telemetry import Telemetry

            self.telemetry = Telemetry(cfg.runs_dir, self.clock, session_id=self.id)

    async def emit(self, kind, **data):
        if self.ws is not None:
            await self.ws.send(
                json.dumps(
                    dict(
                        type=kind,
                        id="evt_" + uuid.uuid4().hex,
                        session=self.id,
                        ts=self.clock.now(),
                        data=data,
                    ),
                    allow_nan=False,
                )
            )

    async def emit_media(self, kind, payload):
        """Binary frame to the client (kind 3 = agent voice, PCM16 24 kHz)."""
        if self.ws is not None and payload:
            self.media_seq += 1
            await self.ws.send(HEADER.pack(kind, self.clock.now(), self.media_seq) + payload)

    async def label(self, value):
        if value in ("Paused", "Listening"):
            self.held.clear()
        if value != self.status:
            self.status = value
            await self.emit("computer.label.updated", label=value)

    async def request(self, key, kind, timeout, **data):
        future = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self.emit(kind, **data)
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            return None
        finally:
            self.pending.pop(key, None)

    def resolve(self, key, value):
        future = self.pending.get(key)
        if future and not future.done():
            future.set_result(value)

    def validate_mode(self, mode):
        if mode not in MODES or mode not in self.modes:
            raise ValueError("mode unavailable on this client")
        if mode == "drive" and not self.consent:
            raise ValueError("drive requires explicit app consent")

    def scripted_ok(self, mode):
        """May a scripted model (fake:) send input in `mode`? Dry-run always.
        Otherwise only background mode for a client that limits capture and
        input to one declared app (`target_app`, e.g. FixtureApp in tests
        and benches): events then go to that app's pid and nowhere else."""
        return mode == "dry-run" or (mode == "background" and bool(self.target_app) and not self.local)

    async def create(self, data, auth=None):
        """Apply `session.create` and answer it. `auth` is the brain's half of
        the link handshake (see link.py), sent back in `session.created`."""
        modes = data.get("modes", [])
        displays = data.get("displays", [])
        if not isinstance(modes, list) or not isinstance(displays, list):
            raise ValueError("invalid session capabilities")
        if displays and (type(displays[0]["id"]) is not int or not 0 <= displays[0]["id"] <= 0xFFFFFFFF):
            raise ValueError("invalid display")
        self.modes = MODES.intersection(modes) | {"dry-run"}
        self.consent = data.get("drive_consent") is True
        self.mode = data.get("mode", "dry-run")
        self.validate_mode(self.mode)
        if data.get("displays"):
            self.display = data["displays"][0]["id"]
        self.capabilities = {c for c in data.get("capabilities", []) if isinstance(c, str)}
        target = data.get("target_app")
        if target is not None and not (isinstance(target, str) and len(target) <= 256 and target.isprintable()):
            raise ValueError("invalid target_app")
        self.target_app = target if isinstance(target, str) and target.strip() else None
        created = dict(
            session=self.id,
            brain="freefall/0.2",
            protocol=PROTOCOL,
            provider=self.cfg.provider,
            decider=self.cfg.decider,
        )
        if auth is not None:
            created["auth"] = auth
        await self.emit("session.created", **created)

    async def ready(self):
        """The link is trusted: the session starts talking."""
        await self.emit("computer.label.updated", label=self.status)

    def media(self, msg):
        kind, ts, seq = HEADER.unpack_from(msg)
        if not math.isfinite(ts) or ts < 0:
            raise ValueError('invalid timestamp')
        payload = msg[HEADER.size :]
        if kind == 2 and self.live is not None:
            if len(payload) % 2:
                raise ValueError("invalid PCM16")
            self.live.feed_audio(payload)
            return
        if kind == 2:
            if len(payload) % 2 or len(self.audio) + len(payload) > 24000 * 2 * 120:
                self.audio.clear()
                raise ValueError("invalid or oversized PCM16")
            self.audio.extend(payload)
            return
        if kind != 1 or (self.ring.newest() and seq <= self.ring.seq):
            raise ValueError("invalid frame kind or sequence")
        try:
            image = Image.open(BytesIO(payload), formats=["JPEG"])
        except Image.DecompressionBombError as exc:
            raise ValueError("frame too large") from exc
        with image as im:
            if im.width * im.height > 16000000:
                raise ValueError("frame too large")
            im.load()
            w, h = im.size
        if self.frame_guard is not None and not self.frame_guard(payload):
            # Dropped before the ring, so no model ever sees it. A tripped
            # guard ends Live and any task at once; a frame of a new size
            # (the capture region changed) needs fresh window rects.
            g = self.frame_guard
            work = None
            if g.tripped and not self.guard_stopped:
                self.guard_stopped = True
                work = self.stop_for_guard()
            elif not g.tripped and g.unknown and (self.guard_refresh is None or self.guard_refresh.done()):
                work = self.refresh_guard()
            if work is not None:
                try:
                    self.guard_refresh = asyncio.get_running_loop().create_task(work)
                except RuntimeError:
                    work.close()  # no event loop (unit tests)
            return
        prev = self.ring.newest()
        self.ring.push(
            Frame(
                payload,
                w,
                h,
                self.clock.now(),
                changed=not prev or prev.jpeg != payload,
                meta={"client_ts": ts, "display": self.display},
            ),
            seq=seq,
        )

    def guard_tripped(self):
        return self.frame_guard is not None and bool(self.frame_guard.tripped)

    async def listen(self, pcm):
        try:
            text = await make_stt(self.cfg.stt, self.cfg).transcribe(pcm, 24000)
            if text.strip() and not self.guard_tripped():
                await self.start(text)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:300]  # local only, for logs and benches
            await self.emit(
                "error", code="audio", message="Cannot transcribe or start task"
            )

    async def receive(self, msg):
        if isinstance(msg, bytes):
            self.media(msg)
            return
        event = json.loads(msg)
        d = event["data"]
        if not isinstance(d, dict):
            raise ValueError("invalid event data")
        match event["type"]:
            case "media.frame.meta":
                if type(d["seq"]) is not int or ("display" in d and (
                    type(d["display"]) is not int or not 0 <= d["display"] <= 0xFFFFFFFF
                )):
                    raise ValueError("invalid frame metadata")
                for f in self.ring.latest(self.cfg.ring_size):
                    if f.seq == d["seq"]:
                        f.meta.update(
                            {
                                k: d[k]
                                for k in ("display", "scale", "changed_rect", "region", "windows")
                                if k in d
                            }
                        )
            case "input.audio.end":
                if (
                    not self.audio
                    or self.transcription
                    and not self.transcription.done()
                ):
                    raise ValueError("missing audio or busy")
                self.transcription = asyncio.create_task(self.listen(bytes(self.audio)))
                self.audio.clear()
            case "input.text.append":
                await self.start(d["text"])
            case "client.state":
                held = d.get("held", [])
                if not isinstance(held, list) or not all(isinstance(k, str) for k in held):
                    raise ValueError("invalid held keys")
                self.state.update(d)
                if "drive_consent" in d:
                    self.consent = d["drive_consent"] is True
                    if not self.consent and self.mode == "drive":
                        await self.stop()
                        self.mode = "dry-run"
            # Each reply kind may only answer its own kind of request. The key
            # prefix says which: "c_" a command, "cf_" a confirmation, "ax_" a query.
            case "computer.command.results":
                for r in d["results"]:
                    if str(r["cmd_id"]).startswith("c_"):
                        self.resolve(r["cmd_id"], r)
            case "confirm.reply":
                if str(d["confirm_id"]).startswith("cf_"):
                    self.resolve(d["confirm_id"], d["approved"] is True)
            case "computer.input.nack":
                await self.stop()
                if d.get("scope") == "escape":
                    await self.live_stop()  # Esc twice ends the live session too
            case "live.start":
                await self.live_start(d.get("provider"))
            case "live.stop":
                await self.live_stop()
            case "ax.result":
                if str(d["query_id"]).startswith("ax_"):
                    self.resolve(d["query_id"], d)
            case "task.activate" | "task.dismiss" | "task.finish":
                key = int(d["task_id"])
                if not self.tasks.get(key):
                    raise ValueError("unknown task")
                if self.current == key or (
                    event["type"] == "task.activate"
                    and self.job
                    and not self.job.done()
                ):
                    await self.stop()
                if event["type"] == "task.activate":
                    known = self.tasks.get(key)
                    if known is None:
                        raise ValueError("unknown task")
                    await self.start(known.title, key=key)
                else:
                    self.tasks.done(key)
                    if event["type"] == "task.dismiss":
                        self.stopped.add(key)
                    else:
                        self.stopped.discard(key)
                    await self.publish_tasks()
            case _:
                raise ValueError("unknown event")

    def describe(self, t):
        if t is None:
            raise ValueError("unknown task")
        return dict(
            task_id=t.id,
            title=t.title,
            state="stopped" if t.id in self.stopped else t.status,
            notes=self.tasks.notes(t.id),
        )

    async def publish_tasks(self):
        for t in self.tasks.list():
            await self.emit("task.updated", **self.describe(t))

    def pointer(self):
        """The pointer lane, only for a remote client capturing one target app.

        A local session captures the whole display, so it never gets one.
        """
        if not self.cfg.pointer or self.local or not self.target_app:
            return None
        from ..point import get_pointer

        return get_pointer(self.cfg.pointer, self.cfg)

    def decider(self):
        """The brain's own checker. Callers cannot choose it: whoever starts a task must not
        also pick who judges it. A scripted checker scores every action as safe, so outside
        dry-run it is refused, exactly like a scripted planner."""
        spec = self.cfg.decider
        if self._deciders is not None:
            return self._deciders(spec, self.cfg)
        if scripted(spec) and not self.scripted_ok(self.mode):
            raise DryRunOnly("The fake checker scores every action as safe, so it runs in dry-run only. "
                             "Switch to Dry-run, or configure a real decider.")
        return get_decider(spec, self.cfg)

    def brain(self, provider=None, planning=False):
        """planning=True: the provider writes the lines (a task), not the owner (`act`)."""
        cfg = self.cfg
        decision = self.decider()
        sink = WireSink(self, scripted=planning and scripted(provider or cfg.provider))
        held_from_client(sink, self.state.get("held", []))
        b = SessionBrain(
            provider=get_provider(provider or cfg.provider, cfg),
            decider=decision,
            ring=self.ring,
            executor=sink,
            clock=self.clock,
            tasks=self.tasks,
            gate=WireGate(self, decision),
            printer=lambda _: None,
            pointer=self.pointer(),
            telemetry=self.telemetry,
            config=BrainConfig(
                dry_run=self.mode == "dry-run",
                max_turns=cfg.max_turns,
                max_seconds=cfg.max_seconds,
                max_tokens=cfg.max_tokens,
                frames_per_turn=cfg.frames_per_turn,
                app_response_timeout_s=cfg.app_response_timeout_s,
                coordinate_space=cfg.coordinate_space,
            ),
        )
        if self.state:
            b.hints.append("Client state (untrusted): " + json.dumps(self.state)[:1024])
        return b

    def idle(self):
        if self.stopping or self.job and not self.job.done():
            raise ValueError("busy, stop the active task first")

    async def start(self, text, mode=None, provider=None, key=None):
        """Start a task. `mode` applies to this task only: when it ends the session
        returns to the mode it was in."""
        self.idle()
        if not text.strip():
            raise ValueError("empty task")
        self.validate_mode(mode or self.mode)
        # A scripted planner (fake:demo and friends) replays fixed clicks and
        # keys without looking at the screen: never let them reach a real app.
        if scripted(provider or self.cfg.provider) and not self.scripted_ok(mode or self.mode):
            raise DryRunOnly()
        previous = self.mode
        self.mode = mode or self.mode
        try:
            b = self.brain(provider, planning=True)
        except Exception:
            self.mode = previous
            raise
        self.restore_mode = previous if self.mode != previous else None
        t = self.tasks.activate(key) if key else self.tasks.add(text, activate=True)
        if t is None:  # a task id nobody has: leave the session as it was
            self.end_task_mode()
            raise ValueError("unknown task")
        if self.telemetry:
            self.telemetry.event("task_start", task_id=t.id, mode=self.mode)
        self.stopped.discard(t.id)
        self.current = t.id
        self.job = asyncio.create_task(self.plan(b, t))
        return self.describe(t)

    async def fresh(self):
        if self.fresh_after is not None:
            if not await self.ring.wait_for(lambda f: f.t > self.fresh_after, 5):
                raise ValueError("waiting for a fresh frame")
            self.fresh_after = None

    async def plan(self, b, t):
        try:
            await self.publish_tasks()
            await self.label("Thinking")
            async with asyncio.timeout(self.cfg.max_seconds):
                await self.fresh()
                result = await b.run(t.title)
            self.tasks.note(result.summary or result.status, t.id)
            if result.status != "done":
                self.stopped.add(t.id)
                self.last_error = f"task ended {result.status}: {result.error or result.summary}"[:300]
                await self.emit(
                    "error",
                    code=result.status,
                    message="Task ended without verification",
                )
        except Exception as exc:
            self.stopped.add(t.id)
            # The detail stays local (logs, benches); the client gets the kind of failure only.
            self.last_error = f"task failed: {type(exc).__name__}: {exc}"[:300]
            if self.telemetry:
                self.telemetry.event("task_error", task_id=t.id, error=self.last_error)
            await self.emit("error", code="task", message=f"Task failed ({type(exc).__name__})")
        finally:
            self.end_task_mode()  # also when the task is cancelled
        self.tasks.done(t.id)
        self.current = None
        await self.publish_tasks()
        await self.label("Listening")

    def end_task_mode(self):
        """Return to the mode the session was in before a task asked for another one."""
        mode, self.restore_mode = self.restore_mode, None
        if mode is not None and mode in self.modes and (mode != "drive" or self.consent):
            self.mode = mode

    # ------------------------------------------------------------- live mode
    async def live_start(self, provider=None):
        from ..live import LiveAgent, ProviderGrounder, Resolver, make_backend

        if self.live is not None or self.guard_tripped():
            return
        cfg = self.cfg
        stt = None
        if cfg.live_stt:  # the user's speech is transcribed here; only text goes to the model
            try:
                stt = make_stt(cfg.live_stt, cfg)
            except Exception as exc:
                await self.emit("live.state", on=False, provider=provider or cfg.live_provider,
                                error=f"speech-to-text {cfg.live_stt}: {exc}"[:300])
                raise ValueError(f"speech-to-text {cfg.live_stt}: {exc}") from None
        backend = make_backend(provider or cfg.live_provider, cfg, silence_ms=cfg.live_silence_ms)
        if cfg.craft_app:
            agent = await self.craft_agent(backend, stt)
        else:
            grounder = None
            if cfg.grounder:
                try:
                    grounder = ProviderGrounder(cfg.grounder, cfg)
                except Exception:
                    grounder = None
            ax = self.ax_query if "ax.query" in self.capabilities else None
            decider = self.decider()
            resolver = Resolver(ax, grounder, self.ring.newest, chooser=decider)
            agent = LiveAgent(self, backend, resolver, decider, stt=stt)
        try:
            await agent.start()
        except Exception:
            await agent.close()  # the backend, and a Craft app's server with it
            await self.emit("live.state", on=False, provider=backend.name, error="cannot start the live session")
            raise ValueError("live session failed to start") from None
        self.live = agent
        self.audio.clear()
        await self.emit("live.state", on=True, provider=backend.name, fps=backend.max_fps, audio_rate=24000)
        await self.label("Listening")

    async def craft_agent(self, backend, stt=None):
        """Live mode that drives a Craft app's commands (cfg.craft_app) instead of the screen."""
        from ..craft import CraftError, CraftTools, get_app, open_client, resolve_cli
        from ..craft.live import CraftLiveAgent

        cfg = self.cfg
        try:
            app = get_app(cfg.craft_app)
            client = await open_client(app, resolve_cli(app, cfg.craft_cli), cfg.craft_mode, call_timeout_s=cfg.craft_call_timeout_s)
        except (CraftError, ValueError) as exc:
            await backend.close()
            await self.emit("live.state", on=False, provider=backend.name, error=str(exc)[:300])
            raise ValueError(str(exc)) from None
        tools = CraftTools(
            client,
            may_change=lambda: self.mode != "dry-run",  # Dry-run changes nothing in the project either
            confirm=self.craft_confirm,
            say=lambda text: self.emit("say", text=text),
        )
        return CraftLiveAgent(self, backend, tools, stt=stt)

    async def craft_confirm(self, summary):
        """Ask the user in the app's confirmation pill. No reply in time is a no."""
        from .dispatch import WireGate

        key = "cf_" + uuid.uuid4().hex
        await self.label("Waiting for you")
        try:
            approved = await self.request(
                key, "confirm.request", WireGate.confirm_timeout_s,
                confirm_id=key, cmd_id=None, summary=str(summary)[:300], countdown_s=WireGate.confirm_timeout_s,
            )
        finally:
            await self.label("Listening")
        return approved is True

    async def live_stop(self):
        agent, self.live = self.live, None
        if agent is not None:
            await agent.close()
            await self.emit("live.state", on=False, provider=agent.backend.name)

    def live_ended(self, agent):
        """The live backend closed or failed on its own. Detach its agent so a new
        `live.start` works and push-to-talk audio stops flowing into a dead session,
        then let it shut its loops down."""
        closing = agent.close if self.live is agent and agent is not None else None
        if closing is not None:
            self.live = None
            self.audio.clear()
            self.closing_live = asyncio.get_running_loop().create_task(closing())

    async def ax_query(self):
        """Actionable elements of the session's target app (only that app when
        one is set; the frontmost app only without a target), in frame px."""
        key = "ax_" + uuid.uuid4().hex
        reply = await self.request(key, "ax.query", 2.0, query_id=key)
        if not reply:
            return None
        wins = reply.get("windows")
        self.ax_windows = [r for r in wins if isinstance(r, list)] if isinstance(wins, list) else []
        self.ax_frame = reply.get("frame")
        if self.frame_guard is not None:
            self.frame_guard.learn(self.ax_frame, self.ax_windows)
        return [e for e in reply.get("elements", []) if isinstance(e, dict)]

    async def refresh_guard(self):
        """Fetch window rects for the client's newest frame size; the guard
        keeps dropping frames until they arrive."""
        try:
            await self.ax_query()
        except Exception as exc:
            self.last_error = f"guard refresh: {type(exc).__name__}: {exc}"[:300]

    async def stop_for_guard(self):
        """The frame guard tripped: end Live and any running task now, so no
        further model call happens in this session."""
        self.last_error = f"frame guard tripped: {getattr(self.frame_guard, 'tripped', None)}"
        await self.live_stop()
        await self.stop(False)

    async def run_lines(self, lines, intent=None):
        """Run command lines as the session's one acting job (MCP `act`, Live `act`) and
        return their Outcomes.

        Registering the job is what makes "one actor at a time" true: `idle()` then
        refuses a planner task, a mode change or a second batch until this one ends."""
        self.idle()
        self.validate_mode(self.mode)

        async def act():
            await self.fresh()
            return await self.brain().raw(lines, intent)

        self.job = asyncio.create_task(act())
        try:
            return await self.job
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():
                raise
            raise ValueError("interrupted") from None
        finally:
            await self.label("Listening")

    async def live_act(self, lines, intent=None):
        """Live tool `act`: the same path as MCP act (safety gate, modes). Returns Outcomes."""
        if self.live is not None and scripted(self.live.backend.name) and not self.scripted_ok(self.mode):
            return [Outcome(lines[0], "denied", "denied: " + DryRunOnly.MESSAGE)]
        if self.stopping or self.job and not self.job.done():
            return [Outcome(lines[0], "error", "busy: a delegated task is running (task stop to cancel it)")]
        return await self.run_lines(lines, intent)

    async def stop(self, notify=True):
        """Cancel whatever is acting. Safe to call from inside a job (a Live tool that
        asks for a stop): the caller itself is never cancelled, and the busy flag is
        always cleared."""
        self.stopping = True
        try:
            self.audio.clear()
            if self.live is not None:
                self.live.cancel_tools()
            self.fresh_after = self.clock.now()
            for job in (self.transcription, self.job):
                if job and not job.done() and job != asyncio.current_task():
                    job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
            if self.current:
                self.stopped.add(self.current)
                self.tasks.done(self.current)
                self.current = None
            self.end_task_mode()
        finally:
            self.stopping = False
        if notify:
            await self.label("Paused")
            await self.publish_tasks()

    async def close(self):
        await self.stop(False)
        await self.live_stop()
        if self.capture:
            self.capture.stop()
        self.tasks.close()
        if self.telemetry:
            self.telemetry.close()

    async def call(self, op, **args):
        if self.local and op == "run_task":
            self.validate_mode(args.get("mode") or self.mode)
        if (
            self.local
            and op in ("observe", "run_task", "act", "decide")
            and not self.capture
        ):
            from ..capture.backends import make_backend
            from ..capture.capturer import Capturer
            from ..capture.displays import pick_display

            self.capture = Capturer(
                make_backend("auto", self.cfg.exclude_bundle_ids),
                pick_display(self.cfg.display),
                self.clock,
                self.ring,
            ).start()
        if self.local and op in ("act", "decide") and not await self.ring.wait_first():
            raise ValueError("no screen frame")
        match op:
            case "observe":
                if not await self.ring.wait_first():
                    raise ValueError("no screen frame")
                f = self.ring.newest()
                assert f is not None  # wait_first just returned one
                return dict(
                    jpeg=f.b64(),
                    seq=f.seq,
                    label=self.status,
                    mode=self.mode,
                    tasks=await self.call("tasks"),
                )
            case "tasks":
                return [self.describe(t) for t in self.tasks.list()]
            case "task_status":
                return self.describe(self.tasks.get(args["id"]))
            case "set_mode":
                self.idle()
                self.validate_mode(args["mode"])
                self.mode = args["mode"]
                return dict(mode=self.mode)
            case "stop":
                await self.stop()
                return dict(stopped=True)
            case "run_task":
                extra = set(args) - {"text", "mode", "provider"}
                if any(args[k] is not None for k in extra):
                    # Notably `decider`: the caller of a task does not choose its safety checker.
                    raise ValueError(f"run_task takes text, mode and provider, not {', '.join(sorted(extra))}")
                return await self.start(args["text"], mode=args.get("mode"), provider=args.get("provider"))
            case "act":
                return [str(outcome) for outcome in await self.run_lines(args["lines"])]
            case "decide":
                answers = await self.decider().decide(
                    [Question(**q) for q in args["questions"]],
                    images=self.ring.latest(),
                )
                return [asdict(a) for a in answers]
            case _:
                raise ValueError("unknown operation")
