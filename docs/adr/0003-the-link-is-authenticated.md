# 3. The app and the brain prove who they are

## Context

The brain listens on a TCP port on the user's Mac. The app connected to whatever answered there, started streaming the screen at once, and ran the commands it was sent. The safety gate lives in the brain, so a program that took the port first received the screen and drove the Mac with no gate at all. In the other direction, any local program could connect to the real brain and use its model keys.

## Decision

Both sides hold a token that only the user's account can read: `~/.freefall/link-token`, mode 0600, in a 0700 directory, created by the brain on first start. Neither side sends it. Each proves it holds it with an HMAC over a nonce from each side, with a different message per role so a proof cannot be sent back as the other.

- The client sends only `session.create` until the brain's proof checks out, and acts on nothing it receives before that.
- The brain reads only `session.auth` after `session.created`, and no session exists for MCP until the client's proof checks out.
- A protocol number is checked first.
- `freefall serve` never runs without a token.

The Swift core carries its own SHA-256 and HMAC so that the handshake is tested on Linux as well as on a Mac. `contract/link.json` holds the values both sides must compute.

## Consequences

This does not stop a program already running as the same user outside a sandbox: it can read the token file, as it can read everything else. It does stop other users, sandboxed programs and web pages.

The link is authenticated, not encrypted. A brain on another machine belongs behind an SSH tunnel, and `serve` says so when it listens beyond loopback.

A Unix socket in the private directory would give the same guarantee from file permissions alone. The Mac client uses URLSession's WebSocket, which cannot connect to one; moving to Network.framework is the cleaner end state.

Tests: `tests/test_link.py`, `app/Tests/FreefallCoreTests/BrainLinkTests.swift`.
