<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Chris Collins <chris@hitorro.com> -->

# Client Mode — the Amiga dials home (reverse TCP)

The [TCP transport](tcp-transport.md) guide covers both network topologies;
this is the dedicated entry for **client mode**, where the connection
direction is flipped: **DevBench listens, the Amiga connects out.**

Why: some real-world setups (PPP via RoadShow, e.g. the NanoMig) put the
Amiga behind a point-to-point link where **inbound** connections to it are
not reliably available — but the Amiga *can* open **outbound** TCP
connections to the host. Client mode exists for exactly that case. The wire
protocol is untouched — the same line-based, pipe-delimited messages
(`CLOG`/`CVAR`/`HB`/`SYSINFO`/…) — so the protocol parser, MCP tools, web UI
and watchdog work unchanged.

## On the host
1. Have a TCP/IP stack available on the host (any normal machine will do —
   this side is plain Python sockets).
2. Edit `devbench.toml`:

       [serial]
       mode = "server"
       host = "0.0.0.0"   # bind address on the devbench host
       port = 1234        # devbench listens here; the Amiga connects in

   `host`/`port` become the bind address/port.
3. Start DevBench (`python3 -m amiga_devbench --config devbench.toml`) and
   look for the listening banner:

       Listening for bridge client on 0.0.0.0:1234 (server mode) ...

   While you wait for the dial-in, `/api/status` (and the web UI) report
   `mode: "server"` with `listening: true` and `connected: false`.

## On the Amiga
1. Have a TCP/IP stack running (RoadShow recommended; `bsdsocket.library`
   must be available).
2. Run the daemon in client mode, pointing at the host that is listening:

       run >NIL: DH0:Dev/amiga-bridge CLIENT 192.168.23.42:1234

   - The argument is a strict `<dotted-quad IPv4>:<port>`: four octets
     0..255, port 1..65535. Hostnames, IPv6 literals and port 0 are refused.
   - Bad input (including a missing argument) prints a usage message and
     exits — there is no sensible default target to fall back to, unlike
     `TCP` (default port 2345) or `SERIAL` (default 115200).
   - The status window title shows `TCP client <ip>:<port>`, and connection
     state is reflected in the window and log lines just like server-mode
     TCP (`TCP client: dialing out to ...`, `TCP client: connected to ...`,
     `TCP client: peer closed — retrying in Ns`).

## How it works
- **DevBench side:** `SerialConnection.connect_server()` binds the port with
  `asyncio.start_server()` and feeds every accepted connection through the
  exact same read loop / message handling / watchdog as TCP mode
  (`amiga-devbench/amiga_devbench/serial_conn.py`). Only one bridge client
  is served at a time: a second connection that arrives while one is already
  being served is rejected and the first is kept — the bridge's own backoff
  retry resolves the overlap.
- **Amiga side:** a third transport, `TRANSPORT_TCP_CLIENT`, dispatched
  alongside serial and TCP-server mode (`amiga-bridge/src/transport.c`).
  Its backend (`amiga-bridge/src/net_client_io.c`) uses `socket()` +
  non-blocking `connect()` instead of `bind()`/`listen()`/`accept()` — a
  dead host must not freeze the daemon's main loop or its status window.
  The `ip:port` argument is parsed by the host-testable `netaddr_util.c`
  (covered by `make host-tests`).
- `SYSINFO`'s trailing `transport` field reports `tcp-client` in this mode,
  so the link is identifiable on the host.

## Reconnect behaviour
The direction of retrying is inverted:

- **Amiga side:** on a drop (host restarts, PPP glitch) the daemon retries
  with exponential backoff — 1s, 2s, 4s, … capped at 15s — and reconnects on
  its own; no manual restart. While disconnected the status window, IPC and
  heartbeat machinery keep running.
- **DevBench side:** instead of retrying to *connect*, it keeps *listening*
  for the Amiga to (re)connect. Killing the Amiga-side connection (or the
  emulator) returns DevBench to the listening state; the next dial-in is
  served without restarting either side.

## Testing without real hardware
- Emulators with a built-in `bsdsocket.library` emulation (FS-UAE, WinUAE,
  Amiberry's `bsdsocket_emu`) can run the daemon's client mode: the guest's
  `connect()` calls are proxied to host sockets. With Amiberry's SLIRP
  networking the host is typically reachable at the gateway address
  (`10.0.2.2`), or use the host's LAN IP — if neither works, check your
  stack's routing before suspecting the bridge.
- Without any emulator, a raw socket client can stand in for the bridge — it
  only has to speak the same lines:

      python3 -c 'import socket,time; s=socket.create_connection(("127.0.0.1",1234)); s.sendall(b"READY|1.0\nHB|1|100000|200000\n"); time.sleep(5)'

  then watch `/api/status` flip to `connected: true` with a heartbeat.

## Known limitations
- The client connection is **unencrypted** — the bridge protocol carries no
  authentication or TLS. PPP links are often private, but treat any network
  the Amiga dials over as you would treat the serial cable: not a trust
  boundary for secrets, and not something to expose to the public internet.
- The `CLIENT` argument takes a literal IPv4 address; name resolution is
  deliberately not performed at transport startup.
- Client mode targets the classic m68k build first; the PPC/OS4 build
  compiles the same sources but is not feature-parity tested for it.

## See also
- [TCP transport](tcp-transport.md) — both topologies side by side
- [Target setup](targets.md) — where client mode fits among the profiles
- [Architecture](architecture.md) — where `SerialConnection` sits