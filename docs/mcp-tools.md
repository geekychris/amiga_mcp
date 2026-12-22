<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 Chris Collins <chris@hitorro.com> -->

# MCP tools reference

[Documentation index](README.md) · [Install DevBench](quickstart.md)

## MCP Tools Reference

All tools are available through Claude Code when connected to the MCP server.

### Build & Deployment

| Tool | Parameters | Description |
|---|---|---|
| `amiga_build` | `project?` | Cross-compile via Docker. Omit project for all. |
| `amiga_clean` | `project?` | Clean build artifacts |
| `amiga_deploy` | `project?` | Copy binaries to AmiKit shared folder |
| `amiga_build_deploy_run` | `project`, `command?` | Build → deploy → launch in one step |

### Connection & Status

| Tool | Parameters | Description |
|---|---|---|
| `amiga_connect` | `mode?`, `host?`, `port?`, `pty_path?` | Connect to Amiga (TCP or PTY) |
| `amiga_disconnect` | — | Close serial connection |
| `amiga_ping` | — | Check if Amiga is alive, get client count and memory |

### Logging

| Tool | Parameters | Description |
|---|---|---|
| `amiga_log` | `count?`, `level?` | Get recent log messages |
| `amiga_watch_logs` | `duration_ms?`, `level?` | Stream logs in real-time |
| `amiga_watch_status` | `duration_ms?` | Stream heartbeats and variable updates |

### Memory

| Tool | Parameters | Description |
|---|---|---|
| `amiga_inspect_memory` | `address`, `size` | Hex dump at address (blocks custom chip regs) |
| `amiga_write_memory` | `address`, `hex_data` | Write hex bytes to RAM address |

### Variables

| Tool | Parameters | Description |
|---|---|---|
| `amiga_get_var` | `name` | Read a registered variable |
| `amiga_set_var` | `name`, `value` | Write a registered variable |

### Process Control

| Tool | Parameters | Description |
|---|---|---|
| `amiga_launch` | `command` | Launch a program on the Amiga |
| `amiga_dos_command` | `command` | Run an AmigaDOS command |
| `amiga_run_script` | `script` | Execute multi-line AmigaDOS script |
| `amiga_break` | `name` | Send CTRL-C break to a task |
| `amiga_stop_client` | `name` | Gracefully stop a bridge client |
| `amiga_kill_task` | `name` | Send CTRL-C to any Amiga task by name (not just bridge clients) |
| `amiga_proc_list` | — | List tracked async processes with IDs and status |
| `amiga_proc_stat` | `proc_id` | Get status of a specific tracked process |
| `amiga_signal` | `proc_id`, `signal?` | Send signal to tracked process (CTRL_C/D/E/F) |

### System Information

| Tool | Parameters | Description |
|---|---|---|
| `amiga_capabilities` | — | Query daemon version, protocol level, supported commands, platform, features and profiles |
| `amiga_list_clients` | — | List connected bridge clients |
| `amiga_list_tasks` | — | List all running tasks/processes |
| `amiga_list_libs` | — | List loaded libraries with versions |
| `amiga_lib_info` | `name` | Detailed library info: version, revision, openCnt, flags, negSize, posSize, base address, ID string |
| `amiga_dev_info` | `name` | Detailed device info: same fields as lib_info but for devices |
| `amiga_client_info` | `client` | Detailed info: vars, hooks, memregs |
| `amiga_list_assigns` | — | List all DOS assigns (logical device assignments) |
| `amiga_assign` | `name`, `path`, `mode?` | Create, replace, add to, or remove a DOS assign |

### Filesystem

| Tool | Parameters | Description |
|---|---|---|
| `amiga_list_dir` | `path?` | List directory contents |
| `amiga_read_file` | `path`, `offset?`, `size?` | Read file content (hex) |
| `amiga_write_file` | `path`, `offset`, `hex_data` | Write hex data to file |
| `amiga_rename` | `old_path`, `new_path` | Rename or move a file |
| `amiga_copy` | `src`, `dst` | Copy a file server-side (no host round-trip) |
| `amiga_append_file` | `path`, `hex_data` | Append hex-encoded data to a file |
| `amiga_checksum` | `path` | Compute CRC32 checksum and file size |
| `amiga_protect` | `path`, `bits?` | Get or set AmigaOS protection bits |
| `amiga_set_comment` | `path`, `comment` | Set file comment (filenote) |
| `amiga_tail` | `path`, `duration_ms?` | Stream live file appends (log monitoring) |

### Hooks & Memory Regions

| Tool | Parameters | Description |
|---|---|---|
| `amiga_list_hooks` | `client?` | List registered hooks |
| `amiga_call_hook` | `client`, `hook`, `args?` | Call a hook function remotely |
| `amiga_list_memregions` | `client?` | List registered memory regions |
| `amiga_read_memregion` | `client`, `region` | Read a named memory region |

### Execution

| Tool | Parameters | Description |
|---|---|---|
| `amiga_exec` | `command` | Send expression to client's command handler |

### Graphics & Hardware Inspection

| Tool | Parameters | Description |
|---|---|---|
| `amiga_screenshot` | `window?` | Capture screen or window as PNG (planar→chunky conversion) |
| `amiga_get_palette` | `screen?` | Read OCS/ECS 12-bit color palette via GetRGB4() |
| `amiga_set_palette` | `index`, `r`, `g`, `b` | Set a palette color (4-bit per channel) |
| `amiga_copper_list` | — | Read and decode copper list (MOVE/WAIT/SKIP instructions) |
| `amiga_sprites` | — | Read 8 hardware sprite channels (copper + SimpleSprites) |
| `amiga_disassemble` | `address`, `count?` | Disassemble 68k code with LVO annotation |
| `amiga_last_crash` | — | Read last crash report (registers, stack, alert code) |

### Client Profiling

| Tool | Parameters | Description |
|---|---|---|
| `amiga_list_resources` | `client` | Query client resource tracking (alloc/free, open/close) |
| `amiga_perf_report` | `client` | Query client performance data (frame timing, sections) |

### Debug & Symbols

| Tool | Parameters | Description |
|---|---|---|
| `amiga_load_symbols` | `project` | Load STABS debug symbols from a cross-compiled binary (requires `-g` flag) |
| `amiga_lookup_symbol` | `address`, `project?` | Look up function name + source file:line for a code address |
| `amiga_list_functions` | `project` | List all function symbols with source file:line mappings |
| `amiga_run_tests` | `project`, `command?` | Build, deploy, run a test suite and collect pass/fail results |

Once symbols are loaded, the disassembler annotates function entry points and source
line changes, and crash reports include symbolic register annotations and stack traces.

### Bridge Debugger

Drives one Amiga task through the bridge daemon. See the
[debugger guide](debuggers.md) for when to use it instead of the FS-UAE debugger.

| Tool | Parameters | Description |
|---|---|---|
| `amiga_debug_attach` | `target` | Attach to a task by name or hex address |
| `amiga_debug_detach` | — | Remove all breakpoints and resume the target |
| `amiga_set_breakpoint` | `address`, `project?` | Set a breakpoint at a hex address or symbol name |
| `amiga_clear_breakpoint` | `id_or_address` | Remove a breakpoint by ID or hex address |
| `amiga_list_breakpoints` | — | List active breakpoints |
| `amiga_step` | — | Single-step one instruction; returns registers and source location |
| `amiga_next` | — | Step over a function call |
| `amiga_continue` | — | Resume until the next breakpoint |
| `amiga_backtrace` | `project?` | Annotated call stack |

### Audio

| Tool | Parameters | Description |
|---|---|---|
| `amiga_audio_channels` | — | Read all 4 Paula audio channel registers (period, volume, length, pointer) |
| `amiga_audio_sample` | `address`, `size?` | Read audio sample data from chip RAM, returns hex + waveform |

### Intuition Inspection

| Tool | Parameters | Description |
|---|---|---|
| `amiga_list_screens` | — | List all Intuition screens with dimensions, depth, title, flags |
| `amiga_list_screen_windows` | `screen?` | List all windows on a screen with positions, sizes, flags |
| `amiga_list_gadgets` | `window` | List gadgets attached to a window (type, position, size, flags) |

### Input Injection

| Tool | Parameters | Description |
|---|---|---|
| `amiga_input_key` | `rawkey`, `direction?` | Inject a keyboard event via input.device (raw key code) |
| `amiga_input_mouse_move` | `dx`, `dy` | Inject a relative mouse move event (goes through Input Prefs acceleration) |
| `amiga_input_pointer_pos` | `x`, `y` | Put the pointer at an absolute screen position, exact (v1.22+, `INPUTPOS`) |
| `amiga_input_click` | `button?`, `direction?` | Inject a mouse button press/release |

### ARexx

| Tool | Parameters | Description |
|---|---|---|
| `amiga_arexx_ports` | — | List all ARexx message ports (running ARexx-aware apps) |
| `amiga_arexx_send` | `port`, `command` | Send an ARexx command to a named port and get the result |

### AmiForge IDE (`amiforge_*`, AmigaOS 4.1)

Drive [AmiForge](https://github.com/geekychris/amiforge), the native AmigaOS 4.1 PPC IDE, running
on the guest: projects, reading and editing files, builds with their errors, runs, and its
source-level debugger. Implemented in `amiga_devbench/amiforge_tools.py` on top of the ARexx
bridge: each tool sends `MCP <command>` to AmiForge's ARexx port and parses the paged, escaped
`AF1 rc more length payload` reply into JSON, so newlines, `|` and results longer than a bridge
line survive the trip. Every tool returns a JSON string; failures are
`{"ok": false, "error": "..."}` with AmiForge's own reason (or "AmiForge isn't running: start it
with amiforge_launch"). Every tool except `amiforge_screenshot` also takes `port` (default `AMIFORGE`; a second copy is
`AMIFORGE.1`, or whatever it was started with as `AmiForge REXXPORT=name`).

| Tool | Parameters | Description |
|---|---|---|
| `amiforge_status` | — | Project, current file and cursor, open files (modified?), build state/result, debugger state and stop location, captured run |
| `amiforge_launch` | `path?`, `project?`, `wait_seconds?` | Start AmiForge (default `DH1:AmiForge/AmiForge`) if its port is missing and wait for it |
| `amiforge_projects` | `depth?` | Projects in the projects folder, and the project templates |
| `amiforge_open_project` | `path` | Open an `.afp` (fails with the reason, e.g. unsaved changes) |
| `amiforge_new_project` | `template`, `name`, `drawer` | Create a project from a template and open it |
| `amiforge_project_info` | — | Project settings and files |
| `amiforge_open_file` | `path`, `line?` | Bring a file to the front at a line |
| `amiforge_read_file` | `path?`, `from_line?`, `to_line?`, `numbered?` | File text as the editor has it (unsaved changes included), numbered |
| `amiforge_edit` | `path`, `old_text`, `new_text`, `replace_all?` | Exact-text replacement in the editor (unique match unless `replace_all`); not saved |
| `amiforge_edit_lines` | `path`, `from_line`, `to_line`, `text` | Replace / insert / delete whole lines |
| `amiforge_save` / `amiforge_revert` | — / `path?` | Save all modified files / reload one from disk |
| `amiforge_build` | `mode?` (build/rebuild/clean), `wait?`, `timeout?` | Build and wait: result, counts, diagnostics with file:line:col and explanations |
| `amiforge_errors` / `amiforge_build_log` | `include_all?` / `tail?` | Last build's diagnostics / log |
| `amiforge_run` | `build?`, `capture_output?`, `wait_seconds?` | Build and run; captured output (`T:AmiForge-mcp-run.txt`) |
| `amiforge_run_output` / `amiforge_stop_program` | — | Output so far / Ctrl-C the captured run |
| `amiforge_debug` | `action`, `file?`, `line?`, `stop_at_main?`, `build?`, `wait?`, `timeout?` | start, continue, step, next, step_out, run_to, pause, stop, state; waits for the stop and returns location, source, locals (and the crash explanation) |
| `amiforge_breakpoint` | `action` (set/clear/clear_all/list), `file?`, `line?`, `condition?` | Project breakpoints |
| `amiforge_locals` / `amiforge_stack` | — / `select_frame?` | Locals of the selected frame / the call stack |
| `amiforge_eval` | `expression`, `children?` | Evaluate a C expression in the stopped program |
| `amiforge_registers` | — | PowerPC registers |
| `amiforge_symbols` / `amiforge_references` | `path?` / `name` | File outline / uses of an identifier |
| `amiforge_git_status` | — | Repository, branch, changed files |
| `amiforge_screenshot` | `window?` | Same as `amiga_screenshot` |
| `amiforge_command` | `command` | Any AmiForge ARexx command, MCP-wrapped |

The full guide (setup, example sessions, limits and safety, the wire format) is in AmiForge's
user guide, section "Controlling AmiForge from an AI assistant (MCP)". Tests:
`amiga-devbench/tests/test_amiforge_tools.py` (a fake bridge and IDE, no Amiga needed).

### Font Browser

Available via the web UI (Tools > Inspect > Font Browser). Enumerates installed Amiga
fonts via `diskfont.library` `AvailFonts()`, grouped by family with available sizes.
Click a font to view metrics: baseline, x/y size, style flags, font type.

Protocol commands: `LISTFONTS` → `FONTS|count|name:sizes|...`, `FONTINFO|name|size` → `FONTINFO|name|size|ysize|xsize|style|flags|baseline`.

### Locale/Catalog Inspector

Available via the web UI (Tools > Inspect > Locale/Catalog Inspector). Browses
installed locale catalogs under `LOCALE:Catalogs/` using the `SCRIPT` command to run
AmigaDOS `list` commands. Click a catalog directory to see its contents.

### Assign Manager

Available via the web UI (Tools > System > Assign Manager). Lists, creates, modifies,
and removes AmigaOS logical assigns (SYS:, LIBS:, FONTS:, etc.). Supports the ADD
flag for multi-directory assigns. Uses the `SCRIPT` command to run `assign` on the Amiga.

### Startup-Sequence Editor

Available via the web UI (Tools > System > Startup-Sequence Editor). Remotely edit
`S:Startup-Sequence`, `S:User-Startup`, or `S:Shell-Startup`. Uses `READFILE`/`WRITEFILE`
protocol commands. Changes take effect on next boot.

### Preferences Editor

Available via the web UI (Tools > System > Preferences Editor). Lists available
Workbench preferences files from `ENV:sys/` and reads their contents. Prefs files
are IFF binary format.

### Custom Chip Register Logger

Available via the web UI (Tools > Debug > Custom Chip Logger). Monitors 13 readable
custom chip registers at $DFF000 for changes: DMACONR, VPOSR, VHPOSR, JOY0DAT,
JOY1DAT, POT0DAT, POT1DAT, POTGOR, INTENAR, INTREQR, DSKBYTR, DENISEID, ADKCONR.

- **Start** — takes initial snapshot and begins polling from the bridge main loop (200ms interval)
- **Stop** — stops monitoring
- **Snapshot** — one-shot read of all registers

Register changes are reported in real-time via `CHIPLOGCHANGE|tick|reg:old:new|...` events.

Protocol commands: `CHIPLOGSTART`, `CHIPLOGSTOP`, `CHIPLOGSNAPSHOT` → `CHIPLOG|reg:val|...`.

### Memory Pool Tracker

Available via the web UI (Tools > Debug > Memory Pool Tracker). Tracks pool-based
memory allocation by patching `exec.library` pool functions via `SetFunction()`:
`CreatePool`, `DeletePool`, `AllocPooled`, `FreePooled`.

- **Start** — installs patches, begins tracking (up to 32 pools)
- **Stop** — restores original function vectors
- **Refresh** — lists active pools with allocation counts and total sizes

Uses `Forbid()`/`Permit()` to protect tracking data and `Disable()`/`Enable()` around
`SetFunction()` calls.

Protocol commands: `POOLSTART`, `POOLSTOP`, `POOLS` → `POOLS|count|addr:puddle:thresh:allocs:total|...`.

### Visual Diff for Screenshots

Available via the web UI (Tools > Graphics > Visual Diff). Pixel-level comparison of
two Amiga screenshots for visual regression testing.

1. **Capture A** — take baseline screenshot
2. Make changes on the Amiga
3. **Capture B** — take comparison screenshot
4. **Compare** — generates diff image with configurable threshold (0-255)

Produces a diff image (dimmed background + magenta changed pixels + yellow bounding boxes).
Reports change percentage, pixel counts, and detected change regions using 16x16 block
grid with flood-fill connected component analysis. Requires Pillow (`pip install Pillow`).

### Clipboard Bridge

Available via the web UI (Tools > Control > Clipboard Bridge). Shares clipboard text
between the host and the Amiga.

- **Get from Amiga** — reads FTXT/CHRS clipboard data via `clipboard.device` + `iffparse.library`
- **Set on Amiga** — writes text to the Amiga clipboard in IFF FTXT format
- **Copy to Host** — copies the displayed text to the host system clipboard via `navigator.clipboard`

Protocol commands: `CLIPGET` → `CLIPBOARD|length|text`, `CLIPSET|text` → `OK|CLIPBOARD|set N bytes`.

### CLI History & Aliases

Available in the web UI Shell tab. Provides persistent command history with arrow-key
navigation and named aliases (e.g., `ll` = `list LFORMAT "%n %l"`). History and aliases
are maintained server-side across sessions.

### Project Scaffolding

| Tool | Parameters | Description |
|---|---|---|
| `amiga_create_project` | `name`, `template?` | Create new example project (window/screen/headless) |
| `amiga_run` | `project`, `command?` | Deploy and launch (skip build). Without `command` it runs the program from the guest's deploy folder: `[paths] amiga_deploy_dir`, else the device a WinUAE `.uae` mounts `deploy_dir` as, else `Dropbox:Dev` |

### FS-UAE Native Debugger (`amiga_fsuae_*`)

Tools that talk to the patched fs-uae HTTP RPC. These work at the *emulator* level — no bridge daemon required. All return JSON; each tool returns a clear "fsuae-rpc not available — install the patched build" error when stock fs-uae is in use, so the agent can probe without hanging.

Always call `amiga_fsuae_status` first to confirm the patched build is detected and the RPC is reachable.

| Tool | Parameters | Description |
|---|---|---|
| **Plumbing** | | |
| `amiga_fsuae_status` | — | Probe `/v1/ping`, return availability + service version |
| **Execution control** | | |
| `amiga_fsuae_pause` | — | Stop the emulator (sticky) |
| `amiga_fsuae_resume` | — | Resume; auto-rearms watchpoints |
| `amiga_fsuae_step` | `n?`, `mode?` | Step N instructions, or `mode='over'` / `mode='out'` |
| `amiga_fsuae_reset` | `hard?` | Hard (RAM-clear) or soft reset |
| `amiga_fsuae_cpu_state` | — | running / paused |
| **CPU** | | |
| `amiga_fsuae_cpu` | — | All registers (D0-D7, A0-A7, PC, SR, USP, ISP) |
| `amiga_fsuae_set_register` | `reg`, `value` | Write any register |
| **Memory** | | |
| `amiga_fsuae_mem_read` | `addr`, `length?` | Read up to 64K via fs-uae's debug accessor (works on ROM) |
| `amiga_fsuae_mem_write` | `addr`, `hex_bytes` | Write hex bytes (pause first) |
| `amiga_fsuae_memmap` | — | Region map: chip/fast/ROM/IO/unmapped |
| `amiga_fsuae_stack` | `depth?` | Read longwords from (A7) with code/data tagging |
| **Disassembly** | | |
| `amiga_fsuae_disasm` | `addr?`, `count?`, `annotate?`, `library?` | Disassemble with library-call annotation |
| **Breakpoints (CPU-level)** | | |
| `amiga_fsuae_breakpoint_add` | `addr`, `skip?`, `oneshot?` | Add BP (up to 20). Works on Kickstart ROM. |
| `amiga_fsuae_breakpoint_list` | — | List with hit counts |
| `amiga_fsuae_breakpoint_clear` | — | Remove all |
| `amiga_fsuae_breakpoint_by_symbol` | `name`, `project?`, `skip?`, `oneshot?` | Install a CPU BP at a function or symbol of the running program: its hunk offset plus where AmigaOS loaded that hunk, read from the guest's process list. Without `project`, the one project `amiga_load_symbols` loaded that defines `name`. Refuses a running copy whose code differs from the build. |
| **Watchpoints (memory)** | | |
| `amiga_fsuae_watchpoint_add` | `addr`, `size?`, `rwi?`, `mustchange?`, `val?`, `valmask?` | Hardware-style watchpoint (up to 20) |
| `amiga_fsuae_watchpoint_list` | — | List active |
| `amiga_fsuae_watchpoint_last` | — | Last hit: addr, PC, value, rwi |
| `amiga_fsuae_watchpoint_clear` | — | Remove all |
| **Chipset & symbols** | | |
| `amiga_fsuae_custom` | — | DMACON, INTENA/REQ, BPLCONx, copper/bitplane ptrs, beam pos |
| `amiga_fsuae_symbol_lookup` | `addr` | Built-in table: chipset, CIA, 68k vectors |
| `amiga_fsuae_fd_load` | `path`, `library` | Load `.fd` file for disassembler annotation |
| `amiga_fsuae_fd_lookup` | `offset`, `library?` | Translate negative offset → function name |
| `amiga_fsuae_fd_libraries` | — | List loaded FD libraries |
| **State snapshots** | | |
| `amiga_fsuae_state_save` | `path` | Save `.uss` snapshot |
| `amiga_fsuae_state_load` | `path` | Restore `.uss` snapshot |

#### Common recipes

```python
# "Who is clobbering my sprite pointer?"
amiga_fsuae_pause()
amiga_fsuae_watchpoint_add(addr="0xC0", size=4, rwi="W", mustchange=True)
amiga_fsuae_resume()
# ... let it run until WP fires ...
amiga_fsuae_watchpoint_last()  # → triggering PC + value
amiga_fsuae_disasm(addr="<that PC>", count=8, annotate=True)

# "What does Kickstart do between FC0000 and the first JSR?"
amiga_fsuae_reset(hard=True)
amiga_fsuae_pause()
amiga_fsuae_breakpoint_add(addr="0xFC0000")
amiga_fsuae_resume()
# ... pauses at first instruction of ROM ...
amiga_fsuae_step(n=1)
amiga_fsuae_cpu()
amiga_fsuae_disasm(count=16, annotate=True)

# "Stop on the 1000th call to CopyMem"
result = amiga_fsuae_fd_lookup(offset=-624)  # CopyMem
# ExecBase + offset → address (use amiga_fsuae_mem_read of $4 to get ExecBase)
amiga_fsuae_breakpoint_add(addr="<CopyMem addr>", skip=999)
amiga_fsuae_resume()
```

### WinUAE Native Debugger (`amiga_winuae_*`)

Tools that talk to WinUAE's built-in GDB server (WinUAE 6.1.0 or newer),
configured in `[winuae_debug]`. Like the FS-UAE tools they work at the
emulator level, without the bridge daemon. `amiga_winuae_control` with
`action="connect"` attaches and pauses the CPU; most other tools require a
paused CPU. The [WinUAE debugger guide](winuae-debugger.md) lists every tool,
its behavior and the FS-UAE equivalents.

| Tool | Parameters | Description |
|---|---|---|
| `amiga_winuae_control` | `action`, `count?`, `hard?`, `resume?`, `timeout?` | Connect, pause, resume, step N, step over, step out, wait, reset |
| `amiga_winuae_debug_run` | `project`, `stop_at?`, `command?`, `launch?`, `build?`, `timeout?` | Build, deploy and launch a project; stop at its entry (`stop_at="entry"`) or a function (default `main`) |
| `amiga_winuae_registers` | `register?`, `value?` | Read registers or write one, including USP, ISP and MSP |
| `amiga_winuae_breakpoint` | `operation`, `address?`, `skip?`, `oneshot?`, `symbol?`, `project?`, `file?`, `process?` | Breakpoints with hit counts; `symbol` is a function of the running program at its loaded address |
| `amiga_winuae_watch` | `operation`, `address?`, `size?`, `access?`, `value?`, `mask?`, `change_only?` | Watches like `amiga_fsuae_watchpoint_*`, plus fetches and an access log |
| `amiga_winuae_disassemble` | `address?`, `count?`, `annotate?`, `library?`, `source_xref?`, `project?`, `file?`, `process?` | Disassembly with library-call names; `source_xref` adds the program's symbols and source lines |
| `amiga_winuae_custom` / `amiga_winuae_stack` / `amiga_winuae_lookup` / `amiga_winuae_fd` | — | Chipset, stack, address names and library offsets |
| `amiga_winuae_checkpoint` / `amiga_winuae_snapshots` | `operation`, `path?` / `slot?` | State files and slots |
| `amiga_winuae_step_line` | `mode` (`into`/`over`), `project?`, `file?` | Run to the start of the next source line (DWARF line table) |
| `amiga_winuae_run_to` | `address?`/`symbol?`/`line?`+`source?`, `timeout?` | Run to a location with a one-shot breakpoint |
| `amiga_winuae_break_line` | `line`, `source?`, `condition?` | Breakpoint on a source line, optionally conditional |
| `amiga_winuae_break_if` | `operation`, `address?`/`symbol?`, `condition?` | Breakpoint that stops only when an expression is non-zero |
| `amiga_winuae_watch_expr` | `operation`, `expression?`, `id?` | Expressions evaluated at every stop |
| `amiga_winuae_call_stack` | `max_frames?`, `project?`, `file?` | DWARF frames, or stack-heuristic frames, each labelled with its source |
| `amiga_winuae_hw_inspect` | `chip?` | Decoded Paula, Denise, Agnus, sprites, Copper, blitter and CIA state |
| `amiga_winuae_debug_state` | `call_stack?`, `project?`, `file?` | Registers, flags, location, call stack, watches and rewind status in one call |
| `amiga_winuae_rewind_enable` / `amiga_winuae_rewind` / `amiga_winuae_rewind_status` | `enabled?`, `ring?` / `steps?` | Snapshot journal and reverse-step; see [DEBUGGER.md](DEBUGGER.md) |
| `amiga_disasm_range` | `file?`, `upload?`, `live?`, `address?`, `length?`, `load_address?`, `base?`, `start?`, `count?`, `trace?` | Whole-image 68k listing with code/data split, labels, LVO and custom-register names; see [DISASSEMBLER.md](DISASSEMBLER.md) |
| `amiga_disasm_xrefs` | `address`, image selection | Cross-references to an address (call, jump, branch, read, abs, imm, pointer, table) |
| `amiga_disasm_annotate` | `labels?`, `comments?`, `regions?`, `entries?`, image selection | Save labels, comments, manual code/data regions and entry points to `disasm.json` |
| `amiga_disasm_export` | `write_to?`, `verify?`, image selection | vasm (Motorola) source; re-assembled and compared byte for byte when vasm is available |
| `amiga_disasm_coverage` | `operation?`, `seconds?`, image selection | Capture executed addresses from WinUAE's PC history into the coverage file |
| `amiga_walkthrough_list` | | The games with a walkthrough (captions, length) and the exempt ones; see [WALKTHROUGHS.md](WALKTHROUGHS.md) |
| `amiga_walkthrough_play` | `game`, `speed?`, `launch?` | Launch the game and replay its captioned input script on WinUAE in the background |
| `amiga_walkthrough_status` / `amiga_walkthrough_stop` | | Current caption, progress and verdict; stop playback |

### REST API for fs-uae debugger

The same operations are available as HTTP endpoints for shell-script / curl use:

```sh
# Status / control
curl     http://localhost:3000/api/fsuae/status
curl -X POST http://localhost:3000/api/fsuae/pause
curl -X POST 'http://localhost:3000/api/fsuae/step?mode=over'

# Inspection
curl 'http://localhost:3000/api/fsuae/cpu'
curl 'http://localhost:3000/api/fsuae/disasm?addr=pc&count=16&annotate=1'
curl 'http://localhost:3000/api/fsuae/memmap'

# Hardware watchpoint
curl -X POST 'http://localhost:3000/api/fsuae/watchpoints?addr=0xC0&size=4&rwi=W&mustchange=1'

# Symbol / FD lookup
curl 'http://localhost:3000/api/fsuae/symbols/lookup?addr=0xDFF096'
curl 'http://localhost:3000/api/fsuae/fd/lookup?offset=-552'
```

Full list: 31 routes under `/api/fsuae/*` — see `amiga-devbench/amiga_devbench/server.py` (`api_fsuae_*` handlers) for the canonical list.

#### Snapshot slot helpers

```sh
# List slot status (size, mtime)
curl http://localhost:3000/api/fsuae/snapshot/list

# Save / load a numbered slot (1..9) under ~/.amiga-devbench/snapshots/
curl -X POST http://localhost:3000/api/fsuae/snapshot/slot/1/save
curl -X POST http://localhost:3000/api/fsuae/snapshot/slot/1/load

# Diff two snapshots (slot-N shorthand, or absolute paths)
curl 'http://localhost:3000/api/fsuae/snapshot/diff?a=slot-1&b=slot-2'
curl 'http://localhost:3000/api/fsuae/snapshot/diff?a=/tmp/before.uss&b=/tmp/after.uss'
```

The diff endpoint shells out to `tools/uss_diff.py` from the patched fork if available — searched in `~/.amiga-devbench/fsuae_remote_patch/`, `~/code/fsuae_remote_patch/`, and `/tmp/fsuae-src/`. Without it, returns a byte-summary instead.

#### Auto-snapshot ring buffer

```sh
# Status (always returns; off by default)
curl http://localhost:3000/api/fsuae/snapshot/autosnap/status

# Enable: snap every 30s into a 5-slot ring
curl -X POST 'http://localhost:3000/api/fsuae/snapshot/autosnap/set?interval=30&ring_size=5'

# Disable
curl -X POST 'http://localhost:3000/api/fsuae/snapshot/autosnap/set?interval=0'
```

Files are written as `~/.amiga-devbench/snapshots/auto-N.uss`. The `snapshot/list` endpoint reports them under an `auto:` key alongside the manual slots.

---
