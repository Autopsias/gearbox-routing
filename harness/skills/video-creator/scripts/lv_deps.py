"""The heavy third-party packages (numpy, soundfile, Playwright, the voices), loaded by name when a step needs them.

Loading by name keeps every module importable without them, so the unit tests run in CI with none installed,
and keeps them out of the type checker's view (it cannot see ~/.cache/video-creator/venv).
"""

import importlib
from typing import Any


def dep(name: str) -> Any:
    return importlib.import_module(name)
