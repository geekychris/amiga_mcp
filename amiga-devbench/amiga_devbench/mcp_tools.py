# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chris Collins <chris@hitorro.com>

"""MCP tool definitions using FastMCP."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

from mcp.server.fastmcp import FastMCP

from .protocol import format_hex_dump, level_name
from .debugger import DebuggerState, annotate_with_symbols
from .disasm import disassemble_hex, format_listing
from .state import AmigaState, EventBus
from .serial_conn import SerialConnection
from .builder import Builder
from .deployer import Deployer, DeployResult
from .scaffolder import create_project
from .screenshot import save_screenshot, parse_palette
from .copper import decode_copper_list, format_copper_list
from .fsuae_rpc import FsuaeRpcClient
from . import file_transfer

logger = logging.getLogger(__name__)

# Module-level holders, set during server init
_conn: SerialConnection | None = None
_state: AmigaState | None = None
_builder: Builder | None = None
_deployer: Deployer | None = None
_event_bus: EventBus | None = None
_dbg_state: DebuggerState | None = None
_fsuae_rpc: FsuaeRpcClient | None = None
_emulator: Any = None  # EmulatorManager | RemoteEmulatorController | None
_config: Any = None  # DevBenchConfig

mcp = FastMCP("amiga-dev")

from .winuae_tools import register_winuae_tools
register_winuae_tools(mcp)


def init_tools(
    conn: SerialConnection,
    state: AmigaState,
    builder: Builder,
    deployer: Deployer,
    event_bus: EventBus,
    fsuae_rpc: FsuaeRpcClient | None = None,
    emulator: Any = None,
    config: Any = None,
) -> None:
    """Initialize module-level references for MCP tools."""
    global _conn, _state, _builder, _deployer, _event_bus, _fsuae_rpc, _emulator, _config
    _conn = conn
    _state = state
    _builder = builder
    _deployer = deployer
    _event_bus = event_bus
    _fsuae_rpc = fsuae_rpc
    _emulator = emulator
    _config = config


def _require_connected() -> tuple[SerialConnection, AmigaState, EventBus]:
    assert _conn is not None and _state is not None and _event_bus is not None
    if not _conn.connected:
        raise RuntimeError("Not connected to Amiga")
    return _conn, _state, _event_bus


# Sentinel echoed by the daemon after an async SCRIPT completes; must match
# SCRIPT_SENTINEL in amiga-bridge/src/protocol_handler.c.
SCRIPT_SENTINEL = "###ABDONE###"


def _bridge_no_response(cmd_name: str) -> str:
    """Build an accurate error when a command got no reply, distinguishing a
    dropped connection / busy-or-hung bridge from a genuinely unsupported
    command (the old code always blamed 'unsupported', which misled users)."""
    if _conn is None or not _conn.connected:
        return (f"ERROR: lost connection to the Amiga bridge — '{cmd_name}' could "
                f"not be delivered. Reconnect and retry (this is a connection "
                f"failure, not an unsupported command).")
    return (f"ERROR: the Amiga bridge did not respond to '{cmd_name}' within the "
            f"timeout. It is reachable but not answering — most likely busy "
            f"running a long command or wedged. This is a communication timeout, "
            f"NOT an unsupported command.")


async def _read_amiga_file_text(conn, bus, path: str, max_bytes: int = 65536,
                                per_chunk_timeout: float = 4.0) -> str | None:
    """Read an Amiga file via the READFILE protocol and return its text.

    Returns None if the bridge errors or stops responding (so callers can tell
    'file not ready / unreachable' from 'empty file'). Decodes latin-1 so raw
    bytes never raise.
    """
    # The daemon caps a chunk so its hex fits one BRIDGE_MAX_LINE (8192):
    # (8192 - len(path) - 40) / 2, about 4070 bytes, so it never returns 4096
    # and a request for 4096 always looked like EOF after the first chunk:
    # SCRIPT output over ~4 KB lost its sentinel and read as "[RUNNING]".
    # Ask for a size every chunk can hold, so only a real EOF reads short.
    chunk_size = 2048
    collected = bytearray()
    offset = 0
    while offset < max_bytes:
        async with bus.subscribe("file", "err") as queue:
            conn.send({"type": "READFILE", "path": path, "offset": offset, "size": chunk_size})
            got = None
            deadline = asyncio.get_event_loop().time() + per_chunk_timeout
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    break
                try:
                    evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                if evt == "err":
                    return None
                if evt == "file" and data.get("path") == path:
                    got = data
                    break
        if got is None:
            return None
        hexd = got.get("hexData", "")
        if not hexd:
            break  # EOF
        chunk = bytes.fromhex(hexd)
        collected.extend(chunk)
        offset += len(chunk)
        if len(chunk) < chunk_size:
            break  # short read => EOF
    return collected.decode("latin-1", errors="replace")


async def script_execute(conn, bus, script_line: str, timeout: float = 120.0):
    """Launch an AmigaDOS SCRIPT and wait for it to finish without blocking the
    bridge. Shared by every SCRIPT caller (MCP tool + web endpoints).

    v1.14+ daemons run the script asynchronously and reply 'ASYNC|<capfile>';
    we poll that file for the completion sentinel. Pre-v1.14 daemons reply with
    the output directly. Returns (status, output):
      'ok'           -> output is the command's output
      'running'      -> still running after `timeout`; output is partial
      'timeout'      -> no launch acknowledgement (bridge busy/unreachable)
      'disconnected' -> connection lost
      'error'        -> output is the error message
    """
    cmd_id = int(time.time() * 1000) % 100000
    ack = None
    async with bus.subscribe("cmd", "err") as queue:
        conn.send({"type": "SCRIPT", "id": cmd_id, "script": script_line})
        deadline = asyncio.get_event_loop().time() + 10.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            if evt == "err":
                return "error", data.get("message", "Error")
            if evt == "cmd" and data.get("id") == cmd_id:
                ack = data
                break
    if ack is None:
        return ("disconnected" if not conn.connected else "timeout"), ""

    resp = ack.get("data", "")
    if not resp.startswith("ASYNC|"):
        return "ok", resp.replace(";", "\n")           # legacy synchronous daemon

    outfile = resp[len("ASYNC|"):].strip()
    deadline = asyncio.get_event_loop().time() + timeout
    last = ""
    while asyncio.get_event_loop().time() < deadline:
        text = await _read_amiga_file_text(conn, bus, outfile)
        if text is not None:
            last = text
            if SCRIPT_SENTINEL in text:
                conn.send({"type": "DELETEFILE", "path": outfile})   # best-effort cleanup
                return "ok", text.split(SCRIPT_SENTINEL)[0].rstrip()
        elif not conn.connected:
            return "disconnected", ""
        await asyncio.sleep(0.4)
    return "running", (last.split(SCRIPT_SENTINEL)[0].rstrip() if last else "")


async def _send_await(conn, bus, msg, target: str, predicate, timeout: float):
    """Send `msg` and wait for the first `target` event matching `predicate`,
    OR an `err` event (the bridge replies ERR instantly for a missing path /
    unreadable object). Returns ('ok', data) / ('err', data) / ('noresp', None).

    Subscribing to both at once is the point: the old code waited only for the
    success event, so the instant ERR was dropped and the call sat until the
    timeout — then blamed a "busy/wedged" bridge for a plain "not found" (BUG A).
    """
    async with bus.subscribe(target, "err") as queue:
        conn.send(msg)
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return "noresp", None
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                return "noresp", None
            if evt == "err":
                return "err", data
            if evt == target and (predicate is None or predicate(data)):
                return "ok", data


async def list_dir_all(conn, bus, path: str, timeout: float = 5.0):
    """List a whole directory, paging until every entry is received.

    The daemon serializes one BRIDGE_MAX_LINE page per LISTDIR and reports the
    TRUE total count, so we page (offset = entries so far) until we have them
    all — fixes the old silent truncation of large dirs (BUG1). Returns the
    entry list, a str error message (path not found / unreadable, BUG A), or
    None if the bridge never answered at all.
    """
    entries: list = []
    offset = 0
    while True:
        kind, msg = await _send_await(
            conn, bus, {"type": "LISTDIR", "path": path, "offset": offset},
            "dir", lambda d: d.get("path") == path, timeout)
        if kind == "err":
            return f"Not found or unreadable: {path}"
        if kind != "ok":
            return entries if entries else None
        page = msg.get("entries", [])
        total = msg.get("count", len(page))
        entries.extend(page)
        offset = len(entries)
        # stop at completion, empty page (can't progress), or a sanity cap
        if not page or offset >= total or offset > 100000:
            break
    return entries


# ─── Build Tools ───

@mcp.tool()
async def amiga_build(project: str | None = None) -> str:
    """Build an Amiga project using Docker cross-compiler. Omit project to build all."""
    assert _builder is not None
    result = await _builder.build(project)
    parts = [f"Build {'SUCCEEDED' if result.success else 'FAILED'} ({result.duration}ms)"]
    if result.output:
        parts.append(f"\n--- Output ---\n{result.output}")
    if result.errors:
        parts.append(f"\n--- Errors ---\n{result.errors}")
    return "".join(parts)


@mcp.tool()
async def amiga_clean(project: str | None = None) -> str:
    """Clean build artifacts for a project."""
    assert _builder is not None
    result = await _builder.clean(project)
    return f"Clean {'done' if result.success else 'failed'}: {result.errors or 'OK'}"


# ─── Connection Tools ───

@mcp.tool()
async def amiga_connect(
    mode: str | None = None,
    host: str | None = None,
    port: int | None = None,
    pty_path: str | None = None,
) -> str:
    """Connect to the Amiga emulator. Uses TCP mode by default. Set mode='pty' for FS-UAE PTY serial, or mode='server' for client mode (DevBench listens, the Amiga dials in with `amiga-bridge CLIENT <host>:<port>`)."""
    assert _conn is not None
    try:
        if _conn.connected:
            _conn.disconnect()

        conn_mode = mode or _conn.mode

        if conn_mode == "tcp":
            h = host or "127.0.0.1"
            p = port or 1234
            _conn.set_target(h, p)
            await _conn.connect()
            return f"Connected via TCP to {h}:{p}"
        elif conn_mode == "server":
            h = host or "0.0.0.0"
            p = port or 1234
            _conn.set_mode("server", host=h, port=p)
            await _conn.connect()
            return (f"Listening for bridge client on {h}:{p} (server mode); "
                    f"run 'amiga-bridge CLIENT {h}:{p}' on the Amiga")
        else:
            pp = pty_path or "/tmp/amiga-serial"
            _conn.set_mode("pty", pty_path=pp)
            await _conn.connect()
            return f"Connected via PTY at {pp}. Configure FS-UAE serial_port={pp}"
    except Exception as e:
        return f"Connection failed: {e}"


@mcp.tool()
async def amiga_disconnect() -> str:
    """Disconnect from Amiga serial port."""
    assert _conn is not None
    _conn.disconnect()
    return "Disconnected"


# ─── Ping / Status ───

@mcp.tool()
async def amiga_ping() -> str:
    """Ping the Amiga to get status/heartbeat."""
    conn, state, bus = _require_connected()
    conn.send({"type": "PING"})
    msg = await bus.wait_for("pong", timeout=5.0)
    if msg:
        return (
            f"Amiga alive - clients: {msg.get('clientCount', '?')}, "
            f"chip: {msg.get('freeChip', '?')} bytes, fast: {msg.get('freeFast', '?')} bytes"
        )
    return "No response from Amiga (timeout)"


# ─── Log Tools ───

@mcp.tool()
async def amiga_log(count: int = 50, level: str | None = None) -> str:
    """Get recent log messages from buffer."""
    assert _state is not None
    logs = _state.get_recent_logs(count, level)
    if not logs:
        return "No log messages"
    return "\n".join(
        f"[{level_name(l['level'])}] tick={l.get('tick', '')} {l['message']}"
        for l in logs
    )


@mcp.tool()
async def amiga_watch_logs(duration_ms: int = 30000, level: str | None = None) -> str:
    """Stream Amiga logs in real-time. Returns after duration_ms (default 30s)."""
    conn, state, bus = _require_connected()
    level_filter = level.upper()[0] if level else None
    count = 0

    async with bus.subscribe("log") as queue:
        deadline = asyncio.get_event_loop().time() + duration_ms / 1000
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if level_filter and data.get("level") != level_filter:
                    continue
                count += 1
            except asyncio.TimeoutError:
                break

    return f"Log watch ended. {count} messages received in {duration_ms / 1000}s."


@mcp.tool()
async def amiga_watch_status(duration_ms: int = 30000) -> str:
    """Stream heartbeats and variable changes in real-time."""
    conn, state, bus = _require_connected()
    hb_count = 0
    var_count = 0

    async with bus.subscribe("heartbeat", "var") as queue:
        deadline = asyncio.get_event_loop().time() + duration_ms / 1000
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "heartbeat":
                    hb_count += 1
                elif evt == "var":
                    var_count += 1
            except asyncio.TimeoutError:
                break

    return (
        f"Status watch ended. {hb_count} heartbeats, "
        f"{var_count} variable updates in {duration_ms / 1000}s."
    )


# ─── Memory Inspection ───

@mcp.tool()
async def amiga_inspect_memory(address: str, size: int) -> str:
    """Request a memory dump from the Amiga."""
    conn, state, bus = _require_connected()
    expected = min(size, 4096)
    chunks: list[dict] = []

    async with bus.subscribe("mem", "err") as queue:
        conn.send({"type": "INSPECT", "address": address, "size": expected})
        deadline = asyncio.get_event_loop().time() + 15.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "INSPECT" in data.get("context", ""):
                    return data.get("message") or "Address not accessible"
                if evt == "mem":
                    chunks.append(data)
                    received = sum(c["size"] for c in chunks)
                    if received >= expected:
                        break
            except asyncio.TimeoutError:
                break

    if chunks:
        all_hex = "".join(c["hexData"] for c in chunks)
        result = format_hex_dump(address, all_hex)
        received = sum(c["size"] for c in chunks)
        if received < expected:
            result += "\n(partial - timed out)"
        return result
    return "Timed out waiting for memory dump"


# ─── Variable Tools ───

@mcp.tool()
async def amiga_get_var(name: str) -> str:
    """Get current value of a registered variable on the Amiga."""
    conn, state, bus = _require_connected()
    conn.send({"type": "GETVAR", "name": name})

    msg = await bus.wait_for(
        "var", timeout=5.0,
        predicate=lambda d: d.get("name") == name,
    )
    if msg:
        return f"{name} ({msg.get('varType', '?')}) = {msg.get('value', '?')}"

    # Check cache
    cached = state.vars.get(name)
    if cached:
        return f"{name} ({cached.get('varType', '?')}) = {cached.get('value', '?')} (cached)"
    return f"Variable '{name}' not found or timed out"


@mcp.tool()
async def amiga_set_var(name: str, value: str) -> str:
    """Set the value of a registered variable on the Amiga."""
    conn, state, bus = _require_connected()
    conn.send({"type": "SETVAR", "name": name, "value": value})
    return f"Set {name} = {value}"


# ─── Exec ───

@mcp.tool()
async def amiga_exec(command: str) -> str:
    """Send a custom command to the running Amiga app."""
    conn, state, bus = _require_connected()
    cmd_id = int(time.time() * 1000) % 100000

    async with bus.subscribe("cmd") as queue:
        conn.send({"type": "EXEC", "id": cmd_id, "expression": command})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if data.get("id") == cmd_id:
                    return f"[{data['status']}] {data['data']}"
            except asyncio.TimeoutError:
                break

    return _bridge_no_response("exec")


# ─── System Info Tools ───

@mcp.tool()
async def amiga_list_clients() -> str:
    """List connected Amiga debug clients."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LISTCLIENTS"})
    msg = await bus.wait_for("clients", timeout=5.0)
    if msg:
        names = msg.get("names", [])
        return f"Clients ({len(names)}): {', '.join(names) if names else 'none'}"
    return _bridge_no_response("LISTCLIENTS")


@mcp.tool()
async def amiga_list_tasks() -> str:
    """List running tasks on the Amiga."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LISTTASKS"})
    msg = await bus.wait_for("tasks", timeout=5.0)
    if msg:
        tasks = msg.get("tasks", [])
        if not tasks:
            return "No tasks found"
        lines = [f"Tasks ({len(tasks)}):"]
        for t in tasks:
            lines.append(
                f"  {t.get('name', '?'):30s} pri={t.get('priority', '?'):3} "
                f"state={t.get('state', '?'):10s} stack={t.get('stackSize', '?')}"
            )
        return "\n".join(lines)
    return _bridge_no_response("LISTTASKS")


@mcp.tool()
async def amiga_list_libs() -> str:
    """List loaded libraries on the Amiga."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LISTLIBS"})
    msg = await bus.wait_for("libs", timeout=5.0)
    if msg:
        libs = msg.get("libs", [])
        if not libs:
            return "No libraries found"
        lines = [f"Libraries ({len(libs)}):"]
        for lib in libs:
            lines.append(f"  {lib.get('name', '?'):30s} v{lib.get('version', '?')}.{lib.get('revision', '?')}")
        return "\n".join(lines)
    return _bridge_no_response("LISTLIBS")


@mcp.tool()
async def amiga_lib_info(name: str) -> str:
    """Get detailed information about a specific Amiga library (version, openCnt, base address, etc)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LIBINFO", "name": name})
    async with bus.subscribe("libinfo", "err") as q:
        try:
            evt, data = await asyncio.wait_for(q.get(), timeout=5.0)
            if evt == "err" and data.get("context") == "LIBINFO":
                return f"Error: {data.get('message', 'Unknown')}"
            if evt == "libinfo":
                lines = [
                    f"Library: {data.get('name', '?')}",
                    f"  Version:   {data.get('version', '?')}.{data.get('revision', '?')}",
                    f"  Open count: {data.get('openCnt', '?')}",
                    f"  Flags:     0x{data.get('flags', 0):02x}",
                    f"  Neg size:  {data.get('negSize', '?')} bytes (jump table)",
                    f"  Pos size:  {data.get('posSize', '?')} bytes (data)",
                    f"  Base addr: 0x{data.get('baseAddr', '?')}",
                    f"  ID string: {data.get('idString', 'n/a')}",
                ]
                return "\n".join(lines)
        except asyncio.TimeoutError:
            pass
    return _bridge_no_response("get_var")


@mcp.tool()
async def amiga_dev_info(name: str) -> str:
    """Get detailed information about a specific Amiga device (version, openCnt, base address, etc)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "DEVINFO", "name": name})
    async with bus.subscribe("devinfo", "err") as q:
        try:
            evt, data = await asyncio.wait_for(q.get(), timeout=5.0)
            if evt == "err" and data.get("context") == "DEVINFO":
                return f"Error: {data.get('message', 'Unknown')}"
            if evt == "devinfo":
                lines = [
                    f"Device: {data.get('name', '?')}",
                    f"  Version:   {data.get('version', '?')}.{data.get('revision', '?')}",
                    f"  Open count: {data.get('openCnt', '?')}",
                    f"  Flags:     0x{data.get('flags', 0):02x}",
                    f"  Neg size:  {data.get('negSize', '?')} bytes (jump table)",
                    f"  Pos size:  {data.get('posSize', '?')} bytes (data)",
                    f"  Base addr: 0x{data.get('baseAddr', '?')}",
                    f"  ID string: {data.get('idString', 'n/a')}",
                ]
                return "\n".join(lines)
        except asyncio.TimeoutError:
            pass
    return _bridge_no_response("set_var")


# ─── File System Tools ───

@mcp.tool()
async def amiga_list_dir(path: str = "SYS:") -> str:
    """List directory contents on the Amiga."""
    conn, state, bus = _require_connected()
    entries = await list_dir_all(conn, bus, path)
    if entries is None:
        return _bridge_no_response("LISTDIR")
    if isinstance(entries, str):
        return entries          # not found / unreadable (BUG A)
    if not entries:
        return f"Empty directory: {path}"
    lines = [f"Directory: {path} ({len(entries)} entries)"]
    for e in entries:
        kind = "DIR " if e.get("type") == "dir" else "FILE"
        size = f"{e.get('size', 0):>8}" if e.get("type") != "dir" else "       -"
        lines.append(f"  {kind} {e.get('name', '?'):30s} {size}  {e.get('date', '')}")
    return "\n".join(lines)


@mcp.tool()
async def amiga_read_file(path: str, offset: int = 0, size: int = 4096) -> str:
    """Read a file from the Amiga filesystem."""
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "READFILE", "path": path, "offset": offset, "size": size},
        "file", lambda d: d.get("path") == path, 5.0)
    if kind == "err":
        return f"Not found or unreadable: {path}"      # BUG A: distinct, instant
    if kind == "ok":
        hex_data = msg.get("hexData", "")
        if hex_data:
            return format_hex_dump(f"{offset:08x}", hex_data)
        return f"File is empty or could not be read: {path}"
    return _bridge_no_response("READFILE")


@mcp.tool()
async def amiga_write_file(path: str, offset: int, hex_data: str) -> str:
    """Write data to a file on the Amiga filesystem (hex-encoded)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "WRITEFILE", "path": path, "offset": offset, "hexData": hex_data})
    return f"Write command sent: {path} at offset {offset}, {len(hex_data) // 2} bytes"


# ─── Process Tools ───

@mcp.tool()
async def amiga_launch(command: str) -> str:
    """Launch a program on the Amiga."""
    conn, state, bus = _require_connected()
    cmd_id = int(time.time() * 1000) % 100000
    conn.send({"type": "LAUNCH", "id": cmd_id, "command": command})

    msg = await bus.wait_for(
        "cmd", timeout=5.0,
        predicate=lambda d: d.get("id") == cmd_id,
    )
    if msg:
        return f"[{msg['status']}] {msg.get('data', '')}"
    return _bridge_no_response("launch")


@mcp.tool()
async def amiga_dos_command(command: str, timeout: float = 30.0) -> str:
    """Execute an AmigaDOS command and return its captured output.

    Runs via the async SCRIPT path: the bridge executes the command with
    stdin=NIL: (a child that waits on input can't wedge the bridge, BUG E) and
    captures stdout/stderr to a temp file we read back (BUG B). The command runs
    async on the bridge, so a long one doesn't block other requests (BUG D).
    """
    conn, state, bus = _require_connected()
    status, output = await script_execute(conn, bus, command, timeout=timeout)
    if status == "ok":
        return output if output.strip() else "[OK] (no output)"
    if status == "running":
        return (f"[RUNNING] still going after {timeout:.0f}s — partial output:\n{output}"
                if output.strip() else
                f"[RUNNING] still going after {timeout:.0f}s (no output yet)")
    if status == "error":
        return f"[ERR] {output}"
    return _bridge_no_response("dos_command")


# ─── Hook Tools ───

@mcp.tool()
async def amiga_list_hooks(client: str = "") -> str:
    """List hooks registered by Amiga debug clients."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LISTHOOKS", "client": client})
    msg = await bus.wait_for("hooks", timeout=5.0)
    if msg:
        hooks = msg.get("hooks", [])
        if not hooks:
            return f"No hooks registered{f' for {client}' if client else ''}"
        lines = [f"Hooks for {msg.get('client', 'all')}:"]
        for h in hooks:
            lines.append(f"  {h['name']}: {h.get('description', '')}")
        return "\n".join(lines)
    return "No response"


@mcp.tool()
async def amiga_call_hook(client: str, hook: str, args: str = "") -> str:
    """Call a named hook on an Amiga client. Returns the hook's result."""
    conn, state, bus = _require_connected()
    cmd_id = int(time.time() * 1000) % 100000
    async with bus.subscribe("cmd") as queue:
        conn.send({"type": "CALLHOOK", "id": cmd_id, "client": client,
                    "hook": hook, "args": args})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if data.get("id") == cmd_id:
                    result = data.get("data", "")
                    # Unescape newlines and pipes from serial protocol
                    result = result.replace("\\n", "\n").replace("\\|", "|")
                    return f"[{data['status']}] {result}"
            except asyncio.TimeoutError:
                break
    return "Hook call timed out"


# ─── Memory Region Tools ───

@mcp.tool()
async def amiga_list_memregions(client: str = "") -> str:
    """List memory regions registered by Amiga debug clients."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LISTMEMREGS", "client": client})
    msg = await bus.wait_for("memregs", timeout=5.0)
    if msg:
        memregs = msg.get("memregs", [])
        if not memregs:
            return f"No memory regions registered{f' for {client}' if client else ''}"
        lines = [f"Memory regions for {msg.get('client', 'all')}:"]
        for m in memregs:
            lines.append(
                f"  {m['name']}: 0x{m['address']} ({m['size']} bytes) - {m.get('description', '')}"
            )
        return "\n".join(lines)
    return "No response"


@mcp.tool()
async def amiga_read_memregion(client: str, region: str) -> str:
    """Read data from a named memory region registered by a client."""
    conn, state, bus = _require_connected()
    chunks: list[dict] = []

    async with bus.subscribe("mem", "err") as queue:
        conn.send({"type": "READMEMREG", "client": client, "region": region})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err":
                    return f"Error: {data.get('message', 'Unknown error')}"
                chunks.append(data)
                break
            except asyncio.TimeoutError:
                break

    if chunks:
        all_hex = "".join(c["hexData"] for c in chunks)
        return format_hex_dump(chunks[0]["address"], all_hex)
    return "Timed out waiting for memory region data"


# ─── Client Info Tools ───

@mcp.tool()
async def amiga_client_info(client: str) -> str:
    """Get detailed info about a connected Amiga client (vars, hooks, memory regions)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "CLIENTINFO", "client": client})
    msg = await bus.wait_for("cinfo", timeout=5.0)
    if msg:
        lines = [f"Client: {msg.get('client', '?')} (id={msg.get('id', '?')}, msgs={msg.get('msgCount', 0)})"]
        if msg.get("vars"):
            lines.append(f"  Variables: {', '.join(msg['vars'])}")
        if msg.get("hooks"):
            lines.append(f"  Hooks: {', '.join(msg['hooks'])}")
        if msg.get("memregs"):
            lines.append(f"  Memory regions: {', '.join(msg['memregs'])}")
        return "\n".join(lines)
    return f"Client '{client}' not found or no response"


@mcp.tool()
async def amiga_kill_task(name: str) -> str:
    """Send SIGBREAKF_CTRL_C to any task by name — a thin wrapper on the bridge's
    BREAK verb + Signal(task, SIGBREAKF_CTRL_C). Works for any Amiga task (not
    just registered bridge clients). The task must be honouring CTRL_C in its
    event/wait loop for the kill to take effect; well-behaved AmigaDOS commands
    will terminate, hung native code may not.

    Common names to try:
      • For a `run` foo.exe launch: the executable's file name (e.g. "python-os4",
        "DH1:python-os4") — CLI processes typically inherit their command name.
      • For a bridge client: the name passed to ab_init().
    """
    conn, state, bus = _require_connected()
    async with bus.subscribe("ok", "err") as queue:
        conn.send({"type": "BREAK", "name": name})
        deadline = asyncio.get_event_loop().time() + 3.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                ctx = data.get("context", "")
                if "BREAK" in ctx or "Task" in ctx:
                    status = "ok" if evt == "ok" else "error"
                    return f"[{status}] {data.get('message', name)}"
            except asyncio.TimeoutError:
                break
    return f"BREAK sent to {name} (no confirmation)"


@mcp.tool()
async def amiga_stop_client(name: str, signal: str = "CTRLC") -> str:
    """Stop a running Amiga client process. Signal can be CTRLC (default), CTRLD, CTRLE, or CTRLF."""
    conn, state, bus = _require_connected()
    async with bus.subscribe("ok", "err") as queue:
        conn.send({"type": "STOP", "name": name, "signal": signal})
        deadline = asyncio.get_event_loop().time() + 3.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                ctx = data.get("context", "")
                if "STOP" in ctx or "Client" in ctx:
                    status = "ok" if evt == "ok" else "error"
                    return f"[{status}] {data.get('message', name)}"
            except asyncio.TimeoutError:
                break
    return f"Stop command sent to {name} (no confirmation)"


# ─── Script Execution ───

@mcp.tool()
async def amiga_run_script(script: str, timeout: float = 120.0) -> str:
    """Write and execute an AmigaDOS script on the Amiga. Use newlines to separate commands.

    The script runs ASYNCHRONOUSLY on the Amiga (so the bridge stays responsive
    even for slow or hung commands); its output is captured to a temp file which
    is polled until the command finishes. `timeout` bounds how long to wait for
    completion before returning with partial output.
    """
    conn, state, bus = _require_connected()
    script_line = script.replace("\n", ";")

    status, output = await script_execute(conn, bus, script_line, timeout=timeout)
    if status == "ok":
        return f"[OK]\n{output}" if output else "[OK] (no output)"
    if status == "running":
        return (f"[STILL RUNNING] Command did not finish within {timeout:.0f}s, but "
                f"the bridge stayed responsive.\nPartial output:\n{output or '(none yet)'}")
    if status == "error":
        return f"ERROR: the Amiga reported: {output}"
    # 'timeout' or 'disconnected'
    return _bridge_no_response("run_script")


# ─── Memory Write Tool ───

@mcp.tool()
async def amiga_write_memory(address: str, hex_data: str) -> str:
    """Write hex data to a memory address on the Amiga. Use with caution - no memory protection!"""
    conn, state, bus = _require_connected()
    async with bus.subscribe("ok", "err") as queue:
        conn.send({"type": "WRITEMEM", "address": address, "hexData": hex_data})
        deadline = asyncio.get_event_loop().time() + 3.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if "WRITEMEM" in data.get("context", ""):
                    if evt == "ok":
                        return f"Wrote {len(hex_data) // 2} bytes to 0x{address}"
                    return f"Error: {data.get('message', 'Write failed')}"
            except asyncio.TimeoutError:
                break
    return "Write command sent (no confirmation)"


# ─── Deploy Tools ───

@mcp.tool()
async def amiga_deploy(project: str | None = None) -> str:
    """Deploy built binaries. Uses the AmiKit shared folder when configured;
    otherwise transparently falls back to streaming over the bridge (works for
    remote emulators and real Amigas without a shared folder)."""
    assert _deployer is not None
    result = await _deployer.deploy_smart(project, conn=_conn, bus=_event_bus)
    parts = [result.message]
    if result.files:
        parts.append("Files: " + ", ".join(result.files))
    return "\n".join(parts)


@mcp.tool()
async def amiga_build_deploy_run(project: str, command: str | None = None) -> str:
    """Build a project, deploy it, and optionally launch it on the Amiga."""
    assert _builder is not None and _deployer is not None

    # Build
    build_result = await _builder.build(project)
    if not build_result.success:
        return f"Build FAILED ({build_result.duration}ms)\n{build_result.errors}"

    # Deploy (auto shared-folder or bridge)
    deploy_result = await _deployer.deploy_smart(project, conn=_conn, bus=_event_bus)
    if not deploy_result.success:
        return f"Build OK but deploy failed: {deploy_result.message}"

    result = (
        f"Build SUCCEEDED ({build_result.duration}ms)\n"
        f"Deploy: {deploy_result.message}"
    )

    # Optionally launch
    if command and _conn and _conn.connected:
        assert _event_bus is not None
        cmd_id = int(time.time() * 1000) % 100000
        _conn.send({"type": "LAUNCH", "id": cmd_id, "command": command})
        msg = await _event_bus.wait_for(
            "proc", timeout=5.0,
            predicate=lambda d: d.get("id") == cmd_id,
        )
        if msg:
            result += f"\nLaunch: [{msg['status']}] {msg.get('output', '')}"
        else:
            result += f"\nLaunch command sent: {command}"

    return result


@mcp.tool()
async def amiga_winuae_debug_run(project: str, stop_at: str = "main", command: str | None = None,
                                 launch: str = "bridge", build: bool = True, timeout: float = 30) -> dict:
    """Debug a project under WinUAE from its start: build and deploy it (unless
    build=false), stop a running instance, arm WinUAE's process break for the
    program's name, launch it in the guest and stop at its first instruction
    (stop_at="entry") or at a function of it (default main). Returns the PC and
    its source line; the CPU stays paused for the other amiga_winuae_* tools.
    launch="bridge" runs command (default: the program in the guest's deploy
    folder, see amiga_deploy_dir) through the guest bridge; launch="none" waits for you to start it, for example with
    amiga_winuae_input or from Workbench. Source lines need a -g build."""
    from .guest_paths import launch_command
    from .winuae_run import debug_run, program_name
    from .winuae_tools import call
    command = command or launch_command(_config, program_name(project), "DH2:Dev")
    return await debug_run(call, project, builder=_builder, deployer=_deployer, conn=_conn, bus=_event_bus,
                           command=command, stop_at=stop_at, launch=launch, build=build, timeout=timeout)


@mcp.tool()
async def amiga_run(project: str, command: str | None = None) -> str:
    """Build, deploy, stop previous instance, and launch an Amiga program. One-shot development cycle."""
    assert _builder is not None and _deployer is not None

    steps: list[str] = []
    binary_name = project.rstrip("/").split("/")[-1]
    from .guest_paths import launch_command as guest_command
    launch_command = command or guest_command(_config, binary_name, "Dropbox:Dev")

    # 1. Build
    build_result = await _builder.build(project)
    steps.append(f"Build: {'OK' if build_result.success else 'FAILED'} ({build_result.duration}ms)")
    if not build_result.success:
        if build_result.errors:
            steps.append(f"Errors:\n{build_result.errors}")
        return "\n".join(steps)

    # 2. Deploy (auto shared-folder or bridge)
    deploy_result = await _deployer.deploy_smart(project, conn=_conn, bus=_event_bus)
    steps.append(f"Deploy: {'OK' if deploy_result.success else 'FAILED'} - {deploy_result.message}")
    if not deploy_result.success:
        return "\n".join(steps)

    # 3. Stop existing client (if connected)
    if _conn and _conn.connected:
        assert _event_bus is not None
        try:
            async with _event_bus.subscribe("ok", "err") as queue:
                _conn.send({"type": "STOP", "name": binary_name})
                deadline = asyncio.get_event_loop().time() + 2.0
                while True:
                    remaining = deadline - asyncio.get_event_loop().time()
                    if remaining <= 0:
                        break
                    try:
                        evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                        ctx = data.get("context", "")
                        if "STOP" in ctx or "Client" in ctx:
                            msg_text = data.get("message", binary_name)
                            steps.append(f"Stop: [{evt}] {msg_text}")
                            break
                    except asyncio.TimeoutError:
                        break
                else:
                    steps.append(f"Stop: sent (no confirmation)")
        except Exception:
            steps.append(f"Stop: skipped (send failed)")

        # Brief pause to let the old process clean up
        await asyncio.sleep(0.3)

        # 4. Launch
        cmd_id = int(time.time() * 1000) % 100000
        try:
            _conn.send({"type": "LAUNCH", "id": cmd_id, "command": launch_command})
            msg = await _event_bus.wait_for(
                "cmd", timeout=5.0,
                predicate=lambda d: d.get("id") == cmd_id,
            )
            if msg:
                steps.append(f"Launch: [{msg['status']}] {msg.get('data', '')}")
            else:
                steps.append(f"Launch: sent {launch_command} (no response)")
        except Exception as e:
            steps.append(f"Launch: failed ({e})")

        # 5. Wait for client to appear
        client_connected = False
        for attempt in range(6):
            await asyncio.sleep(0.5)
            try:
                _conn.send({"type": "LISTCLIENTS"})
                clients_msg = await _event_bus.wait_for("clients", timeout=1.0)
                if clients_msg:
                    names = clients_msg.get("names", [])
                    if binary_name in names:
                        client_connected = True
                        break
            except Exception:
                pass
        steps.append(f"Client: {'connected' if client_connected else 'not detected (timeout)'}")
    else:
        steps.append("Stop: skipped (not connected to Amiga)")
        steps.append("Launch: skipped (not connected to Amiga)")
        steps.append("Client: skipped (not connected to Amiga)")

    return "\n".join(steps)


# ─── Project Scaffolding ───

@mcp.tool()
async def amiga_create_project(name: str, template: str = "window") -> str:
    """Create a new Amiga project with boilerplate code. Templates: window, screen, headless."""
    assert _builder is not None
    project_root = _builder._root
    return create_project(project_root, name, template)


# ─── Disassembly Tool ───

@mcp.tool()
async def amiga_disassemble(address: str, count: int = 20) -> str:
    """Disassemble 68k machine code at a memory address on the Amiga.
    Returns an assembly listing with addresses, hex bytes, and mnemonics.
    Annotates JSR/JMP through A6 with exec.library, dos.library, intuition.library,
    and graphics.library LVO names when recognized."""
    conn, state, bus = _require_connected()

    # Read enough bytes: max 68k instruction is 10 bytes, plus we want some margin
    read_size = min(count * 10, 4096)
    addr_int = int(address, 16) if isinstance(address, str) else address
    addr_hex = f"{addr_int:08X}"

    chunks: list[dict] = []
    async with bus.subscribe("mem", "err") as queue:
        conn.send({"type": "INSPECT", "address": addr_hex, "size": read_size})
        deadline = asyncio.get_event_loop().time() + 15.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "INSPECT" in data.get("context", ""):
                    return f"Cannot read memory at ${addr_hex}: {data.get('message', 'not accessible')}"
                if evt == "mem":
                    chunks.append(data)
                    received = sum(c["size"] for c in chunks)
                    if received >= read_size:
                        break
            except asyncio.TimeoutError:
                break

    if not chunks:
        return f"Timed out reading memory at ${addr_hex}"

    hex_data = "".join(c["hexData"] for c in chunks)
    instructions = disassemble_hex(hex_data, addr_int, count)
    if not instructions:
        return f"No instructions decoded at ${addr_hex}"

    # Use symbol annotations if any tables are loaded
    from . import symbols
    project = None
    for name, table in symbols.get_all_tables().items():
        if table.lookup_address(addr_int):
            project = name
            break
    return format_listing(instructions, project=project)


# ─── Screenshot Tool ───

@mcp.tool()
async def amiga_screenshot(window: str = "") -> str:
    """Capture a screenshot of the Amiga screen or a specific window. Returns the image file path."""
    conn, state, bus = _require_connected()

    scrinfo_msg = None
    scrdata_msgs: list[dict] = []
    scrrgb_msgs: list[dict] = []
    scrrle_msgs: list[dict] = []
    expected_total = 0

    async with bus.subscribe("scrinfo", "scrdata", "scrrgb", "scrrle", "err") as queue:
        if window:
            conn.send({"type": "SCREENSHOT", "window": window})
        else:
            conn.send({"type": "SCREENSHOT"})

        # Idle timeout, not a fixed total: a full 1280x1024 screen over 115200
        # serial streams for minutes (one row at a time), so a hard deadline
        # would truncate it. Instead keep collecting as long as rows keep
        # arriving and give up only after IDLE seconds of silence, with a long
        # absolute cap as a backstop.
        IDLE = 20.0
        hard_cap = asyncio.get_event_loop().time() + 600.0
        deadline = asyncio.get_event_loop().time() + IDLE
        while True:
            now = asyncio.get_event_loop().time()
            remaining = deadline - now
            if remaining <= 0 or now > hard_cap:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                deadline = asyncio.get_event_loop().time() + IDLE   # got data: extend
                if evt == "err" and "SCREENSHOT" in data.get("context", ""):
                    return f"Screenshot failed: {data.get('message', 'unknown error')}"
                if evt == "scrinfo":
                    scrinfo_msg = data
                    expected_total = data["height"] * data["depth"]
                elif evt == "scrrle":
                    # RLE-compressed row (true-colour or chunky): one per row.
                    scrrle_msgs.append(data)
                    if scrinfo_msg and len(scrrle_msgs) >= scrinfo_msg["height"]:
                        break
                elif evt == "scrrgb":
                    # True-colour (RTG): one RGB row per line.
                    scrrgb_msgs.append(data)
                    if scrinfo_msg and len(scrrgb_msgs) >= scrinfo_msg["height"]:
                        break
                elif evt == "scrdata":
                    scrdata_msgs.append(data)
                    # Chunky (RTG) rows use plane==255 and send one line per
                    # row, not one per bitplane.
                    if data.get("plane") == 255 and scrinfo_msg:
                        needed = scrinfo_msg["height"]
                    else:
                        needed = expected_total
                    if scrinfo_msg and needed and len(scrdata_msgs) >= needed:
                        break
            except asyncio.TimeoutError:
                break

    if not scrinfo_msg:
        return "Timed out waiting for screenshot header"

    if not scrdata_msgs and not scrrgb_msgs and not scrrle_msgs:
        return f"Got header ({scrinfo_msg['width']}x{scrinfo_msg['height']}x{scrinfo_msg['depth']}) but no pixel data"

    path = save_screenshot(scrinfo_msg, scrdata_msgs,
                           rgb_lines=scrrgb_msgs or None,
                           rle_lines=scrrle_msgs or None)
    if scrrle_msgs:
        rows, kind = len(scrrle_msgs), "RLE"
    elif scrrgb_msgs:
        rows, kind = len(scrrgb_msgs), "truecolor"
    else:
        rows, kind = len(scrdata_msgs), f"{scrinfo_msg['depth']} planes"
    return f"Screenshot saved: {path} ({scrinfo_msg['width']}x{scrinfo_msg['height']}, {kind}, {rows} rows received)"


# ─── Palette Tools ───

@mcp.tool()
async def amiga_get_palette(screen: str = "") -> str:
    """Read the color palette of the current Amiga screen."""
    conn, state, bus = _require_connected()

    async with bus.subscribe("palette", "err") as queue:
        conn.send({"type": "PALETTE"})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "PALETTE" in data.get("context", ""):
                    return f"Palette read failed: {data.get('message', 'unknown error')}"
                if evt == "palette":
                    depth = data["depth"]
                    colors = parse_palette(data["palette"])
                    num_colors = len(colors)
                    lines = [f"Palette ({num_colors} colors, depth={depth}):"]
                    for i, (r, g, b) in enumerate(colors):
                        # Show both 4-bit and 8-bit values
                        r4 = r // 17
                        g4 = g // 17
                        b4 = b // 17
                        lines.append(
                            f"  {i:2d}: ${r4:X}{g4:X}{b4:X}  "
                            f"R={r:3d} G={g:3d} B={b:3d}  "
                            f"#{r:02X}{g:02X}{b:02X}"
                        )
                    return "\n".join(lines)
            except asyncio.TimeoutError:
                break
    return "Timed out waiting for palette data"


@mcp.tool()
async def amiga_set_palette(index: int, r: int, g: int, b: int) -> str:
    """Set a color in the Amiga screen palette. r/g/b are 0-15 (OCS 4-bit RGB)."""
    conn, state, bus = _require_connected()

    if not (0 <= r <= 15 and 0 <= g <= 15 and 0 <= b <= 15):
        return "Error: r, g, b must be 0-15"
    if index < 0 or index > 255:
        return "Error: index must be 0-255"

    rgb_hex = f"{r:X}{g:X}{b:X}"

    async with bus.subscribe("ok", "err") as queue:
        conn.send({"type": "SETPALETTE", "index": index, "rgb": rgb_hex})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if "SETPALETTE" in data.get("context", ""):
                    if evt == "ok":
                        return f"Color {index} set to ${rgb_hex} (R={r} G={g} B={b})"
                    return f"Error: {data.get('message', 'failed')}"
            except asyncio.TimeoutError:
                break
    return "Set palette command sent (no confirmation)"


# ─── Copper List Tool ───

@mcp.tool()
async def amiga_copper_list() -> str:
    """Read and decode the current Amiga copper list."""
    conn, state, bus = _require_connected()

    copper_chunks: list[dict] = []

    async with bus.subscribe("copper", "err") as queue:
        conn.send({"type": "COPPERLIST"})
        deadline = asyncio.get_event_loop().time() + 10.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "COPPERLIST" in data.get("context", ""):
                    return f"Copper list read failed: {data.get('message', 'unknown error')}"
                if evt == "copper":
                    copper_chunks.append(data)
                    # Check if last chunk contains END marker
                    hex_data = data["hexData"]
                    if "fffffffffe" in hex_data.lower() or "FFFFFFFFFE" in hex_data:
                        break
                    # Brief pause to collect more chunks
                    remaining = deadline - asyncio.get_event_loop().time()
                    if remaining <= 0.5:
                        break
            except asyncio.TimeoutError:
                break

    if not copper_chunks:
        return "Timed out waiting for copper list data"

    # Combine all chunks
    all_hex = ""
    base_addr = int(copper_chunks[0]["address"], 16)
    for chunk in copper_chunks:
        all_hex += chunk["hexData"]

    instructions = decode_copper_list(all_hex, base_addr)
    return format_copper_list(instructions)


# ─── Sprite Inspector Tool ───

@mcp.tool()
async def amiga_sprites() -> str:
    """Inspect hardware sprite data and positions."""
    conn, state, bus = _require_connected()

    sprites: list[dict] = []

    async with bus.subscribe("sprite", "err") as queue:
        conn.send({"type": "SPRITES"})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "SPRITES" in data.get("context", ""):
                    return f"Sprite inspection failed: {data.get('message', 'unknown error')}"
                if evt == "sprite":
                    sprites.append(data)
                    # Keep collecting for a short time to get all sprites
                    if len(sprites) >= 8:
                        break
            except asyncio.TimeoutError:
                break

    if not sprites:
        return "No active sprites found (or timed out)"

    lines = [f"Hardware Sprites ({len(sprites)} active):"]
    lines.append(f"{'ID':>2s}  {'VStart':>6s}  {'VStop':>5s}  {'HStart':>6s}  {'Attach':>6s}  {'Height':>6s}  {'Data':>6s}")
    lines.append("-" * 55)

    for spr in sorted(sprites, key=lambda s: s["id"]):
        height = spr["vstop"] - spr["vstart"] if spr["vstop"] > spr["vstart"] else 0
        data_bytes = len(spr.get("hexData", "")) // 2
        attached = "Yes" if spr.get("attached") else "No"

        lines.append(
            f"{spr['id']:2d}  {spr['vstart']:6d}  {spr['vstop']:5d}  "
            f"{spr['hstart']:6d}  {attached:>6s}  {height:6d}  {data_bytes:6d}B"
        )

        # Show first few words of sprite data
        hex_data = spr.get("hexData", "")
        if hex_data:
            # Show control words and first few data words
            ctrl_hex = hex_data[:8]  # First 4 bytes = 2 control words
            data_hex = hex_data[8:40]  # Next 16 bytes of image data
            lines.append(f"      Ctrl: {ctrl_hex}  Data: {data_hex}{'...' if len(hex_data) > 40 else ''}")

    return "\n".join(lines)


# ─── Crash Catcher ───

@mcp.tool()
async def amiga_last_crash() -> str:
    """Get details of the last Amiga crash/guru meditation caught by the bridge."""
    conn, state, bus = _require_connected()

    # First check cached crash data
    if state.last_crash:
        return _format_crash(state.last_crash)

    # Query the bridge for last crash data
    async with bus.subscribe("crash", "err") as queue:
        conn.send({"type": "LASTCRASH"})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "crash":
                    state.last_crash = data
                    return _format_crash(data)
                if evt == "err" and "LASTCRASH" in data.get("context", ""):
                    return "No crash data recorded"
            except asyncio.TimeoutError:
                break

    return "No crash data available"


def _format_crash(crash: dict) -> str:
    """Format crash data into a readable report with symbolic annotations."""
    from . import symbols

    lines = [
        "=== AMIGA CRASH REPORT ===",
        f"Alert: 0x{crash.get('alertNum', '?')} ({crash.get('alertName', 'Unknown')})",
        f"Time: {crash.get('timestamp', '?')}",
        "",
        "Data Registers:",
    ]

    dregs = crash.get("dataRegs", [])
    for i, val in enumerate(dregs):
        lines.append(f"  D{i}: 0x{val}")

    lines.append("")
    lines.append("Address Registers:")
    aregs = crash.get("addrRegs", [])
    for i, val in enumerate(aregs):
        ann = ""
        try:
            addr = int(val, 16)
            sym = symbols.annotate_address(addr)
            if sym:
                ann = f"  ; {sym}"
                src = symbols.source_line_for_address(addr)
                if src:
                    ann += f" [{src}]"
        except (ValueError, TypeError):
            pass
        lines.append(f"  A{i}: 0x{val}{ann}")

    lines.append("")
    lines.append(f"Stack Pointer: 0x{crash.get('sp', '?')}")

    stack_hex = crash.get("stackHex", "")
    if stack_hex:
        lines.append("")
        lines.append("Stack Trace:")
        sp = int(crash.get("sp", "0"), 16)
        # Try to resolve stack entries as return addresses
        for i in range(0, min(len(stack_hex), 64), 8):
            word_hex = stack_hex[i:i + 8]
            if len(word_hex) < 8:
                break
            addr = int(word_hex, 16)
            offset = i // 2
            sym = symbols.annotate_address(addr)
            if sym and addr > 0x1000:
                src = symbols.source_line_for_address(addr)
                src_str = f" [{src}]" if src else ""
                lines.append(f"  SP+{offset:02d}: 0x{word_hex} -> {sym}{src_str}")
            else:
                lines.append(f"  SP+{offset:02d}: 0x{word_hex}")

        lines.append("")
        lines.append("Raw Stack:")
        from .protocol import format_hex_dump
        lines.append(format_hex_dump(f"{sp:08X}", stack_hex))

    return "\n".join(lines)


# ─── Resource Tracker ───

@mcp.tool()
async def amiga_list_resources(client: str) -> str:
    """List tracked resources (allocations, open files) for an Amiga client. Shows potential leaks."""
    conn, state, bus = _require_connected()

    async with bus.subscribe("resources", "err") as queue:
        conn.send({"type": "LISTRESOURCES", "client": client})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "LISTRESOURCES" in data.get("context", ""):
                    return f"Error: {data.get('message', 'failed')}"
                if evt == "resources":
                    resources = data.get("resources", [])
                    if not resources:
                        return f"No tracked resources for {client}"

                    lines = [f"Resources for {data.get('client', client)} ({len(resources)} tracked):"]
                    lines.append(f"{'Type':<8s} {'Tag':<24s} {'Ptr':<12s} {'Size':>8s} {'State':<8s}")
                    lines.append("-" * 65)

                    leaks = 0
                    for r in resources:
                        state_str = r.get("state", "?")
                        if state_str == "OPEN":
                            leaks += 1
                        lines.append(
                            f"{r.get('type', '?'):<8s} "
                            f"{r.get('tag', '?'):<24s} "
                            f"0x{r.get('ptr', '0'):<10s} "
                            f"{r.get('size', 0):>8d} "
                            f"{state_str:<8s}"
                        )

                    open_res = [r for r in resources if r.get("state") == "OPEN"]
                    closed_res = [r for r in resources if r.get("state") == "CLOSED"]
                    lines.append("")
                    lines.append(f"Open: {len(open_res)}, Closed: {len(closed_res)}")
                    if open_res:
                        lines.append(f"** {len(open_res)} potentially leaked resource(s) **")

                    return "\n".join(lines)
            except asyncio.TimeoutError:
                break

    return "Timed out waiting for resource data"


# ─── Performance Profiler ───

@mcp.tool()
async def amiga_perf_report(client: str) -> str:
    """Get performance profiling data from an Amiga client (frame timing, section timing)."""
    conn, state, bus = _require_connected()

    async with bus.subscribe("perf", "err") as queue:
        conn.send({"type": "GETPERF", "client": client})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "GETPERF" in data.get("context", ""):
                    return f"Error: {data.get('message', 'failed')}"
                if evt == "perf":
                    return _format_perf(data)
            except asyncio.TimeoutError:
                break

    return "Timed out waiting for performance data"


def _format_perf(perf: dict) -> str:
    """Format performance data into a readable report."""
    lines = [
        f"=== PERFORMANCE REPORT: {perf.get('client', '?')} ===",
        "",
        "Frame Timing (VHPOS units, ~64us/line):",
        f"  Avg: {perf.get('frameAvg', 0)}",
        f"  Min: {perf.get('frameMin', 0)}",
        f"  Max: {perf.get('frameMax', 0)}",
        f"  Frames: {perf.get('frameCount', 0)}",
    ]

    # Convert VHPOS to approximate microseconds
    # VHPOS high byte = line number, each line ~ 64us on PAL
    frame_avg = perf.get("frameAvg", 0)
    if frame_avg > 0:
        avg_lines = frame_avg >> 8
        avg_us = avg_lines * 64
        lines.append(f"  (~{avg_us}us avg, ~{avg_us / 1000:.1f}ms)")

        # Estimate FPS: PAL frame = 312 lines at 64us = ~20ms
        if avg_us > 0:
            fps = 1000000 / avg_us
            lines.append(f"  (~{fps:.1f} fps)")

    sections = perf.get("sections", [])
    if sections:
        lines.append("")
        lines.append("Section Timing:")
        lines.append(f"  {'Label':<20s} {'Avg':>8s} {'Min':>8s} {'Max':>8s} {'Count':>8s}")
        lines.append("  " + "-" * 56)
        for s in sections:
            lines.append(
                f"  {s.get('label', '?'):<20s} "
                f"{s.get('avg', 0):>8d} "
                f"{s.get('min', 0):>8d} "
                f"{s.get('max', 0):>8d} "
                f"{s.get('count', 0):>8d}"
            )
    else:
        lines.append("")
        lines.append("No named sections profiled")

    return "\n".join(lines)


# ---- Symbol Table ----

@mcp.tool()
async def amiga_load_symbols(project: str) -> str:
    """Load debug symbols from a compiled Amiga binary. Parses nm symbols and
    STABS debug info (source lines, struct types) if compiled with -g.
    Enables symbolic disassembly and crash analysis."""
    from . import symbols
    table = await symbols.load_symbols(project)
    if not table.symbols:
        return f"No symbols found for project '{project}' (binary: {table.binary_path})"
    funcs = [s for s in table.symbols if s.sym_type in ("T", "t")]
    data = [s for s in table.symbols if s.sym_type in ("D", "d", "B", "b")]
    parts = [f"Loaded {len(table.symbols)} symbols ({len(funcs)} functions, {len(data)} data) from {table.binary_path}"]
    if table.source_lines:
        parts.append(f"STABS debug info: {len(table.source_lines)} source line mappings")
    if table.struct_types:
        parts.append(f"Struct types: {', '.join(table.struct_types.keys())}")
    if table.func_source:
        parts.append(f"Function sources: {len(table.func_source)} mapped to source files")
    return "\n".join(parts)


@mcp.tool()
async def amiga_lookup_symbol(address: str, project: str = "") -> str:
    """Look up a symbol by hex address. Returns symbol name, offset, and source file:line if available."""
    from . import symbols
    addr = int(address, 16)
    ann = symbols.annotate_address_full(addr, project or None)
    if "symbol" not in ann:
        return f"0x{addr:08x}: no symbol found (load symbols first with amiga_load_symbols)"
    parts = [f"0x{addr:08x} = {ann['symbol']}"]
    if "file" in ann:
        parts.append(f"Source: {ann['file']}:{ann.get('line', '?')}")
    return "\n".join(parts)


@mcp.tool()
async def amiga_list_functions(project: str) -> str:
    """List all function symbols loaded for a project, with source file:line if available."""
    from . import symbols
    funcs = symbols.list_functions(project)
    if not funcs:
        return f"No functions found for '{project}' (load symbols first)"
    lines = [f"Functions in {project} ({len(funcs)}):", ""]
    for f in funcs:
        src = ""
        if "file" in f:
            src = f"  [{f['file']}:{f.get('line', '?')}]"
        lines.append(f"  {f['address']}  {f['name']}{src}")
    return "\n".join(lines)


# ---- Audio Inspector ----

@mcp.tool()
async def amiga_audio_channels() -> str:
    """Read Paula audio channel status (DMA enable, interrupt request/enable)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "AUDIOCHANNELS"})
    msg = await bus.wait_for("audiochannels", timeout=5.0)
    if not msg:
        return "Timeout waiting for audio channel data"
    dma = int(msg.get("dmaEnabled", "0"), 16)
    ireq = int(msg.get("intReq", "0"), 16)
    iena = int(msg.get("intEna", "0"), 16)
    lines = ["Paula Audio Channels:", ""]
    for ch in range(4):
        dma_on = bool(dma & (1 << ch))
        int_req = bool(ireq & (1 << ch))
        int_ena = bool(iena & (1 << ch))
        lines.append(f"  Channel {ch}: DMA={'ON' if dma_on else 'off'}  IntReq={'YES' if int_req else 'no'}  IntEna={'YES' if int_ena else 'no'}")
    return "\n".join(lines)


@mcp.tool()
async def amiga_audio_sample(address: str, size: int = 256) -> str:
    """Read audio sample data from chip RAM. Returns hex dump."""
    conn, state, bus = _require_connected()
    if size > 512:
        size = 512
    conn.send({"type": "AUDIOSAMPLE", "address": address, "size": size})
    async with bus.subscribe("audiosample", "err") as q:
        import asyncio
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return "Timeout"
            try:
                evt, data = await asyncio.wait_for(q.get(), timeout=remaining)
                if evt == "err":
                    return f"Error: {data.get('message', '?')}"
                if evt == "audiosample":
                    hex_data = data.get("hexData", "")
                    from . import protocol
                    return protocol.format_hex_dump(data.get("address", "0"), hex_data)
            except asyncio.TimeoutError:
                return "Timeout"


# ---- Intuition Inspector ----

@mcp.tool()
async def amiga_list_screens() -> str:
    """List all Intuition screens with details (title, dimensions, depth, modes)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LISTSCREENS"})
    msg = await bus.wait_for("screens", timeout=5.0)
    if not msg:
        return "Timeout waiting for screen list"
    screens = msg.get("screens", [])
    if not screens:
        return "No screens found"
    lines = [f"Screens ({len(screens)}):", ""]
    for s in screens:
        modes = []
        vm = int(s.get("viewModes", "0"), 16)
        if vm & 0x8000:
            modes.append("HIRES")
        if vm & 0x0004:
            modes.append("LACE")
        if vm & 0x0800:
            modes.append("HAM")
        mode_str = "+".join(modes) if modes else "LORES"
        lines.append(f"  {s['title']}  {s['width']}x{s['height']}  {s['depth']}bpp  {mode_str}  @{s['addr']}")
    return "\n".join(lines)


@mcp.tool()
async def amiga_list_screen_windows(screen: str = "") -> str:
    """List windows on a screen. Pass screen hex address or empty for first screen."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LISTWINDOWS2", "screen": screen})
    async with bus.subscribe("windows", "err") as q:
        import asyncio
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return "Timeout"
            try:
                evt, data = await asyncio.wait_for(q.get(), timeout=remaining)
                if evt == "err":
                    return f"Error: {data.get('message', '?')}"
                if evt == "windows":
                    windows = data.get("windows", [])
                    if not windows:
                        return "No windows found on this screen"
                    lines = [f"Windows on screen @{data.get('screenAddr', '?')} ({len(windows)}):", ""]
                    for w in windows:
                        lines.append(f"  {w['title']}  pos=({w['left']},{w['top']})  size={w['width']}x{w['height']}  @{w['addr']}")
                    return "\n".join(lines)
            except asyncio.TimeoutError:
                return "Timeout"


@mcp.tool()
async def amiga_list_gadgets(window: str) -> str:
    """List gadgets for a window. Pass window hex address."""
    conn, state, bus = _require_connected()
    conn.send({"type": "LISTGADGETS", "window": window})
    async with bus.subscribe("gadgets", "err") as q:
        import asyncio
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                return "Timeout"
            try:
                evt, data = await asyncio.wait_for(q.get(), timeout=remaining)
                if evt == "err":
                    return f"Error: {data.get('message', '?')}"
                if evt == "gadgets":
                    gadgets = data.get("gadgets", [])
                    if not gadgets:
                        return "No gadgets found"
                    lines = [f"Gadgets ({len(gadgets)}):", ""]
                    for g in gadgets:
                        lines.append(f"  ID={g['id']}  pos=({g['left']},{g['top']})  size={g['width']}x{g['height']}  type={g['gadgetType']}  text={g['text']}  @{g['addr']}")
                    return "\n".join(lines)
            except asyncio.TimeoutError:
                return "Timeout"


@mcp.tool()
async def amiga_window_move(window: str, x: int, y: int) -> str:
    """Move an Intuition window to absolute position (x, y) on its screen.

    window: hex address from amiga_list_screen_windows. Uses Intuition MoveWindow()
    daemon-side. This is the reliable way to move a window: simulated mouse drags of
    a title bar CANNOT move Intuition windows (the drag loop tracks the physical mouse,
    not injected events)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "WINMOVE", "window": window, "x": x, "y": y})
    msg = await bus.wait_for("ok", timeout=5.0)
    if msg:
        return msg.get("message", "Window moved")
    return "Timeout (window not found?)"


@mcp.tool()
async def amiga_window_resize(window: str, width: int, height: int) -> str:
    """Resize an Intuition window to width x height pixels.

    window: hex address from amiga_list_screen_windows. Uses Intuition SizeWindow()
    daemon-side (clamped to the window's min/max size). This is the reliable way to
    resize a window: simulated mouse corner-drags CANNOT resize Intuition windows."""
    conn, state, bus = _require_connected()
    conn.send({"type": "WINSIZE", "window": window, "width": width, "height": height})
    msg = await bus.wait_for("ok", timeout=5.0)
    if msg:
        return msg.get("message", "Window resized")
    return "Timeout (window not found?)"


# ---- Input Injection ----

@mcp.tool()
async def amiga_input_key(rawkey: str, direction: str = "down") -> str:
    """Inject a keyboard event. rawkey is hex Amiga raw key code (e.g. 45=Esc, 44=Return). direction: down/up."""
    conn, state, bus = _require_connected()
    conn.send({"type": "INPUTKEY", "rawkey": rawkey, "direction": direction})
    msg = await bus.wait_for("ok", timeout=5.0)
    if msg:
        return msg.get("message", "Key injected")
    return "Timeout"


@mcp.tool()
async def amiga_input_mouse_move(dx: int, dy: int) -> str:
    """Inject a relative mouse movement (dx, dy pixels)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "INPUTMOVE", "dx": dx, "dy": dy})
    msg = await bus.wait_for("ok", timeout=5.0)
    if msg:
        return msg.get("message", "Mouse moved")
    return "Timeout"


@mcp.tool()
async def amiga_input_pointer_pos(x: int, y: int) -> str:
    """Move the mouse pointer to an absolute screen position (pixels). Unlike
    amiga_input_mouse_move this is exact: no Input Prefs acceleration applies."""
    conn, state, bus = _require_connected()
    conn.send({"type": "INPUTPOS", "x": x, "y": y})
    msg = await bus.wait_for("ok", timeout=5.0)
    if msg:
        return msg.get("message", "Pointer positioned")
    return "Timeout"


@mcp.tool()
async def amiga_input_click(button: str = "left", direction: str = "down") -> str:
    """Inject a mouse button event. button: left/right/middle. direction: down/up."""
    conn, state, bus = _require_connected()
    conn.send({"type": "INPUTCLICK", "button": button, "direction": direction})
    msg = await bus.wait_for("ok", timeout=5.0)
    if msg:
        return msg.get("message", "Click injected")
    return "Timeout"


# ---- Test Harness ----

@mcp.tool()
async def amiga_run_tests(project: str, command: str | None = None) -> str:
    """Build, deploy, and run an Amiga test program. Collects test results (pass/fail/total).

    The test program should use ab_test_begin/AB_ASSERT/ab_test_end from the bridge client library.
    Returns structured test results after the program completes."""
    import asyncio
    conn, state, bus = _require_connected()

    # Build and deploy. A project may build its tests as a separate binary
    # (command); deploy that one if it exists, else the project's binary.
    assert _builder is not None and _deployer is not None
    build_result = await _builder.build(project)
    if not build_result.success:
        return f"Build failed ({build_result.duration}ms)\n{build_result.errors}"

    cmd_name = command or project.rstrip("/").split("/")[-1]
    test_bin = _deployer._root / project / cmd_name
    if test_bin.is_file():
        deploy_result = (_deployer.deploy_file(str(test_bin), cmd_name) if _deployer.has_shared_folder
                         else DeployResult(success=False, message="no shared folder", files=[]))
        if not deploy_result.success:
            # no (writable) shared folder: stream this exact binary over the
            # bridge, as deploy_smart does for a project's main binary
            from . import file_transfer
            amiga_path = f"DH2:Dev/{cmd_name}"
            pushed = await file_transfer.push_file(conn, bus, str(test_bin), amiga_path)
            deploy_result = DeployResult(
                success=pushed.success,
                message=(f"Deployed via bridge -> {amiga_path} ({pushed.message})" if pushed.success
                         else f"Bridge deploy failed: {pushed.message}"),
                files=[amiga_path] if pushed.success else [])
    else:
        deploy_result = await _deployer.deploy_smart(project, conn=_conn, bus=_event_bus)
    if not deploy_result.success:
        return f"Build OK but deploy failed: {deploy_result.message}"

    # Stop any previous instance
    conn.send({"type": "STOP", "name": cmd_name})
    await asyncio.sleep(0.5)

    # Launch the test program
    import time
    cmd_id = int(time.time()) & 0xFFFFFF
    conn.send({"type": "LAUNCH", "id": cmd_id, "command": f"DH2:Dev/{cmd_name}"})

    # Collect test events for up to 30 seconds
    results: list[dict] = []
    suite_name = ""
    async with bus.subscribe("test") as q:
        deadline = asyncio.get_event_loop().time() + 30.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                _, data = await asyncio.wait_for(q.get(), timeout=remaining)
                results.append(data)
                if data.get("type") == "TEST_BEGIN":
                    suite_name = data.get("suite", "")
                if data.get("type") == "TEST_END":
                    break
            except asyncio.TimeoutError:
                break

    # Format results
    if not results:
        return "No test results received (timeout after 30s)"

    lines = [f"Test Suite: {suite_name}", ""]
    passed = failed = 0
    for r in results:
        if r["type"] == "TEST_PASS":
            passed += 1
            lines.append(f"  PASS: {r.get('testName', '?')}")
        elif r["type"] == "TEST_FAIL":
            failed += 1
            lines.append(f"  FAIL: {r.get('testName', '?')} ({r.get('file', '?')}:{r.get('line', 0)})")
        elif r["type"] == "TEST_END":
            lines.append("")
            total = r.get("total", passed + failed)
            lines.append(f"Results: {passed} passed, {failed} failed, {total} total")
            if failed == 0:
                lines.append("ALL TESTS PASSED")
            else:
                lines.append("SOME TESTS FAILED")

    return "\n".join(lines)


# ─── ARexx Bridge ───

@mcp.tool()
async def amiga_arexx_ports() -> str:
    """List all public message ports on the Amiga that can receive ARexx commands.
    Returns port names that can be used with amiga_arexx_send."""
    conn, state, bus = _require_connected()
    conn.send({"type": "AREXXPORTS"})
    msg = await bus.wait_for("arexxports", timeout=5.0)
    if not msg:
        return "Timeout waiting for port list"
    ports = msg.get("ports", [])
    if not ports:
        return "No public ports found"
    lines = [f"Public message ports ({msg.get('count', len(ports))}):", ""]
    for p in ports:
        lines.append(f"  {p}")
    return "\n".join(lines)


@mcp.tool()
async def amiga_arexx_send(port: str, command: str) -> str:
    """Send an ARexx command to a named port on the Amiga and return the result.
    Many Amiga applications have ARexx ports for scripting (e.g. 'REXX', app-specific ports).
    Use amiga_arexx_ports to discover available ports first."""
    conn, state, bus = _require_connected()
    conn.send({"type": "AREXXSEND", "port": port, "command": command})
    msg = await bus.wait_for("arexxresult", timeout=15.0)
    if not msg:
        return "Timeout waiting for ARexx result"
    rc = msg.get("rc", -1)
    result = msg.get("result", "")
    if rc == 0:
        return f"[OK] {result}" if result else "[OK]"
    return f"[RC={rc}] {result}" if result else f"[RC={rc}] Command failed"


# ─── Capabilities ───

@mcp.tool()
async def amiga_capabilities() -> str:
    """Query the bridge daemon's capabilities: version, protocol level, supported commands, platform, features and profiles."""
    conn, state, bus = _require_connected()
    conn.send({"type": "CAPABILITIES"})
    msg = await bus.wait_for("capabilities", timeout=5.0)
    if not msg:
        return "No response (timeout)"
    lines = [
        f"Version: {msg.get('version', '?')}",
        f"Protocol Level: {msg.get('protocolLevel', '?')}",
        f"Max Line: {msg.get('maxLine', '?')}",
        f"Commands ({len(msg.get('commands', []))}): {', '.join(msg.get('commands', []))}",
    ]
    if "platform" in msg:  # protocol level 2 (daemon v1.21+)
        lines.append(f"Platform: {msg['platform']}")
        lines.append(f"Features: {', '.join(msg.get('features', []))}")
        lines.append(f"Profiles: {', '.join(msg.get('profiles', []))}")
    if msg.get("malformed"):
        lines.append("Warning: level-2 CAPABILITIES line is missing platform/features/profiles")
    return "\n".join(lines)


# ─── Process Management ───

@mcp.tool()
async def amiga_proc_list() -> str:
    """List all tracked async processes with their ID, command, and status."""
    conn, state, bus = _require_connected()
    conn.send({"type": "PROCLIST"})
    msg = await bus.wait_for("proclist", timeout=5.0)
    if not msg:
        return "No response (timeout)"
    procs = msg.get("processes", [])
    if not procs:
        return "No tracked processes"
    lines = [f"Tracked processes ({len(procs)}):"]
    for p in procs:
        lines.append(f"  [{p['id']}] {p['command']} — {p['status']}")
    return "\n".join(lines)


@mcp.tool()
async def amiga_proc_stat(proc_id: int) -> str:
    """Get status of a specific tracked process by ID."""
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "PROCSTAT", "id": proc_id},
        "procstat", lambda d: d.get("id") == proc_id, 5.0)
    if kind == "ok":
        return f"Process {msg['id']}: {msg.get('command', '?')} — {msg.get('status', '?')}"
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("PROCSTAT")


@mcp.tool()
async def amiga_signal(proc_id: int, signal: str = "CTRL_C") -> str:
    """Send a signal to a tracked async process.

    Args:
        proc_id: Process ID from amiga_proc_list
        signal: Signal type - CTRL_C (default), CTRL_D, CTRL_E, or CTRL_F
    """
    sig_map = {"CTRL_C": 0, "CTRL_D": 1, "CTRL_E": 2, "CTRL_F": 3}
    sig_type = sig_map.get(signal.upper(), 0)
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "SIGNAL", "id": proc_id, "sigType": sig_type},
        "ok", lambda d: d.get("context") == "SIGNAL", 5.0)
    if kind == "ok":
        return msg.get("message", "Signal sent")
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("SIGNAL")


# ─── File Tail (Live Streaming) ───

@mcp.tool()
async def amiga_tail(path: str, duration_ms: int = 10000) -> str:
    """Stream live file appends from an Amiga file.

    Watches a file for new data being appended and returns the new content.
    Useful for monitoring log files in real-time.

    Args:
        path: Amiga file path to tail (e.g. "T:mylog.txt")
        duration_ms: How long to stream in milliseconds (default 10000)
    """
    from .protocol import hex_to_ascii
    conn, state, bus = _require_connected()
    # Wait for OK acknowledgment (or an error) before streaming.
    kind, data = await _send_await(
        conn, bus, {"type": "TAIL", "path": path},
        "ok", lambda d: d.get("context") == "TAIL", 5.0)
    if kind == "err":
        return f"Error: {data.get('message', '?')}"
    if kind != "ok":
        return _bridge_no_response("TAIL")

    # Collect tail data
    chunks: list[str] = []
    try:
        async with bus.subscribe("taildata") as queue:
            deadline = asyncio.get_event_loop().time() + duration_ms / 1000.0
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    break
                try:
                    evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                    hex_data = data.get("data", "")
                    if hex_data == "TRUNCATED":
                        chunks.append("[file truncated]")
                    elif hex_data:
                        chunks.append(hex_to_ascii(hex_data))
                except asyncio.TimeoutError:
                    break
    finally:
        # Stop tailing
        conn.send({"type": "STOPTAIL"})
        await bus.wait_for("ok", timeout=2.0,
                           predicate=lambda d: d.get("context") == "STOPTAIL")

    if not chunks:
        return f"No new data in {path} during {duration_ms}ms"
    return f"Tail of {path}:\n" + "".join(chunks)


# ─── File Checksum ───

@mcp.tool()
async def amiga_checksum(path: str) -> str:
    """Compute CRC32 checksum of a file on the Amiga. Useful for verifying deploys.

    Args:
        path: Amiga file path (e.g. "DH2:Dev/myprogram")
    """
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "CHECKSUM", "path": path},
        "checksum", lambda d: d.get("path") == path, 10.0)
    if kind == "ok":
        return f"File: {msg['path']}\nCRC32: {msg['crc32']}\nSize: {msg['size']} bytes"
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("CHECKSUM")


# ─── File Transfer (Serial) ───

@mcp.tool()
async def amiga_push_file(local_path: str, amiga_path: str) -> str:
    """Transfer a file from the host to the Amiga via serial bridge.

    Multi-chunk transfer with CRC32 verification. For remote setups where
    the shared folder is not available. Supports binary files of any size.

    Args:
        local_path: Path on host filesystem (absolute or relative to project root)
        amiga_path: Destination path on Amiga (e.g. "DH2:Dev/myprogram")
    """
    conn, state, bus = _require_connected()
    result = await file_transfer.push_file(conn, bus, local_path, amiga_path)
    return result.message


@mcp.tool()
async def amiga_pull_file(amiga_path: str, local_path: str) -> str:
    """Transfer a file from the Amiga to the host via serial bridge.

    Multi-chunk download with CRC32 verification. For retrieving files
    from the Amiga when shared folder is not available.

    Args:
        amiga_path: Source path on Amiga (e.g. "DH2:Dev/myprogram")
        local_path: Destination path on host filesystem
    """
    conn, state, bus = _require_connected()
    result = await file_transfer.pull_file(conn, bus, amiga_path, local_path)
    return result.message


@mcp.tool()
async def amiga_fetch_url(
    url: str,
    amiga_path: str,
    timeout: float = 120.0,
) -> str:
    """Download a URL on the host and push the file to the Amiga via bridge.

    The host does the HTTP work (better bandwidth, real DNS/TLS,
    handles redirects). The Amiga receives the bytes over the serial
    bridge and lands them at `amiga_path`. Useful for pulling .lha
    archives from os4depot.net into RAM: or DH1: without needing
    working networking on the OS4 side.

    Args:
        url: HTTP(S) URL to fetch (redirects followed).
        amiga_path: Where to land the file on Amiga (e.g. "RAM:amiupdate.lha").
        timeout: Seconds to wait for the download (default 120).
    """
    import urllib.request
    import tempfile
    import os

    _require_connected()   # fail early if the bridge isn't up

    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "amiga-devbench/1.0",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
    except Exception as e:
        return f"Fetch failed for {url}: {e}"

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".dl")
    try:
        tmp.write(data)
        tmp.close()
        conn, state, bus = _require_connected()
        result = await file_transfer.push_file(conn, bus, tmp.name, amiga_path)
        return f"Fetched {len(data)} bytes from {url}\n{result.message}"
    finally:
        os.unlink(tmp.name)


@mcp.tool()
async def amiga_install_lha(
    url_or_path: str,
    extract_to: str = "RAM:",
    run_installer: bool = False,
) -> str:
    """Fetch an .lha archive (URL or local path), transfer it to the
    Amiga, and extract it with LhA.

    Composes amiga_fetch_url / amiga_push_file + `lha x` via the DOS
    command bridge. If `run_installer` is set and the archive contains
    an `Installer` icon or script in its top-level dir, invokes it.

    Args:
        url_or_path: HTTP(S) URL to download OR a local host path to
            an existing .lha file.
        extract_to: Amiga path to extract into (default RAM:).
        run_installer: If True, look for and run an Installer script
            after extraction. Off by default because installers often
            want user interaction (screen prompts, EULA acceptance).
    """
    conn, state, bus = _require_connected()

    # Step 1 — get the .lha onto the Amiga at a scratch path.
    scratch = "T:_install.lha"
    if url_or_path.startswith(("http://", "https://")):
        r1 = await amiga_fetch_url(url_or_path, scratch)  # type: ignore
        if "failed" in r1.lower() or "error" in r1.lower():
            return f"Fetch step failed:\n{r1}"
    else:
        result = await file_transfer.push_file(conn, bus, url_or_path, scratch)
        if "error" in result.message.lower() or "fail" in result.message.lower():
            return f"Push step failed:\n{result.message}"

    # Step 2 — extract via LhA. Redirect stdout so devbench captures
    # the "extracting..." lines for the tool response.
    cmd = f'lha x {scratch} {extract_to}'
    from .protocol import Message
    from . import protocol as _p
    # Fall back to amiga_dos_command via the same script_execute path.
    extract_out = await script_execute(conn, bus, cmd, timeout=180.0)

    if run_installer:
        # Look for an Installer script in the extract dir. Convention:
        # first-level dir with `Install-<Name>` or `Installer` script.
        find_cmd = f'echo "extract done: {extract_to}"; list {extract_to}#? PAT #?Install#?'
        find_out = await script_execute(conn, bus, find_cmd, timeout=15.0)
        return (f"Fetched + extracted to {extract_to}\n\n"
                f"--- lha output ---\n{extract_out}\n\n"
                f"--- installer files ---\n{find_out}\n\n"
                f"Run the Installer manually from Workbench (they usually "
                f"need interactive prompts).")
    return f"Fetched + extracted to {extract_to}\n\n{extract_out}"


@mcp.tool()
async def amiga_transfer(
    source: str,
    dest: str,
    source_is_amiga: bool = False,
    dest_is_amiga: bool = True,
) -> str:
    """Transfer files between host and Amiga via serial bridge.

    Copies a file in either direction over the serial connection.
    Set source_is_amiga/dest_is_amiga to control direction.
    Supports multi-file copy with glob patterns on the host side.

    Args:
        source: Source path (host or Amiga depending on flags)
        dest: Destination path (host or Amiga depending on flags)
        source_is_amiga: True if source is on Amiga (default: False = host)
        dest_is_amiga: True if dest is on Amiga (default: True)
    """
    conn, state, bus = _require_connected()

    if source_is_amiga and not dest_is_amiga:
        # Amiga -> Host
        result = await file_transfer.pull_file(conn, bus, source, dest)
    elif not source_is_amiga and dest_is_amiga:
        # Host -> Amiga
        from pathlib import Path
        import glob as globmod
        src_path = Path(source)
        if '*' in source or '?' in source:
            # Glob pattern: copy multiple files
            files = sorted(globmod.glob(source))
            if not files:
                return f"No files match pattern: {source}"
            pairs = []
            for f in files:
                fname = Path(f).name
                amiga_dest = dest.rstrip("/") + "/" + fname if dest.endswith(("/", ":")) else dest
                pairs.append((f, amiga_dest))
            result = await file_transfer.push_files(conn, bus, pairs)
        else:
            result = await file_transfer.push_file(conn, bus, source, dest)
    else:
        return "Invalid direction: source and dest cannot both be on the same side"

    return result.message


@mcp.tool()
async def amiga_serial_deploy(project: str, amiga_dest: str = "DH2:Dev") -> str:
    """Build and deploy a project to the Amiga via serial transfer.

    Alternative to amiga_deploy for remote setups without a shared folder.
    Builds the project, finds the binary, and transfers it over serial.

    Args:
        project: Project path (e.g. "examples/dot_chase")
        amiga_dest: Destination directory on Amiga (default: DH2:Dev)
    """
    conn, state, bus = _require_connected()

    # Build first
    assert _builder is not None
    build_result = _builder.build(project)
    if not build_result.success:
        return f"Build FAILED: {build_result.message}"

    # Find binary
    assert _deployer is not None
    binary = _deployer._find_binary(project)
    if not binary:
        return f"Build succeeded but no binary found for: {project}"

    # Transfer via serial
    amiga_path = amiga_dest.rstrip("/") + "/" + binary.name
    result = await file_transfer.push_file(
        conn, bus, str(binary), amiga_path
    )

    if result.success:
        return (
            f"Build: OK\n"
            f"Serial deploy: {result.message}\n"
            f"Amiga path: {amiga_path}"
        )
    return f"Build: OK\nSerial deploy FAILED: {result.message}"


# ─── Assign Management ───

@mcp.tool()
async def amiga_list_assigns() -> str:
    """List all DOS assigns (logical device assignments) on the Amiga."""
    conn, state, bus = _require_connected()
    conn.send({"type": "ASSIGNS"})
    msg = await bus.wait_for("assigns", timeout=5.0)
    if not msg:
        return "No response (timeout)"
    assigns = msg.get("assigns", [])
    if not assigns:
        return "No assigns found"
    type_map = {"A": "assign", "L": "late", "N": "nonbinding", "?": "unknown"}
    lines = [f"Assigns ({len(assigns)}):"]
    for a in assigns:
        atype = type_map.get(a.get("assignType", "?"), a.get("assignType", "?"))
        lines.append(f"  {a['name']}: -> {a.get('path', '?')} [{atype}]")
    return "\n".join(lines)


@mcp.tool()
async def amiga_assign(name: str, path: str, mode: str = "") -> str:
    """Create, replace, add to, or remove a DOS assign.

    Args:
        name: Assign name (without colon, e.g. "DEVTOOLS")
        path: Target path (e.g. "DH2:Dev/Tools")
        mode: Empty for replace (default), "ADD" to add path, "REMOVE" to remove assign
    """
    conn, state, bus = _require_connected()
    cmd: dict = {"type": "ASSIGN", "name": name, "path": path}
    if mode:
        cmd["mode"] = mode.upper()
    kind, msg = await _send_await(
        conn, bus, cmd, "ok", lambda d: d.get("context") == "ASSIGN", 5.0)
    if kind == "ok":
        return msg.get("message", "Assign updated")
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("ASSIGN")


# ─── File Metadata ───

@mcp.tool()
async def amiga_protect(path: str, bits: str | None = None) -> str:
    """Get or set AmigaOS protection bits for a file.

    Args:
        path: Amiga file path
        bits: Hex protection bits to set (e.g. "00000000"). Omit to read current bits.
    """
    conn, state, bus = _require_connected()
    cmd: dict = {"type": "PROTECT", "path": path}
    if bits:
        cmd["bits"] = bits
    kind, msg = await _send_await(
        conn, bus, cmd, "protect", lambda d: d.get("path") == path, 5.0)
    if kind == "ok":
        raw = int(msg["bits"], 16)
        # Decode AmigaOS protection bits (active-low for RWED)
        flags = []
        if not (raw & 0x08): flags.append("r")
        if not (raw & 0x04): flags.append("w")
        if not (raw & 0x02): flags.append("e")
        if not (raw & 0x01): flags.append("d")
        if raw & 0x80: flags.append("h")  # hidden
        if raw & 0x40: flags.append("s")  # script
        if raw & 0x20: flags.append("p")  # pure
        if raw & 0x10: flags.append("a")  # archive
        return f"File: {msg['path']}\nProtection: {msg['bits']} ({''.join(flags)})"
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("PROTECT")


@mcp.tool()
async def amiga_rename(old_path: str, new_path: str) -> str:
    """Rename or move a file on the Amiga.

    Args:
        old_path: Current file path
        new_path: New file path
    """
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "RENAME", "oldPath": old_path, "newPath": new_path},
        "ok", lambda d: d.get("context") == "RENAME", 5.0)
    if kind == "ok":
        return f"Renamed: {old_path} -> {msg.get('message', new_path)}"
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("RENAME")


@mcp.tool()
async def amiga_set_comment(path: str, comment: str) -> str:
    """Set a file comment (filenote) on the Amiga.

    Args:
        path: Amiga file path
        comment: Comment text to set
    """
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "SETCOMMENT", "path": path, "comment": comment},
        "ok", lambda d: d.get("context") == "SETCOMMENT", 5.0)
    if kind == "ok":
        return f"Comment set on {path}"
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("SETCOMMENT")


# ─── Server-Side Copy ───

@mcp.tool()
async def amiga_copy(src: str, dst: str) -> str:
    """Copy a file on the Amiga without round-tripping through the host.

    Args:
        src: Source file path on the Amiga
        dst: Destination file path on the Amiga
    """
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "COPY", "src": src, "dst": dst},
        "ok", lambda d: d.get("context") == "COPY", 30.0)
    if kind == "ok":
        return f"Copied: {src} -> {msg.get('message', dst)}"
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("COPY")


# ─── File Append ───

@mcp.tool()
async def amiga_append_file(path: str, hex_data: str) -> str:
    """Append data to an existing file on the Amiga.

    Args:
        path: Amiga file path
        hex_data: Hex-encoded data to append (e.g. "48656c6c6f" for "Hello")
    """
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "APPEND", "path": path, "hexData": hex_data},
        "ok", lambda d: d.get("context") == "APPEND", 5.0)
    if kind == "ok":
        return f"Appended {msg.get('message', '?')} bytes to {path}"
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("APPEND")


# ─── System Commands ───

AMIGA_EPOCH = datetime(1978, 1, 1)


def date_to_amiga(dt: datetime) -> tuple[int, int, int]:
    """Convert a Python datetime to AmigaOS DateStamp (days, mins, ticks)."""
    delta = dt - AMIGA_EPOCH
    days = delta.days
    mins = dt.hour * 60 + dt.minute
    ticks = dt.second * 50
    return days, mins, ticks


@mcp.tool()
async def amiga_version() -> str:
    """Get AmigaBridge daemon version."""
    conn, state, bus = _require_connected()
    conn.send({"type": "VERSION"})
    msg = await bus.wait_for("version", timeout=5.0)
    if msg:
        return f"{msg.get('name', 'AmigaBridge')} v{msg.get('major', '?')}.{msg.get('minor', '?')} ({msg.get('date', '')})"
    return _bridge_no_response("VERSION")


@mcp.tool()
async def amiga_get_env(name: str, archive: bool = False) -> str:
    """Get an AmigaOS environment variable. Set archive=True to read from ENVARC: (persistent) instead of ENV: (volatile)."""
    conn, state, bus = _require_connected()
    conn.send({"type": "GETENV", "name": name, "archive": archive})
    async with bus.subscribe("env", "err") as queue:
        try:
            evt, data = await asyncio.wait_for(queue.get(), timeout=5.0)
            if evt == "err":
                return f"Error: {data.get('message', 'Unknown')}"
            if evt == "env":
                return f"{data.get('name', name)}={data.get('value', '')}"
        except asyncio.TimeoutError:
            pass
    return "No response (timeout)"


@mcp.tool()
async def amiga_set_env(name: str, value: str, archive: bool = False) -> str:
    """Set an AmigaOS environment variable. Set archive=True to also save to ENVARC: (persistent)."""
    conn, state, bus = _require_connected()
    kind, msg = await _send_await(
        conn, bus, {"type": "SETENV", "name": name, "value": value, "archive": archive},
        "ok", lambda d: d.get("context") == "SETENV", 5.0)
    if kind == "ok":
        return f"Set {name}={value}" + (" (archived)" if archive else "")
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("SETENV")


@mcp.tool()
async def amiga_set_date(path: str, date: str = "") -> str:
    """Set file modification date. Date format: YYYY-MM-DD HH:MM:SS. Empty = current time."""
    conn, state, bus = _require_connected()
    if date:
        try:
            dt = datetime.strptime(date, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return "Error: date must be in YYYY-MM-DD HH:MM:SS format"
    else:
        dt = datetime.now()
    days, mins, ticks = date_to_amiga(dt)
    kind, msg = await _send_await(
        conn, bus, {"type": "SETDATE", "path": path, "days": days, "mins": mins, "ticks": ticks},
        "ok", lambda d: d.get("context") == "SETDATE", 5.0)
    if kind == "ok":
        return f"Date set on {path}: {dt.strftime('%Y-%m-%d %H:%M:%S')}"
    if kind == "err":
        return f"Error: {msg.get('message', '?')}"
    return _bridge_no_response("SETDATE")


@mcp.tool()
async def amiga_list_volumes() -> str:
    """List mounted volumes/filesystems with usage statistics."""
    conn, state, bus = _require_connected()
    conn.send({"type": "VOLUMES"})
    msg = await bus.wait_for("volumes", timeout=5.0)
    if msg:
        volumes = msg.get("volumes", [])
        if not volumes:
            return "No volumes found"
        lines = [f"Volumes ({len(volumes)}):"]
        for v in volumes:
            name = v.get("name", "?")
            handler = v.get("handler", "")
            state_str = v.get("state", "")
            used = v.get("usedKB", 0)
            free = v.get("freeKB", 0)
            total = used + free
            lines.append(f"  {name:20s} {handler:12s} {state_str:8s} {used:>8d}KB / {total:>8d}KB ({free}KB free)")
        return "\n".join(lines)
    return _bridge_no_response("VOLUMES")


@mcp.tool()
async def amiga_list_ports() -> str:
    """List all public message ports on the Amiga."""
    conn, state, bus = _require_connected()
    conn.send({"type": "PORTS"})
    msg = await bus.wait_for("ports", timeout=5.0)
    if msg:
        ports = msg.get("ports", [])
        if not ports:
            return "No public ports found"
        lines = [f"Public Message Ports ({len(ports)}):"]
        for p in ports:
            lines.append(f"  {p}")
        return "\n".join(lines)
    return _bridge_no_response("PORTS")


@mcp.tool()
async def amiga_sysinfo() -> str:
    """Get aggregated system information: memory, CPU, exec version, PAL/NTSC."""
    conn, state, bus = _require_connected()
    conn.send({"type": "SYSINFO"})
    msg = await bus.wait_for("sysinfo", timeout=5.0)
    if msg:
        chip_free = msg.get("chipFree", 0)
        fast_free = msg.get("fastFree", 0)
        chip_total = msg.get("chipTotal", 0)
        fast_total = msg.get("fastTotal", 0)
        vblank = msg.get("vblankHz", 0)
        video = "PAL (50Hz)" if vblank == 50 else "NTSC (60Hz)" if vblank == 60 else f"{vblank}Hz"
        lines = [
            "System Information:",
            f"  Exec:     v{msg.get('execVer', '?')}.{msg.get('execRev', '?')}",
            f"  CPU:      {msg.get('cpuType', '?')}",
            f"  Video:    {video}",
            f"  Chip RAM: {chip_free:,} / {chip_total:,} bytes free",
            f"  Fast RAM: {fast_free:,} / {fast_total:,} bytes free",
            f"  Total:    {chip_free + fast_free:,} / {chip_total + fast_total:,} bytes free",
        ]
        return "\n".join(lines)
    return _bridge_no_response("SYSINFO")


@mcp.tool()
async def amiga_uptime() -> str:
    """Get AmigaBridge daemon uptime."""
    conn, state, bus = _require_connected()
    conn.send({"type": "UPTIME"})
    msg = await bus.wait_for("uptime", timeout=5.0)
    if msg:
        secs = msg.get("seconds", 0)
        hours, remainder = divmod(secs, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"Uptime: {hours}h {minutes}m {seconds}s ({secs} seconds)"
    return _bridge_no_response("UPTIME")


@mcp.tool()
async def amiga_reboot() -> str:
    """Reboot the Amiga (cold reboot). WARNING: All unsaved work will be lost."""
    conn, state, bus = _require_connected()
    conn.send({"type": "REBOOT"})
    return "Reboot command sent"


@mcp.tool()
async def amiga_shutdown() -> str:
    """Shut down the AmigaBridge daemon cleanly."""
    conn, state, bus = _require_connected()
    conn.send({"type": "SHUTDOWN"})
    ok = await bus.wait_for("ok", timeout=5.0,
                            predicate=lambda d: d.get("context") == "SHUTDOWN")
    if ok:
        return "AmigaBridge daemon shutting down"
    return "Shutdown command sent (no confirmation)"


# ─── Debugger Tools ───

def _require_dbg() -> DebuggerState:
    global _dbg_state
    if _dbg_state is None:
        _dbg_state = DebuggerState()
    return _dbg_state


@mcp.tool()
async def amiga_debug_attach(target: str) -> str:
    """Attach the remote debugger to an Amiga task by name or hex address.

    Args:
        target: Task name (e.g. 'bouncing_ball') or hex address (e.g. '0x00207a00')
    """
    conn, state, bus = _require_connected()
    dbg = _require_dbg()

    # Subscribe before sending to avoid race
    async with bus.subscribe("dbg_state", "err") as queue:
        conn.send({"type": "DBGATTACH", "target": target})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "DBGATTACH" in data.get("context", ""):
                    return f"Attach failed: {data.get('message', '?')}"
                if evt == "dbg_state":
                    dbg.update_from_state(data)
                    return f"Attached to '{dbg.target_name}' — debugger ready"
            except asyncio.TimeoutError:
                break

    return "Attach sent (no confirmation received)"


@mcp.tool()
async def amiga_debug_detach() -> str:
    """Detach the remote debugger, restoring all breakpoints and resuming the target."""
    conn, state, bus = _require_connected()
    dbg = _require_dbg()

    async with bus.subscribe("dbg_detached") as queue:
        conn.send({"type": "DBGDETACH"})
        try:
            await asyncio.wait_for(queue.get(), timeout=5.0)
            msg = True
        except asyncio.TimeoutError:
            msg = False
    dbg.reset()
    return "Debugger detached" if msg else "Detach sent"


@mcp.tool()
async def amiga_set_breakpoint(address: str, project: str | None = None) -> str:
    """Set a breakpoint at a hex address or symbol name.

    Args:
        address: Hex address (e.g. '00207a00') or function name to resolve via symbols
        project: Project name for symbol resolution (optional)
    """
    conn, state, bus = _require_connected()

    # Try to resolve symbol name to address
    resolved_addr = address
    if not all(c in "0123456789abcdefABCDEF" for c in address):
        try:
            from .symbols import _loaded_tables
            for proj_name, sym_table in _loaded_tables.items():
                if project and proj_name != project:
                    continue
                for sym in sym_table.symbols:
                    if sym.name == address:
                        resolved_addr = f"{sym.address:08x}"
                        break
                if resolved_addr != address:
                    break
        except Exception:
            pass
        if resolved_addr == address:
            return f"Symbol '{address}' not found. Use hex address or load symbols first."

    async with bus.subscribe("dbg_bpinfo", "err") as queue:
        conn.send({"type": "BPSET", "address": resolved_addr})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "err" and "BPSET" in data.get("context", ""):
                    return f"Failed: {data.get('message', '?')}"
                if evt == "dbg_bpinfo":
                    addr = data.get("address", 0)
                    bp_id = data.get("id", 0)
                    sym_info = ""
                    if resolved_addr != address:
                        sym_info = f" ({address})"
                    return f"Breakpoint #{bp_id} set at 0x{addr:08X}{sym_info}"
            except asyncio.TimeoutError:
                break

    return "Breakpoint command sent (no confirmation)"


@mcp.tool()
async def amiga_clear_breakpoint(id_or_address: str) -> str:
    """Remove a breakpoint by ID number or hex address.

    Args:
        id_or_address: Breakpoint ID (e.g. '0') or hex address (e.g. '00207a00')
    """
    conn, state, bus = _require_connected()
    async with bus.subscribe("ok", "err") as queue:
        conn.send({"type": "BPCLEAR", "id": id_or_address})
        deadline = asyncio.get_event_loop().time() + 5.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "ok" and "BPCLEAR" in data.get("context", ""):
                    return "Breakpoint cleared"
                if evt == "err" and "BPCLEAR" in data.get("context", ""):
                    return f"Failed: {data.get('message', '?')}"
            except asyncio.TimeoutError:
                break
    return "Clear command sent"


@mcp.tool()
async def amiga_list_breakpoints() -> str:
    """List all active breakpoints."""
    conn, state, bus = _require_connected()
    dbg = _require_dbg()

    msg = None
    async with bus.subscribe("dbg_bplist") as queue:
        conn.send({"type": "BPLIST"})
        try:
            _, msg = await asyncio.wait_for(queue.get(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
    if msg:
        bps = msg.get("breakpoints", [])
        if not bps:
            return "No breakpoints set"
        lines = [f"Breakpoints ({len(bps)}):"]
        for bp in bps:
            addr = bp.get("address", 0)
            bp_id = bp.get("id", 0)
            enabled = "enabled" if bp.get("enabled") else "disabled"
            lines.append(f"  #{bp_id}  0x{addr:08X}  [{enabled}]  orig=0x{bp.get('originalWord', 0):04X}")
        return "\n".join(lines)
    return "No response"


@mcp.tool()
async def amiga_step() -> str:
    """Single-step one instruction. Returns registers and source location after step."""
    conn, state, bus = _require_connected()
    dbg = _require_dbg()

    msg = None
    async with bus.subscribe("dbg_stop") as queue:
        conn.send({"type": "DBGSTEP"})
        try:
            _, msg = await asyncio.wait_for(queue.get(), timeout=30.0)
        except asyncio.TimeoutError:
            pass
    if msg:
        dbg.update_from_stop(msg)
        result = f"Stopped: {dbg.stop_reason} at PC=0x{dbg.pc:08X}\n\n"
        result += dbg.format_regs()
        # Try source annotation
        try:
            from .symbols import _loaded_tables
            if _loaded_tables:
                sym_table = list(_loaded_tables.values())[0]
                sym = sym_table.lookup_address(dbg.pc)
                src = sym_table.lookup_source_line(dbg.pc)
                if sym:
                    result += f"\n\nSymbol: {sym}"
                if src:
                    result += f"\nSource: {src[0]}:{src[1]}"
        except Exception:
            pass
        if dbg.warnings:
            result += "\n\nWarnings: " + ", ".join(dbg.warnings)
        return result
    return "Step sent (no stop received — target may still be running)"


@mcp.tool()
async def amiga_next() -> str:
    """Step over a function call. Returns registers and source location."""
    conn, state, bus = _require_connected()
    dbg = _require_dbg()

    msg = None
    async with bus.subscribe("dbg_stop") as queue:
        conn.send({"type": "DBGNEXT"})
        try:
            _, msg = await asyncio.wait_for(queue.get(), timeout=30.0)
        except asyncio.TimeoutError:
            pass
    if msg:
        dbg.update_from_stop(msg)
        result = f"Stopped: {dbg.stop_reason} at PC=0x{dbg.pc:08X}\n\n"
        result += dbg.format_regs()
        try:
            from .symbols import _loaded_tables
            if _loaded_tables:
                sym_table = list(_loaded_tables.values())[0]
                sym = sym_table.lookup_address(dbg.pc)
                src = sym_table.lookup_source_line(dbg.pc)
                if sym:
                    result += f"\n\nSymbol: {sym}"
                if src:
                    result += f"\nSource: {src[0]}:{src[1]}"
        except Exception:
            pass
        if dbg.warnings:
            result += "\n\nWarnings: " + ", ".join(dbg.warnings)
        return result
    return "Next sent (no stop received)"


@mcp.tool()
async def amiga_continue() -> str:
    """Resume execution until the next breakpoint is hit."""
    conn, state, bus = _require_connected()
    dbg = _require_dbg()

    # Subscribe before sending to avoid race
    async with bus.subscribe("dbg_running", "dbg_stop") as queue:
        conn.send({"type": "DBGCONT"})
        deadline = asyncio.get_event_loop().time() + 2.0
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                break
            try:
                evt, data = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt == "dbg_running":
                    dbg.stopped = False
                    return "Target resumed — will notify on breakpoint hit"
                if evt == "dbg_stop":
                    dbg.update_from_stop(data)
                    return f"Immediately stopped: {dbg.stop_reason} at PC=0x{dbg.pc:08X}\n\n{dbg.format_regs()}"
            except asyncio.TimeoutError:
                break

    return "Continue sent"


@mcp.tool()
async def amiga_backtrace(project: str | None = None) -> str:
    """Get an annotated call stack backtrace.

    Args:
        project: Project name for symbol resolution (optional)
    """
    conn, state, bus = _require_connected()
    dbg = _require_dbg()

    msg = None
    async with bus.subscribe("dbg_bt") as queue:
        conn.send({"type": "DBGBT"})
        try:
            _, msg = await asyncio.wait_for(queue.get(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
    if msg:
        dbg.update_backtrace(msg.get("frames", []))
        # Annotate with symbols
        try:
            from .symbols import _loaded_tables
            for proj_name, sym_table in _loaded_tables.items():
                if project and proj_name != project:
                    continue
                annotate_with_symbols(dbg, sym_table)
                break
        except Exception:
            pass
        return f"Backtrace ({msg.get('depth', 0)} frames):\n{dbg.format_backtrace()}"
    return "No backtrace response"


# ─── FS-UAE Native Debugger Tools (patched fs-uae only) ───
# These wrap the HTTP RPC exposed by https://github.com/geekychris/fsuae_remote_patch
# and operate at the *emulator* level — they can pause Kickstart ROM, set
# hardware watchpoints, dump 68k registers, etc. — independent of the
# AmigaBridge daemon running inside Amiga RAM. When the stock fs-uae build
# is in use, every tool returns a clear "not available" message instead of
# silently hanging.

import json as _json


def _rpc_unavailable() -> str:
    """Render a uniform error explaining how to enable the patched build."""
    if _fsuae_rpc is None:
        return ("FS-UAE RPC client not initialized. Restart devbench after "
                "setting [fsuae_rpc] enabled = \"on\" in devbench.toml.")
    snap = _fsuae_rpc.snapshot()
    return (
        f"FS-UAE RPC not available (status={snap['status']}, "
        f"probing {snap['base_url']}).\n"
        "This feature requires the patched fs-uae build from "
        "https://github.com/geekychris/fsuae_remote_patch and the "
        "FSUAE_RPC_PORT env var set when launching. Devbench sets it "
        "automatically when [fsuae_rpc] enabled is \"auto\" or \"on\"; "
        "stock fs-uae ignores the env var and this feature stays disabled."
    )


def _rpc_render(body: dict[str, Any]) -> str:
    """Pretty-print a JSON-RPC response."""
    if not body.get("ok", False):
        return f"Error: {body.get('err', 'unknown')}"
    return _json.dumps(body, indent=2)


@mcp.tool()
async def amiga_fsuae_status() -> str:
    """Get the FS-UAE remote-debug RPC status (available/unavailable/disabled).

    Always succeeds. Use this to check whether the patched fs-uae build is
    in use before calling other amiga_fsuae_* tools.
    """
    if _fsuae_rpc is None:
        return "FS-UAE RPC client not initialized."
    await _fsuae_rpc.probe()
    return _json.dumps(_fsuae_rpc.snapshot(), indent=2)


@mcp.tool()
async def amiga_fsuae_pause() -> str:
    """Pause the FS-UAE emulator (sticky — survives until amiga_fsuae_resume)."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.pause())


@mcp.tool()
async def amiga_fsuae_resume() -> str:
    """Resume the FS-UAE emulator. Auto-rearms installed watchpoints."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.resume())


@mcp.tool()
async def amiga_fsuae_step(n: int = 1, mode: str | None = None) -> str:
    """Step the FS-UAE CPU.

    n: number of instructions (default 1)
    mode: 'over' to step over JSR/BSR, 'out' to step until return
    """
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.step(n=n, mode=mode))


@mcp.tool()
async def amiga_fsuae_reset(hard: bool = True) -> str:
    """Reset the emulator. hard=True is power-on (RAM cleared); False is soft."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.reset(hard=hard))


@mcp.tool()
async def amiga_fsuae_cpu() -> str:
    """Read the 68k CPU registers (D0-D7, A0-A7, PC, SR, USP, ISP). Pause first for stable read."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.cpu())


@mcp.tool()
async def amiga_fsuae_cpu_state() -> str:
    """Check whether the emulator is paused or running."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.state())


@mcp.tool()
async def amiga_fsuae_set_register(reg: str, value: str) -> str:
    """Write a CPU register. reg = 'd0'..'d7', 'a0'..'a7', 'pc', 'sr', 'usp', 'isp'."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.cpu_write(reg, value))


@mcp.tool()
async def amiga_fsuae_mem_read(addr: str, length: int = 64) -> str:
    """Read emulated memory directly via fs-uae's debug memory accessor.

    Unlike amiga_memory_read, this works without the bridge daemon — useful
    for inspecting Kickstart ROM or memory during early boot. Returns hex.

    addr: '0xC0' / '$C0' / '192'   length: 1..65536
    """
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.mem_read(addr, length))


@mcp.tool()
async def amiga_fsuae_mem_write(addr: str, hex_bytes: str) -> str:
    """Write bytes to emulated memory. hex_bytes is a contiguous hex string (e.g. 'DEADBEEF'). Pause first for safety."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.mem_write(addr, hex_bytes))


@mcp.tool()
async def amiga_fsuae_disasm(addr: str = "pc", count: int = 16,
                             annotate: bool = True, library: str | None = None) -> str:
    """Disassemble 68k instructions.

    addr: 'pc' or hex/decimal address    count: 1..256 instructions
    annotate: add 'JSR -$xxx(A6)' → 'exec.OpenLibrary()' style hints
    library: override the preferred FD library for annotation
    """
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    body = await _fsuae_rpc.disasm(addr=addr, count=count, annotate=annotate, library=library)
    if not body.get("ok"):
        return _rpc_render(body)
    # Render lines plainly for readability
    lines = body.get("lines") or body.get("disasm") or []
    if isinstance(lines, list) and lines and isinstance(lines[0], dict):
        out = []
        for ln in lines:
            text = ln.get("text") or f"{ln.get('addr','')}  {ln.get('bytes','')}  {ln.get('insn','')}"
            if ln.get("annotation"):
                text += f"   ; {ln['annotation']}"
            out.append(text)
        return "\n".join(out)
    return _rpc_render(body)


@mcp.tool()
async def amiga_fsuae_custom() -> str:
    """Snapshot the Amiga chipset custom registers (DMACON, INTENA/REQ, BPLCONx, copper/bitplane ptrs, beam pos)."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.custom())


@mcp.tool()
async def amiga_fsuae_memmap() -> str:
    """Memory region map (chip/slow/fast/ROM/IO/unmapped). Read before a memory write to verify the region accepts writes."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.memmap())


@mcp.tool()
async def amiga_fsuae_stack(depth: int = 32) -> str:
    """Read longwords from (A7) with code/data heuristic tagging. depth 1..1024."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.stack(depth=depth))


@mcp.tool()
async def amiga_fsuae_breakpoint_add(addr: str, skip: int = 0, oneshot: bool = False) -> str:
    """Install a CPU PC breakpoint via fs-uae (independent of the bridge daemon).

    Works on Kickstart ROM and pre-boot code. Up to 20 active.

    skip: silently ignore the first N hits (use for high-frequency routines)
    oneshot: auto-clear after the first fire
    """
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.bp_add(addr, skip=skip, oneshot=oneshot))


@mcp.tool()
async def amiga_fsuae_breakpoint_list() -> str:
    """List active FS-UAE breakpoints with hit counts and remaining skip counts."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.bp_list())


@mcp.tool()
async def amiga_fsuae_breakpoint_clear() -> str:
    """Remove all FS-UAE breakpoints."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.bp_clear())


@mcp.tool()
async def amiga_fsuae_breakpoint_by_symbol(name: str, project: str | None = None,
                                            skip: int = 0, oneshot: bool = False) -> str:
    """Install a fs-uae CPU breakpoint at a function or symbol of a running program.

    The program must be running in the guest: AmigaOS loads it wherever it
    finds memory, and the breakpoint goes to the symbol's offset in its hunk
    plus that hunk's load address, read from the guest's process list.
    Static functions are found through the DWARF of a -g build.

    name: function/symbol name (e.g. "draw_ball" or "main")
    project: the project the program is built from; without it, the project
        whose symbols amiga_load_symbols loaded and that defines name
    skip/oneshot: same semantics as amiga_fsuae_breakpoint_add
    """
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    from .fsuae_symbols import symbol_breakpoint
    return _rpc_render(await symbol_breakpoint(_fsuae_rpc, name, project, skip=skip, oneshot=oneshot))


@mcp.tool()
async def amiga_fsuae_watchpoint_add(addr: str, size: int = 1, rwi: str = "RW",
                                     mustchange: bool = False,
                                     val: str | None = None,
                                     valmask: str | None = None) -> str:
    """Install a memory watchpoint. Pauses on any matching access in [addr, addr+size).

    rwi: any combination of R, W, I (e.g. 'W', 'RW', 'RWI')
    mustchange: fire only when a write actually changes the value (skip clr.l etc.)
    val/valmask: fire only when the written value matches val under valmask
    """
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.wp_add(
        addr, size=size, rwi=rwi, mustchange=mustchange, val=val, valmask=valmask,
    ))


@mcp.tool()
async def amiga_fsuae_watchpoint_list() -> str:
    """List active FS-UAE watchpoints."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.wp_list())


@mcp.tool()
async def amiga_fsuae_watchpoint_last() -> str:
    """Details (addr, PC, value) of the most recent watchpoint hit."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.wp_last())


@mcp.tool()
async def amiga_fsuae_watchpoint_clear() -> str:
    """Remove all FS-UAE watchpoints."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.wp_clear())


@mcp.tool()
async def amiga_fsuae_state_save(path: str) -> str:
    """Save emulator state snapshot to an absolute path (.uss file)."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.state_save(path))


@mcp.tool()
async def amiga_fsuae_state_load(path: str) -> str:
    """Restore emulator state from an absolute path."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.state_load(path))


@mcp.tool()
async def amiga_fsuae_symbol_lookup(addr: str) -> str:
    """Look up a well-known Amiga address (DFF000 chipset, BFExxx CIA, exception vectors)."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.symbol_lookup(addr))


@mcp.tool()
async def amiga_fsuae_fd_lookup(offset: int, library: str = "exec") -> str:
    """Look up an AmigaOS library function by negative offset (e.g. -552 → exec.OpenLibrary)."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.fd_lookup(offset, library=library))


@mcp.tool()
async def amiga_fsuae_fd_load(path: str, library: str) -> str:
    """Load an .fd file from disk and register it under `library` for disassembler annotation."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.fd_load(path, library))


@mcp.tool()
async def amiga_fsuae_fd_libraries() -> str:
    """List loaded FD libraries with function counts."""
    if not _fsuae_rpc or not _fsuae_rpc.available:
        return _rpc_unavailable()
    return _rpc_render(await _fsuae_rpc.fd_libraries())


# ─── Emulator lifecycle (local FS-UAE or remote SSH-driven) ─────────

def _emu_or_error() -> str | None:
    if _emulator is None:
        return "No emulator manager configured."
    return None


@mcp.tool()
async def amiga_emulator_status() -> str:
    """Report whether the (local or remote) emulator is running and how it's controlled."""
    err = _emu_or_error()
    if err:
        return err
    s = _emulator.get_status()
    kind = "remote (SSH)" if s.get("remote") else "local subprocess"
    running = "RUNNING" if s.get("running") else "STOPPED"
    parts = [f"Emulator: {running} ({kind})"]
    if s.get("binary"):
        parts.append(f"  binary: {s['binary']}")
    if s.get("uptime") is not None:
        parts.append(f"  uptime: {s['uptime']}s")
    if s.get("ready_probe"):
        parts.append(f"  ready probe: {s['ready_probe']}")
    if s.get("pid"):
        parts.append(f"  pid: {s['pid']}")
    return "\n".join(parts)


@mcp.tool()
async def amiga_emulator_start() -> str:
    """Bring the emulator up. For pi-amikit this SSHes the start_cmd and
    falls back to a full reboot if the bridge port doesn't respond in time."""
    err = _emu_or_error()
    if err:
        return err
    if _emulator.is_running:
        return "Emulator already running."
    ok = await _emulator.start()
    if ok:
        return "Emulator started."
    return "Emulator failed to start — check the devbench log for details."


@mcp.tool()
async def amiga_emulator_stop() -> str:
    """Stop the emulator (local kill, or remote stop_cmd for pi-amikit)."""
    err = _emu_or_error()
    if err:
        return err
    if not _emulator.is_running:
        return "Emulator already stopped."
    ok = await _emulator.stop()
    return "Emulator stopped." if ok else "Emulator did not stop cleanly."


@mcp.tool()
async def amiga_emulator_restart() -> str:
    """Stop, wait, and start the emulator."""
    err = _emu_or_error()
    if err:
        return err
    ok = await _emulator.restart()
    return "Emulator restarted." if ok else "Emulator restart failed."
