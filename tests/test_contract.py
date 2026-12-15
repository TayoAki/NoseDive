"""The command grammar's contract: contract/commands.json.

The brain judges a line and the Mac client runs it, so both parsers must read
every line the same way. This file runs the Python parser against the shared
cases; app/Tests/FreefallCoreTests/ContractTests.swift runs the Swift one
against the same file.
"""
import json
from pathlib import Path

import pytest

from freefall.act.keys import ALIASES, KEY_CODES, MODIFIERS
from freefall.commands import Command, LineParser, Rejected, parse_line

CONTRACT = json.loads((Path(__file__).parent.parent / "contract" / "commands.json").read_text(encoding="utf-8"))
FRAME = CONTRACT["frame"]
CASES = [
    pytest.param(case, id=f"{group['name']} #{n}")
    for group in CONTRACT["groups"]
    for n, case in enumerate(group["cases"], 1)
]


def shape(cmd: Command) -> dict:
    """A parsed command as the contract writes it. Two details the brain keeps
    for itself are left out, because the client's commands do not carry them:
    whether a held key is a modifier, and which button `release mouse` named."""
    args = {k: v for k, v in cmd.args.items() if k != "modifier"}
    if cmd.verb == "release" and args.get("key") == "mouse":
        del args["button"]
    return {"verb": cmd.verb, **args}


def outcome(parsed) -> dict:
    if parsed is None:
        return {"prose": True}
    if isinstance(parsed, Rejected):
        return {"rejected": parsed.reason}
    return {"command": shape(parsed)}


def expected(case: dict) -> dict:
    return {k: case[k] for k in ("command", "rejected", "prose") if k in case}


def size(case: dict) -> dict:
    return {} if case.get("unbounded") else {"width": FRAME["width"], "height": FRAME["height"]}


@pytest.mark.parametrize("case", CASES)
def test_the_line_is_what_the_contract_says(case):
    assert outcome(parse_line(case["line"], **size(case))) == expected(case), case["line"]


@pytest.mark.parametrize("case", [c for c in CASES if "command" in c.values[0]])
def test_the_canonical_line_is_the_same_command(case):
    parsed = parse_line(case["line"], **size(case))
    assert parsed.canonical == case["canonical"]
    again = parse_line(case["canonical"], **size(case))
    assert outcome(again) == expected(case)
    assert again.canonical == case["canonical"]  # and it is a fixed point


@pytest.mark.parametrize("stream", CONTRACT["streams"], ids=lambda s: s["name"])
def test_streamed_text_splits_into_the_same_lines(stream):
    parser = LineParser(width=FRAME["width"], height=FRAME["height"])
    results = [r for chunk in stream["chunks"] for r in parser.feed(chunk)] + parser.flush()
    assert [outcome(r) for r in results] == stream["results"]
    assert parser.prose == stream["prose"]


def test_every_case_is_exactly_one_kind():
    for param in CASES:
        case = param.values[0]
        assert len(expected(case)) == 1, case
        assert ("canonical" in case) == ("command" in case), case
        assert case.get("only") in (None, "python"), case


def test_the_key_tables_are_the_contract_ones():
    assert KEY_CODES == CONTRACT["keys"]["codes"]
    assert ALIASES == CONTRACT["keys"]["aliases"]
    assert sorted(MODIFIERS) == CONTRACT["keys"]["modifiers"]
