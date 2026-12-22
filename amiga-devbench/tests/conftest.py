# SPDX-License-Identifier: MIT
"""The `needs(var, ok, reason)` marker: see tests/require.py."""
import os

import pytest

from tests.require import unavailable


def pytest_configure(config):
    config.addinivalue_line('markers', 'needs(var, ok, reason): skip unless ok; fail instead when var is 1')


def pytest_collection_modifyitems(items):
    # A plain skip mark makes -rs name the test's file, not this one.
    for item in items:
        for mark in item.iter_markers('needs'):
            var, ok, reason = mark.args
            if not ok and os.environ.get(var) != '1':
                item.add_marker(pytest.mark.skip(reason=reason))


def pytest_runtest_setup(item):
    for mark in item.iter_markers('needs'):
        var, ok, reason = mark.args
        if not ok:
            unavailable(var, reason)
