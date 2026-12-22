# SPDX-License-Identifier: MIT
"""AM-8: the REST server must not listen on the whole LAN by default."""
import asyncio
import json
from argparse import Namespace

from amiga_devbench import disasm_actions, server
from amiga_devbench.config import load_config
from tests.disasm_fixture import BASE, CODE
from tests.test_config_save import arguments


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


@pytest.fixture
def runs(monkeypatch):
    """Record subprocess.run calls instead of making them."""
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def test_hostkey_process_injection_is_inert(monkeypatch, tmp_path, runs):
    c = _client(monkeypatch, tmp_path)
    for bad in ('x" to true\ndo shell script "touch /tmp/pwned',
                'x" to true & (do shell script "touch /tmp/pwned") & "'):
        assert c.post("/api/hostkey", json={"text": "a", "process": bad}).status_code == 400
    assert not runs
    assert c.post("/api/hostkey", json={"text": "a", "process": "fs-uae"}).status_code == 200
    osa = runs[0]
    assert osa[0] == "osascript" and osa[-1] == "fs-uae"  # a plain argv element
    assert not any("fs-uae" in osa[i + 1] for i, a in enumerate(osa) if a == "-e")


@pytest.mark.parametrize("name", [
    "Terminal", "iTerm2", "Finder", "bash", "qemu-system-", "xqemu-system-ppc",
    "qemu-system-ppc Terminal", "qemu-system-ppc\n", "fs-uae2", "", None, 5])
def test_hostkey_refuses_non_emulators(monkeypatch, tmp_path, runs, name):
    c = _client(monkeypatch, tmp_path)
    r = c.post("/api/hostkey", json={"text": "a", "enter": True, "process": name})
    assert r.status_code == 400
    assert not runs


@pytest.mark.parametrize("body", [[], "Terminal", 5, None])
def test_hostkey_refuses_non_object_body(monkeypatch, tmp_path, runs, body):
    c = _client(monkeypatch, tmp_path)
    r = c.post("/api/hostkey", content=json.dumps(body))
    assert r.status_code == 400
    assert not runs


@pytest.mark.parametrize("name", [
    "qemu-system-ppc", "qemu-system-m68k", "fs-uae", "winuae", "WinUAE64.exe", None])
def test_hostkey_allows_emulators(monkeypatch, tmp_path, runs, name):
    c = _client(monkeypatch, tmp_path)
    body = {"text": "a"} if name is None else {"text": "a", "process": name}
    assert c.post("/api/hostkey", json=body).status_code == 200
    assert runs[0][-1] == (name or "qemu-system-ppc")


def test_hostkey_configured_process(monkeypatch, tmp_path, runs):
    monkeypatch.delenv("DEVBENCH_TOKEN", raising=False)
    monkeypatch.delenv("DEVBENCH_HOST", raising=False)
    cfg = load_config(project_root=str(tmp_path))
    cfg.emulator_process = "Amiberry"
    c = TestClient(server.create_app(arguments(tmp_path), cfg), base_url="http://127.0.0.1:3000")
    post = lambda name: c.post("/api/hostkey", json={"text": "a", "process": name}).status_code
    assert post("Amiberry") == 200
    assert post("Terminal") == 400
    cfg.emulator_binary = "/x/Terminal"  # what POST /api/config can change
    assert post("Terminal") == 400


def test_disasm_file_confined_over_http(monkeypatch, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "prog").write_bytes(CODE)
    outside = tmp_path / "secret"
    data = secrets.token_bytes(32)
    outside.write_bytes(data)
    monkeypatch.setattr(disasm_actions, "STORE", tmp_path / "store")
    monkeypatch.setattr(disasm_actions, "ROOTS", list(disasm_actions.ROOTS))
    c = _client(monkeypatch, proj)

    def disasm(name):
        return c.post("/api/disasm/range", json={"file": name, "load_address": BASE, "count": 50})

    for name in (str(outside), "../secret"):
        r = disasm(name)
        assert r.json()["ok"] is False
        assert data[:4].hex() not in r.text.lower()
    assert disasm("prog").json()["ok"] is True


MIB = 1024 * 1024


@pytest.mark.parametrize("path", ["/api/walkthrough/play", "/api/command", "/mcp"])
@pytest.mark.parametrize("chunked", [False, True])
def test_body_over_cap_is_413(monkeypatch, tmp_path, path, chunked):
    c = _client(monkeypatch, tmp_path)
    body = b" " * (MIB + 1)
    content = iter([body[:MIB], body[MIB:]]) if chunked else body
    assert c.post(path, content=content).status_code == 413


def test_body_at_cap_and_upload_pass(monkeypatch, tmp_path):
    monkeypatch.setattr(disasm_actions, "STORE", tmp_path / "store")
    c = _client(monkeypatch, tmp_path)
    head = b'{"game": "no-such-game"'
    body = head + b" " * (MIB - len(head) - 1) + b"}"
    assert len(body) == MIB
    r = c.post("/api/walkthrough/play", content=body)
    assert r.status_code == 400 and "no-such-game" in r.text  # the body arrived whole
    r = c.post("/api/disasm/upload", content=b"\x01" * (2 * MIB))
    assert r.status_code == 200 and r.json()["result"]["size"] == 2 * MIB


def test_oversized_request_without_token_is_401(monkeypatch, tmp_path):
    c = _client(monkeypatch, tmp_path, "0.0.0.0", secrets.token_hex(16))
    assert c.post("/api/command", content=b" " * (MIB + 1)).status_code == 401


def _asgi(headers, messages, path="/api/command"):
    """Drive BodyLimitMiddleware directly: (statuses sent, messages the app received)."""
    queue, sent, got = list(messages), [], []

    async def receive():
        return queue.pop(0)

    async def send(message):
        sent.append(message)

    async def app(scope, receive, send):
        got.append(await receive())
        got.append(await receive())

    scope = {"type": "http", "method": "POST", "path": path, "headers": headers}
    asyncio.run(server.BodyLimitMiddleware(app)(scope, receive, send))
    return [m["status"] for m in sent if "status" in m], got


def _chunk(body, more):
    return {"type": "http.request", "body": body, "more_body": more}


def test_body_limit_counts_bytes_not_the_header():
    status, got = _asgi([(b"content-length", b"1")], [_chunk(b"x" * MIB, True), _chunk(b"x", False)])
    assert status == [413] and not got


def test_body_limit_replays_then_passes_disconnect_on():
    gone = {"type": "http.disconnect"}
    status, got = _asgi([], [_chunk(b"ab", True), _chunk(b"cd", False), gone])
    assert not status and got == [_chunk(b"abcd", False), gone]


def test_body_limit_client_gone_mid_body():
    status, got = _asgi([], [_chunk(b"ab", True), {"type": "http.disconnect"}])
    assert not status and not got
