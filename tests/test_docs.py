"""The documents that describe the protocol and the safety model say what the code does."""
import re
from pathlib import Path

from freefall.server.link import PROTOCOL, TOKEN_ENV, TOKEN_FILE

ROOT = Path(__file__).parent.parent


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def swift_event_types():
    source = read("app/Sources/FreefallCore/Protocol.swift")
    body = source[source.index("public enum EventType {"):]
    body = body[: body.index("\n}\n")]
    return set(re.findall(r'public static let \w+ = "([^"]+)"', body))


def test_the_protocol_document_names_every_event_the_client_knows():
    events = swift_event_types()
    assert len(events) >= 30 and {"session.create", "session.auth", "computer.commands"} <= events
    documented = set(re.findall(r"`([a-z_]+(?:\.[a-z_]+)*)`", read("PROTOCOL.md")))
    assert events - documented == set()


def test_the_brain_handles_every_event_the_client_sends():
    source = read("app/Sources/FreefallCore/Protocol.swift")
    body = source[source.index("// client -> brain"): source.index("// brain -> client")]
    sent = set(re.findall(r'= "([^"]+)"', body)) - {"session.create", "session.auth"}  # the handshake, handled by the hub
    handled = set(re.findall(r'"([a-z_]+(?:\.[a-z_]+)+)"', read("src/freefall/server/session.py")))
    assert sent and sent - handled == set()


def test_the_documents_agree_with_the_code_on_the_link():
    protocol, security = read("PROTOCOL.md"), read("SECURITY.md")
    assert f"(version {PROTOCOL})" in protocol and f'"protocol": {PROTOCOL}' in protocol
    assert TOKEN_ENV in protocol
    for text in (protocol, security, read("README.md")):
        assert f"~/.freefall/{TOKEN_FILE}" in text
    assert f"public static let protocolVersion = {PROTOCOL}" in read("app/Sources/FreefallCore/BrainLink.swift")


def test_links_between_the_documents_point_at_files_that_exist():
    for name in ("README.md", "SECURITY.md", "CONTRIBUTING.md", "AGENTS.md", "PROTOCOL.md", "GLOSSARY.md"):
        for target in re.findall(r"\]\((?!https?://|#|mailto:)([^)#]+)(?:#[^)]*)?\)", read(name)):
            assert (ROOT / target).exists(), f"{name} links to {target}, which is not in the repo"
    for adr in sorted((ROOT / "docs" / "adr").glob("*.md")):
        for path in re.findall(r"`((?:tests|app|src)/[\w./-]+\.(?:py|swift))`", adr.read_text(encoding="utf-8")):
            assert (ROOT / path).exists(), f"{adr.name} names {path}, which is not in the repo"
