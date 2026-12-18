# SPDX-License-Identifier: MIT
"""Client mode: [serial] mode = "server" — config parsing / round-trip, and
the listen/accept path of SerialConnection (the Amiga dials in with
`amiga-bridge CLIENT <host>:<port>` instead of DevBench connecting out)."""
import asyncio
import textwrap

import pytest

from amiga_devbench.config import (apply_cli_overrides, load_config, save_config)
from amiga_devbench.serial_conn import SerialConnection
from amiga_devbench.state import AmigaState, EventBus

SERVER_TOML = textwrap.dedent("""\
    [serial]
    mode = "server"
    host = "0.0.0.0"
    port = 4567
""")


# ── Config parsing / round-trip ──────────────────────────────────────

def test_config_parses_server_mode(tmp_path):
    """mode = "server" in the flat [serial] section loads as-is."""
    path = tmp_path / "devbench.toml"
    path.write_text(SERVER_TOML)
    cfg = load_config(config_path=str(path), project_root=str(tmp_path))
    assert cfg.serial_mode == "server"
    assert cfg.serial_host == "0.0.0.0"
    assert cfg.serial_port == 4567


def test_profile_can_select_server_mode(tmp_path):
    """A named profile may carry mode = "server" too."""
    path = tmp_path / "devbench.toml"
    path.write_text(textwrap.dedent("""\
        active_profile = "dialin"

        [profiles.dialin]
        mode = "server"
        host = "127.0.0.1"
        port = 9999
    """))
    cfg = load_config(config_path=str(path), project_root=str(tmp_path))
    assert cfg.serial_mode == "server"
    assert cfg.serial_port == 9999


def test_cli_mode_server(tmp_path):
    """--mode server overrides the config file."""
    path = tmp_path / "devbench.toml"
    path.write_text("[serial]\nmode = \"tcp\"\nport = 1234\n")
    cfg = load_config(config_path=str(path), project_root=str(tmp_path))

    from argparse import Namespace
    args = Namespace(config=None, project_root=str(tmp_path), profile=None,
                     mode="server", serial_host=None, serial_port=1234,
                     pty_path="/tmp/amiga-serial", port=3000, deploy_dir=None,
                     log_level="INFO", simulator=False)
    apply_cli_overrides(cfg, args)
    assert cfg.serial_mode == "server"


def test_save_config_roundtrips_server_mode(tmp_path):
    """The web UI's Config -> Save must preserve mode = "server"."""
    path = tmp_path / "devbench.toml"
    path.write_text(SERVER_TOML)
    cfg = load_config(config_path=str(path), project_root=str(tmp_path))
    assert cfg.serial_mode == "server"

    out = save_config(cfg, str(tmp_path / "saved.toml"))
    reloaded = load_config(config_path=out, project_root=str(tmp_path))
    assert reloaded.serial_mode == "server"
    assert reloaded.serial_host == "0.0.0.0"
    assert reloaded.serial_port == 4567


def test_existing_modes_unaffected(tmp_path):
    """pty/tcp configs still parse exactly as before (no regression)."""
    path = tmp_path / "devbench.toml"
    path.write_text("[serial]\nmode = \"tcp\"\nhost = \"1.2.3.4\"\nport = 2345\n")
    cfg = load_config(config_path=str(path), project_root=str(tmp_path))
    assert (cfg.serial_mode, cfg.serial_host, cfg.serial_port) == ("tcp", "1.2.3.4", 2345)

    path.write_text("[serial]\nmode = \"pty\"\npty_path = \"/tmp/x\"\n")
    cfg = load_config(config_path=str(path), project_root=str(tmp_path))
    assert cfg.serial_mode == "pty"
    assert cfg.pty_path == "/tmp/x"


# ── SerialConnection server mode (functional, no emulator) ───────────

def _run(coro):
    """Run a coroutine on a fresh event loop (no pytest-asyncio in deps)."""
    return asyncio.run(coro)


def test_server_mode_accepts_and_processes_bridge_lines():
    """A raw socket client speaking the bridge protocol gets the same
    treatment as in TCP mode: heartbeat, SYSINFO and CLOG land in state."""
    async def scenario():
        state = AmigaState()
        bus = EventBus()
        conn = SerialConnection(state=state, event_bus=bus,
                                host="127.0.0.1", port=0)   # 0 = ephemeral
        conn.set_mode("server")
        await conn.connect()
        assert conn._server is not None, "server mode must be listening"
        # Find the ephemeral port asyncio.start_server actually bound.
        bound_port = conn._server.sockets[0].getsockname()[1]

        reader, writer = await asyncio.open_connection("127.0.0.1", bound_port)
        writer.write(b"HB|1234|100000|200000\n")
        writer.write(b"SYSINFO|100000|200000|500000|1000000|39|107|68020|50|tcp-client\n")
        writer.write(b"CLOG|demo|I|10|hello from client mode\n")
        await writer.drain()

        # Give the read loop a moment to process the lines.
        for _ in range(50):
            if state.last_heartbeat is not None and state.last_bridge_message_at:
                break
            await asyncio.sleep(0.05)

        assert state.connected, "state must report connected once a client dials in"
        assert state.connection_mode == "server"
        assert state.last_heartbeat is not None
        assert state.last_heartbeat["tick"] == 1234
        assert state.last_heartbeat["freeChip"] == 100000
        # CLOG is stored in the log buffer with the client prefix.
        msgs = [m.get("message", "") for m in state.logs]
        assert any("hello from client mode" in m for m in msgs)

        status = conn.get_status()
        assert status["connected"] is True
        assert status["mode"] == "server"
        assert status["listening"] is True
        assert status["port"] == bound_port

        writer.close()
        conn.disconnect()
        assert conn._server is None, "disconnect must stop listening"

    _run(scenario())


def test_server_mode_reconnects_after_drop():
    """Acceptance criterion 3: killing the client connection leaves DevBench
    listening, and a second (re)connect is served — no restart of either
    side. Also pins the one-client policy: a second CONCURRENT connection
    is rejected while the first is still served."""
    async def scenario():
        state = AmigaState()
        bus = EventBus()
        conn = SerialConnection(state=state, event_bus=bus,
                                host="127.0.0.1", port=0)
        conn.set_mode("server")
        await conn.connect()
        bound_port = conn._server.sockets[0].getsockname()[1]

        # First bridge client connects and sends a heartbeat.
        w1, wr1 = await asyncio.open_connection("127.0.0.1", bound_port)
        wr1.write(b"HB|1|10|20\n")
        await wr1.drain()
        for _ in range(50):
            if state.last_heartbeat is not None:
                break
            await asyncio.sleep(0.05)
        assert state.connected

        # A second CONCURRENT client is rejected (first is kept).
        wr2, rw2 = await asyncio.open_connection("127.0.0.1", bound_port)
        for _ in range(50):
            if wr2.at_eof():
                break
            await asyncio.sleep(0.05)
        assert wr2.at_eof(), "second concurrent client must be closed"
        assert state.connected, "first client must stay connected"

        # Now kill the first connection: DevBench must stay LISTENING.
        wr1.close()
        for _ in range(100):
            if not state.connected:
                break
            await asyncio.sleep(0.05)
        assert not state.connected, "state must drop when the client goes away"
        assert conn._server is not None, "listener must survive the drop"

        # The bridge comes back: a fresh connection is served.
        wr3, rw3 = await asyncio.open_connection("127.0.0.1", bound_port)
        rw3.write(b"HB|2|30|40\n")
        await rw3.drain()
        for _ in range(50):
            if state.last_heartbeat and state.last_heartbeat["tick"] == 2:
                break
            await asyncio.sleep(0.05)
        assert state.connected, "reconnected bridge must be accepted"
        assert state.last_heartbeat["tick"] == 2

        rw3.close()
        conn.disconnect()

    _run(scenario())


def test_server_mode_send_raw_goes_to_dialed_in_client():
    """Host -> Amiga direction works over the accepted socket too."""
    async def scenario():
        state = AmigaState()
        bus = EventBus()
        conn = SerialConnection(state=state, event_bus=bus,
                                host="127.0.0.1", port=0)
        conn.set_mode("server")
        await conn.connect()
        bound_port = conn._server.sockets[0].getsockname()[1]

        reader, writer = await asyncio.open_connection("127.0.0.1", bound_port)
        assert conn.connected

        conn.send_raw("GETVAR|demo|score")
        data = await asyncio.wait_for(reader.readline(), timeout=5.0)
        assert data == b"GETVAR|demo|score\n"

        writer.close()
        conn.disconnect()

    _run(scenario())