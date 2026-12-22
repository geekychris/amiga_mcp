# Source-level debugger (`/debug`)

A standalone DevBench page for the **WinUAE native debugger** (68k). It adds
source-line stepping, conditional breakpoints, watch expressions, a call stack,
hardware inspectors and reverse-step on top of the existing `amiga_winuae_*`
operations (see [winuae-debugger.md](winuae-debugger.md)). It is the 68k
counterpart of the c64_dev debugger and follows its design where it transfers.

![The debugger page](images/devbench-debugger.png)

Open `http://localhost:3001/debug` (or the **Debug** link in the header and the
WinUAE tab). Enable `[winuae_debug]` first. The page uses only
`POST /api/winuae/{action}`, so the same-origin and POST-only rules apply.

## Using it

| Control | Does |
|---|---|
| Attach / Detach | Connect to WinUAE's GDB port (the CPU pauses) or release it |
| Run, Pause | Resume; interrupt |
| Step, Over, Out | One instruction; over a call; until the subroutine returns |
| Line into / Line over | Run to the start of the next source line, following or skipping calls |
| Run to cursor | Click a source line, then run to it (one-shot breakpoint) |
| Gutter click | Toggle a breakpoint on that line; Shift+click asks for a condition |
| Record, Rewind | Save a state before every host-driven step; restore the newest |

F5 run, F6 pause, F10 over, F11 step, Shift+F11 out.

Name the program in **Program**: a DevBench project, or the path of a Hunk
executable built with `-g` (or a linked ELF with mappings through the API). The
line table, source text and symbols come from its DWARF data; this needs
`pip install amiga-devbench[dwarf]`. Without debug info the source panel shows
the disassembly and the line commands step one instruction.

Panels: source, registers and flags, call stack and stack words, memory (the
address field takes any expression, including symbols), watch expressions,
breakpoints, and Paula/Denise/Agnus/sprite/Copper/blitter/CIA inspectors.

## Expressions

Used by conditional breakpoints, watches, the memory address and `eval_expr`.
They are parsed by `winuae_expr.py`; nothing is passed to `eval`.

    numbers      123  $FF  0xFF  0b101
    registers    d0-d7 a0-a7 pc sp sr
    flags        fx fn fz fv fc
    symbols      functions and hunk symbols of the program
    memory       byte(e) word(e) long(e)   *e (longword)
    operators    unary - ~ !   * / %   + -   << >>   < > <= >=   == !=   &  ^  |  &&  ||

Values are unsigned 32-bit. Division by zero, unreadable memory, unknown symbols,
calls and member access are errors. A breakpoint condition that errors **stops**
and shows the error. Symbols in a condition are resolved when it is set.

## Operations added

`source_line`, `source_file`, `step_line`, `run_to`, `break_line`, `break_if`,
`watch_expr`, `eval_expr`, `call_stack`, `hw_inspect`, `debug_state`,
`rewind_enable`, `rewind`, `rewind_status`. All except `source_file` and
`eval_expr` have `amiga_winuae_*` MCP tools ([mcp-tools.md](mcp-tools.md)).

## Limits (read these)

* **Conditional breakpoints** stop in the host, then resume: each false hit costs
  a round trip, so hot loops are slow. The stop is briefly visible to WinUAE.
* **Call stack** uses DWARF call-frame info. Without it the frames are return
  addresses found on the stack (best effort); each frame says which it is.
* **Reverse-step** is a journal of WinUAE savestates (ring of 32), not instruction
  replay. It is exact for host-driven steps only; there is no reverse-continue.
  Memory or register writes, input, reset and disconnect clear it. A savestate
  is taken at a frame boundary, so the saved PC can differ slightly from the PC
  at the click; the journal shows the PCs it holds. It was written against
  WinUAE's `checkpoint` monitor command but only tested with a fake target: try
  it on a real WinUAE before relying on it.
* **CIA inspector** never reads ICR (the read clears pending interrupts).
* **Not covered:** FS-UAE and the bridge debugger, PPC/OS4.

## Tests

`tests/test_winuae_expr.py`, `test_winuae_session.py`, `test_winuae_rewind.py`
run against a fake RSP target and the DWARF fixture `tests/fixtures/winuae_program`
(a Hunk executable built with `-g`; source beside it). `tests/ui/test_debugger_ui.py`
drives the page in Chromium (`pip install -e "amiga-devbench[ui]"`,
`playwright install chromium`); it skips without them. Set
`DEBUGGER_SCREENSHOT=path.png` to keep a screenshot.
