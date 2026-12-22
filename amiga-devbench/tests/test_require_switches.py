# SPDX-License-Identifier: MIT
"""The REQUIRE_* switches: a missing optional tool skips, or fails when required."""
import json
import os
import subprocess
import sys
from pathlib import Path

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


NO_PLAYWRIGHT = "sys.modules['playwright.sync_api'] = None"
NO_VASM = 'from amiga_devbench import disasm_image; disasm_image.find_assembler = lambda *a, **k: None'


@pytest.mark.parametrize('var, hide, target', [
    ('REQUIRE_WINUAE', '', 'tests/test_winuae_live.py'),
    ('REQUIRE_WINUAE', '', 'tests/test_walkthrough_replay.py'),
    ('REQUIRE_VASM', NO_VASM, 'tests/test_disasm_export.py::test_roundtrip_byte_identical'),
    ('REQUIRE_UI', NO_PLAYWRIGHT, 'tests/ui/test_debugger_ui.py'),
    ('REQUIRE_UI', NO_PLAYWRIGHT, 'tests/ui/test_disasm_walkthrough_ui.py'),
])
def test_switch_is_wired_into_the_optional_tests(var, hide, target):
    """Run the real test files with their tool hidden: the switch must turn the skip into a failure."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(('REQUIRE_', 'WINUAE_'))}
    env[var] = '1'
    code = f'import sys\n{hide}\nimport pytest\nsys.exit(pytest.main([{target!r}, "-q", "-p", "no:cacheprovider"]))'
    done = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode != 0, done.stdout
    assert f'{var}=1 but' in done.stdout, done.stdout + done.stderr
