"""Who is on the other end of the app-to-brain link.

The brain listens on a TCP port on this Mac. Anything can listen on that port
before the brain does, and anything can connect to it. The app streams the
screen and microphone to whatever answers and runs the commands it sends back;
a client spends the brain's model keys. So before either side sends anything
else, each proves it can read a token that only this user can read
(`~/.freefall/link-token`, mode 0600), without sending the token itself:

    client  session.create   {protocol, auth: {nonce: C}}
    brain   session.created  {protocol, auth: {nonce: S, proof: HMAC(token, brain, C, S)}}
    client  session.auth     {proof: HMAC(token, client, C, S)}

Both nonces are random, so a recorded exchange cannot be replayed, and the
proofs differ by role, so one cannot be sent back as the other. `protocol` is
checked first: an app and a brain from different versions say so instead of
misreading each other.

What this does not stop: a program already running as this user outside a
sandbox. It can read the token file, as it can read everything else the user
can. The link is authenticated, not encrypted; over anything but loopback, put
it in an SSH tunnel.

`contract/link.json` holds the values the Swift client must compute the same
way; both test suites run it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
from pathlib import Path

PROTOCOL = 2
TOKEN_ENV = "FREEFALL_LINK_TOKEN"
TOKEN_FILE = "link-token"
MIN_TOKEN_CHARS = 32
_NONCE = re.compile(r"[0-9a-f]{32}")


class LinkRefused(Exception):
    """The other end may not use this link. `reason` goes into the close frame."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def private_dir(directory: Path) -> Path:
    """Create `directory` for this user only. One that exists with looser permissions is
    tightened when it is ours (`freefall run` used to create it 0755); one that belongs to
    somebody else is refused."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.stat()
    if info.st_uid != os.getuid():
        raise PermissionError(f"{directory} belongs to another user")
    if info.st_mode & 0o077:
        directory.chmod(0o700)
    return directory


def new_nonce() -> str:
    return secrets.token_hex(16)


def valid_nonce(value: object) -> bool:
    return isinstance(value, str) and _NONCE.fullmatch(value) is not None


def proof(token: str, role: str, client_nonce: str, server_nonce: str) -> str:
    """What `role` ("brain" or "client") sends to show it holds `token`."""
    message = "\n".join(("freefall-link-v1", role, client_nonce, server_nonce)).encode()
    return hmac.new(token.encode(), message, hashlib.sha256).hexdigest()


def load_token(directory: Path | None = None) -> str:
    """The link token: FREEFALL_LINK_TOKEN when set, else the token file in the
    owner-only data directory, created on first use."""
    given = os.environ.get(TOKEN_ENV, "").strip()
    if given:
        if len(given) < MIN_TOKEN_CHARS:
            raise ValueError(f"{TOKEN_ENV} must be at least {MIN_TOKEN_CHARS} characters")
        return given
    path = private_dir(directory or Path.home() / ".freefall") / TOKEN_FILE
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        info = path.stat()
        if info.st_uid != os.getuid():
            raise PermissionError(f"{path} belongs to another user") from None
        if info.st_mode & 0o077:
            path.chmod(0o600)
        token = path.read_text(encoding="utf-8").strip()
        if len(token) < MIN_TOKEN_CHARS:
            raise ValueError(f"{path} is damaged; delete it and start the brain again") from None
        return token
    token = secrets.token_hex(32)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    return token


class Handshake:
    """The brain's half of the exchange for one connection.

    `token=None` leaves the link unauthenticated. Only code that builds a Hub
    in-process does that (tests); `freefall serve` always has a token.
    """

    def __init__(self, token: str | None):
        self.token = token
        self._expected: str | None = None

    def answer(self, create: dict) -> dict | None:
        """Check `session.create`; return what `session.created` carries as `auth`."""
        if create.get("protocol") != PROTOCOL:
            raise LinkRefused(f"protocol {PROTOCOL} expected: the app and the brain are different versions")
        if self.token is None:
            return None
        auth = create.get("auth")
        client_nonce = auth.get("nonce") if isinstance(auth, dict) else None
        if not isinstance(client_nonce, str) or not valid_nonce(client_nonce):
            raise LinkRefused("link authentication required")
        server_nonce = new_nonce()
        self._expected = proof(self.token, "client", client_nonce, server_nonce)
        return {"nonce": server_nonce, "proof": proof(self.token, "brain", client_nonce, server_nonce)}

    def verify(self, raw: object) -> None:
        """Check the client's `session.auth`, the only thing it may send next."""
        sent = None
        if isinstance(raw, str):
            try:
                event = json.loads(raw)
                if event["type"] == "session.auth":
                    sent = event["data"]["proof"]
            except (ValueError, TypeError, KeyError, RecursionError):
                sent = None
        if not (isinstance(sent, str) and self._expected and hmac.compare_digest(sent.encode(), self._expected.encode())):
            raise LinkRefused("link authentication failed")
