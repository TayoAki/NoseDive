"""Line-command grammar, incremental parser and validation.

One command per line; a line is executed as soon as its newline arrives.

    move X Y            click X Y [left|right|middle] [xN]     double X Y
    drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
    press KEY[+KEY]     hold KEY | release KEY                  wait MS
    hold mouse [left|right|middle] | release mouse
    inspect X Y W H     say "short spoken reply"                done "summary"
    task add "..." | task activate ID | task done ID | note "..."
    point "Click the Apply button"   (hand one mouse step to the pointer lane)

Coordinates are screenshot pixels. Every line is one of three things:

    a command   the first word is a verb and the rest fits the grammar exactly
    rejected    the first word is a verb and the rest does not fit; the planner
                is told why, and the lines after it in that turn do not run
    prose       anything else; ignored (kept in `LineParser.prose`)

The parser forgives how a model decorates a line: bullets, numbering,
backticks, code fences, commas between numbers, `click(10, 20)` and curly
quotes around text. It forgives nothing about what the line says. Text must be
quoted, a command takes its own arguments and no others, and a line that
starts with a verb but reads like a sentence ("press enter to submit the
form") is rejected, never half-run. A capitalised sentence ("Press enter to
submit the form.") is prose.

The Swift client has its own copy of this grammar
(`app/Sources/FreefallCore/Commands.swift`). `contract/commands.json` holds
the cases the two must agree on, and both test suites run it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Union

from .act.keys import MODIFIERS, normalize_key, parse_combo

VERBS = {
    "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release",
    "wait", "inspect", "say", "done", "task", "note", "point",
}
VERB_ALIASES = {
    "doubleclick": "double", "double_click": "double", "dblclick": "double",
    "rightclick": "click", "right_click": "click", "mouse_move": "move", "hover": "move",
    "key": "press", "hotkey": "press", "keypress": "press", "sleep": "wait",
    "finish": "done", "write": "type",
}
# Commands that change the outside world (used by safety and timing).
MUTATING = {"click", "double", "drag", "type", "press", "hold", "scroll"}
POINTER = {"move", "click", "double", "drag", "scroll", "inspect"}
STRING_VERBS = {"type", "say", "done", "note", "point"}
BUTTONS = ("left", "right", "middle")
MAX_WAIT_MS = 10_000
MAX_TYPE_CHARS = 2_000
MAX_POINT_CHARS = 200


@dataclass
class Command:
    verb: str
    args: dict[str, Any]
    raw: str
    index: int = 0
    # The line as the model wrote it, when `raw` was rewritten (coordinates
    # converted from the model's grid). Shown back to that model.
    source: str | None = None

    def summary(self) -> str:
        return self.raw

    @property
    def as_written(self) -> str:
        return self.source or self.raw

    @property
    def canonical(self) -> str:
        """This command as one exact line, built from the parsed arguments.

        It is what the client runs, what the risk checker reads and what a
        confirmation shows, so none of them depends on how the line was spelled.
        """
        return format_command(self)


@dataclass
class Rejected:
    raw: str
    reason: str
    index: int = 0


Parsed = Union[Command, Rejected]

_PREFIX = re.compile(r"(?:[-*•>]+[ \t]*|[0-9]+[.)][ \t]+|`+)")
_CALL = re.compile(r"([A-Za-z_]+)\((.*)\)[ \t]*;?", re.S)
_VERB = re.compile(r"[A-Za-z_]+")
_NUM = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")  # ASCII digits only, like the Swift parser
_SEPARATORS = re.compile(r"[ \t,]+")
_PLUS = re.compile(r"[ \t]*\+[ \t]*")
# A quoted argument opens and closes with quotes of one family. Curly quotes
# only ever delimit: inside the text they stay as written.
_QUOTE_FAMILIES = ('"“”„', "'‘’")
_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}
# Keys whose own character the line grammar would swallow, spelled by name.
_KEY_WORDS = {"`": "backtick", ",": "comma"}


def _unescape(inner: str) -> str:
    out, i = [], 0
    while i < len(inner):
        ch = inner[i]
        if ch == "\\" and i + 1 < len(inner):
            nxt = inner[i + 1]
            out.append(_ESCAPES.get(nxt, "\\" + nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _quoted(text: str) -> str | None:
    """The inside of one quoted argument with escapes resolved; None when
    `text` is not exactly one quoted string."""
    if len(text) >= 2:
        for family in _QUOTE_FAMILIES:
            if text[0] in family and text[-1] in family:
                return _unescape(text[1:-1])
    return None


def quote(text: str) -> str:
    """`text` as one double-quoted argument that `parse_line` reads back exactly."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t") + '"'


def _clean(line: str) -> str:
    s = line.strip()
    if prefix := _PREFIX.match(s):  # one bullet, "1." / "1)", or opening backticks
        s = s[prefix.end():]
    s = s.rstrip("`").strip()
    # click(10, 20) -> click 10, 20
    call = _CALL.fullmatch(s)
    return f"{call.group(1)} {call.group(2)}" if call else s


def _number(token: str) -> int | None:
    """One whole value (pixels, milliseconds) from one token, or None."""
    if not _NUM.fullmatch(token):
        return None
    value = float(token)
    if not -(2**31) <= value <= 2**31 - 1:
        return None
    return round(value)


def _fraction(x: str, y: str) -> bool:
    """True when a point is written as a 0-1 fraction of the screen ("0.52 0.31")."""
    return ("." in x or "." in y) and 0 <= float(x) <= 1 and 0 <= float(y) <= 1


def parse_line(line: str, *, width: int | None = None, height: int | None = None, index: int = 0) -> Parsed | None:
    """Parse one line. Returns None for blank lines and prose."""
    s = _clean(line)
    if not s or s.startswith("#") or s.startswith("//"):
        return None
    m = _VERB.match(s)
    if not m:
        return None
    word, after = m.group(), s[m.end():]
    if after[:1].isalnum():
        return None  # "click1 2", "typeé": the first word is not a verb
    verb = VERB_ALIASES.get(word.lower(), word.lower())
    if verb not in VERBS:
        return None
    rest = after.strip()
    raw = s
    sentence = word[0].isupper()

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    def misshapen(reason: str, attempt: bool = False) -> Rejected | None:
        """The arguments are not this verb's. A capitalised line is a sentence that
        happens to start with a verb, unless its arguments start like a command's
        (`attempt`); every other line is a command gone wrong."""
        return bad(reason) if attempt or not sentence else None

    def in_bounds(x: int, y: int) -> bool:
        if width is None or height is None:
            return x >= 0 and y >= 0
        return 0 <= x < width and 0 <= y < height

    if verb in STRING_VERBS:
        arg = rest[1:].strip() if rest.startswith(":") else rest
        if not arg and verb == "done":
            return None if sentence else Command(verb, {"text": ""}, raw, index)  # a bare "done" ends the task
        text = _quoted(arg)
        if text is None:
            opened = arg[:1] != "" and any(arg[0] in family for family in _QUOTE_FAMILIES)
            return misshapen(f'{verb} needs its text in quotes: {verb} "..."', attempt=opened)
        if verb == "type" and not text:
            return bad("type needs text")
        if verb == "type" and len(text) > MAX_TYPE_CHARS:
            return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        if verb == "point" and not (text.strip() and len(text) <= MAX_POINT_CHARS and text.isprintable()):
            return bad(f"point needs one short instruction (1-{MAX_POINT_CHARS} printable chars)")
        return Command(verb, {"text": text}, raw, index)

    tokens = [t for t in _SEPARATORS.split(rest) if t]
    numeric = bool(tokens) and _NUM.fullmatch(tokens[0]) is not None

    def numbers(n: int) -> list[int] | None:
        values = [v for v in map(_number, tokens[:n]) if v is not None]
        return values if len(values) == n else None

    def only(n: int, usage: str) -> Rejected | None:
        """Refuse anything written after the `n` arguments a verb takes."""
        return bad(f"{verb} takes {usage} and nothing else (found '{tokens[n]}')") if len(tokens) > n else None

    def off_screen(i: int, name: str = "point") -> Rejected | None:
        """Refuse the point at tokens[i], tokens[i + 1] when it is not a pixel inside the screenshot."""
        if _fraction(tokens[i], tokens[i + 1]):
            return bad(f"{name} {tokens[i]},{tokens[i + 1]} is a fraction of the screen; write screenshot pixels")
        x, y = _number(tokens[i]), _number(tokens[i + 1])
        if x is None or y is None or not in_bounds(x, y):
            return bad(f"{name} {x},{y} outside screenshot")
        return None

    if verb in {"move", "double", "click"}:
        xy = numbers(2)
        if xy is None:
            return misshapen(f"{verb} needs X Y", attempt=numeric)
        if refused := (only(2, "X Y") if verb != "click" else None) or off_screen(0):
            return refused
        if verb != "click":
            return Command(verb, {"x": xy[0], "y": xy[1]}, raw, index)
        button = "right" if word.lower() in {"rightclick", "right_click"} else "left"
        count = 1
        for t in tokens[2:]:
            tl = t.lower()
            if tl in BUTTONS:
                button = tl
            elif re.fullmatch(r"x[0-9]+", tl):
                count = int(tl[1:]) if len(tl) == 2 else 0
            else:
                return bad(f"unknown click option '{t}'")
        if not 1 <= count <= 3:
            return bad("click count must be 1-3")
        return Command("click", {"x": xy[0], "y": xy[1], "button": button, "count": count}, raw, index)

    if verb == "drag":
        v = numbers(4)
        if v is None:
            return misshapen("drag needs X1 Y1 X2 Y2", attempt=numeric)
        if refused := only(4, "X1 Y1 X2 Y2") or off_screen(0, "drag point") or off_screen(2, "drag point"):
            return refused
        return Command("drag", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3]}, raw, index)

    if verb == "scroll":
        v = numbers(4)
        if v is None:
            return misshapen("scroll needs X Y DX DY", attempt=numeric)
        if refused := only(4, "X Y DX DY") or off_screen(0, "scroll point"):
            return refused
        return Command("scroll", {"x": v[0], "y": v[1], "dx": v[2], "dy": v[3]}, raw, index)

    if verb == "inspect":
        v = numbers(4)
        if v is None:
            return misshapen("inspect needs X Y W H", attempt=numeric)
        if refused := only(4, "X Y W H") or off_screen(0, "inspect point"):
            return refused
        if v[2] <= 0 or v[3] <= 0:
            return bad("inspect needs positive W H")
        return Command("inspect", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)

    if verb == "press":
        if not rest:
            return misshapen("press needs KEY[+KEY]")
        combo_text = _PLUS.sub("+", rest)
        if " " in combo_text or "\t" in combo_text:
            return misshapen("press takes one key, or keys joined with +: press cmd+a")
        combo = parse_combo(combo_text)
        if combo is None:
            return bad(f"unknown key in '{rest}'")
        return Command("press", {"keys": combo}, raw, index)

    if verb in {"hold", "release"}:
        if not tokens:
            return misshapen(f"{verb} needs KEY")
        if tokens[0].lower() == "mouse":
            # hold mouse [left|right|middle] / release mouse: press or release a
            # button at the current pointer (pair with move for drags).
            if len(tokens) > 2:
                return misshapen(f"{verb} mouse takes one button and nothing else (found '{tokens[2]}')")
            button = tokens[1].lower() if len(tokens) > 1 else "left"
            if button not in BUTTONS:
                return bad(f"unknown mouse button '{tokens[1]}'")
            return Command(verb, {"key": "mouse", "button": button, "modifier": False}, raw, index)
        if len(tokens) > 1:
            return misshapen(f"{verb} takes one key and nothing else (found '{tokens[1]}')")
        if verb == "release" and tokens[0].lower() == "all":
            return Command("release", {"key": "all"}, raw, index)
        key = normalize_key(tokens[0])
        if key is None:
            return bad(f"unknown key '{tokens[0]}'")
        return Command(verb, {"key": key, "modifier": key in MODIFIERS}, raw, index)

    if verb == "wait":
        v = numbers(1)
        if v is None:
            return misshapen("wait needs MS", attempt=numeric)
        extra = tokens[2:] if len(tokens) > 1 and tokens[1].lower() == "ms" else tokens[1:]
        if extra:
            return bad(f"wait takes MS and nothing else (found '{extra[0]}')")
        if not 0 <= v[0] <= MAX_WAIT_MS:
            return bad(f"wait must be 0-{MAX_WAIT_MS} ms")
        return Command("wait", {"ms": v[0]}, raw, index)

    if verb == "task":
        parts = re.split(r"[ \t]+", rest, maxsplit=1)
        sub, tail = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
        if sub == "add":
            text = _quoted(tail)
            if text is None:
                return bad('task add needs its text in quotes: task add "..."')
            if not text:
                return bad("task add needs text")
            return Command("task", {"op": "add", "text": text}, raw, index)
        if sub in {"activate", "done"}:
            tid = tail.strip('"')
            if not re.fullmatch(r"[0-9]{1,18}", tid):
                return bad(f"task {sub} needs a numeric ID")
            return Command("task", {"op": sub, "id": int(tid)}, raw, index)
        return misshapen("task needs add|activate|done")

    return None


# --------------------------------------------------------------- coordinates
# How a model writes X and Y. "pixels": screenshot pixels (the grammar's
# native space). "norm1000": a 0-1000 grid over the screenshot, x then y,
# which Gemini models use whatever the prompt says. Lines in "norm1000" are
# validated on the grid, then converted to the frame's pixels (the whole
# display or the app crop, whichever the frame is) and rewritten, so the
# safety gate, the logs and the client only ever see pixels.
PIXELS, NORM1000 = "pixels", "norm1000"
COORDINATE_SPACES = (PIXELS, NORM1000)
GRID = 1000


def grid_to_px(value: int, size: int) -> int:
    """0-1000 grid -> [0, size - 1] pixels (same rule as Gemini computer use)."""
    v = max(0, min(GRID - 1, value))
    return max(0, min(size - 1, int(v / GRID * size)))


def grid_len_to_px(value: int, size: int) -> int:
    """A width or height on the grid -> pixels, at least 1."""
    return max(1, round(max(0, min(GRID, value)) / GRID * size))


def key_word(key: str) -> str:
    """How to write a key in a command line. A backtick or a comma written as
    itself would be read as decoration or as a separator, so those go by name."""
    return _KEY_WORDS.get(key, key)


def format_command(cmd: Command) -> str:
    """The canonical line for a command: `parse_line` reads it back to the same
    arguments, and so does the Swift parser."""
    a = cmd.args
    v = cmd.verb
    if v in {"move", "double"}:
        return f"{v} {a['x']} {a['y']}"
    if v == "click":
        tail = f" {a['button']}" + (f" x{a['count']}" if a["count"] > 1 else "")
        return f"click {a['x']} {a['y']}{tail}"
    if v == "drag":
        return f"drag {a['x1']} {a['y1']} {a['x2']} {a['y2']}"
    if v == "scroll":
        return f"scroll {a['x']} {a['y']} {a['dx']} {a['dy']}"
    if v == "inspect":
        return f"inspect {a['x']} {a['y']} {a['w']} {a['h']}"
    if v in STRING_VERBS:
        return f"{v} {quote(a['text'])}"
    if v == "press":
        return "press " + "+".join(key_word(k) for k in a["keys"])
    if v in {"hold", "release"}:
        if a["key"] == "mouse":
            return f"hold mouse {a['button']}" if v == "hold" else "release mouse"
        return f"{v} {key_word(a['key'])}"
    if v == "wait":
        return f"wait {a['ms']}"
    if v == "task":
        return f"task add {quote(a['text'])}" if a["op"] == "add" else f"task {a['op']} {a['id']}"
    return cmd.raw


def grid_to_frame(cmd: Command, width: int, height: int) -> Command:
    """Convert a command written on the 0-1000 grid to frame pixels.

    Points and inspect sizes are scaled; scroll amounts (DX DY) stay as they
    are, since the grammar defines them as an amount to scroll, not a place.
    """
    if cmd.verb not in POINTER:
        return cmd
    a = dict(cmd.args)
    for kx, ky in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
        if kx in a:
            a[kx], a[ky] = grid_to_px(a[kx], width), grid_to_px(a[ky], height)
    if cmd.verb == "inspect":
        a["w"], a["h"] = grid_len_to_px(a["w"], width), grid_len_to_px(a["h"], height)
    out = Command(cmd.verb, a, cmd.raw, cmd.index, source=cmd.raw)
    out.raw = format_command(out)
    return out


@dataclass
class LineParser:
    """Feed streamed text; get complete, validated commands back immediately.

    `width`/`height` are the frame's pixel size. With `space="norm1000"` the
    model's numbers are read on a 0-1000 grid and converted to that size.
    """

    width: int | None = None
    height: int | None = None
    buffer: str = ""
    count: int = 0
    in_fence: bool = False
    prose: list[str] = field(default_factory=list)
    space: str = PIXELS

    def __post_init__(self) -> None:
        if self.space not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {self.space!r}; use one of {COORDINATE_SPACES}")
        if self.space == NORM1000 and not (self.width and self.height and self.width > 0 and self.height > 0):
            # Without the frame size, grid points cannot be converted and
            # would reach the client as if they were pixels.
            raise ValueError(f"{NORM1000} needs the frame width and height, got {self.width}x{self.height}")

    def feed(self, chunk: str) -> list[Parsed]:
        self.buffer += chunk
        out: list[Parsed] = []
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            out.extend(self._line(line))
        return out

    def flush(self) -> list[Parsed]:
        line, self.buffer = self.buffer, ""
        return self._line(line) if line.strip() else []

    def _line(self, line: str) -> list[Parsed]:
        stripped = line.strip()
        if stripped.startswith("```"):
            self.in_fence = not self.in_fence
            rest = stripped.lstrip("`").strip()
            # ```text  -> language tag, ignore; ```click 1 2``` -> command
            if not rest or re.fullmatch(r"[A-Za-z0-9_-]+", rest) and rest.lower() not in VERBS:
                return []
            line = rest
        if self.space == NORM1000:
            # Validate on the grid (0..1000 inclusive), then convert.
            p = parse_line(line, width=GRID + 1, height=GRID + 1, index=self.count)
            if isinstance(p, Command):
                assert self.width is not None and self.height is not None  # checked in __post_init__
                p = grid_to_frame(p, self.width, self.height)
        else:
            p = parse_line(line, width=self.width, height=self.height, index=self.count)
        if p is None:
            if stripped:
                self.prose.append(stripped)
            return []
        self.count += 1
        return [p]


def parse_all(text: str, *, width: int | None = None, height: int | None = None, space: str = PIXELS) -> list[Parsed]:
    p = LineParser(width=width, height=height, space=space)
    return p.feed(text) + p.flush()


def coordinate_space(provider, override: str | None = None) -> str:
    """The space a planner writes coordinates in: `override` (config) when it
    names a space, else the provider's own `coordinate_space`, else pixels."""
    if override and override != "auto":
        if override not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {override!r}; use auto or one of {COORDINATE_SPACES}")
        return override
    space = getattr(provider, "coordinate_space", PIXELS)
    return space if space in COORDINATE_SPACES else PIXELS


def model_space(model: str) -> str:
    """Convention by model id, for adapters that serve many vendors' models."""
    return NORM1000 if "gemini" in model.lower() else PIXELS
