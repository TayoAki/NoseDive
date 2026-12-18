# 5. Craft apps: undo is the safety net

## Context

FilmCraft and SoundCraft expose every action as a named command over MCP, and every edit they make is on the app's undo history. Freefall can drive them by voice through those commands instead of the screen. The safety gate was built for screen input: it asks a decision model how risky a click or a key press is, because a click's effect is unknown until it lands. A craft command's effect is known from its id and the app's own description, and an edit can be taken back.

Asking the decider about each edit would add a model call to every "cut here" and "louder", and would still not know more than the command list says. Not asking anything would let the model save over a project, export over a file, clear the undo history or change the app's settings.

## Decision

Craft commands are judged by a fixed rule (`craft/policy.py`), not by the gate or a model:

- An edit runs, because undo takes it back. New items added to the project (a bin, bars and tone, a color matte) run too: tests check against the real FilmCraft that undo removes each one.
- Anything undo cannot take back asks the user first: the file, session, app, export, jobs and window families; commands whose names say save, export, bounce, import, print, relink, consolidate, back up, record, revert, recover, quit, download or upload; clearing the undo history; deleting render files, caches, models, presets or proxies; writing proxies; any call that names a file path; any call with a delete, overwrite, force or discard flag set.
- The app's own settings and machinery are refused: preferences, setup, shortcuts, plug-in management, agent integrations, test commands and the apps' own UI automation. The user changes those themselves. A command that only reads runs in any family.
- An id that is not in the app's command list is refused. The model must find commands, not guess them.
- Steps sent together are refused if any is refused, and ask once, naming every step that asks, if any asks.
- Dry-run changes nothing: an edit is described, not run. Reading still works, so the model can plan.
- The question goes to the app's confirmation pill (Live mode) or the terminal (`freefall craft`). No answer, an error, a closed pill and anything but an explicit yes all mean no, as everywhere else in Freefall.

In window mode both apps quietly fall back to a hidden session when the user has not let agents into the window. Freefall checks for the window first and stops if it is not there, so edits never go to a project nobody can see.

## Consequences

A spoken edit costs no extra model call and needs no confirmation, and the user's undo takes it back. A command family the rule does not know runs as an edit, so a new kind of command that touches files has to be added to the rule; the rule is reviewed against the apps' full command lists (`freefall craft --rules`), and `tests/test_craft_real.py` checks it against the real ones.

The rule trusts that the app's undo covers its edits. That is the apps' design and is checked for the commands Freefall's tests use, not for all of them.

Tests: `tests/test_craft.py`, `tests/test_craft_live.py`, `tests/test_craft_cli.py`, and `tests/test_craft_real.py` with the real apps.
