# SPDX-License-Identifier: MIT
"""AM-8: the REST server must not listen on the whole LAN by default."""
from argparse import Namespace

from amiga_devbench import server


def test_default_bind_is_localhost(monkeypatch):
    seen = {}

    class FakeServer:
        def __init__(self, config):
            seen["host"] = config.host

        def run(self):
            pass

    monkeypatch.setattr(server.uvicorn, "Server", FakeServer)
    monkeypatch.setattr(server, "create_app", lambda args, cfg=None: object())
    monkeypatch.setattr(server, "_kill_stale_instance", lambda: None)
    monkeypatch.setattr(server, "_write_pid_file", lambda: None)
    monkeypatch.setattr(server, "_set_pid_file", lambda port: None)
    monkeypatch.delenv("DEVBENCH_HOST", raising=False)
    monkeypatch.delenv("DEVBENCH_TOKEN", raising=False)

    server.run(Namespace(log_level="INFO", port=3000), None)

    assert seen["host"] in ("127.0.0.1", "localhost", "::1"), \
        f"devbench listens on {seen['host']} by default; must be loopback only"


import os
import secrets
import subprocess

import pytest
from starlette.testclient import TestClient


def _ns(**kw):
    return Namespace(log_level="INFO", port=3000, **kw)


def test_lan_mode_without_token_is_refused(monkeypatch):
    monkeypatch.setenv("DEVBENCH_HOST", "0.0.0.0")
    monkeypatch.delenv("DEVBENCH_TOKEN", raising=False)
    monkeypatch.setattr(server, "_kill_stale_instance", lambda: pytest.fail("started"))
    with pytest.raises(SystemExit):
        server.run(_ns(), None)


def test_listen_flag_without_token_is_refused(monkeypatch):
    monkeypatch.delenv("DEVBENCH_HOST", raising=False)
    monkeypatch.delenv("DEVBENCH_TOKEN", raising=False)
    monkeypatch.setattr(server, "_kill_stale_instance", lambda: pytest.fail("started"))
    with pytest.raises(SystemExit):
        server.run(_ns(listen="0.0.0.0"), None)


def _client(monkeypatch, tmp_path, host="127.0.0.1", token=None):
    if token:
        monkeypatch.setenv("DEVBENCH_TOKEN", token)
    else:
        monkeypatch.delenv("DEVBENCH_TOKEN", raising=False)
    monkeypatch.setenv("DEVBENCH_HOST", host)
    args = Namespace(config=None, project_root=str(tmp_path), profile=None, mode=None,
                     serial_host=None, serial_port=1234, pty_path="/tmp/amiga-serial",
                     port=3000, deploy_dir=None, log_level="INFO", simulator=False,
                     listen=None)
    return TestClient(server.create_app(args, None),
                      base_url="http://127.0.0.1:3000")


def test_token_required_in_lan_mode(monkeypatch, tmp_path):
    tok = secrets.token_hex(16)
    c = _client(monkeypatch, tmp_path, "0.0.0.0", tok)
    assert c.get("/health").status_code == 401
    assert c.get("/health", headers={"X-Devbench-Token": "wrong"}).status_code == 401
    assert c.get("/health", headers={"X-Devbench-Token": tok}).status_code == 200
    assert c.get("/health", headers={"Authorization": f"Bearer {tok}"}).status_code == 200


def test_cross_origin_post_refused(monkeypatch, tmp_path):
    c = _client(monkeypatch, tmp_path)
    r = c.post("/api/hostkey", json={}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_rebinding_host_refused_on_loopback(monkeypatch, tmp_path):
    c = _client(monkeypatch, tmp_path)
    assert c.get("/health", headers={"Host": "evil.example"}).status_code == 403


def test_hostkey_process_injection_is_inert(monkeypatch, tmp_path):
    c = _client(monkeypatch, tmp_path)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    bad = 'x" to true\ndo shell script "touch /tmp/pwned'
    assert c.post("/api/hostkey", json={"text": "a", "process": bad}).status_code == 400
    assert not calls
    payload = 'x" to true & (do shell script "touch /tmp/pwned") & "'
    c.post("/api/hostkey", json={"text": "a", "process": payload})
    assert calls, "focus call expected"
    osa = calls[0]
    assert osa[0] == "osascript"
    scripts = [osa[i + 1] for i, a in enumerate(osa) if a == "-e"]
    assert not any("pwned" in sc for sc in scripts)
    assert payload in osa  # passed as a plain argv element
    r = c.post("/api/hostkey", json={"text": "a", "process": 5})
    assert r.status_code == 400
