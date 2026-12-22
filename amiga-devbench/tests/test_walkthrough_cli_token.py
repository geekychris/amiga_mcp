"""AM-9: the walkthrough command line sends DEVBENCH_TOKEN when it is set."""
import asyncio
import io
import secrets
import subprocess
import urllib.request

import pytest

from amiga_devbench import walkthrough

HEADER = 'X-devbench-token'       # urllib capitalizes header names this way


@pytest.fixture(params=[True, False], ids=['token', 'no-token'])
def token(request, monkeypatch):
    if not request.param:
        monkeypatch.delenv('DEVBENCH_TOKEN', raising=False)
        return None
    value = secrets.token_hex(16)
    monkeypatch.setenv('DEVBENCH_TOKEN', value)
    return value


def test_actions_send_token(monkeypatch, token):
    seen = []

    def fake_urlopen(req, timeout):
        seen.append(req)
        return io.BytesIO(b'{"ok": true, "result": 1}')

    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    assert asyncio.run(walkthrough._http_call('http://127.0.0.1:3000')('resume')) == 1
    assert seen[0].get_header(HEADER) == token


def test_start_health_poll_sends_token(monkeypatch, token):
    seen = []

    class Server:
        def terminate(self):
            pass

    def fake_urlopen(req, timeout):
        seen.append(req)
        if req.full_url.endswith('/health'):
            return io.BytesIO(b'{}')
        raise OSError('stop here')

    monkeypatch.setenv('WINUAE_PATH', 'winuae')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: Server())
    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    assert walkthrough.main(['walkthrough_demo', '--start', '--no-launch', '--headless']) == 2
    assert seen[0].full_url.endswith('/health')
    assert seen[0].get_header(HEADER) == token
