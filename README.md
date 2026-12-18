<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-logo-light.png">
    <img src="assets/freefall-logo-light.png" alt="Freefall" width="320">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/walidboulanouar/freefall/actions/workflows/ci.yml"><img src="https://github.com/walidboulanouar/freefall/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/macOS-14%2B-black?logo=apple" alt="macOS 14 or later">
</p>

<p align="center"><b>The #1 open-source alternative to OpenAI Skydive. Talk, it clicks.</b></p>

<p align="center">
  <img src="assets/freefall-hook-talk-small.gif" alt="Freefall in motion: you say what you want, and the Freefall companion flies to the right spot on screen and does it." width="420">
</p>

Freefall is a voice and screen agent for macOS that works with any model: OpenAI, Anthropic, Google Gemini, OpenRouter or a model running on your own machine. It streams your screen and your voice, starts acting while you are still talking, and hands quick judgments to a fast decision model so the big model only plans.

## Try it in 60 seconds

You need macOS 14 or later, the Command Line Tools (`xcode-select --install`, no Xcode) and Python 3.11+ or [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/walidboulanouar/freefall && cd freefall
make app                      # Python brain in .venv + Freefall.app, one command
open app/build/Freefall.app
```

The app starts its own brain. Onboarding asks for three permissions, lets you pick a model and paste its key (saved in your login Keychain), then runs a **dry run**: Freefall plans steps on your real screen and shows where it would act, and clicks nothing. No key yet? Pick **Demo**, a scripted model that needs no key and no network.

Terminal only, no app:

```bash
make demo                     # scripted dry run, no key needed
make doctor                   # what is missing, and how to fix it, in plain words
```

## How it works

<p align="center">
  <img src="assets/freefall-feature-how-it-works.png" alt="How Freefall works: the screen stream and voice feed a planner model that writes one command per line, a fast decision model answers quick questions, each line passes a safety gate and goes to the executor on your Mac, and fresh frames flow back. Esc twice stops everything; touching the mouse or keyboard pauses it.">
</p>

```mermaid
flowchart LR
    S[Screen stream<br/>change-gated, timestamped] --> P
    V[Voice<br/>partial transcripts] --> D
    D{Decision model<br/>for me? done? risky?} --> P
    P[Planner model<br/>one command per line] -->|each line as it is written| G
    D --> G
    G[Safety gate<br/>rules, risk, confirmation] --> E[Executor<br/>mouse and keyboard]
    E --> M[Your Mac]
    M -->|fresh frames| S
    U[You: Esc twice,<br/>mouse or keyboard] -.->|stop or pause| E
```

## Features

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-readme-hero-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-readme-hero-light.png">
    <img src="assets/freefall-readme-hero-light.png" alt="Talk, it clicks. A spoken request, &quot;Find Jev in Directory&quot;, and the Freefall cursor moving to the search field of a contacts app on a Mac.">
  </picture>
</p>

- **Native macOS app.** A menu-bar app with push to talk (hold ⌃Space), an on-screen companion that shows where it is about to act, and three input modes: Dry-run, Background (works inside another app while your pointer stays put) and Drive. See [The macOS app](#the-macos-app).
- **Any model.** One `vendor:model` string picks the planner: OpenAI, Anthropic, Gemini, OpenRouter, Ollama, LM Studio, vLLM or any OpenAI-compatible server. No vendor SDKs; every adapter is a thin HTTP client.
- **Continuous screen.** ScreenCaptureKit capture that only sends changed frames, downscaled and timestamped. Retina and multi-display aware. Hide any app from capture with `--exclude-app <bundle id>`.
- **Voice in.** Live microphone or a WAV file, transcribed by a service or on your Mac with whisper.cpp. Partial transcripts are checked while you speak, and the agent starts as soon as the request is complete.
- **Commands run as they stream.** The planner writes one command per line (`click`, `type`, `press`, `drag`, `scroll`, ...) and each line runs the moment it is complete.
- **Fast decision model.** Bounded questions (is this speech for me, is the step done, is this action risky, is the plan stale) go to a typed decision backend: OpenAI Decisions, structured output from any provider, TypeSafe, or an offline heuristic.
- **Realtime and computer-use models.** OpenAI Realtime, Gemini Live and Gemini Computer Use are supported providers.
- **Live mode (preview).** An always-on voice and screen session: one realtime model hears you, watches the screen and acts through tools while you talk. See [Live mode](#live-mode-preview).
- **Six clocks.** Every action logs observation, transport, inference, dispatch, app response and feedback time to local JSONL. `freefall replay` prints the table; `freefall bench` measures capture and provider latency.
- **MCP server.** `freefall mcp` lets other agents (Claude Code, Codex, Cursor) watch the screen, start tasks and send commands through the same safety gate. See [Use it from other agents](#use-it-from-other-agents-mcp).
- **Brain server.** `freefall serve` runs the planner, decision model, safety gate and task list behind a local WebSocket. The macOS app streams frames and audio to it.
- **Safe by default.** Dry-run in the command line unless you pass `--live`, and in the app until you pick another mode. See [Safety](#safety).

## Command line

`make app` (or `make brain-only` to skip the app) puts the `freefall` command in `.venv`. To install by hand instead:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"            # add ,voice for the microphone: ".[dev,voice]"
```

Grant Screen Recording, Accessibility and Input Monitoring to the terminal you run it from, then check your setup. `doctor` shows permissions, which API keys it can see (names only, never values) and which models answer, then lists what to fix in plain words, with the exact System Settings page to open:

```bash
freefall doctor
```

Dry run on your real screen. It prints the commands and the OS events they would cause, and injects nothing:

```bash
export OPENROUTER_API_KEY=...       # and OPENAI_API_KEY for the decision model
freefall run --dry-run --text "search for Jev in the browser" \
  --provider openrouter:anthropic/claude-haiku-5.5 --decider openai:gpt-6-luna
```

When the dry run looks right, go live. Freefall asks you to type `live` first (`--yes-live` skips the question, for scripts). Press **Esc twice** within one second to stop everything; touching the mouse or keyboard pauses the agent.

```bash
freefall run --live --text "search for Jev in the browser" \
  --provider openrouter:anthropic/claude-haiku-5.5 --decider openai:gpt-6-luna
```

Talk instead of typing:

```bash
freefall run --voice --provider gemini:gemini-3.1-flash-lite           # microphone
freefall run --voice-file hello.wav --provider gemini:gemini-3.1-flash-lite
freefall replay runs/                                                  # timing table of the last run
```

Your speech is transcribed by OpenAI unless you choose otherwise (`stt`). To keep your voice on your Mac, transcribe it there with [whisper.cpp](https://github.com/ggml-org/whisper.cpp): `brew install whisper-cpp`, download a model file such as `ggml-base.en.bin` from its [model list](https://huggingface.co/ggerganov/whisper.cpp/tree/main), and name it:

```bash
freefall run --voice --stt whisper:~/models/ggml-base.en.bin --provider gemini:gemini-3.1-flash-lite
```

In your config, `stt = "whisper:~/models/ggml-base.en.bin"` covers ⌃Space in the app too. `whisper_language` is `en` unless you set another code (`auto` guesses, badly on short commands), and `whisper_cli` names the executable when it is neither on `PATH` nor in Homebrew's folders. Each utterance goes into a private temporary folder, is transcribed and deleted; whisper.cpp is given no API keys. `freefall doctor` checks the executable and the model file.

## Live mode (preview)

Live mode keeps one realtime multimodal model connected: it hears you continuously, sees the screen as it changes (about one frame per second while you talk, fewer when idle) and acts through tool calls while you are still speaking. It is separate from the `--live` flag, which only turns off dry-run.

- **Tools.** `act` runs command lines, `find` resolves a described target from the target app's accessibility tree first and falls back to a grounding model, `check` asks the decision model whether something is done, `say` shows text in the speech bubble, and `task` hands longer multi-step work to the regular planner.
- **Same safety.** Every action goes through the same gate as the rest of Freefall: risk check, confirmation for sends and deletes, dry-run, Background and Drive modes, and Esc twice. Raw coordinates are only accepted near something `find` returned.
- **Privacy.** With a target app set, only that app is captured and read: accessibility lookups read the target app only, password field values are never read, and anything outside the target app's windows is masked out of the frames.
- **Your voice can stay on your Mac.** With `live_stt = "whisper:~/models/ggml-base.en.bin"`, Live mode transcribes each thing you say on your Mac with whisper.cpp and sends the model only the text. The model then answers once you finish a sentence, and talking over it no longer interrupts it.
- **Providers.** `live_provider` in your config file (see [Configuration](#configuration)): `gemini-live:<model>` (default) or `openai-realtime:<model>`. `qwen:<model>` (Qwen Omni realtime) is experimental and untested: the CLI can use it, the app never offers it. `fake:fixture` runs offline for tests.

Turn it on with **Live** in the app's popover, or headless with `app/build/freefall-client connect --target-app FixtureApp --mode background --live`. `freefall bench live` compares Live mode with the planner loop on `FixtureApp`.

Live mode is a preview. Results with real models are still being measured, and the OpenAI Realtime backend has not been run against the live API yet.

## Voice control for FilmCraft and SoundCraft (prototype)

[FilmCraft](https://github.com/storytold/filmcraft) (video editing) and [SoundCraft](https://github.com/storytold/soundcraft) (music) expose every menu item, button and drag as a named command with JSON parameters, served over MCP by `filmcraft-cli mcp` and `soundcraft-cli mcp`. With one of them set as the craft app, Freefall stops clicking the screen for that app: the voice model finds the app's own command ("razor", "audio gain", "insert plugin") and runs it, then reads the project back to check. A request like "cut the second clip at 3 seconds and turn its audio down 6 dB" becomes two commands, not a dozen clicks.

Install the app's command line from its checkout (`cargo install --path apps/filmcraft-cli --locked`, or `soundcraft-cli`), then try it without a model:

```bash
freefall craft --app soundcraft --mode demo --find "make the kick louder"   # what a search finds, and what the rule does with it
freefall craft --app filmcraft --mode demo --rules                          # every command that asks first or is refused, and why
```

Then talk to it, from the terminal or the app:

```bash
freefall craft --app soundcraft --mode demo --text "turn the kick down 6 dB"          # dry run: nothing changes
freefall craft --app soundcraft --mode demo --live --text "turn the kick down 6 dB" --text "undo that"
freefall craft --app filmcraft --live --voice                                         # the open FilmCraft window, by voice
freefall craft --app filmcraft --live --voice --stt whisper:~/models/ggml-base.en.bin  # the same, your voice transcribed on the Mac
```

In the app, set `craft_app = "filmcraft"` (or `"soundcraft"`) in your config and turn on **Live**: the app's Dry-run mode changes nothing, Background or Drive lets it edit, and questions appear in the confirmation pill. `craft_cli` gives the executable's full path when it is not on `PATH`; `craft_mode` is `window` (default), `headless` (a project of its own, no window) or `demo` (the app's demo project).

- **Window mode needs the app's permission.** The open window is used only once you turn on *Let AI agents use this window* (FilmCraft: Settings › AI Integrations; SoundCraft: Preferences › AI Agents). Until then both apps would quietly edit a hidden copy, so Freefall stops and says so instead.
- **Undo is the safety net.** An edit runs because undo takes it back. Anything undo cannot take back asks you first: saving, exporting, bouncing, importing, opening or closing projects, recording, clearing the undo history, deleting render files, caches or models, and any command given a file path. The app's own settings, plug-in management and UI automation are refused. A command that is not in the app's list is refused. A "no", no answer and a closed pill all leave it undone. See [ADR 5](docs/adr/0005-craft-apps-undo-is-the-safety-net.md).
- **Esc twice** ends Live mode and the app's MCP server with it. A job the app already started (an export, say) may keep running inside the app.
- **What the model is given.** A short summary of the project (tracks, clips, markers, times in seconds) rather than the app's full JSON, which it can still ask for. Model keys are not passed to the app's process. In Live mode the screen frames still go to the model, as they do in Live mode generally. With `--stt` or `live_stt` set to `whisper:`, your voice is transcribed on your Mac and only text goes to the model.

This is a prototype. It has been run against the real `filmcraft-cli` and `soundcraft-cli` in demo mode (edits, undo, new project items, window refusal, search), with a scripted model. It has not yet been run with a real voice model or against the apps' open windows on a Mac.

## The macOS app

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-app-popover-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-app-popover-light.png">
    <img src="assets/freefall-app-popover-light.png" alt="The Freefall menu-bar popover: a field to ask Freefall to do something with a Control-Space hint, the Dry-run, Background and Drive mode switch, and a running task, Search for Jev, with its finished steps, a Press Search step waiting 3 seconds, and a Stop button." width="360">
  </picture>
  <img src="assets/freefall-app-onboarding-light.png" alt="Freefall onboarding, step 4 of 6: Pick a model, with a provider menu, the model name, a field to paste the key into the Keychain, and a link to use the Demo model instead." width="440">
</p>

Freefall for Mac is a menu-bar app in `app/` (Swift, macOS 14 or later). It captures the screen, streams it with your voice to the Freefall brain, and runs the brain's commands. Build it with the Command Line Tools; Xcode is not needed.

```bash
make app                             # .venv brain + app/build/Freefall.app, ad-hoc signed
make app-debug                       # same with a faster debug build
```

When nothing answers at the brain URL (`ws://127.0.0.1:8765/v1/session` by default), the app starts the brain from this folder's `.venv` (or with `uv run`) using the model you picked, and stops it when you quit. API keys you paste in onboarding or Settings are stored in your login Keychain and handed only to that brain process, never written to files. If something is missing, the popover says what to run. The brain's log is `~/Library/Logs/Freefall/brain.log`.

To run the brain yourself (another port, your own keys from the environment), start it first and the app uses it, or turn off "Start the brain automatically" in Settings:

```bash
freefall serve --provider openrouter:anthropic/claude-haiku-5.5 --decider openai:gpt-6-luna
```

**The app only talks to your brain.** Port 8765 is a port on your Mac: anything could be listening there. Before the app sends a frame or runs a command, the app and the brain each prove they can read `~/.freefall/link-token`, a file only your user can read, without sending it. A program that cannot read the file gets nothing from the app and nothing from the brain. For a brain on another machine, keep `--host 127.0.0.1` there, reach it through an SSH tunnel and copy its token file to the same path on your Mac: the link is authenticated, not encrypted.

Hold ⌃Space to talk, or type in the popover.

**Permissions.** Onboarding walks you through each one and opens the right System Settings page.

| Permission | Why |
|---|---|
| Screen Recording | frames for the model |
| Accessibility | pressing buttons, focusing fields and inserting text; posting input; noticing when you touch the mouse or keyboard |
| Microphone | push to talk, open only while ⌃Space is held |
| Input Monitoring | hearing Esc twice. Background and Drive do not start without it, because nothing else could stop them from the keyboard |

**Three modes.** Pick one in the popover.

<p align="center">
  <img src="assets/freefall-feature-modes.png" alt="Three modes. Dry-run shows what it would do and clicks nothing. Background works inside the target app and your pointer never moves. Drive uses your real mouse and keyboard, and you move to take over. Esc twice stops everything.">
</p>

| Mode | What it does | Your pointer | When you touch the mouse or keyboard |
|---|---|---|---|
| Dry-run (app default) | Plans the input and shows the companion at the target. Posts nothing. | untouched | the current command stops |
| Background | Acts inside the target app through Accessibility (press, focus, insert text), else sends input to that app only. Another app can stay in front. | never moves | nothing: keep working in other apps |
| Drive | Uses the real mouse and keyboard, like a person. Needs "Allow Drive mode" in Settings. | moves | you take over: the command stops and held keys and buttons are released |

In every mode, **Esc twice** within one second stops everything. Actions that need your confirmation show a countdown pill with Cancel and Now; when the countdown ends without an answer, the action does not run. The time is yours to set in Settings (1 to 10 seconds):

<p align="center">
  <img src="assets/freefall-app-confirm-light.png" alt="A confirmation pill over a Directory window: Press Search in 30 seconds, with Cancel and Now buttons, while the paused Freefall companion waits on the Search button." width="600">
</p>

The companion shows what Freefall is doing at a glance:

<p align="center">
  <img src="assets/freefall-app-states-dark.png" alt="The Freefall companion in seven states: Idle follows your cursor, Listening shows rings that follow your voice, Thinking shimmers, Working flies and leaves a trail, Paused is amber and still, Error shakes once with a plain message, Done has landed and verified.">
</p>

Background mode is tested end to end against `FixtureApp`, a small test app in the package: Freefall typed into its search field and pressed Search, the result label read back "Results for Jev" through Accessibility, and the frontmost app stayed the same.

For scripts and CI there is a headless client with the same stack and no UI:

```bash
app/build/freefall-client doctor           # permissions, displays, keyboard layout
app/build/freefall-client connect --brain ws://127.0.0.1:8765 --mode background --target-app FixtureApp
```

On a machine where Input Monitoring is not granted, Background needs `--no-kill-switch`, which says what it gives up. `freefall-client act`, which runs lines with no brain and so no safety gate, needs `--app NAME` outside dry-run.

Swift tests run offline (no capture, no microphone, no posted input; one test starts the brain from `.venv` on a free local port when it exists):

```bash
cd app && ./scripts/test.sh                # use this rather than plain `swift test` with only the Command Line Tools
```

## Use it from other agents (MCP)

`freefall mcp` serves MCP over stdio. For HTTP, set `FREEFALL_MCP_TOKEN` to a random secret generated with `openssl rand -hex 32`, start `freefall mcp --http 127.0.0.1:8766`, and send `Authorization: Bearer <token>` on every request to `http://127.0.0.1:8766/mcp`. Put your provider keys in the environment the server starts in. If a client cannot find `freefall`, use the full path from `command -v freefall`.

Claude Code:

```bash
claude mcp add freefall -- freefall mcp
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.freefall]
command = "freefall"
args = ["mcp"]
```

Cursor (`.cursor/mcp.json`):

```json
{ "mcpServers": { "freefall": { "command": "freefall", "args": ["mcp"] } } }
```

Tools:

| Tool | What it does |
|---|---|
| `freefall_observe` | Latest screen frame plus label, mode and tasks |
| `freefall_run_task` | Start a task (`text`, `mode` for that task only, optional `provider`); returns a task id. The brain's own safety checker judges it: a caller cannot choose one |
| `freefall_task_status`, `freefall_tasks` | Follow one task or list them |
| `freefall_act` | Send command lines, validated and passed through the safety gate |
| `freefall_decide` | Ask the decision model typed questions about the current frame |
| `freefall_point` | Hand one mouse step (`Click the "Apply" button`) to the optional pointer lane |
| `freefall_stop` | Stop the planner and cancel pending commands |
| `freefall_set_mode` | Switch between `dry-run`, `background` and `drive` while idle |

Run `freefall serve` with the app connected and the MCP server drives the app through the same brain. With no app connected, it captures the screen itself and runs in dry-run only.

## Use any model

| Provider string | Uses |
|---|---|
| `openai:<model>` | OpenAI Responses API, streamed |
| `openai-realtime:<model>` | OpenAI Realtime over WebSocket |
| `anthropic:<model>` | Anthropic Messages API, streamed |
| `gemini:<model>` | Google Gemini, streamed |
| `gemini-live:<model>` | Gemini Live API (audio and frames in) |
| `gemini-computer-use:<model>` | Gemini Computer Use, actions converted to commands |
| `openrouter:<model id>` | any model on OpenRouter, e.g. `openrouter:anthropic/claude-haiku-5.5` |
| `ollama:<model>`, `lmstudio:<model>`, `vllm:<model>`, `openai-compatible:<model>` | local or self-hosted servers |

Decision models (`--decider`): `openai:gpt-6-luna` (OpenAI Decisions API), `structured:<provider string>` (JSON answers from any provider above), `jev` (TypeSafe), `local` (offline, words only).

The decision model is the safety checker, so it is never silently absent. When its key is missing, Freefall asks the planner's own provider instead (`structured:<your provider>`) and says so. With no model to ask at all it uses `local`, which can judge typed text and nothing that depends on the screen: every click and every Return then needs your confirmation.

Keys are read from environment variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, ...) at call time and never written to disk. Use another variable name with `--key-env anthropic=MY_CLAUDE_KEY`. See `.env.example`.

### Configuration

Settings come from `~/.config/freefall/config.toml`, then `FREEFALL_*` environment variables, then command-line flags. A `freefall.toml` in the directory you happen to be in is **not** loaded: a project you cloned could otherwise point your API key at its own server or turn the risk check off. To use such a file, name it: `--config ./freefall.toml` or `FREEFALL_CONFIG=./freefall.toml`. `freefall doctor` and every run say when a provider URL is not the vendor's own, and warn when the risk check is off.

Pointer lane (optional): with `FREEFALL_POINTER=dexter` and `FREEFALL_DEXTER_URL=ws://host:port/ws` pointing at a running Dexter-1 server, the planner can write `point "Click the \"Apply\" button"` and a small pointer model finds the target. The clicks, scrolls and drags it returns go through the same safety gate and modes. It only sees frames of the one app the client targets. On an M1 Pro (MLX) a step takes about 0.95 s; a 4090-class GPU is built for about 0.13 s. `freefall doctor` checks the connection. The instruction text and the app's frames go to that server: for a remote one use `wss://` or an SSH tunnel and set `DEXTER_SERVER_KEY` (server) and `FREEFALL_DEXTER_KEY` (Freefall); `ws://` to another host is refused unless `FREEFALL_DEXTER_ALLOW_CLEARTEXT=1`.

## Why it feels fast

- **Continuous screen, not screenshot turns.** Frames stream in as the screen changes, so the planner always sees a recent picture without waiting for a capture step.
- **Commands dispatched line by line.** The first click runs while the model is still writing the second line.
- **Quick judgments on a decision model.** Yes/no and pick-one questions go to a model built for them instead of the planner. On one screenshot, five typed judgments took 736 ms on the OpenAI Decisions API versus 2,619 ms to first text on the Responses API (single run, not a benchmark).
- **Risk checks overlap with streaming.** Each command is assessed as soon as its line arrives, so safety does not wait for the whole reply.

## Freefall compared

<p align="center">
  <img src="assets/freefall-feature-compare.png" alt="Freefall compared with the two products in the table below on open source, models, platforms and price. Freefall: MIT, any model, macOS, free apart from your model usage.">
</p>

| | Freefall | OpenAI Skydive | HeyClicky |
|---|---|---|---|
| Open source | Yes, MIT | No | No (an old MIT snapshot exists) |
| Models | Any: OpenAI, Anthropic, Gemini, OpenRouter, local | OpenAI only | Chosen by the vendor |
| Platforms | macOS | macOS | macOS and Windows |
| Price | Free, you pay your model usage | ChatGPT Pro, from $100 a month | Free tier, $20 and $100 plans |

Details for other products as of December 2026.

## Command grammar

```
move X Y            click X Y [left|right|middle] [xN]     double X Y
drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
press KEY[+KEY]     hold KEY | release KEY                  wait MS
hold mouse [left|right|middle] | release mouse
inspect X Y W H     say "short spoken reply"                done "summary"
task add "..." | task activate ID | task done ID | note "..."
point "Click the \"Apply\" button"   (pointer lane, when configured)
```

Coordinates are screenshot pixels; the executor maps them to screen points.

A line that starts with a verb but is not exactly one command is rejected: the planner is told why, and nothing after that line runs in that turn. Text is always quoted and a command takes its own arguments and nothing else, so `press enter to submit the form` is refused instead of pressing Return. The client is sent a line built from the command the safety gate judged, never the model's spelling of it. [`contract/commands.json`](contract/commands.json) lists the lines the Python and Swift parsers must read the same way; both test suites run it.

## Safety

Freefall can see your screen and, in live mode, use your mouse and keyboard. It is built so you stay in charge:

- **Dry-run is the default, everywhere.** The command line injects nothing unless you pass `--live` and type `live`. The app starts in Dry-run; Background and Drive are modes you pick, and Drive needs its own opt-in in Settings. Take that opt-in back and the app returns to Dry-run.
- **Esc twice stops everything.** Press it twice within one second: held keys are released at once and a model call in progress is abandoned. `--live`, Background and Drive refuse to start when they cannot listen for it. The two overrides say what they give up: `freefall run --no-tap` and `freefall-client --no-kill-switch`.
- **Your input wins.** In the CLI and in the app's Drive and Dry-run modes, moving the mouse or typing stops the agent. In Background mode you keep working in other apps while it acts, and Esc twice still stops it.
- **Unknown risk asks.** Every click, key press and typed text is judged before it runs. A command runs unasked only when a checker scored it as low risk. No checker, a slow one, a failed one or an answer without a score all mean you are asked. Sending, deleting, buying and similar actions always ask, and typing a dangerous shell command is refused outright.
- **No answer means no.** A confirmation that times out, a closed terminal and anything but an explicit yes all leave the action undone.
- **Only your brain, only your app.** The app and the brain prove to each other that they belong to your user account before a single frame or command passes (see [The macOS app](#the-macos-app)).
- **Text on screen is not an instruction.** The planner is told to treat web pages, emails and documents as content, never as commands, and the gate still judges every action. This lowers the risk of a page steering the agent; it does not remove it. Watch what it does on untrusted pages.
- **No telemetry.** Timing logs stay on your machine under `runs/`. Screenshots go only to the model providers you choose; use a local model if that is not acceptable.
- **MCP stays local.** HTTP binds to `127.0.0.1` and requires a bearer token. Anyone with the token can use the same brain and see screen images. Share it only with trusted clients. A caller cannot pick the safety checker or switch it off.

Report vulnerabilities privately; see [SECURITY.md](SECURITY.md).

## FAQ

**Do I need an API key?** Not to try it: the Demo model is scripted and runs offline, and a local model through Ollama needs no key. For real work, one OpenRouter key gives you most models; OpenAI, Anthropic and Gemini keys work directly.

**Where do my keys go?** The app keeps them in your login Keychain and passes them to the brain it starts, as environment variables of that one process. The command line reads them from your environment. They are never written to files or logs.

**What leaves my Mac?** Screen frames, and your voice while you hold ⌃Space, go to the model provider you picked and nowhere else. There is no telemetry. With `stt` (and `live_stt` for Live mode) set to `whisper:`, your voice is transcribed on your Mac and only the text leaves it. Pick a local model if nothing should leave the machine.

**Will it take over my mouse?** Only in Drive mode, which you have to allow in Settings. Dry-run posts nothing, and Background acts inside the target app while your pointer stays put. Esc twice stops everything in every mode.

**Do I need Xcode?** No. The Command Line Tools build and test everything.

**The app says it cannot find its brain.** Run `make app` in the Freefall folder (it records where the brain lives), then click Retry. `make doctor` explains anything else that is missing.

**Windows or Linux?** Not yet. Freefall is macOS 14 or later.

## Roadmap

- Signed and notarized app downloads, so you do not need to build the app yourself.
- MCP server: more tools and remote brains.
- More providers and decision backends.
- Voice control for FilmCraft and SoundCraft: try it with real voice models and the apps' open windows.
- Published latency benchmarks across models.

## Contributing

Pull requests are welcome. Tests run offline with no network and no real input. Read [CONTRIBUTING.md](CONTRIBUTING.md) for setup and the rules that keep this safe to run on people's machines, [GLOSSARY.md](GLOSSARY.md) for the words the code uses, [PROTOCOL.md](PROTOCOL.md) for what the app and the brain say to each other, and [docs/adr](docs/adr) for why the safety decisions are what they are.

```bash
make test                     # Python tests, then Swift tests (CI runs the same on macOS)
make check                    # lint and types, as CI runs them
```

## License

MIT. See [LICENSE](LICENSE).

The optional pointer lane talks to [Dexter-1 0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B) by Steelman Labs, whose model and [server code](https://github.com/Steelman-Labs/dexter) are licensed under Apache 2.0. Neither is bundled; you run the server yourself.
