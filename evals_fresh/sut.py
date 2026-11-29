"""Shim so evals_fresh/suite.yaml can name its target as `python:sut:answer`.

evalproof puts the suite's directory on sys.path, which here is evals_fresh/, not evals/.
This loads evals/sut.py by file path (under another module name, so the two never clash)
and re-exports `answer`. Nothing runs at import time except that module's own imports.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SOURCE = Path(__file__).resolve().parent.parent / "evals" / "sut.py"
_NAME = "ga_golden_sut"

if _NAME in sys.modules:
    _module = sys.modules[_NAME]
else:
    _spec = importlib.util.spec_from_file_location(_NAME, _SOURCE)
    assert _spec is not None and _spec.loader is not None
    _module = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _module
    _spec.loader.exec_module(_module)

answer = _module.answer
render = _module.render
