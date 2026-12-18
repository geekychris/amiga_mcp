<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Chris Collins <chris@hitorro.com> -->

# Amiga DevBench - Cross-Development Environment

## Project Overview
Amiga cross-development environment with MCP server integration for Codex.
Compiles C code on macOS/Linux/Windows via Docker, deploys to AmiKit emulator,
and provides real-time debug monitoring over serial/TCP.

## Architecture (Current)
- **amiga-bridge/**: Amiga-side daemon + client library (libbridge.a). Owns serial.device, IPC via MsgPorts.
  - `amiga-bridge/client/`: Client library apps link against (`ab_init`, `ab_log`, `ab_poll`, etc.)
- **amiga-devbench/**: Host-side Python server (MCP + web UI + serial protocol).
  - Run: `python3 -m amiga_devbench` or `make start`
  - Serves web UI at http://localhost:3000/, MCP at /mcp
- **examples/**: Git submodule — sample Amiga programs (games, demos, tools) using bridge client lib. Lives at [github.com/geekychris/amiga_games](https://github.com/geekychris/amiga_games). Clone with `--recurse-submodules` or run `git submodule update --init` after cloning.
- **docker/**: Dockerfile for cross-compilation environment.
- **scripts/**: Build, deploy, and test scripts.

### Deprecated (do NOT use)
- `amiga-debug-lib/` — Old C library, replaced by amiga-bridge client lib.
- `mcp-server/` — Old TypeScript MCP server, replaced by amiga-devbench.

## Build Requirements
- Docker with `amigadev/crosstools:m68k-amigaos` image
- Python 3.10+ for devbench (`pip install -e amiga-devbench`)
- AmiKit or FS-UAE with serial port exposed as TCP (default: `127.0.0.1:1234`)

## Build Commands
```bash
make setup        # One-time: pip install devbench
make start        # Start devbench (reads devbench.toml)
make bridge       # Build amiga-bridge daemon + libbridge.a
make examples     # Build example apps via Docker
make all          # Build everything
make clean        # Clean all build artifacts
```

## Amiga C Conventions
- Always use `-noixemul` flag (no Unix emulation, pure AmigaOS)
- Target 68020 with `-m68020`
- Include paths: `-I../../amiga-bridge/include`
- Link with: `-L../../amiga-bridge -lbridge -lamiga`
- Use `%ld` with `(long)` cast for printf (amiga.lib `%d` reads 16-bit WORD)
- Use `(long)` cast for all integer format specifiers

## Bridge Client API
```c
#include "bridge_client.h"
ab_init("app_name");                                    // Register with daemon
ab_register_var("name", AB_TYPE_I32, &variable);        // Expose variable
ab_register_hook("name", "description", callback_fn);   // Register remote hook
ab_register_memregion("name", ptr, size);               // Expose memory region
AB_I("format %ld", (long)val);                          // Log info message
ab_poll();                                              // Process bridge messages (call each frame)
ab_cleanup();                                           // Disconnect
```

## Bridge Protocol
Line-based text protocol over serial/TCP, pipe-delimited fields.

### Amiga → Host
- `CLOG|client|level|tick|message` — Client log message
- `CVAR|client|name|type|value` — Variable report
- `HB|tick|free_chip|free_fast` — Heartbeat (three fields)
- `CAPABILITIES|version|protocolLevel|maxLine|commands|platform|features|profiles` — Protocol level 2 (v1.21+); level 1 stops after `commands`. The command list is honest per build: the PPC/OS4 daemon omits the verbs it cannot perform (debugger, crash, snoop, pools, chipset, Paula, `READREGS`, `LIBFUNCS`) and answers `ERR|Unknown command|<VERB>` for them. Lists built in `amiga-bridge/src/caps_util.c` (host-testable).
- `SYSINFO|chipFree|fastFree|chipTotal|fastTotal|execVer|execRev|cpuType|vblankHz|transport` — `transport` is `serial` or `tcp` (v1.21+)
- `INPUTPOS|x|y` — put the pointer at an absolute screen position via `IECLASS_POINTERPOS` (v1.22+); `INPUTMOVE` deltas are subject to Input Prefs mouse acceleration, `INPUTPOS` is exact
- `LISTCLIENTS|id|name|...` — Client enumeration
- `HOOK_RESULT|client|hook|status|result` — Hook call result

### Host → Amiga
- `GETVAR|client|name` — Read variable
- `SETVAR|client|name|value` — Write variable
- `CALLHOOK|client|hook|args` — Call registered hook
- `READMEMREG|client|name` — Read memory region
- `SCRIPT|script_text` — Execute AmigaDOS script
- `STOP|client` — Stop a client process

## Transport Modes

Three transports carry the protocol above; all are line-based and identical
on the wire, everything downstream of the byte stream works unchanged:

| Mode | Amiga side | DevBench side | Direction |
|---|---|---|---|
| Serial | `amiga-bridge [SERIAL [baud]]` (default) | `[serial] mode = "pty"` or serial passthrough | — |
| TCP (server) | `amiga-bridge TCP [port]` | `[serial] mode = "tcp"`, host/port of the Amiga | Amiga listens, DevBench connects in |
| TCP client mode | `amiga-bridge CLIENT <ip:port>` | `[serial] mode = "server"`, host/port = bind address | DevBench listens, **Amiga dials out** |

Client mode exists for setups where inbound connections to the Amiga are not
reliably available (PPP via RoadShow, e.g. the NanoMig). The Amiga reconnects
with exponential backoff (1s…15s) while DevBench keeps listening for the
dial-in; only one bridge client is served at a time (a second concurrent
connection is rejected). `SYSINFO`'s `transport` field reports `tcp-client`.
**Known limitation:** the client connection is unencrypted — see
[docs/tcp-transport.md](docs/tcp-transport.md) for the full walkthrough.

## Emulator Setup
- Sample FS-UAE config: `AmiKit-Debug.fs-uae` in project root (copy and customize)
- Key setting: `serial_port = tcp://0.0.0.0:1234` enables serial-over-TCP
- Emulator config path goes in `devbench.toml` under `[emulator] config = "..."`
- Once running, edit FS-UAE config from web UI: Settings tab → FS-UAE Config Editor
- AmiKit users: run `./scripts/configure-amikit.sh` for automatic setup
- See `/fsuae-setup` skill for detailed walkthrough

## Deploy
Binaries deploy to AmiKit shared folder:
`/Applications/AmiKit.app/Contents/SharedSupport/prefix/drive_c/AmiKit/Dropbox/Dev/`
Amiga sees this as `DH2:Dev/`

## Testing Without Emulator
```bash
python3 -m amiga_devbench --simulator   # Starts with fake Amiga on TCP 1234
```

## Codex MCP Config
Register the stdio launcher, which starts DevBench when it isn't running:

```bash
codex mcp add amiga-dev -- "$PWD/.venv/bin/python" -m amiga_devbench.mcp_stdio \
    --project-root "$PWD" --config "$PWD/devbench.local.toml" --no-emulator
```

Or, with DevBench already running, `codex mcp add amiga-dev --url http://localhost:3000/mcp`.

Codex reads `config.toml`; the repository's `.mcp.json` is for Claude Code.
See [MCP client setup](docs/using-the-mcp.md) for both clients and
[installation](docs/quickstart.md) for the virtual environment and local config.

## Windows Quick Start
Follow [Install DevBench](docs/quickstart.md) for PowerShell commands using
an isolated Python environment, then [MCP client setup](docs/using-the-mcp.md).
Target-specific setup is in [Target setup](docs/targets.md).
