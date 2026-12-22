# SPDX-License-Identifier: MIT
"""Tests needing an optional tool skip with the reason; REQUIRE_<tool>=1 makes that a failure."""
import importlib
import os

import pytest


def unavailable(var: str, reason: str, module: bool = False):
    """Skip the test (the whole module with module=True), or fail it if `var` is '1'."""
    __tracebackhide__ = True  # -rs then reports the caller's file and line
    if os.environ.get(var) == '1':
        pytest.fail(f'{var}=1 but {reason}', pytrace=False)
    pytest.skip(reason, allow_module_level=module)


def import_or_skip(name: str, var: str):
    """Like pytest.importorskip, but honouring `var`. For use at module level."""
    __tracebackhide__ = True
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        unavailable(var, f'could not import {name!r}: {exc}', module=True)
