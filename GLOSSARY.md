# Glossary

The words the code and the docs use, one meaning each. Where the code uses a different word from the one people say, both are listed.

## Who does what

**Brain.** The Python side: it plans, judges and keeps tasks. It runs inside `freefall run`, or as a server (`freefall serve`) that the app connects to.

**Client.** Whatever captures the screen and posts input for a brain: the Mac app, the headless `freefall-client`, or the command line's own executor.

**Planner.** The model that looks at the screen and writes command lines. In code, a *provider*.

**Provider.** An adapter for one model vendor (`openai:`, `anthropic:`, `gemini:`, `openrouter:`, `ollama:` …). No vendor SDKs; each is a thin HTTP client.

**Decider.** The model that answers small typed questions: how risky is this action, is the step done, is this speech for me, is the plan stale. Also called the *decision model*; when it is judging risk, the *checker*. It is the only thing that can let a command run unasked.

**Safety gate.** The single place every command passes before it runs. Rules first (deny, always ask), then the decider's risk score, then the user's answer.

## Things that happen

**Task.** A request from the user, with a title and a state (active, queued, done, stopped).

**Run.** One pass of the planner loop over one task, from the first screenshot to an end state: done, unverified, stopped, timeout, max turns, error.

**Turn.** One call to the planner and the lines it wrote in reply.

**Line.** One line of text from the planner, the user or an MCP caller. A line is a *command*, *rejected* (starts with a verb but is not exactly one command; ends the turn) or *prose* (ignored).

**Command.** A parsed line: a verb (`click`, `type`, `press` …) and its arguments.

**Canonical line.** The one exact spelling of a command, built from its arguments. It is what the client runs, what the checker reads and what a confirmation shows.

**Verdict.** What the gate decided about a command: allow, confirm or deny.

**Outcome.** What became of a command: ok, denied, error or skipped. Code reads the kind, never the text.

**Confirmation.** A question to the user before a command runs. Only an explicit yes runs it.

## Modes

**Dry-run.** Commands are planned and shown, and nothing is posted. The default everywhere.

**Background.** The app acts inside one target app, through Accessibility or events sent to that app only. The pointer does not move.

**Drive.** The app uses the real mouse and keyboard. Needs consent in Settings.

**`--live` (command line).** Leave dry-run and post real input. Not the same thing as Live mode.

**Live mode.** An always-on voice and screen session with a realtime model that acts through tools (`act`, `find`, `check`, `say`, `task`). A preview feature.

**Speech to text (STT).** What turns recorded speech into text: a service (`openai:…`) or whisper.cpp on this Mac (`whisper:<model file>`). `stt` serves ⌃Space and `--voice`. `live_stt`, when set, makes Live mode and `freefall craft` transcribe here and send the model text instead of the user's voice.

## Stopping

**Kill switch.** Esc twice within one second. Releases held input at once and ends the run.

**Interrupt.** The user touched the mouse or keyboard, a command was rejected or denied, or the screen changed under the plan. The turn ends and the planner looks again.

**Input tap.** The listen-only hook that hears Esc and the user's own input. Needs Input Monitoring. Freefall's own events carry a mark so the tap can tell them apart.

**Held input.** Keys and mouse buttons currently down because a command held them. Released when a run ends, however it ends.

## Seeing

**Frame.** One screenshot, with a sequence number and the time it was taken.

**Stale target.** A pointer command whose frame is old and whose target has changed since. It is not run.

**Target app.** The one app a client limits capture and input to.

**Frame guard.** A check that a frame shows nothing outside the target app's windows. One failure ends Live mode and any running task.

**Pointer lane.** An optional small model (Dexter) that turns `point "Click the Apply button"` into moves and clicks, each of which goes through the gate.

## Between the two halves

**Link.** The WebSocket between a client and the brain.

**Link token.** A secret in `~/.freefall/link-token` that only the user's account can read. Both ends prove they hold it before anything else passes.

**Contract.** A file under `contract/` with cases both the Python and the Swift code must agree on. Both test suites run it.

**Six clocks.** The time each command spent in observation, transport, inference, dispatch, app response and feedback.

## Craft apps

**Craft app.** FilmCraft or SoundCraft. Every action in them is a named command (an *id* such as `timeline.razor`) with JSON parameters, served over MCP. With `craft_app` set, Live mode and `freefall craft` run those commands instead of clicking the screen.

**Craft rule.** What decides whether a craft command runs, asks first or is refused (`craft/policy.py`). Undo is the net: an edit runs; what undo cannot take back asks; the app's own settings and unknown ids are refused. It does not use the safety gate or the decider: the app's command list says exactly what each command does.

**Craft mode.** Which session of the app Freefall drives: `window` (the open app, once it lets agents in), `headless` (a project of its own with no window) or `demo` (headless, from the app's demo project). Not the same thing as Dry-run, Background and Drive, which still decide whether anything changes.

**Summary (inspect).** The short view of a project the model is given: tracks, clips, ids, markers and times in seconds. The app's full JSON is the `full` part.
