"""Live mode: offline tests (fake backend, local session, no network)."""
import array
import asyncio
import json
import math
from io import BytesIO

from PIL import Image

from freefall.config import Config
from freefall.live import make_backend, match_ax
from freefall.live.agent import voiced
from freefall.live.base import Usage, resample_pcm16
from freefall.live.fake import FakeLiveBackend
from freefall.live.gemini import GeminiLiveBackend, usage_from
from freefall.live.openai import OpenAIRealtimeBackend
from freefall.live.openai import usage_from as oa_usage
from freefall.server.session import Session
from freefall.types import Frame

FIXTURE = [
    dict(role="AXStaticText", value="Fixture", x=907, y=526, w=54, h=20),
    dict(role="AXTextField", placeholder="Search", id="search-field", x=907, y=558, w=259, h=20),
    dict(role="AXButton", label="Search", id="search-button", x=1172, y=558, w=57, h=20),
    dict(role="AXStaticText", id="result-label", value="Results for Jev", x=907, y=590, w=120, h=15),
    dict(role="AXButton", title="Jev result 1", id="result-1", x=907, y=612, w=90, h=16),
    dict(role="AXButton", title="Jev result 2", id="result-2", x=907, y=632, w=90, h=16),
    dict(role="AXButton", title="Jev result 3", id="result-3", x=907, y=652, w=90, h=16),
]


def tone(seconds, amp=0.3, rate=24000):
    a = array.array("h", (int(amp * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(seconds * rate))))
    return a.tobytes()


def silence(seconds, rate=24000):
    return b"\0" * (int(seconds * rate) * 2)


def jpeg(w=1280, h=831):
    b = BytesIO()
    Image.new("RGB", (w, h), "black").save(b, "JPEG")
    return b.getvalue()


def test_match_ax_targets_and_ordinals():
    get = lambda t: (match_ax(t, FIXTURE) or ({},))[0].get("id")  # noqa: E731
    assert get("search field") == "search-field"
    assert get("the Search button") == "search-button"
    assert get("second result") == "result-2"
    assert get("the second result in the list") == "result-2"
    assert get("last result") == "result-3"
    assert get("send button") is None


def test_voiced_and_resample():
    assert voiced(tone(0.04)) and not voiced(silence(0.04))
    out = resample_pcm16(tone(0.1), 24000, 16000)
    assert abs(len(out) // 2 - 1600) <= 1


def test_usage_cost():
    u = usage_from({"promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 1000}, {"modality": "IMAGE", "tokenCount": 2000},
                                            {"modality": "TEXT", "tokenCount": 500}], "responseTokenCount": 30, "thoughtsTokenCount": 20})
    assert (u.in_audio, u.in_image, u.in_text, u.out_text) == (1000, 2000, 500, 50)
    assert abs(u.cost("gemini-4-live") - (1000 * 3 + 2000 * 1 + 500 * 0.75 + 50 * 4.5) / 1e6) < 1e-12
    o = oa_usage({"input_token_details": {"audio_tokens": 10, "image_tokens": 5}, "output_token_details": {"text_tokens": 3}})
    assert (o.in_audio, o.in_image, o.out_text) == (10, 5, 3)
    assert Usage().cost("unknown-model") == 0.0


class StubGeminiSession:
    def __init__(self, msgs):
        self.msgs = list(msgs)

    async def recv_message(self):
        if not self.msgs:
            from freefall.providers.base import ProviderError

            raise ProviderError("closed")
        return self.msgs.pop(0)


def test_gemini_events_parsing():
    b = GeminiLiveBackend(api_key="k")
    b.session = StubGeminiSession([
        {"voiceActivity": {"type": "ACTIVITY_START"}},
        {"serverContent": {"inputTranscription": {"text": "search for Jev"}}},
        {"toolCall": {"functionCalls": [{"id": "c1", "name": "act", "args": {"lines": ["press enter"]}}]}},
        {"serverContent": {"interrupted": True}},
        {"serverContent": {"outputTranscription": {"text": "Done."}, "turnComplete": True},
         "usageMetadata": {"promptTokenCount": 10, "responseTokenCount": 2}},
    ])

    async def run():
        return [e async for e in b.events()]

    kinds = [(e.kind, e.name or e.text) for e in asyncio.run(run())]
    assert ("activity", "") in kinds
    assert ("transcript_in", "search for Jev") in kinds
    assert ("tool_call", "act") in kinds
    assert ("interrupted", "") in kinds
    assert ("transcript_out", "Done.") in kinds and ("turn_complete", "") in kinds
    assert kinds[-1][0] == "closed"


def test_openai_session_update_has_tools_and_vad():
    b = OpenAIRealtimeBackend(api_key="k")
    from freefall.live import TOOLS

    s = b.session_update("sys", TOOLS)["session"]
    assert {t["name"] for t in s["tools"]} == {"act", "find", "check", "say", "task"}
    assert s["audio"]["input"]["turn_detection"]["interrupt_response"] is True
    assert b.prefers_crops and b.max_fps <= 1


def local_session():
    cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture")
    s = Session(cfg)
    s.capabilities = {"ax.query"}
    s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
    seen = []

    async def ax_query():
        seen.append(1)
        return FIXTURE

    s.ax_query = ax_query
    return s, seen


def test_live_agent_end_to_end_with_fake_backend():
    async def run():
        s, seen = local_session()
        await s.live_start()
        assert isinstance(s.live.backend, FakeLiveBackend)
        # utterance 1, pause, utterance 2, pause: sent like a client mic
        for chunk in (tone(0.6), silence(0.5), tone(0.6), silence(0.5)):
            for i in range(0, len(chunk), 1920):
                s.media(bytes([2]) + b"\0" * 12 + chunk[i : i + 1920])
            await asyncio.sleep(0.05)
        for _ in range(100):
            if len(s.live.backend.results) >= 3:
                break
            await asyncio.sleep(0.05)
        results = s.live.backend.results
        trace = s.live.trace
        await s.live_stop()
        return results, trace, seen

    results, trace, seen = asyncio.run(run())
    acts = [r for n, r in results if n == "act"]
    assert len(acts) == 2 and all(a["ok"] for a in acts), results
    assert acts[0]["done"][0].startswith("click 1036 568")  # search field center
    assert acts[1]["done"][0].startswith("click 952 640")  # second result center
    assert seen and any(t.get("vad") == "end" for t in trace)


def test_act_rejects_raw_coordinates_and_unknown_refs():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        raw = await a.tool_act(["click 100 100"])
        ref = await a.tool_act(["click @t9"])
        found = await a.tool_find("Search button")
        by_ref = await a.tool_act([f"click @{found['ref']}"])
        near = await a.tool_act(["click 1200 567"])  # within 16 px of a find result
        await s.live_stop()
        return raw, ref, found, by_ref, near

    raw, ref, found, by_ref, near = asyncio.run(run())
    assert not raw["ok"] and "raw coordinates" in raw["error"]
    assert not ref["ok"] and "unknown ref" in ref["error"]
    assert found["found"] and found["via"] == "ax"
    assert by_ref["ok"] and near["ok"]


def test_frame_pacing_fast_when_speaking_slow_when_idle():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        idle = a.frame_gap()
        a.last_voice_t = s.clock.now()
        talking = a.frame_gap()
        await s.live_stop()
        return idle, talking

    idle, talking = asyncio.run(run())
    assert idle == 3.0 and talking == 1.0


def test_live_protocol_events_route_audio_and_stop():
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, m):
            self.sent.append(m)

    async def run():
        s, _ = local_session()
        s.ws, s.local = WS(), False
        await s.receive(json.dumps({"type": "live.start", "data": {}}))
        s.media(bytes([2]) + b"\0" * 12 + tone(0.04))
        await asyncio.sleep(0.05)
        heard = s.live.metrics.audio_s
        await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape", "cmd_ids": [], "released": []}}))
        types = [json.loads(m)["type"] for m in s.ws.sent if isinstance(m, str)]
        return heard, s.live, types, len(s.audio)

    heard, live, types, buffered = asyncio.run(run())
    assert heard > 0 and buffered == 0  # live audio is not buffered for push-to-talk
    assert live is None  # Esc twice ends the live session
    assert types.count("live.state") == 2


def test_scripted_models_need_dry_run_or_a_declared_target_app():
    async def run():
        s, _ = local_session()
        s.local = False
        s.modes = {"dry-run", "background", "drive"}
        s.mode = "background"
        out = {"dry": s.scripted_ok("dry-run"), "bg_no_target": s.scripted_ok("background")}
        await s.live_start()
        out["live_act_no_target"] = await s.live_act(["press enter"])
        s.target_app = "FixtureApp"
        out["bg_target"] = s.scripted_ok("background")
        s.consent = True
        out["drive_target"] = s.scripted_ok("drive")
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert out["dry"] and not out["bg_no_target"] and out["bg_target"] and not out["drive_target"]
    assert out["live_act_no_target"][0].kind == "denied"


def test_grounder_follows_the_provider_coordinate_space():
    from freefall.live.resolve import ProviderGrounder

    class Stub:
        def __init__(self, space, reply):
            self.coordinate_space, self.reply, self.prompt = space, reply, ""

        async def stream(self, msgs, images=None, max_tokens=0):
            self.prompt = msgs[-1].content
            yield self.reply

    def grounder(provider):
        g = ProviderGrounder.__new__(ProviderGrounder)
        g.provider, g.calls, g.input_tokens, g.output_tokens = provider, 0, 0, 0
        return g

    frame = Frame(jpeg(1000, 800), 1000, 800, 0.0)
    grid = Stub("norm1000", "click 500 500")
    assert asyncio.run(grounder(grid).locate("Search", frame)) == (500, 400)
    assert "0-1000 grid" in grid.prompt
    px = Stub("pixels", "click 500 500")
    assert asyncio.run(grounder(px).locate("Search", frame)) == (500, 500)
    assert "1000x800" in px.prompt


def test_make_backend_specs():
    cfg = Config()
    assert make_backend("fake:fixture", cfg).name == "fake:fixture"
    try:
        make_backend("nope:x", cfg)
    except ValueError as exc:
        assert "unknown live provider" in str(exc)
    else:
        raise AssertionError


# ---------------------------------------------------------------- act outcomes
def live_agent(session=None):
    """Start Live on a local dry-run session; returns (session, agent)."""
    async def start():
        s = session or local_session()[0]
        await s.live_start()
        return s, s.live

    return start()


def test_what_the_user_asked_to_type_cannot_make_a_successful_act_look_failed():
    async def run():
        s, a = await live_agent()
        results = [await a.tool_act([f'type "{text}"', "press tab"])
                   for text in ("I am busy tomorrow", "there was an error", "access denied again", "I skipped lunch")]
        await s.live_stop()
        return results

    for result in asyncio.run(run()):
        assert result["ok"] and len(result["done"]) == 2, result


def test_more_lines_than_the_limit_are_refused_before_anything_runs():
    async def run():
        s, a = await live_agent()
        result = await a.tool_act([f"wait {i}" for i in range(1, 15)])
        await s.live_stop()
        return result

    result = asyncio.run(run())
    assert not result["ok"] and "at most 12" in result["error"] and "done" not in result


def test_an_at_sign_in_typed_text_is_typed_as_written():
    async def run():
        s, a = await live_agent()
        before = await a.tool_act(['type "mail bob@t1.example.com"'])
        await a.tool_find("Search button")  # t1 now exists; it must still not be read out of typed text
        after = await a.tool_act(['type "mail bob@t1.example.com"', 'type "cc @\\"Search button\\" team"'])
        await s.live_stop()
        return before, after

    before, after = asyncio.run(run())
    assert before["ok"] and before["done"][0].startswith('type "mail bob@t1.example.com"')
    assert after["ok"] and after["done"][0].startswith('type "mail bob@t1.example.com"')
    assert "Search button" in after["done"][1]


def test_every_point_of_a_pointer_command_must_sit_on_something_found():
    async def run():
        s, a = await live_agent()
        found = await a.tool_find("Search button")
        drag = await a.tool_act([f"drag @{found['ref']} 300 300"])
        two_refs = await a.tool_act([f'drag @{found["ref"]} @"search field"'])
        await s.live_stop()
        return drag, two_refs

    drag, two_refs = asyncio.run(run())
    assert not drag["ok"] and "raw coordinates" in drag["error"]
    assert two_refs["done"][0].startswith("drag 1200 568 1036 568")  # both refs resolved


def test_the_safety_gate_is_told_what_a_live_click_is_for():
    seen = []

    class Recorder:
        name = "recorder"

        async def decide(self, questions, *, text="", images=(), state=None):
            seen.append(text)
            from freefall.decide.base import Answer

            return [Answer(q.name, q.kind, probability=0.5, score=0.0) for q in questions]

    async def run():
        cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture")
        s = Session(cfg, deciders=lambda spec, cfg: Recorder())
        s.capabilities = {"ax.query"}
        s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))

        async def ax_query():
            return FIXTURE

        s.ax_query = ax_query
        await s.live_start()
        from freefall.live.base import LiveEvent

        model = s.live.backend
        await model.q.put(LiveEvent("transcript_in", text="press the search button for me", final=True))
        await model.q.put(LiveEvent("tool_call", call_id="c1", name="act", args={"lines": ['click @"Search button"']}))
        for _ in range(100):
            if model.results:
                break
            await asyncio.sleep(0.02)
        await s.live_stop()
        return model.results

    results = asyncio.run(run())
    assert results[0][1]["ok"], results
    risk_text = next(t for t in seen if t.startswith("Proposed action: click 1200 568"))
    assert "press the search button for me" in risk_text  # the user's own words
    assert 'click @"Search button"' in risk_text  # the line as the model wrote it
    assert "Target: " in risk_text and "Search" in risk_text.split("Target: ")[1]  # what it resolved to


def test_check_says_so_when_no_verifier_can_look_at_the_screen():
    async def run():
        s, a = await live_agent()  # the offline checker cannot see
        result = await a.tool_check("Is the second result opened?")
        await s.live_stop()
        return result

    result = asyncio.run(run())
    assert not result["ok"] and "no verifier" in result["error"]


def test_the_choice_tier_only_takes_a_confident_pick_and_respects_none_of_these():
    """When no element matches by name, a checker picks from the numbered list.
    A weak pick, or "none of these", must fall through to no target: a click on
    the wrong control is worse than asking the user again."""
    from freefall.decide.base import Answer
    from freefall.live.resolve import Resolver

    class Picks:
        name = "test"

        def __init__(self, choose):
            self.choose = choose

        async def decide(self, questions, *, text="", images=(), state=None):
            choice, p = self.choose(questions[0].options)
            return [Answer("target", "choice", choice=choice, probabilities={choice: p} if choice else None, backend="test")]

    async def ax():
        return FIXTURE

    async def find(choose):
        r = Resolver(ax, None, lambda: None, chooser=Picks(choose))
        found = await r.find("the thing that opens the report", wait_s=0)
        return (found.via, found.x, found.y) if found else None

    sure = asyncio.run(find(lambda options: (options[0], 0.9)))
    assert sure is not None and sure[0] == "ax+choice"
    assert asyncio.run(find(lambda options: (options[0], 0.2))) is None           # a guess is not a target
    assert asyncio.run(find(lambda options: ("none of these", 0.95))) is None     # the checker said it is not there
    assert asyncio.run(find(lambda options: ("42. something not listed", 0.9))) is None


# ------------------------------------------------- speech transcribed here (live_stt)
class Sent:
    def __init__(self):
        self.sent = []

    async def send(self, message):
        if isinstance(message, str):
            self.sent.append(json.loads(message))

    def data(self, kind):
        return [e["data"] for e in self.sent if e["type"] == kind]


async def speak(s, *chunks):
    """Client microphone audio, as the app sends it: 24 kHz PCM16 in 40 ms pieces."""
    for chunk in chunks:
        for i in range(0, len(chunk), 1920):
            s.media(bytes([2]) + b"\0" * 12 + chunk[i : i + 1920])
        await asyncio.sleep(0.05)


async def until(predicate, timeout_s=8.0):
    for _ in range(int(timeout_s / 0.05)):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


def test_with_live_stt_the_model_gets_the_words_and_never_the_audio():
    async def run():
        s, _ = local_session()
        s.cfg.live_stt = "fake:open the second result"
        s.ws = Sent()
        await s.live_start()
        backend = s.live.backend
        await speak(s, tone(1.2), silence(0.8))
        await until(lambda: backend.texts)
        said, gate_context = list(backend.texts), s.live.user_text
        await s.live_stop()
        return said, gate_context, backend.audio_bytes, s.ws.data("live.transcript")

    said, gate_context, audio_bytes, transcripts = asyncio.run(run())
    assert said == ["open the second result"] and audio_bytes == 0
    assert {"role": "user", "text": "open the second result", "final": True} in transcripts
    assert gate_context == "open the second result"  # what the safety gate is told the user asked


def test_without_live_stt_the_model_hears_the_audio():
    async def run():
        s, _ = local_session()
        await s.live_start()
        await speak(s, tone(0.3))
        audio_bytes = s.live.backend.audio_bytes
        await s.live_stop()
        return audio_bytes

    assert asyncio.run(run()) > 0


def test_a_failed_transcription_is_reported_and_live_mode_goes_on(tmp_path):
    from fake_whisper import model, wrapper

    async def run():
        s, _ = local_session()
        s.cfg.live_stt = f"whisper:{model(tmp_path, exit=3, stderr='error: failed to load model')}"
        s.cfg.whisper_cli = wrapper(tmp_path)
        s.ws = Sent()
        await s.live_start()
        await speak(s, tone(0.8), silence(0.8))
        await until(lambda: s.ws.data("error"))
        live, backend = s.live, s.live.backend
        errors = list(live.metrics.errors)
        await s.live_stop()
        return live, backend, errors, s.ws.data("error")

    live, backend, errors, sent = asyncio.run(run())
    assert sent == [{"code": "audio", "message": "Cannot transcribe what you said"}]
    assert live is not None and backend.texts == [] and backend.audio_bytes == 0
    assert "failed to load model" in errors[0]


def test_live_mode_does_not_start_with_a_speech_to_text_it_cannot_use(tmp_path):
    async def run():
        s, _ = local_session()
        s.cfg.live_stt = f"whisper:{tmp_path / 'ggml-missing.bin'}"
        s.ws = Sent()
        try:
            await s.live_start()
        except ValueError as exc:
            return s.live, str(exc), s.ws.data("live.state")
        raise AssertionError("Live mode started")

    live, error, states = asyncio.run(run())
    assert live is None and "not found" in error
    assert states[-1]["on"] is False and "ggml-missing.bin" in states[-1]["error"]
