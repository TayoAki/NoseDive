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
