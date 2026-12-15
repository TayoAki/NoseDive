# The app-to-brain protocol (version 2)

The brain (`freefall serve`) listens on a WebSocket at `/v1/session`. A client (the Mac app or `freefall-client`) streams the screen and voice up, and receives command lines to run. One connection is one session.

The code is the reference: `src/freefall/server/` on the brain side, `app/Sources/FreefallCore/Protocol.swift` and `BrainLink.swift` on the client side. Two files under `contract/` hold the parts both sides must compute identically, and both test suites run them.

## Messages

Text messages are JSON envelopes:

```json
{"type": "computer.commands", "id": "evt_…", "session": "s_…", "ts": 12.5, "data": {}}
```

`ts` is seconds on the sender's session clock. The client may leave out `id` and `session`.

Binary messages are media frames: one byte kind, eight bytes float64 timestamp, four bytes uint32 sequence number (all big-endian), then the payload.

| Kind | Direction | Payload |
|---|---|---|
| `1` | client → brain | a JPEG frame of the screen, at most 16 megapixels, with a rising sequence number |
| `2` | client → brain | PCM16 mono 24 kHz audio (little-endian samples). At most two minutes are buffered |
| `3` | brain → client | the Live agent's voice, PCM16 mono 24 kHz |

## Opening a connection

Nothing else is sent, by either side, until these three messages have passed. The reasons are in [docs/adr/0003](docs/adr/0003-the-link-is-authenticated.md).

1. **client → brain `session.create`**

   ```json
   {"protocol": 2, "auth": {"nonce": "<32 hex>"},
    "client": "Freefall.app/0.2", "mode": "dry-run", "modes": ["dry-run", "background"], "drive_consent": false,
    "displays": [{"id": 1, "width_pt": 1512, "height_pt": 982, "scale": 2, "origin": [0, 0]}],
    "input_backend": "cgevent", "target_app": null, "capabilities": ["ax.query", "live", "voice.out"]}
   ```

   `modes` are the modes this client can run; `mode` is the one it starts in. Drive needs `drive_consent` to be exactly `true`. A `protocol` other than 2 closes the connection with a reason that says so.

2. **brain → client `session.created`**

   ```json
   {"session": "s_…", "brain": "freefall/0.2", "protocol": 2, "provider": "…", "decider": "…",
    "auth": {"nonce": "<32 hex>", "proof": "<64 hex>"}}
   ```

   `proof` is `HMAC-SHA256(token, "freefall-link-v1\nbrain\n" + client_nonce + "\n" + server_nonce)` in lower-case hex, where `token` is the content of `~/.freefall/link-token` (or `FREEFALL_LINK_TOKEN`). The client checks it. If it is missing or wrong, the client closes the connection and tells the user; it has sent no frame, state or audio, and it has handled nothing else the peer sent.

3. **client → brain `session.auth`**

   ```json
   {"proof": "<64 hex>"}
   ```

   The same HMAC with `client` in place of `brain`. The brain reads nothing else first: any other message, a wrong proof or ten seconds of silence closes the connection (code 1008). Until then no session exists for MCP to drive.

`contract/link.json` has worked examples of the proofs.

## Client → brain

| Type | Data | Meaning |
|---|---|---|
| `media.frame.meta` | `seq`, `width`, `height`, `display`, `scale`, `changed_rect`, `region`, `windows` | facts about the frame with that sequence number |
| `input.text.append` | `text` | start a task from typed text |
| `input.audio.end` | | the push-to-talk audio sent so far is one request |
| `computer.command.results` | `results: [{cmd_id, ok, at, error, observed}]` | what happened to a command |
| `computer.input.nack` | `scope` (`user-input`, `escape`, `permission`), `cmd_ids`, `released` | the user took over, or pressed Esc twice: stop |
| `confirm.reply` | `confirm_id`, `approved` | the user's answer. Only exactly `true` approves |
| `client.state` | `held`, `frontmost_app`, `pointer`, `drive_consent` | what is held down and where the pointer is. Untrusted context for the planner |
| `task.activate`, `task.dismiss`, `task.finish` | `task_id` | the user picked, dismissed or finished a task |
| `live.start`, `live.stop` | `provider` | Live mode on or off |
| `ax.result` | `query_id`, `app`, `elements`, `windows`, `frame` | the answer to `ax.query` |

## Brain → client

| Type | Data | Meaning |
|---|---|---|
| `computer.label.updated` | `label`, `detail` | Listening, Thinking, Working, Waiting for you, Paused, Idle |
| `computer.safety.started`, `computer.safety.finished` | `cmd_id`, `outcome`, `risk`, `reason` | the gate is judging a command; what it decided |
| `confirm.request` | `confirm_id`, `cmd_id`, `summary`, `countdown_s` | ask the user. `summary` is the exact line that would run. No reply in time is a no |
| `computer.commands` | `cmds: [{cmd_id, line, seq, frame_seq, mode, target}]` | run this line and report the result |
| `ink.draw` | `shape`, `params`, `color`, `ttl_ms` | draw on the overlay |
| `say` | `text` | show or speak this |
| `task.updated` | `task_id`, `state`, `title`, `notes` | a task changed |
| `clock.report` | `cmd_id`, `obs`, `net`, `inf`, `line`, `disp`, `app`, `fb` | the six clocks of one command, in milliseconds |
| `live.state`, `live.transcript`, `live.activity` | | Live mode status, words and tool activity |
| `ax.query` | `query_id`, `app` | ask for the target app's actionable elements |
| `error` | `code`, `message` | the last client message was refused |

## Command lines

`line` in `computer.commands` is one command in the grammar of `src/freefall/commands.py`. The brain builds it from the command it parsed and judged, so the client always receives the canonical spelling:

```
click 640 400 left      type "it’s here"      press cmd+comma      hold mouse left      release mouse
```

The client parses the line again before running it. `contract/commands.json` lists lines with what each must parse to, and both parsers are tested against it. A client that cannot parse a line answers `ok: false` with `error: "bad_command: …"`.

`mode` on a command is the mode it must run in. A client never runs a command in a stronger mode than its session has: a `dry-run` command is simulated, and a command for a mode the session is not in is refused.

## Closing

Either side may close at any time. The client releases every key and button it holds when the connection ends, when it sends `computer.input.nack`, and when the brain reports Paused or Listening.
