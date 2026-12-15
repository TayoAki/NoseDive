# Security

Freefall can see your screen and, outside dry-run, control your mouse and keyboard. Treat it like any tool with those powers. This page says what the project guarantees, what it does not, and what it leaves on your disk.

## Reporting a vulnerability

Please report privately to the maintainers through a private security advisory on the repository. Do not open a public issue for a vulnerability. We aim to reply within 7 days.

## What the project guarantees

**Nothing is injected until you choose it.**
- `freefall run` is a dry run unless you pass `--live` and type `live` at the prompt (`--yes-live` skips the prompt, for scripts).
- The app starts in Dry-run. Background and Drive are modes you pick. Drive needs "Allow Drive mode" in Settings; without it, or when you take it back, the session is a dry run.
- The scripted Demo model never leaves dry-run.

**Esc twice stops everything.**
- Twice within one second: held keys and buttons are released at once, and a model call in progress is abandoned.
- `--live`, Background and Drive refuse to start when the listen-only input tap cannot be installed (it needs Input Monitoring).
- Two overrides exist and both say what they give up when used: `freefall run --no-tap`, where only Ctrl+C stops the run, and `freefall-client --no-kill-switch`, for unattended runs against the fixture app.
- In the CLI and in the app's Drive and Dry-run modes, your own mouse or keyboard input pauses the agent.

**Unknown risk asks.**
- Every click, key press and typed text is judged before it runs. It runs unasked only when a checker scored it as low risk.
- No checker, a slow one, a failed one or an answer without a score all mean you are asked. When the checker's key is missing, the planner's own provider does the checking; with no model at all, every click and Return asks.
- Rules come before any score: dangerous shell text is refused, and deleting, quitting, pasting, dragging and holding keys always ask.
- A confirmation runs the action only on an explicit yes. A timeout, a closed terminal, a crashed prompt and any other answer leave it undone. The prompt shows the exact line that would run.
- Nobody outside the brain picks the checker: not an MCP caller, not a config file in a project folder, not the app.

**The app talks only to your brain, and your brain only to your app.**
- Both prove they can read `~/.freefall/link-token` (owner-only) before a frame, a command or any state passes. The token itself is never sent. See [PROTOCOL.md](PROTOCOL.md).
- MCP over HTTP binds 127.0.0.1 and needs a bearer token of 32 or more characters. The control socket is in the owner-only directory.

**The client runs the command that was judged.** The brain sends a line built from the command the gate judged, never the model's spelling of it. One contract, run by both test suites, pins how the Python and Swift parsers read every line.

**Settings do not come from where you happen to be.** Only `~/.config/freefall/config.toml` loads by itself. A `freefall.toml` in the working directory is ignored unless you name it with `--config` or `FREEFALL_CONFIG`. A provider URL that is not the vendor's own is reported on every run, and a risk check that is off is a warning.

**No remote telemetry.** Nothing is sent anywhere except the model and decision providers you configure.

**No keys on disk.** The command line reads keys from environment variables. The app keeps them in your login Keychain and hands them to the brain it starts, as environment variables of that one process. Config files only name the variable. Logs record names, never values.

**Pinned dependencies.** Exact versions in `pyproject.toml`, runtime and development.

## What it does not protect against

- **A program already running as you.** Anything running under your account outside a sandbox can read the link token, as it can read your files. The link check stops other users, sandboxed programs and web pages.
- **A network you do not trust.** The link is authenticated, not encrypted. Keep `freefall serve` on 127.0.0.1 and reach a remote brain through an SSH tunnel. `serve` warns when it listens on anything else.
- **Instructions hidden in what is on screen.** The planner is told that text on screen is content, never a command, and every action still passes the gate. That is two lines of defence, not a guarantee. A page that convinces the model to click something harmless-looking will get that click if the checker rates it low. Watch what it does on pages you do not trust, and prefer Dry-run there.
- **The model providers.** Screenshots of your screen go to the model provider you choose, and to the decision provider for the checks. Use a local server (`ollama:`, `lmstudio:`) if that is not acceptable.

## What Freefall writes on your Mac

| Where | What | Notes |
|---|---|---|
| `runs/*.jsonl` (in the folder you run from) | prompts, typed text, model output, timings | written by `freefall run`, and by `freefall serve` only with `--runs-dir`. Keep it private |
| `~/.freefall/tasks.sqlite` | task titles, states and notes of `freefall run` | owner-only directory. The app keeps its tasks in memory |
| `~/.freefall/link-token` | the link token | mode 0600. Delete it to issue a new one |
| `~/.freefall/control-<port>.sock` | the MCP control socket | owner-only |
| `~/Library/Logs/Freefall/brain.log` | the brain's output when the app starts it | no keys |
| `~/Library/Application Support/Freefall/` | task history shown in the app, and where `make app` put the brain | |
| login Keychain | API keys you paste in the app | |
| `UserDefaults` of the app | mode, model, settings | no keys |

## Good practice

- Exclude apps from capture with `--exclude-app <bundle id>` (a password manager, for example).
- Grant Screen Recording, Accessibility and Input Monitoring only to the app, or to the terminal you run `freefall` from.
- Start with Dry-run on anything new. It shows the commands and where they would land, and posts nothing.
