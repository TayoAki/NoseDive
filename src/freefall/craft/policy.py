"""Which app commands a voice request may run on its own.

The Craft apps record every edit in their undo history, so the safety net for
a misheard request is "undo that", not a question before each change. That net
does not cover what leaves the session: files written or read, a project or
session opened, closed or replaced, the undo history cleared, recording, the
app quitting. Those ask the user first, in the app (or the terminal), never the
model. The app's own preferences are not the agent's to change at all.

The rule fails closed. A command the app does not list is refused, and a
command is run unasked only when none of the rules below say otherwise. The
apps do not say which commands can be undone, so the rules are written from
their command families and checked against both apps' full command lists in
the tests.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from .catalog import Catalog, CommandInfo, words

RUN, ASK, REFUSE = "run", "ask", "refuse"
MAX_STEPS = 50

# Settings, keyboard shortcuts, test hooks and raw UI input: not the agent's to touch.
REFUSE_FAMILIES = frozenset(
    {"prefs", "preferences", "settings", "setup", "shortcuts", "integrations", "agents", "plugins", "test", "ui"}
)
REFUSE_COMMANDS = frozenset({"options.destructive_record"})

# Families that work on files, the project or session as a whole, or the app itself.
ASK_FAMILIES = frozenset({"file", "session", "app", "export", "jobs", "window"})
# In-project items that FilmCraft files under File > New. They touch no file and can be undone.
PROJECT_ITEMS = frozenset(
    {
        "file.newbin",
        "file.newadjustmentlayer",
        "file.newbarsandtone",
        "file.newblackvideo",
        "file.newcolormatte",
        "file.newcountingleader",
        "file.newtransparentvideo",
    }
)
# Words in a command's name that mean a file is read or written, or something leaves the undo history.
ASK_WORDS = frozenset(
    {"save", "export", "bounce", "import", "print", "relink", "purge", "consolidate", "backup", "backups", "record",
     "revert", "recover", "quit", "download", "upload"}
)
# Deleting what lives on disk (render files, caches, downloaded models, presets) is not in the undo history.
DESTRUCTIVE_VERBS = frozenset({"delete", "remove", "clean", "clear", "purge", "erase"})
ON_DISK = frozenset({"file", "files", "cache", "render", "renders", "model", "models", "preset", "presets", "backups", "voices", "proxies"})
# Parameters that turn an ordinary command into one that deletes or overwrites,
# e.g. FilmCraft's media.makeOffline {"deleteFiles": true}.
RISKY_PARAM_WORDS = frozenset({"delete", "overwrite", "force", "discard"})
ASK_COMMANDS = frozenset({"history.clear", "history.deleteredoable", "media.configure"})
# Parameters that name a place on disk or elsewhere. Not `out`, `output` or `destination`:
# in an editor those are an Out point and a mixer route, ordinary edits.
PATH_KEYS = frozenset(
    {"path", "paths", "file", "files", "filename", "filepath", "folder", "folders", "dir", "directory", "url", "uri"}
)
# Commands that only read: they never ask and they run in dry-run too.
READ_WORDS = frozenset({"inspect", "list", "status", "info", "get", "query", "find", "search", "parity", "describe", "health"})
READ_ANYWHERE = frozenset({"inspect", "health", "status"})  # "audio_health", "sequence_inspect"


@dataclass(frozen=True)
class Ruling:
    action: str  # run | ask | refuse
    reason: str = ""
    read_only: bool = False


def _names_a_path(value: Any, depth: int = 0) -> bool:
    if depth > 6:
        return True  # too deep to read through: treat it as naming one
    if isinstance(value, Mapping):
        return any(str(k).lower() in PATH_KEYS or _names_a_path(v, depth + 1) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_names_a_path(v, depth + 1) for v in value)
    return False


def _risky_flag(value: Any, depth: int = 0) -> bool:
    """A parameter such as deleteFiles or overwrite, set to anything but false or empty."""
    if depth > 6 or not isinstance(value, Mapping):
        return False
    for k, v in value.items():
        if set(words(str(k))) & RISKY_PARAM_WORDS and v not in (False, None, 0, "", [], {}):
            return True
        if isinstance(v, Mapping) and _risky_flag(v, depth + 1):
            return True
    return False


def judge(command: str, params: Mapping[str, Any], info: CommandInfo | None, *, app: str = "the app") -> Ruling:
    """Run, ask or refuse one command call."""
    if info is None:
        return Ruling(REFUSE, f"{command!r} is not a command of {app}; use find_commands to get the right id")
    lowered = command.lower()
    family = lowered.partition(".")[0]
    if not isinstance(params, Mapping):
        return Ruling(REFUSE, "params must be a JSON object")
    refused = family in REFUSE_FAMILIES or lowered in REFUSE_COMMANDS
    settings = Ruling(REFUSE, f"{command} changes {app}'s own settings, which the user does themselves")
    if _names_a_path(params):
        return settings if refused else Ruling(ASK, "it reads or writes a file")
    if _risky_flag(params):
        return settings if refused else Ruling(ASK, "its parameters ask it to delete or overwrite")
    all_words = set(words(command))  # from the id as written: camelCase marks the word breaks
    last = words(command.rpartition(".")[2])
    # Reading changes nothing, even in a family the agent may not change.
    if last and (last[0] in READ_WORDS or set(last) & READ_ANYWHERE):
        return Ruling(RUN, "it only reads", read_only=True)
    if refused:
        return settings
    if lowered in PROJECT_ITEMS:
        return Ruling(RUN, "it adds an item to the project, which undo takes back")
    if family in ASK_FAMILIES:
        return Ruling(ASK, f"{family} commands work on files or the whole {'session' if family == 'session' else 'project'}")
    if lowered in ASK_COMMANDS or (all_words - {family}) & ASK_WORDS:
        return Ruling(ASK, "undo cannot take it back")
    if all_words & DESTRUCTIVE_VERBS and all_words & ON_DISK:
        return Ruling(ASK, "it deletes something on disk that undo cannot bring back")
    if "create" in all_words and {"proxy", "proxies"} & all_words:
        return Ruling(ASK, "it writes new media files")
    return Ruling(RUN, "undo takes it back")


def judge_steps(steps: Sequence[tuple[str, Mapping[str, Any]]], catalog: Catalog, *, app: str = "the app") -> tuple[Ruling, list[Ruling]]:
    """One ruling for a list of steps, and one per step: refuse if any step is refused,
    ask once if any step asks, otherwise run."""
    if not steps:
        return Ruling(REFUSE, "no steps"), []
    if len(steps) > MAX_STEPS:
        return Ruling(REFUSE, f"{len(steps)} steps is too many for one request; send at most {MAX_STEPS}"), []
    rulings = [judge(c, p, catalog.get(c), app=app) for c, p in steps]
    for (command, _), r in zip(steps, rulings, strict=True):
        if r.action == REFUSE:
            return Ruling(REFUSE, f"{command}: {r.reason}"), rulings
    asking = [f"{command} ({r.reason})" for (command, _), r in zip(steps, rulings, strict=True) if r.action == ASK]
    if asking:
        return Ruling(ASK, "; ".join(asking)), rulings
    return Ruling(RUN, "undo takes every step back", read_only=all(r.read_only for r in rulings)), rulings


def summarize(rulings: Iterable[tuple[str, Ruling]]) -> dict[str, list[str]]:
    """Commands grouped by what the rule does with them (for reviews and tests)."""
    out: dict[str, list[str]] = {RUN: [], ASK: [], REFUSE: []}
    for command, r in rulings:
        out[r.action].append(command)
    return out
