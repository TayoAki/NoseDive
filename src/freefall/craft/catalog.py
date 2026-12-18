"""The app's commands, and finding the right one from a few spoken words.

A voice model cannot hold hundreds of commands as tools. It asks for a few
words ("fade out", "turn the kick down") and gets back the best matches with
their parameter notes, then runs one by id.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SPLIT = re.compile(r"[^a-z0-9]+")
STOPWORDS = frozenset(
    "a an and the to of on in at for by with from into onto this that these those it its my me i "
    "please can could would you make set some up here there now just bit little".split()
)
# What a request acts on rather than what it does: "split the clip" is about splitting.
OBJECT_WORDS = frozenset(
    "clip clips track tracks sequence sequences project session timeline selection selected layer bin item items".split()
)
# Spoken words that rarely appear in command names, mapped to words that do.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "louder": ("volume", "gain"),
    "quieter": ("volume", "gain"),
    "softer": ("volume", "gain"),
    "level": ("volume", "gain"),
    # A table that lists the spoken word itself ranks its meanings: "cut" in an editor is a razor
    # cut first (FilmCraft's Razor, SoundCraft's Separate) and the clipboard's Cut last.
    "cut": ("razor", "separate", "split", "cut"),
    "split": ("razor", "separate", "split"),
    "chop": ("razor", "separate", "split"),
    "clipboard": ("cut", "copy", "paste"),
    "remove": ("delete", "remove", "clear"),
    "erase": ("delete", "clear"),
    "brighter": ("exposure", "brightness"),
    "darker": ("exposure", "brightness"),
    "slower": ("speed", "rate", "stretch"),
    "faster": ("speed", "rate", "stretch"),
    "slow": ("speed", "rate", "stretch"),
    "fast": ("speed", "rate", "stretch"),
    "shorter": ("trim", "duration", "speed"),
    "longer": ("trim", "duration", "extend"),
    "silence": ("mute",),
    "start": ("play",),
    "begin": ("play",),
    "pause": ("stop", "pause"),
    "beginning": ("start", "rtz", "home"),
    "title": ("title", "text", "graphics"),
    "caption": ("caption", "captions", "subtitle"),
    "subtitles": ("caption", "captions"),
}


def words(text: str) -> list[str]:
    """Lower-case words of an id, label or request: `timeline.rippleDelete` -> timeline ripple delete."""
    return [w for w in _SPLIT.split(_CAMEL.sub(" ", text).lower()) if w]


@dataclass(frozen=True)
class CommandInfo:
    id: str
    label: str = ""
    menu: tuple[str, ...] = ()
    shortcut: str | None = None
    params: str = ""
    enabled: bool = True
    disabled_reason: str | None = None

    @classmethod
    def from_json(cls, raw: Any) -> "CommandInfo | None":
        if not isinstance(raw, Mapping) or not isinstance(raw.get("id"), str) or not raw["id"].strip():
            return None
        menu = raw.get("menu") or ()
        reason = raw.get("disabled_reason") or raw.get("disabledReason")
        return cls(
            id=raw["id"].strip(),
            label=str(raw.get("label") or ""),
            menu=tuple(str(m) for m in menu) if isinstance(menu, (list, tuple)) else (),
            shortcut=str(raw["shortcut"]) if raw.get("shortcut") else None,
            params=str(raw.get("params") or ""),
            enabled=raw.get("enabled") is not False,
            disabled_reason=str(reason) if reason else None,
        )

    def brief(self, params_chars: int = 240) -> dict[str, Any]:
        """What the model sees for one command."""
        out: dict[str, Any] = {"id": self.id, "label": self.label}
        if self.menu:
            out["menu"] = " > ".join(self.menu)
        if self.params and self.params.strip() not in {"", "{}"}:
            out["params"] = self.params if len(self.params) <= params_chars else self.params[:params_chars] + "..."
        if not self.enabled:
            out["enabled"] = False
            if self.disabled_reason:
                out["why_disabled"] = self.disabled_reason
        return out


def parse_commands(data: Any) -> list[CommandInfo]:
    """The command list from either app: a list, or an object holding one."""
    if isinstance(data, Mapping):
        data = data.get("commands", data.get("items", []))
    if not isinstance(data, list):
        return []
    return [c for c in (CommandInfo.from_json(item) for item in data) if c is not None]


class Catalog:
    def __init__(self, commands: Iterable[CommandInfo]):
        self.commands: dict[str, CommandInfo] = {}
        for c in commands:
            self.commands.setdefault(c.id, c)
        self._index = {
            c.id: (set(words(c.label)), set(words(c.id)), set(w for m in c.menu for w in words(m)), set(words(c.params)))
            for c in self.commands.values()
        }

    def __len__(self) -> int:
        return len(self.commands)

    def get(self, command: str) -> CommandInfo | None:
        return self.commands.get(command)

    def search(self, query: str, limit: int = 8) -> list[CommandInfo]:
        asked = [w for w in words(query) if w not in STOPWORDS]
        if not asked:
            return []
        # What the request does decides; what it acts on ("the clip") only breaks ties.
        actions = [w for w in asked if w not in OBJECT_WORDS] or asked
        phrase = " ".join(words(query))
        scored: list[tuple[float, str]] = []
        for cid, (label, ident, menu, params) in self._index.items():
            score, matched = 0.0, 0
            for w in asked:
                synonyms = SYNONYMS.get(w, ())
                ranked = w in synonyms  # the table orders the word's meanings, the word itself among them
                options = synonyms if ranked else (w, *synonyms)
                best = 0.0
                for rank, o in enumerate(options):
                    if ranked:
                        weight = 1.0 - 0.15 * rank
                    else:
                        weight = 1.0 if o == w else 0.8 - 0.05 * rank  # the first synonym wins a tie
                    for field_words, field_weight in ((label, 3.0), (ident, 2.5), (menu, 1.5), (params, 0.5)):
                        if o in field_words:
                            best = max(best, field_weight * weight)
                        elif len(o) >= 4 and any(fw.startswith(o) or o.startswith(fw) and len(fw) >= 4 for fw in field_words):
                            best = max(best, field_weight * weight * 0.6)
                if best:
                    if w in actions:
                        matched += 1
                        score += best
                    else:
                        score += 0.3
            if not matched:
                continue
            command = self.commands[cid]
            if matched == len(actions):
                score += 2.0
            label_words = words(command.label)
            label_phrase = f" {' '.join(label_words)} "
            # A label of several words said as it is ("ripple delete"), or the whole request inside a label.
            # One word is not a phrase: its match is already counted.
            if (len(label_words) > 1 and label_phrase in f" {phrase} ") or (len(asked) > 1 and f" {phrase} " in label_phrase):
                score += 3.0
            if not command.enabled:
                score -= 0.5
            scored.append((score, cid))
        scored.sort(key=lambda s: (-s[0], len(s[1]), s[1]))
        return [self.commands[cid] for _, cid in scored[:limit]]
