<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Chris Collins <chris@hitorro.com> -->

# Amiga DevBench - Cross-Development Environment

## Project Overview
Amiga cross-development environment with MCP server integration for Claude Code.
Compiles C code on macOS/Linux/Windows via Docker, deploys to Amiga emulators,
and provides real-time debug monitoring over serial/TCP.

**Two target architectures supported:**
- **Classic 68k** (AmigaOS 3.x) on FS-UAE / AmiKit — the original path
- **PowerPC OS4** (AmigaOS 4.1) on QEMU sam460ex — newer path, see
  [`docs/amigaos4-setup.md`](docs/amigaos4-setup.md) and
  [`docs/quickstart.md`](docs/quickstart.md)

Switch between them with `python3 -m amiga_devbench --profile <name>`
(profiles live in `devbench.toml`). The web UI header shows the active
profile + target arch as a coloured badge.

## Architecture (Current)
- **amiga-bridge/**: Amiga-side daemon + client library (libbridge.a). Owns serial.device, IPC via MsgPorts.
  - `amiga-bridge/client/`: Client library apps link against (`ab_init`, `ab_log`, `ab_poll`, etc.)
- **amiga-devbench/**: Host-side Python server (MCP + web UI + serial protocol).
  - `amiga_devbench/amiforge_tools.py`: the `amiforge_*` MCP tools that drive the [AmiForge](https://github.com/geekychris/amiforge) IDE through its ARexx port (tests: `tests/test_amiforge_tools.py`; reference: `docs/mcp-tools.md`).
  - Run: `scripts/start.sh` (both targets; see SETUP.md) or `make devbench` (one, active profile)
  - Serves the web UI and MCP (`/mcp`) on the port its profile is started with: `scripts/start.sh` uses :3000 for AmigaOS 4 (qemu-os4) and :3001 for classic 68k (local-fsuae); a plain `python3 -m amiga_devbench` uses :3000
- **examples/**: Git submodule — sample Amiga programs (games, demos, tools) using bridge client lib. Lives at [github.com/geekychris/amiga_games](https://github.com/geekychris/amiga_games). Clone with `--recurse-submodules` or run `git submodule update --init` after cloning.
- **docker/**: Dockerfile for cross-compilation environment.
- **scripts/**: Build, deploy, and test scripts.

### Related repos (separate from this checkout)
- **[github.com/geekychris/python-amigaos4](https://github.com/geekychris/python-amigaos4)** — CPython 3.12 port for AmigaOS 4.1 PPC. Uses the same walkero cross-compile toolchain; will eventually integrate with the bridge client for scriptable Amiga automation from devbench.

### Deprecated (do NOT use)
- `amiga-debug-lib/` — Old C library, replaced by amiga-bridge client lib.
- `mcp-server/` — Old TypeScript MCP server, replaced by amiga-devbench.

## Build Requirements

**Classic 68k target:**
- Docker with `amigadev/crosstools:m68k-amigaos` image
- Python 3.10+ for devbench (`pip install -e amiga-devbench`)
- AmiKit or FS-UAE with serial port exposed as TCP (default: `127.0.0.1:1234`)

**PowerPC OS4 target (additional):**
- Docker with `walkero/amigagccondocker:os4-gcc11-{arm64,amd64}` (host-arch-dependent)
- QEMU with sam460ex machine (`brew install qemu`)
- `lha` for extracting the OS4 install ISO from Hyperion (`brew install lha`)
- Python `amitools` (via pip, for reading/writing HDF hardfiles from macOS)
- AmigaOS 4.1 Final Edition — commercial, from Hyperion Entertainment

**One-shot install of all Docker images (both arches + gdb-multiarch):**
```
scripts/install-toolchains.sh
```

## Setup and startup (see SETUP.md)
```bash
scripts/setup.sh [68k|os4|all]     # install deps, toolchains, build + deploy the bridges (make setup)
scripts/doctor.sh [68k|os4|all]    # check prerequisites, with a fix for each problem (make doctor)
scripts/start.sh [68k|os4|all]     # devbench + emulator, waits for the bridge (make start / start-68k / start-os4)
scripts/start.sh status | stop     # (make status / make stop)
```
Ports: AmigaOS 4 devbench :3000 (profile qemu-os4), classic 68k devbench :3001 (profile local-fsuae).
`make devbench` is the old single `python3 -m amiga_devbench` on the active profile.

## Build Commands

**Classic 68k (default):**
```bash
make setup        # One-time: scripts/setup.sh (everything)
make start        # scripts/start.sh: both devbenches + emulators
make bridge       # Build amiga-bridge daemon + libbridge.a (68k)
make examples     # Build example apps via Docker (68k)
make all          # Build everything (68k)
make clean        # Clean all build artifacts
```

**PowerPC OS4:**
```bash
scripts/install-toolchains.sh                     # one-time: docker pulls
scripts/build-bridge-ppc.sh                       # build amiga-bridge daemon + libbridge (PPC)
scripts/build-example-ppc.sh hello_world          # build a single example (PPC)
scripts/build-example-ppc.sh void_trader          # ditto (needs OS4-porting per example)

# Devbench with the OS4 profile
python3 -m amiga_devbench --profile qemu-os4

# Boot the OS4 emulator (QEMU sam460ex)
scripts/start-qemu-os4.sh                         # normal boot
scripts/start-qemu-os4.sh --install               # boot install CD (first time)
scripts/start-qemu-os4.sh --gdb                   # boot + open GDB stub on TCP 1234

# Deploy into the dev HDF (works while OS4 is running — auto diskchange)
scripts/deploy-os4.sh path/to/binary target-name

# Debug PPC binary via QEMU's GDB stub (from --gdb launch)
scripts/gdb-os4.sh amiga-bridge/amiga-bridge      # gdb-multiarch attached
```

## Amiga C Conventions (classic 68k)
- Always use `-noixemul` flag (no Unix emulation, pure AmigaOS)
- Target 68020 with `-m68020`
- Include paths: `-I../../amiga-bridge/include`
- Link with: `-L../../amiga-bridge -lbridge -lamiga`
- Use `%ld` with `(long)` cast for printf (amiga.lib `%d` reads 16-bit WORD)
- Use `(long)` cast for all integer format specifiers
- `-lamiga` brings in amiga.lib's `sprintf`, which replaces libnix's: its `%d`
  reads a 16-bit WORD. Code with plain `%d` (e.g. the 3DO ports' game code)
  must not link amiga.lib; reach the chip registers via
  `(*(volatile struct Custom *)0xDFF000)` instead of amiga.lib's `custom`
- Paula's audio registers are write-only: keep the volume/period you set in a
  variable rather than reading `custom.aud[n].ac_vol` back
- Examples whose Makefile builds both arches (planet_chomp, rolling_steel,
  spectral_keep, terra_strike): `scripts/build-example-68k.sh <name>` runs
  `make ARCH=m68k`

## Amiga C Conventions (PPC OS4)
- Compile with `-mcrt=newlib -O2 -mcpu=powerpc -Wall -D__PPC__ -D__USE_INLINE__ -D__USE_OLD_TIMEVAL__`
- **Never `-mcpu=440` or `-mcpu=440fp`.** With them GCC inlines string
  functions (`strlen`, `strcat`, ...) using `dlmzb.`, a 440/460-only
  instruction: it runs on QEMU's sam460ex, so tests pass, but real X5000
  (e5500), A1222 and G3/G4 machines crash with an illegal instruction
  (alert 0x80000004). Generic `-mcpu=powerpc` is hard float with this GCC 11
  and links against hard-float libraries (libm, `third_party/mesa-os4`).
  Check a binary: `ppc-amigaos-objdump -d <file> | grep -c dlmzb` must be 0
- OpenGL: no Warp3D driver exists for QEMU's SM502, so MiniGL can't be used.
  `third_party/mesa-os4/build.sh` builds software Mesa (OSMesa 7.8.2); see
  `examples/planet_chomp` (perspective 3D) and `examples/rolling_steel`
  (pre-projected orthographic faces + depth) for games that use it. For
  speed use `glDepthFunc(GL_LESS)` with flat shading and nothing else
  enabled (OSMesa's fast path), and a `$STACK` cookie of ~2 MB.
  `examples/spectral_keep` is the third 3DO port (software sprite compositing)
- **newlib `memcpy` bug on the QEMU guest:** a `memcpy` of >= ~300 KB can
  silently leave its last 256 KB uncopied (alignment-dependent; <= 200 KB
  was fine in tests). Copy big buffers with a plain loop
- `-D__USE_INLINE__` pulls in inline4/*.h so classic call names
  (`GetMsg`, `OpenWindow`, etc.) work as macros that dispatch to
  `IExec->GetMsg()` etc. Without it, you get "implicit declaration" wall.
- `-D__USE_OLD_TIMEVAL__` keeps `struct timerequest` fields `tr_node`
  / `tr_time` / `tv_secs` / `tv_micro` intact (OS4 renamed the base
  struct to `TimeRequest`/`TimeVal` to avoid POSIX collision).
- **Never** declare `struct ExecBase *SysBase`, `struct IntuitionBase
  *IntuitionBase`, `struct GfxBase *GfxBase`, or `struct DosLibrary
  *DOSBase` on PPC — OS4's `<proto/*>` already declares them as
  `struct Library *`. Gate any such declarations with `#ifndef __PPC__`.
- **Do not use `Delay(1)`** as a frame-pacing primitive — triggers DSI
  under our current -lauto / newlib setup. Root cause TBD; use a
  timer.device `TR_ADDREQUEST` for small delays.
- **`WaitTOF()` is not a vblank wait on the QEMU guest:** it returns about
  345 times a second, so a loop that waits on it spins the CPU and starves
  other tasks (bridge transfers dropped from 40 KB/s to 1.2 KB/s). Pace
  frames by sleeping on timer.device on a fixed schedule; see
  `examples/terra_strike/main_os4.c` (`sleep_us`)
- **No direct chip register access** (`custom.color[]`, `custom.dmacon`,
  `$DFF000`). sam460ex has no chip RAM. Use `graphics.library`
  (`WritePixel`, `RectFill`, `Draw`) or CGX APIs.
- **No inline `__asm("dN")` register captures** — 68k-only. If a
  source file uses these, gate it out of the PPC build (see how the
  amiga-bridge Makefile splits `DAEMON_SRCS_PORTABLE` vs
  `DAEMON_SRCS_68K_ONLY`).
- Same `%ld` + `(long)` cast rule applies — OS4 sprintf isn't any
  more forgiving of int-vs-long mixups than classic amiga.lib.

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

## Emulator Setup
- Sample FS-UAE config: `AmiKit-Debug.fs-uae` in project root (copy and customize)
- Key setting: `serial_port = tcp://0.0.0.0:1234` enables serial-over-TCP
- Emulator config path goes in `devbench.toml` under `[emulator] config = "..."`
- WinUAE's native debugger is configured in `[winuae_debug]` (`enabled`, `host`,
  `port`; profiles use `winuae_debug_*`); see `docs/winuae-debugger.md`
- Once running, edit FS-UAE config from web UI: Settings tab → FS-UAE Config Editor
- AmiKit users: run `./scripts/configure-amikit.sh` for automatic setup
- See `/fsuae-setup` skill for detailed walkthrough

## Deploy

**Classic 68k (AmiKit shared folder):**
`/Applications/AmiKit.app/Contents/SharedSupport/prefix/drive_c/AmiKit/Dropbox/Dev/`
Amiga sees this as `DH2:Dev/`.

**PowerPC OS4 (dev HDF via amitools):**
`~/AmigaOS4/amigaos4-dev.hdf` — devbench + `scripts/deploy-os4.sh`
write straight into the raw hardfile via `xdftool`. OS4 sees this as
`DH1:` (labelled `DevDrive:` after `init-dev-hdf.sh`).

**⚠️ Concurrency:** the deploy writes to the raw HDF from macOS while
OS4 (inside QEMU) has the same file open as a block device. Both sides
maintain their own cache of the filesystem, so a write from macOS
during OS4 operation can corrupt the on-disk state. `deploy-os4.sh`
detects an attached QEMU with `pgrep` and refuses by default; set
`FORCE=1` only when you accept the risk. The `diskchange DH1:` nudge
the script fires after a write only refreshes OS4's directory
listing — it does **not** make the write atomic or safe against a
concurrent read from OS4.

The `qemu-os4` profile in `devbench.toml` already points `deploy_dir`
at that HDF; MCP's `amiga_deploy` tool and the web UI's Deploy button
detect the `.hdf` suffix and shell out to `deploy-os4.sh` transparently.

## Two emulators at once
Run one devbench per emulator on different HTTP ports, e.g. OS4 on 3000
(`--profile qemu-os4 --no-emulator`) and FS-UAE on 3001
(`--profile local-fsuae --port 3001`). Each keeps its own PID file
(`/tmp/amiga-devbench[-PORT].pid`), so starting one no longer kills the other.

Stopping or restarting a devbench leaves its emulator running unless the
emulator is still that devbench's own child process (for an `emulator_ssh`
remote emulator: unless that devbench brought it up itself), and then it stops
only that process. Before this change, a
devbench shut down with SIGTERM also killed any running QEMU it could find,
including one that isn't its child (here, the QEMU behind the qemu-os4 profile
that `scripts/start.sh` brought up), which took the guest down. To stop the emulator, use
`scripts/start.sh stop` (POST `/api/emulator/stop`).

## Testing on an emulator the user also uses
The user plays on the same emulators. A test takes the emulator lock and
shows a "CLAUDE IS TESTING" banner on the Amiga's screen for as long as it
runs (`scripts/claude_busy.py`, Amiga side `tools/claude_busy`):
```python
sys.path.insert(0, "<amiga_mcp>/scripts")
from claude_busy import claude_testing
with claude_testing("http://localhost:3010/mcp", "Boing Twist tests"):   # 3001 = 68k
    ...
```
or `scripts/claude_busy.py run --url URL --message M -- <command>`. The
banner's window is never active, so injected keys still reach the game.
Read test state through a hook of your own client rather than a variable
name another program could also register (devbench looks variables up by
name only).

## HTTP binding and auth
DevBench listens on 127.0.0.1 only. To listen on the LAN set `--listen ADDR` or
`DEVBENCH_HOST=0.0.0.0`; this requires `DEVBENCH_TOKEN` (the server refuses to
start without it) and every route then needs `Authorization: Bearer <token>`
or `X-Devbench-Token`. Cross-origin POSTs (Origin != Host) are always refused,
and in loopback mode so is any non-loopback Host header (DNS rebinding).

The browser dashboard (`/`, `/debug`, `/disasm`) cannot send the token header, so
it does not work in token mode (401). Use it on the loopback default, or reach a
remote DevBench through an SSH tunnel (`ssh -L 3000:127.0.0.1:3000 host`) with
DevBench left on 127.0.0.1. API and MCP clients send the header; the walkthrough
command line sends `DEVBENCH_TOKEN` when it is set.

Endpoint limits (details in `SECURITY.md`): `/api/hostkey` types only into an
emulator process, disassembler `file=` is confined to the project, and request
bodies are capped at 1 MiB (`/api/disasm/upload`: 16 MiB).

## Testing Without Emulator
```bash
python3 -m amiga_devbench --simulator   # Starts with fake Amiga on TCP 1234
```

## Claude Code MCP Config
```json
{
  "mcpServers": {
    "amiga-dev": {
      "type": "streamable-http",
      "url": "http://localhost:3000/mcp"
    }
  }
}
```

## Windows Quick Start
1. Install [Docker Desktop for Windows](https://www.docker.com/products/docker-desktop/)
2. Install Python 3.10+ from [python.org](https://www.python.org/downloads/)
3. Clone the repo (with submodules): `git clone --recurse-submodules <repo-url> && cd amiga_mcp` — or after cloning, run `git submodule update --init` to fetch the `examples/` submodule
4. Install devbench: `pip install -e amiga-devbench`
5. Pull cross-compiler: `docker pull amigadev/crosstools:m68k-amigaos`
6. Build everything: `make all` (or use Docker directly on Windows: `docker run --rm -v %cd%:/work -w /work amigadev/crosstools:m68k-amigaos make -C amiga-bridge`)
7. Install [FS-UAE](https://fs-uae.net/) or [WinUAE](https://www.winuae.net/), configure serial as TCP `127.0.0.1:1234`
8. Edit `devbench.toml` — set `deploy_dir` to your emulator's shared folder path
9. Start devbench: `python -m amiga_devbench`
10. Configure Claude Code MCP (see above), then use `amiga_build_deploy_run` to iterate
