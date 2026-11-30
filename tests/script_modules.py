"""Load the study scripts under evals/ and evals_fresh/, which are not packages.

They run as `uv run python evals_fresh/score.py`, so they cannot be imported by name. This
loads one by file path under a fixed module name (the way evals_fresh/sut.py loads
evals/sut.py), registering it in sys.modules before it executes so dataclasses and
repeated loads work.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent

# evals/sut.py and evals/profile.py quiet these loggers at import. Restore them so loading a
# script in one test module cannot change what another test module captures.
_QUIETED = ("ga_agent", "mcp", "httpx")


def load_script(name: str, relative_path: str) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    path = ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    levels = {logger: logging.getLogger(logger).level for logger in _QUIETED}
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    finally:
        for logger, level in levels.items():
            logging.getLogger(logger).setLevel(level)
    return module
