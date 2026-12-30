"""
conftest.py — root pytest configuration for GestureFlow AI tests.

Adds ai/src to sys.path so all test files can `import gaze_mouse`,
`import tracker`, etc. without any manual path manipulation.
Works regardless of whether pytest is run from the repo root or from
inside ai/tests/.
"""
import sys
from pathlib import Path

# Repo root is two levels up from ai/tests/conftest.py
_REPO_ROOT = Path(__file__).resolve().parents[2]
_AI_SRC    = _REPO_ROOT / "ai" / "src"
_TOOLS     = _REPO_ROOT / "tools"

# Shared fixtures must also resolve when pytest imports this directory as a package.
for _p in (Path(__file__).resolve().parent, _AI_SRC, _TOOLS):
    s = str(_p)
    if s not in sys.path:
        sys.path.insert(0, s)
