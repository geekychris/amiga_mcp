# SPDX-License-Identifier: MIT
"""The REQUIRE_* switches: a missing optional tool skips, or fails when required."""
import json

import pytest

from tests import conftest
from tests.require import import_or_skip, unavailable

VAR = 'REQUIRE_EXAMPLE'


@pytest.mark.parametrize('value', [None, '0'])
def test_unavailable_skips_without_switch(monkeypatch, value):
    monkeypatch.delenv(VAR, raising=False)
    if value is not None:
        monkeypatch.setenv(VAR, value)
    with pytest.raises(pytest.skip.Exception, match='tool is missing'):
        unavailable(VAR, 'tool is missing')


def test_unavailable_fails_with_switch(monkeypatch):
    monkeypatch.setenv(VAR, '1')
    with pytest.raises(pytest.fail.Exception, match=f'{VAR}=1 but tool is missing'):
        unavailable(VAR, 'tool is missing')


def test_import_or_skip(monkeypatch):
    monkeypatch.delenv(VAR, raising=False)
    assert import_or_skip('json', VAR) is json
    with pytest.raises(pytest.skip.Exception, match='no_such_module'):
        import_or_skip('no_such_module', VAR)
    monkeypatch.setenv(VAR, '1')
    with pytest.raises(pytest.fail.Exception, match=f'{VAR}=1 but .*no_such_module'):
        import_or_skip('no_such_module', VAR)


class Item:
    def __init__(self, ok):
        self.mark = pytest.mark.needs(VAR, ok, 'tool is missing').mark

    def iter_markers(self, name):
        return [self.mark] if name == self.mark.name else []


def test_needs_marker_hook(monkeypatch):
    monkeypatch.delenv(VAR, raising=False)
    conftest.pytest_runtest_setup(Item(ok=True))
    with pytest.raises(pytest.skip.Exception, match='tool is missing'):
        conftest.pytest_runtest_setup(Item(ok=False))
    monkeypatch.setenv(VAR, '1')
    conftest.pytest_runtest_setup(Item(ok=True))
    with pytest.raises(pytest.fail.Exception, match=VAR):
        conftest.pytest_runtest_setup(Item(ok=False))
