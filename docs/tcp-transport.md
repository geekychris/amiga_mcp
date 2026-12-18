<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Chris Collins <chris@hitorro.com> -->

# TCP/RoadShow Transport (network instead of serial)

The `amiga-bridge` daemon can talk to `amiga-devbench` over TCP/IP using the
Amiga's `bsdsocket.library` (RoadShow, AmiTCP, Miami, or an emulator's bsdsocket
emulation) instead of a serial cable. There are two TCP topologies, differing
only in who opens the connection:

- **Server mode (default TCP)** — the Amiga **listens**; devbench connects in.
- **Client mode** (`CLIENT <ip:port>` / `[serial] mode = "server"`) — the
  **direction is flipped**: devbench listens, and the Amiga **dials out**.
  Use this where inbound connections to the Amiga are not reliably available
  (PPP via RoadShow, e.g. the NanoMig).

The serial path is unchanged — running the daemon with no arguments still uses
`serial.device` exactly as before. TCP is opt-in via a command-line argument.

## On the Amiga
1. Have a TCP/IP stack running (RoadShow recommended; `bsdsocket.library` must be
   available).
2. Run the daemon in TCP mode:

       run >NIL: DH0:Dev/amiga-bridge TCP 2345

   - no args  → serial, 115200 baud (unchanged behavior)
   - `TCP`     → TCP server on the default port 2345
   - `TCP <port>` → TCP server on `<port>`

   The bridge status window logs `TCP: listening`, then `TCP: client connected`
   once devbench attaches.
3. Note the Amiga's IP (RoadShow: `ShowNetStatus`, or your router's DHCP table).

## On the host
Edit `devbench.toml`:

    [serial]
    mode = "tcp"
    host = "<amiga-ip>"   # the Amiga's LAN address
    port = 2345           # must match the daemon's TCP port

    [emulator]
    auto_start = false    # no emulator process to launch for real hardware

Start devbench (`python -m amiga_devbench`) and verify with the `amiga_ping`
MCP tool, then `amiga_sysinfo`.

## How it works
The daemon's transport is selected at startup behind a small dispatch layer
(`transport.c`): serial I/O via `serial_io.c`, or TCP via `net_io.c`. In TCP
mode the daemon creates a non-blocking listening socket bound to `INADDR_ANY`.
Its main loop already wakes at least every 200ms on a timer tick, and it polls
the transport (non-blocking `accept`/`recv`) on every wake, so the line protocol
above the transport is untouched and no reliance is placed on the stack's SIGIO
delivery (which proved unreliable on RoadShow). A single host client is served
at a time; a new connection replaces an existing one. On connect the daemon
sends `READY|1.0`.

## Testing without real hardware
WinUAE and FS-UAE provide a built-in `bsdsocket.library` emulation that maps
Amiga sockets to host sockets. Enable it, run `amiga-bridge TCP 2345` inside the
emulator, and point `devbench.toml` at `127.0.0.1:2345`. For a real RoadShow
stack under emulation, use a WinUAE configuration with a working TCP/IP setup.

## Client mode — the Amiga dials home

> Full guide (reconnect details, emulator testing, limitations): see
> [Client mode](client-mode.md). This section is the short version.

Some setups (notably PPP links via RoadShow, e.g. the NanoMig) put the Amiga
behind a point-to-point link where **inbound** connections are not reliably
available — but the Amiga *can* open **outbound** TCP connections to the host.
Client mode flips the connection direction for exactly that case:

- **DevBench (host)** listens on a TCP port (`[serial] mode = "server"`).
- **amiga-bridge (Amiga)** connects out to `IP:Port` as a TCP client.

### On the host
Edit `devbench.toml`:

    [serial]
    mode = "server"
    host = "0.0.0.0"   # bind address on the devbench host
    port = 1234        # devbench listens here; the Amiga connects in

Start devbench (`python -m amiga_devbench`) and watch for
`Listening for bridge client on <host>:<port> (server mode)`.

### On the Amiga

    run >NIL: DH0:Dev/amiga-bridge CLIENT 192.168.23.42:1234

The argument is a strict `<dotted-quad IPv4>:<port>`; bad input (including a
missing port, hostnames, or port 0) prints a usage message and exits — there is
no sensible default target to fall back to. The status window title shows
`TCP client <ip>:<port>`; connection state is reflected in the window and log
just like server-mode TCP.

### Reconnect behaviour
The direction of retrying is inverted too:

- **Amiga side:** if the connection drops (host restarts, PPP glitch), the
  daemon retries with exponential backoff (1s, 2s, 4s, … capped at 15s) and
  reconnects on its own — no manual restart. While disconnected the status
  window, IPC and heartbeat machinery keep running.
- **DevBench side:** instead of retrying to *connect*, it keeps *listening*
  for the Amiga to (re)connect. Only one bridge client is served at a time; a
  second connection that arrives while one is already being served is rejected
  (the first is kept — the bridge's backoff retry resolves the overlap).

The wire protocol is identical in both directions — the same line-based,
pipe-delimited messages (`CLOG`/`CVAR`/`HB`/`SYSINFO`/…), so the protocol
parser, MCP tools, web UI and watchdog need no changes. `SYSINFO`'s trailing
`transport` field reports `tcp-client` in this mode so the link is identifiable.

### Known limitation
The client connection is **unencrypted** — the bridge protocol carries no
authentication or TLS. PPP links are often private, but treat any network the
Amiga dials over as you would treat the serial cable: not a trust boundary for
secrets, and not exposed to the public internet.

