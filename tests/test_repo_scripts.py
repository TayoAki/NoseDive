"""Every Python file in the repo parses, including the scripts no test imports.

`app/scripts/bench_pointer.py` once shipped with a function named
`freefall-client` after a rename: a syntax error nothing ran into, because the
script is only used by hand on a Mac.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SKIP = {".venv", ".git", "build", ".build", "node_modules", "__pycache__"}
FILES = sorted(p for p in ROOT.rglob("*.py") if not SKIP & set(p.relative_to(ROOT).parts))


def test_the_scripts_are_found():
    names = {str(p.relative_to(ROOT)) for p in FILES}
    assert {"app/scripts/bench_pointer.py", "app/scripts/brain_ctl.py", "src/freefall/cli.py"} <= names


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_it_parses(path):
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def test_every_dependency_is_pinned_to_an_exact_version():
    """This tool injects input into a Mac, so the dependency set is fixed and reviewed.
    That goes for the development tools too: the checks run them on every push."""
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    listed = list(project["dependencies"])
    for extra in project["optional-dependencies"].values():
        listed += extra
    assert len(listed) > 40
    unpinned = [d for d in listed if "==" not in d.split(";")[0] or any(c in d.split(";")[0] for c in "<>~*")]
    assert unpinned == []


def test_the_installed_tools_bring_in_nothing_that_is_not_pinned():
    """A pin list that misses a tool's own dependency lets that one float."""
    import re
    import tomllib
    from importlib.metadata import PackageNotFoundError, requires

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = lambda items: {re.split(r"[=<>!~;\\[ ]", d, maxsplit=1)[0].lower().replace("_", "-") for d in items}  # noqa: E731
    pinned = names(project["dependencies"]) | names(d for extra in project["optional-dependencies"].values() for d in extra)
    missing = set()
    for tool in ("pytest", "ruff", "mypy"):
        try:
            needs = requires(tool) or []
        except PackageNotFoundError:
            continue
        for requirement in needs:
            if "extra ==" in requirement or "python_version <" in requirement or "sys_platform ==" in requirement:
                continue  # optional extras, older Pythons, other platforms
            missing |= names([requirement]) - pinned
    assert missing == set()
