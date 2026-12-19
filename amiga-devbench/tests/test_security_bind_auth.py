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
