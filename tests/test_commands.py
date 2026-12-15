import pytest

from freefall.commands import MAX_TYPE_CHARS, Command, LineParser, Rejected, format_command, parse_all, parse_line, quote


def cmd(line, **kw):
    p = parse_line(line, **kw)
    assert isinstance(p, Command), p
    return p


def test_numeric_bounds():
    for prefix in ("wait ", "click 0 0 x", "task activate ", "scroll 0 0 0 "):
        assert isinstance(parse_line(prefix + "9" * 5000), Rejected)
    assert cmd("move 2.5 3.5").args == {"x": 2, "y": 4}


def test_basic_verbs():
    assert cmd("move 10 20").args == {"x": 10, "y": 20}
    assert cmd("click 5 6").args == {"x": 5, "y": 6, "button": "left", "count": 1}
    assert cmd("click 5 6 right x2").args == {"x": 5, "y": 6, "button": "right", "count": 2}
    assert cmd("double 1 2").verb == "double"
    assert cmd("drag 1 2 3 4").args == {"x1": 1, "y1": 2, "x2": 3, "y2": 4}
    assert cmd("scroll 100 200 0 300").args == {"x": 100, "y": 200, "dx": 0, "dy": 300}
    assert cmd('type "hello world"').args == {"text": "hello world"}
    assert cmd("press cmd+shift+t").args == {"keys": ["cmd", "shift", "t"]}
    assert cmd("press Enter").args == {"keys": ["return"]}
    assert cmd("hold shift").args == {"key": "shift", "modifier": True}
    assert cmd("release shift").args["key"] == "shift"
    assert cmd("wait 250").args == {"ms": 250}
    assert cmd("inspect 1 2 30 40").args == {"x": 1, "y": 2, "w": 30, "h": 40}
    assert cmd('say "on it"').args == {"text": "on it"}
    assert cmd('done "searched"').args == {"text": "searched"}
    assert cmd('note "remember"').args == {"text": "remember"}
    assert cmd('task add "buy milk"').args == {"op": "add", "text": "buy milk"}
    assert cmd("task activate 3").args == {"op": "activate", "id": 3}
    assert cmd("task done 3").args == {"op": "done", "id": 3}


def test_lenient_forms():
    assert cmd("- click 10, 20").args["x"] == 10
    assert cmd("1. click(10, 20)").args["y"] == 20
    assert cmd("`press cmd+l`").args["keys"] == ["cmd", "l"]
    assert cmd("click 10.6 20.2").args == {"x": 11, "y": 20, "button": "left", "count": 1}
    assert cmd("type “smart quotes”").args["text"] == "smart quotes"
    assert cmd('type "line\\nbreak \\"q\\""').args["text"] == 'line\nbreak "q"'
    assert cmd("press cmd + l").args["keys"] == ["cmd", "l"]
    assert cmd("hotkey cmd+t").verb == "press"
    assert cmd("doubleclick 3 4").verb == "double"


def test_prose_is_ignored():
    assert parse_line("I will open the browser now.") is None
    assert parse_line("Move the mouse to the search box") is None
    assert parse_line("Type the query into the box") is None
    assert parse_line("") is None
    assert parse_line("# comment") is None


def test_rejections():
    assert isinstance(parse_line("click 10"), Rejected)
    assert isinstance(parse_line("press cmd+notakey"), Rejected)
    assert isinstance(parse_line("wait 999999"), Rejected)
    assert isinstance(parse_line("click 2000 10", width=1280, height=800), Rejected)
    assert isinstance(parse_line("click 1 2 sideways"), Rejected)
    assert isinstance(parse_line("task activate abc"), Rejected)
    assert isinstance(parse_line('type ""'), Rejected)


def test_incremental_parser_emits_only_complete_lines():
    p = LineParser(width=1280, height=800)
    assert p.feed("click 1") == []
    assert p.feed("0 20\npre") and p.buffer == "pre"
    out = p.feed('ss return\ntype "a')
    assert [c.verb for c in out] == ["press"]
    out = p.feed('b"\n')
    assert out[0].args["text"] == "ab"
    assert p.flush() == []


def test_code_fences_and_flush():
    text = "```\nclick 1 2\npress return\n```\ndone \"ok\""
    out = parse_all(text)
    assert [c.verb for c in out] == ["click", "press", "done"]
    assert [c.index for c in out] == [0, 1, 2]


# The grammar itself is pinned by contract/commands.json (tests/test_contract.py), which
# the Swift parser runs too. What follows is what that file cannot say in one line.


def test_typed_text_length_counts_code_points():
    assert cmd('type "' + "x" * MAX_TYPE_CHARS + '"').args["text"] == "x" * MAX_TYPE_CHARS
    assert isinstance(parse_line('type "' + "x" * (MAX_TYPE_CHARS + 1) + '"'), Rejected)
    # "e" + a combining accent is one visible character and two code points: the
    # Swift parser must count it the same way, or the two disagree near the limit.
    accented = "e\u0301" * (MAX_TYPE_CHARS // 2)
    assert cmd(f'type "{accented}"').args["text"] == accented
    assert isinstance(parse_line(f'type "{accented}e\u0301"'), Rejected)


@pytest.mark.parametrize("text", [
    "", " ", "plain", 'say "hi"', "it's", "back\\slash", "C:\\new\\table", "line\nbreak", "tab\there", "ends with \\",
    '"', "\\", '\\"', "“curly” ‘quotes’ „low“", "emoji 😀 👨\u200d👩\u200d👧", "- not a bullet", "click 10 20", "`backticks`",
    "# not a comment", "trailing space ", " leading space", "a\rb", "(call);", "@t1 + cmd+q",
])
def test_any_text_survives_being_written_as_a_line_and_read_back(text):
    for verb in ("type", "say", "done", "note"):
        if verb == "type" and not text:
            continue  # typing nothing is rejected
        line = f"{verb} {quote(text)}"
        parsed = cmd(line)
        assert parsed.args == {"text": text}
        assert parsed.canonical == line
    assert cmd(f"task add {quote(text)}").args["text"] == text if text else True


def test_the_canonical_line_does_not_depend_on_how_the_command_was_written():
    spellings = ["click 10 20", "- click 10, 20", "1. click(10, 20);", "`CLICK 10 20 left`", "click 10.4 19.6 x1"]
    assert {cmd(line).canonical for line in spellings} == {"click 10 20 left"}
    assert cmd('point “Click the Apply button”').canonical == 'point "Click the Apply button"'
    assert format_command(cmd("release mouse right")) == "release mouse"


def test_fractions_are_refused_on_the_grid_too():
    out = parse_all("click 0.5 0.5\nclick 500 500\n", width=1280, height=800, space="norm1000")
    assert isinstance(out[0], Rejected) and "fraction of the screen" in out[0].reason
    assert out[1].raw == "click 640 400 left" and out[1].canonical == out[1].raw
