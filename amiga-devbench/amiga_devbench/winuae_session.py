# SPDX-License-Identifier: MIT
"""Source-level debugging for the /debug page and the MCP tools.

Builds on the native WinUAE operations: source-line stepping, run to a
location, conditional breakpoints, watch expressions, a call stack,
hardware inspectors and a snapshot journal for reverse-stepping. Everything
is an @action, so it is served by /api/winuae/{action} like the rest.

Source lines come from the DWARF line table of the Hunk or ELF program
(winuae_dwarf, winuae_program); without debug info these operations fall back
to instruction level and say so.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import winuae_state
from .winuae_chipset import (BPLCON0_BITS, CIA_REGISTERS, DMACON_BITS, INT_BITS, bits,
                             custom_registers, _stack)
from .winuae_debug import (ACTIONS, STOP_FILTERS, DebugError, Point, WinuaeDebugger, _next_address,
                           _step_once, _stepped, action, boolean, integer)
from .winuae_expr import Context, ExprError, evaluate, parse, symbols_in

# The unwrapped operations: the journal records once per host-driven operation.
_STEP_OVER, _STEP_OUT = ACTIONS['step_over'].func, ACTIONS['step_out'].func
PROGRAM_KEYS = ('file', 'project', 'process', 'mappings')
MAX_WATCHES = 32
RING = 32


def program_args(args: dict) -> dict:
    return {k: args[k] for k in PROGRAM_KEYS if args.get(k) is not None}


# ── line table ───────────────────────────────────────────────────────

@dataclass
class Row:
    address: int
    line: int
    file: str
    end: bool


class LineTable:
    def __init__(self, files: list[dict], rows: list[list]):
        names = [f['file'] for f in files]
        self.files = files
        self.rows = [Row(a, ln, names[f], bool(e)) for a, ln, f, e in rows]
        self.addresses = [r.address for r in self.rows]

    def _index(self, pc: int) -> int | None:
        """The row whose range contains pc, or None outside the line table."""
        from bisect import bisect_right
        i = bisect_right(self.addresses, pc) - 1
        return None if i < 0 or self.rows[i].end else i

    def _same(self, j: int, i: int) -> bool:
        a, b = self.rows[j], self.rows[i]
        return not a.end and (a.line, a.file) == (b.line, b.file)

    def at(self, pc: int) -> dict | None:
        """Line, file and the merged address range [low, high) of pc's line."""
        i = self._index(pc)
        if i is None:
            return None
        lo = hi = i
        while lo > 0 and self._same(lo - 1, i):
            lo -= 1
        while hi + 1 < len(self.rows) and self._same(hi + 1, i):
            hi += 1
        high = self.rows[hi + 1].address if hi + 1 < len(self.rows) else self.rows[hi].address + 2
        return dict(line=self.rows[i].line, file=self.rows[i].file, low=self.rows[lo].address, high=high)

    def is_start(self, pc: int) -> bool:
        from bisect import bisect_left
        i = bisect_left(self.addresses, pc)
        while i < len(self.rows) and self.rows[i].address == pc:
            if not self.rows[i].end:
                return True
            i += 1
        return False

    def addresses_for(self, line: int, source: str | None = None) -> list[int]:
        found = []
        for i, r in enumerate(self.rows):
            if r.end or r.line != line:
                continue
            if source and Path(r.file).name != Path(source).name:
                continue
            # The first row of each run of the same line, not every row of a loop.
            if i and not self.rows[i - 1].end and (self.rows[i - 1].line, self.rows[i - 1].file) == (r.line, r.file):
                continue
            found.append(r.address)
        return sorted(set(found))


async def line_table(d: WinuaeDebugger, prog: dict) -> LineTable:
    from .winuae_dwarf import dwarf_tool
    result = await dwarf_tool(d, 'lines', prog)
    return LineTable(result['files'], result['rows'])


async def try_line_table(d: WinuaeDebugger, prog: dict) -> tuple[LineTable | None, str | None]:
    try:
        return await line_table(d, prog), None
    except DebugError as exc:
        return None, str(exc)


# ── expressions ──────────────────────────────────────────────────────

async def expression_context(d: WinuaeDebugger, prog: dict, resolved: dict | None = None) -> Context:
    """Context for evaluating at the current stop; call with the lock held."""
    regs = await d.registers()
    cache: dict[str, int | None] = dict(resolved or {})

    async def symbol(name: str) -> int | None:
        if name not in cache:
            from .winuae_program import function_address
            try:
                cache[name] = await function_address(d, name, prog.get('project'), prog.get('file'), prog.get('process'))
            except DebugError:
                cache[name] = None
        return cache[name]
    return Context(regs, d.read_bytes, symbol)


async def resolve_symbols(d: WinuaeDebugger, text: str, prog: dict) -> dict[str, int]:
    """Validate an expression and resolve its symbols now."""
    try:
        names = symbols_in(text)
    except ExprError as exc:
        raise DebugError(f'Bad expression: {exc}') from None
    if not names:
        return {}
    from .winuae_program import function_address
    found = {}
    for name in sorted(names):
        try:
            found[name] = await function_address(d, name, prog.get('project'), prog.get('file'), prog.get('process'))
        except DebugError as exc:
            raise DebugError(f'Bad expression: unknown symbol {name} ({exc})') from None
    return found


# ── addresses ────────────────────────────────────────────────────────

async def locate(d: WinuaeDebugger, args: dict, prog: dict) -> int:
    """An address from address, symbol, or source line (with optional file)."""
    if args.get('address') is not None:
        text = args['address']
        if isinstance(text, str) and not re.fullmatch(r'\s*(\$|0x)?[0-9A-Fa-f]+\s*', text):
            return await evaluate_text(d, text, prog)
        return integer(text, 'address')
    if args.get('symbol'):
        from .winuae_program import function_address
        return await function_address(d, str(args['symbol']), prog.get('project'), prog.get('file'), prog.get('process'))
    if args.get('line') is not None:
        line = integer(args['line'], 'line', 1000000, 1)
        table = await line_table(d, prog)
        found = table.addresses_for(line, args.get('source'))
        if not found:
            raise DebugError(f'No code for line {line}' + (f' of {args["source"]}' if args.get('source') else ''))
        return found[0]
    raise DebugError('Supply address, symbol or line')


async def evaluate_text(d: WinuaeDebugger, text: str, prog: dict) -> int:
    try:
        return await evaluate(text, await expression_context(d, prog))
    except ExprError as exc:
        raise DebugError(str(exc)) from None


# ── source ───────────────────────────────────────────────────────────

@action('source_line')
async def _source_line(d: WinuaeDebugger, address: Any = None, line: Any = None, source: Any = None,
                       **args: Any) -> dict:
    """Source location of an address (default the PC), or the addresses of a
    source line. Without debug info, the disassembly at the address."""
    prog = program_args(args)
    pc = (await d.registers())['PC'] if address is None else integer(address, 'address')
    table, reason = await try_line_table(d, prog)
    if line is not None:
        if table is None:
            raise DebugError(reason or 'No debug info')
        wanted = integer(line, 'line', 1000000, 1)
        return dict(line=wanted, addresses=table.addresses_for(wanted, source))
    where = table.at(pc) if table else None
    if where:
        return dict(address=pc, source='dwarf', file=where['file'], line=where['line'],
                    low=where['low'], high=where['high'])
    from .winuae_chipset import _disassemble
    text = await _disassemble(d, address=pc, count=8)
    return dict(address=pc, source='disassembly', reason=reason or 'The address has no line info', disassembly=text)


@action('source_file')
async def _source_file(d: WinuaeDebugger, name: Any = None, **args: Any) -> dict:
    """Text of a source file named in the program's line table, with the
    lines that have code. The file is looked up where the compiler recorded
    it, then beside the program and in the parent folders of that."""
    if not isinstance(name, str) or not name:
        raise DebugError('Supply the source file name')
    prog = program_args(args)
    table = await line_table(d, prog)
    wanted = Path(name).name
    candidates = [f for f in table.files if Path(f['file']).name == wanted]
    if not candidates:
        raise DebugError(f'{wanted} is not in the program\'s line table')
    found = None
    for item in candidates:
        base = Path(item['directory']) if item['directory'] else Path('.')
        paths = [base / item['file']]
        if prog.get('file'):
            for parent in list(Path(prog['file']).resolve().parents)[:4]:
                paths.append(parent / wanted)
        for path in paths:
            if path.is_file():
                found = path
                break
        if found:
            break
    if found is None:
        raise DebugError(f'Source file {wanted} was not found on this host')
    if found.stat().st_size > 1024 * 1024:
        raise DebugError('Source file is larger than 1 MiB')
    text = found.read_text(errors='replace')
    code = sorted({r.line for r in table.rows if not r.end and Path(r.file).name == wanted})
    return dict(name=wanted, path=str(found), lines=text.splitlines(), code_lines=code)


@action('eval_expr')
async def _eval_expr(d: WinuaeDebugger, expression: Any = None, **args: Any) -> dict:
    """Evaluate one expression (as for break_if) at the current stop."""
    if not isinstance(expression, str):
        raise DebugError('Supply an expression')
    value = await evaluate_text(d, expression, program_args(args))
    return dict(expression=expression, value=value, hex=f'{value:08x}')


@action('step_line', locked=False, stopped=False)
async def _step_line(d: WinuaeDebugger, mode: str = 'over', max_steps: Any = 5000, timeout: Any = 20,
                     **args: Any) -> dict:
    """Run to the start of the next source line. mode=into follows calls that
    have line info; mode=over runs them. Without line info it steps one
    instruction."""
    if mode not in ('into', 'over'):
        raise DebugError('mode must be into or over')
    limit = integer(max_steps, 'max_steps', 100000, 1)
    if not isinstance(timeout, (int, float)) or not 0 < timeout <= 60:
        raise DebugError('timeout must be greater than zero and at most 60 seconds')
    prog = program_args(args)
    deadline = asyncio.get_running_loop().time() + timeout
    async with d._lock:
        d._paused()
        table, reason = await try_line_table(d, prog)
        start = table.at((await d.registers())['PC']) if table else None
    if start is None:
        reply = await _step_once(d, 's', 'step', d.timeout)
        return dict(d.snapshot(), steps=1, reason=reason or 'no line info at the PC', source='instruction')
    for done in range(1, limit + 1):
        async with d._lock:
            d._paused()
            pc = (await d.registers())['PC']
            opcode = int.from_bytes(await d.read_bytes(pc, 2), 'big')
            call = (opcode & 0xffc0) == 0x4e80 or (opcode & 0xff00) == 0x6100 or (opcode & 0xfff0) == 0x4e40
            target = await _next_address(d, pc) if call else None
        left_call = False
        if call and mode == 'over':
            async with d._lock:
                d._paused()
                d.require('step-over')
                await _STEP_OVER(d)
            result = await d.wait_stopped(max(0.1, deadline - asyncio.get_running_loop().time()))
            if result['timed_out']:
                raise DebugError('The called subroutine has not returned; the CPU is still running')
            async with d._lock:
                if (await d.registers())['PC'] != target:
                    return dict(d.snapshot(), steps=done, reason='stopped inside a call')
        else:
            reply = await _step_once(d, 's', 'step', d.timeout)
            if not _stepped(reply):
                return dict(d.snapshot(), steps=done, reason=reply)
            left_call = call
        async with d._lock:
            d._paused()
            pc = (await d.registers())['PC']
        here = table.at(pc)
        if here is None:
            if left_call:     # entered code without line info: run it to its return
                await _STEP_OUT(d)
                continue
            return dict(d.snapshot(), steps=done, reason='left the code that has line info', source='instruction')
        if table.is_start(pc) and ((here['line'], here['file']) != (start['line'], start['file'])
                                   or not start['low'] <= pc < start['high']):
            return dict(d.snapshot(), steps=done, file=here['file'], line=here['line'], source='dwarf')
        if asyncio.get_running_loop().time() > deadline:
            break
    return dict(d.snapshot(), steps=done, reason='step or time budget exhausted')


@action('run_to', locked=False, stopped=False)
async def _run_to(d: WinuaeDebugger, timeout: Any = 10, wait: Any = True, **args: Any) -> dict:
    """Run until an address, symbol or source line. A one-shot breakpoint is
    set (an existing breakpoint there is kept) and removed again if another
    stop ends the run first."""
    if not isinstance(timeout, (int, float)) or not 0 < timeout <= 60:
        raise DebugError('timeout must be greater than zero and at most 60 seconds')
    prog = program_args(args)
    async with d._lock:
        d._paused()
        address = await locate(d, args, prog)
        if address & 1:
            raise DebugError('Instruction addresses are even')
        key = (0, address, 2)
        added = key not in d._points
        if added:
            await ACTIONS['breakpoint'].func(d, operation='add', address=address, oneshot=True)
        d._run('c', 'continue')
    if not boolean(wait, 'wait'):
        return dict(d.snapshot(), target=address)
    result = await d.wait_stopped(timeout)
    if result['timed_out']:
        return dict(result, target=address, reached=False)
    async with d._lock:
        if added and key in d._points:     # another stop came first
            await d._ok(f'z0,{address:x},2')
            del d._points[key]
        pc = (await d.registers())['PC']
    return dict(d.snapshot(), target=address, reached=pc == address, pc=pc)


@action('break_line')
async def _break_line(d: WinuaeDebugger, line: Any = None, source: Any = None, condition: Any = None,
                      **args: Any) -> list:
    """Set an execute breakpoint on a source line, optionally conditional."""
    address = await locate(d, dict(line=line, source=source), program_args(args))
    if condition:
        return await _break_if(d, address=address, condition=condition, **args)
    return await ACTIONS['breakpoint'].func(d, operation='add', address=address)


# ── conditional breakpoints ──────────────────────────────────────────

@action('break_if')
async def _break_if(d: WinuaeDebugger, address: Any = None, condition: Any = None, operation: str = 'add',
                    **args: Any) -> dict:
    """An execute breakpoint that only stops when the expression is non-zero;
    otherwise the CPU resumes by itself. operation: add, remove or list."""
    table = d.state.setdefault('break_if', {})
    if operation == 'list':
        return dict(conditions=[dict(address=a, **{k: v for k, v in c.items() if k != 'symbols'}) for a, c in sorted(table.items())])
    prog = program_args(args)
    target = await locate(d, dict(args, address=address), prog)
    if operation == 'remove':
        table.pop(target, None)
        return await ACTIONS['breakpoint'].func(d, operation='remove', address=target)
    if operation != 'add':
        raise DebugError('operation must be add, remove or list')
    if not isinstance(condition, str) or not condition.strip():
        raise DebugError('Supply a condition expression')
    symbols = await resolve_symbols(d, condition, prog)
    breakpoints = await ACTIONS['breakpoint'].func(d, operation='add', address=target)
    table[target] = dict(condition=condition, symbols=symbols, prog=prog, evaluated=0, stops=0, errors=0)
    return dict(breakpoints=breakpoints, address=target, condition=condition)


async def _condition_false(d: WinuaeDebugger, pc: int, point: Point) -> bool:
    entry = d.state.get('break_if', {}).get(pc)
    if entry is None:
        return False
    entry['evaluated'] += 1
    try:
        ctx = await expression_context(d, entry['prog'], entry['symbols'])
        value = await evaluate(entry['condition'], ctx)
    except (ExprError, DebugError) as exc:
        entry['errors'] += 1                       # stop, so that the error is seen
        d.state['last_condition'] = dict(address=pc, condition=entry['condition'], error=str(exc))
        return False
    if value == 0:
        return True
    entry['stops'] += 1
    d.state['last_condition'] = dict(address=pc, condition=entry['condition'], value=value)
    return False


STOP_FILTERS.append(_condition_false)


# ── watch expressions ────────────────────────────────────────────────

@action('watch_expr', locked=False, stopped=False)
async def _watch_expr(d: WinuaeDebugger, operation: str = 'list', expression: Any = None, id: Any = None,
                      **args: Any) -> dict:
    """Expressions evaluated at every stop. operation: add, remove, clear,
    list or evaluate (needs a stopped CPU). A failing expression reports its
    error without affecting the others."""
    items: list[dict] = d.state.setdefault('watch_exprs', [])
    if operation == 'add':
        if not isinstance(expression, str):
            raise DebugError('Supply an expression')
        try:
            parse(expression)
        except ExprError as exc:
            raise DebugError(f'Bad expression: {exc}') from None
        if len(items) >= MAX_WATCHES:
            raise DebugError(f'At most {MAX_WATCHES} watch expressions')
        ident = max([i['id'] for i in items], default=0) + 1
        items.append(dict(id=ident, expression=expression.strip(), prog=program_args(args)))
        return dict(id=ident, watches=_listed(items))
    if operation == 'remove':
        ident = integer(id, 'id')
        if not any(i['id'] == ident for i in items):
            raise DebugError(f'No watch expression {ident}')
        items[:] = [i for i in items if i['id'] != ident]
        return dict(watches=_listed(items))
    if operation == 'clear':
        items.clear()
        return dict(watches=[])
    if operation == 'list':
        return dict(watches=_listed(items))
    if operation != 'evaluate':
        raise DebugError('operation must be add, remove, clear, list or evaluate')
    async with d._lock:
        d._paused()
        return dict(watches=await evaluate_watches(d, items, program_args(args)))


def _listed(items: list[dict]) -> list[dict]:
    return [dict(id=i['id'], expression=i['expression']) for i in items]


async def evaluate_watches(d: WinuaeDebugger, items: list[dict], fallback: dict) -> list[dict]:
    out = []
    contexts: dict[str, Context] = {}
    for item in items:
        prog = item['prog'] or fallback
        key = repr(sorted(prog.items(), key=str))
        try:
            ctx = contexts.get(key)
            if ctx is None:
                ctx = contexts[key] = await expression_context(d, prog)
            value = await evaluate(item['expression'], ctx)
            out.append(dict(id=item['id'], expression=item['expression'], value=value, hex=f'{value:08x}'))
        except (ExprError, DebugError) as exc:
            out.append(dict(id=item['id'], expression=item['expression'], error=str(exc)))
    return out


# ── call stack ───────────────────────────────────────────────────────

@action('call_stack')
async def _call_stack(d: WinuaeDebugger, max_frames: Any = 16, **args: Any) -> dict:
    """Frames from DWARF call-frame info; without it, return addresses found
    on the stack. Every frame says which method produced it."""
    count = integer(max_frames, 'max_frames', 64, 1)
    prog = program_args(args)
    reason = None
    try:
        from .winuae_dwarf import dwarf_tool
        found = await dwarf_tool(d, 'backtrace', dict(prog, max_frames=count))
        frames = []
        for f in found['frames']:
            where = (f.get('source') or {})
            loc = (where.get('locations') or [{}])[0]
            frames.append(dict(index=f['index'], pc=f['pc'], sp=f.get('sp'), function=(where.get('functions') or [None])[0],
                               file=loc.get('file'), line=loc.get('line'), source='dwarf-cfi' if f.get('unwind') else 'dwarf-pc'))
        return dict(frames=frames, method='dwarf', stop_reason=found.get('stop_reason'))
    except DebugError as exc:
        reason = str(exc)
    regs = await d.registers()
    stack = await _stack(d, depth=min(256, count * 8))
    frames = [dict(index=0, pc=regs['PC'], sp=regs['A7'], source='pc')]
    for word in stack['words']:
        if word['kind'] == 'return' and len(frames) < count:
            frames.append(dict(index=len(frames), pc=word['value'], sp=word['address'], source='stack-heuristic'))
    try:
        from .winuae_program import annotate
        notes = await annotate(d, [f['pc'] for f in frames], prog.get('project'), prog.get('file'), prog.get('process'))
        for f in frames:
            n = notes.get(f['pc'], {})
            f.update(function=n.get('function') or n.get('symbol'), file=n.get('file'), line=n.get('line'))
    except DebugError:
        pass
    return dict(frames=frames, method='heuristic', reason=reason)


# ── hardware inspectors ──────────────────────────────────────────────

CIA_BASE = {'ciaa': 0xBFE001, 'ciab': 0xBFD000}


def decode_hardware(regs: dict[int, int], cia: dict[str, dict[str, int]] | None = None) -> dict:
    """Decode a 0x200-byte custom-register block into per-chip views."""
    long = lambda o: (regs[o] << 16) | regs[o + 2]
    dmacon, bplcon0 = regs[0x002], regs[0x100]
    planes = ((bplcon0 >> 12) & 7) + (8 if bplcon0 & 0x10 else 0)
    mode = 'hires' if bplcon0 & 0x8000 else 'lores'
    paula = dict(
        dmacon=bits(dmacon, DMACON_BITS), intena=bits(regs[0x01C], INT_BITS), intreq=bits(regs[0x01E], INT_BITS),
        adkcon=regs[0x010], master_interrupt=bool(regs[0x01C] & 0x4000),
        audio=[dict(channel=n, enabled=bool(dmacon & (1 << n)) and bool(dmacon & 0x200), pointer=long(0x0A0 + n * 0x10),
                    length_words=regs[0x0A4 + n * 0x10], period=regs[0x0A6 + n * 0x10],
                    volume=regs[0x0A8 + n * 0x10] & 0x7f) for n in range(4)],
        serial=dict(serper=regs[0x032], serdatr=regs[0x018]),
        disk=dict(pointer=long(0x020), dsklen=regs[0x024], dsksync=regs[0x07E]))
    denise = dict(
        bplcon0=bits(bplcon0, BPLCON0_BITS), bplcon1=regs[0x102], bplcon2=regs[0x104], bplcon3=regs[0x106],
        planes=planes, mode=mode + ('+lace' if bplcon0 & 4 else ''), ham=bool(bplcon0 & 0x800), dual_playfield=bool(bplcon0 & 0x400),
        bitplane_pointers=[long(0x0E0 + n * 4) for n in range(planes)],
        modulos=dict(bpl1mod=regs[0x108], bpl2mod=regs[0x10A]),
        window=dict(diwstrt=regs[0x08E], diwstop=regs[0x090], ddfstrt=regs[0x092], ddfstop=regs[0x094]),
        colors=[regs[0x180 + n * 2] for n in range(32)])
    sprites = [dict(index=n, pointer=long(0x120 + n * 4), pos=regs[0x140 + n * 8], ctl=regs[0x142 + n * 8],
                    enabled=bool(dmacon & 0x20) and bool(dmacon & 0x200),
                    attached=bool(regs[0x142 + n * 8] & 0x80) if n & 1 else False) for n in range(8)]
    agnus = dict(dma_enabled=bool(dmacon & 0x200), dma=[b for b in bits(dmacon, DMACON_BITS) if b.endswith('EN')],
                 vposr=regs[0x004], vhposr=regs[0x006], beamcon0=regs[0x1DC])
    copper = dict(cop1lc=long(0x080), cop2lc=long(0x084), copcon=regs[0x02E], enabled=bool(dmacon & 0x80))
    blitter = dict(enabled=bool(dmacon & 0x40), busy=bool(dmacon & 0x4000), zero=bool(dmacon & 0x2000),
                   bltcon0=regs[0x040], bltcon1=regs[0x042], size=regs[0x058], afwm=regs[0x044], alwm=regs[0x046],
                   pointers=dict(a=long(0x050), b=long(0x04C), c=long(0x048), d=long(0x054)),
                   modulos=dict(a=regs[0x064], b=regs[0x062], c=regs[0x060], d=regs[0x066]))
    out = dict(paula=paula, denise=denise, agnus=agnus, sprites=sprites, copper=copper, blitter=blitter)
    if cia is not None:
        out['cia'] = {name: decode_cia(values) for name, values in cia.items()}
    return out


def decode_cia(values: dict[str, int]) -> dict:
    cra, crb = values.get('CRA', 0), values.get('CRB', 0)
    return dict(registers=values,
                timer_a=dict(counter=values.get('TALO', 0) | values.get('TAHI', 0) << 8, running=bool(cra & 1),
                             one_shot=bool(cra & 8), spmode_output=bool(cra & 0x40)),
                timer_b=dict(counter=values.get('TBLO', 0) | values.get('TBHI', 0) << 8, running=bool(crb & 1),
                             one_shot=bool(crb & 8)),
                tod=values.get('TODLO', 0) | values.get('TODMID', 0) << 8 | values.get('TODHI', 0) << 16)


async def read_cia(d: WinuaeDebugger) -> dict[str, dict[str, int]]:
    """CIA registers except ICR, whose read clears pending interrupts. CIA-A
    sits on odd and CIA-B on even addresses, a register every $100 bytes."""
    out = {}
    for name, base in CIA_BASE.items():
        values = {}
        for n, reg in enumerate(CIA_REGISTERS):
            if reg and reg != 'ICR':
                values[reg] = (await d.read_bytes(base + n * 0x100, 1))[0]
        out[name] = values
    return out


@action('hw_inspect')
async def _hw_inspect(d: WinuaeDebugger, chip: str = 'all') -> dict:
    """Decoded chip state: paula, denise, agnus, sprites, copper, blitter, cia or all."""
    names = ('paula', 'denise', 'agnus', 'sprites', 'copper', 'blitter', 'cia', 'all')
    if chip not in names:
        raise DebugError('chip must be ' + ', '.join(names))
    data = decode_hardware(await custom_registers(d), await read_cia(d) if chip in ('cia', 'all') else None)
    return data if chip == 'all' else {chip: data[chip]}


# ── debug state ──────────────────────────────────────────────────────

@action('debug_state', locked=False, stopped=False)
async def _debug_state(d: WinuaeDebugger, call_stack: Any = True, **args: Any) -> dict:
    """Everything the debugger page shows at a stop in one call."""
    state = dict(d.snapshot(), rewind=_rewind_status(d), watch_exprs=_listed(d.state.get('watch_exprs', [])),
                 break_if=_break_if_summary(d))
    if not d.connected or d.execution != 'stopped':
        return state
    prog = program_args(args)
    async with d._lock:
        if d.execution != 'stopped':
            return state
        regs = await d.registers()
        state['registers'] = regs
        sr = regs['SR']
        state['flags'] = {n: bool(sr >> b & 1) for n, b in (('X', 4), ('N', 3), ('Z', 2), ('V', 1), ('C', 0))}
        table, reason = await try_line_table(d, prog)
        where = table.at(regs['PC']) if table else None
        state['location'] = dict(address=regs['PC'], file=where['file'], line=where['line'], source='dwarf') if where \
            else dict(address=regs['PC'], source='none', reason=reason)
        if d.state.get('last_condition', {}).get('address') == regs['PC']:
            state['condition'] = d.state['last_condition']
        state['watches'] = await evaluate_watches(d, d.state.get('watch_exprs', []), prog)
    if boolean(call_stack, 'call_stack'):
        async with d._lock:
            d._paused()
            state['call_stack'] = await _call_stack(d, **prog)
    return state


def _break_if_summary(d: WinuaeDebugger) -> list[dict]:
    return [dict(address=a, condition=c['condition'], evaluated=c['evaluated'], stops=c['stops'], errors=c['errors'])
            for a, c in sorted(d.state.get('break_if', {}).items())]


# ── snapshot journal (reverse-step) ──────────────────────────────────

async def _save(d: WinuaeDebugger, path: Path) -> dict:
    return await winuae_state._checkpoint(d, 'save', path)


async def _restore(d: WinuaeDebugger, path: Path) -> dict:
    return await winuae_state._checkpoint(d, 'restore', path)


def _journal(d: WinuaeDebugger) -> dict:
    return d.state.setdefault('rewind', dict(enabled=False, entries=[], serial=0, ring=RING))


def _rewind_status(d: WinuaeDebugger) -> dict:
    j = d.state.get('rewind') or dict(enabled=False, entries=[], ring=RING)
    return dict(enabled=j['enabled'], depth=len(j['entries']), ring=j['ring'],
                entries=[dict(id=e['id'], pc=e['pc']) for e in j['entries']])


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def clear_journal(d: WinuaeDebugger) -> int:
    j = d.state.get('rewind')
    if not j:
        return 0
    n = len(j['entries'])
    for e in j['entries']:
        _discard(e['path'])
    j['entries'].clear()
    return n


async def record(d: WinuaeDebugger) -> None:
    """Take a savestate before a host-driven run-control operation. Call with
    the lock held. A failed save is reported in the journal, not raised, so
    that stepping keeps working."""
    j = d.state.get('rewind')
    if not j or not j['enabled'] or d.execution != 'stopped' or 'checkpoint' not in d.commands():
        return
    j['serial'] += 1
    path = winuae_state.SNAPSHOT_DIR / f'rewind-{j["serial"]}.uss'
    try:
        saved = await _save(d, path)
    except DebugError as exc:
        j['last_error'] = str(exc)
        return
    j['last_error'] = None
    j['entries'].append(dict(id=j['serial'], path=path, pc=saved['registers']['PC']))
    while len(j['entries']) > j['ring']:
        _discard(j['entries'].pop(0)['path'])


def _recording(name: str, locked: bool) -> None:
    """Make an existing operation record a savestate first."""
    entry = ACTIONS[name]
    inner = entry.func
    if locked:
        async def wrapper(d, *a, **k):
            await record(d)
            return await inner(d, *a, **k)
    else:
        async def wrapper(d, *a, **k):
            if d.state.get('rewind', {}).get('enabled'):
                async with d._lock:
                    if d.connected and d.execution == 'stopped':
                        await record(d)
            return await inner(d, *a, **k)
    wrapper.__name__, wrapper.__doc__ = inner.__name__, inner.__doc__
    entry.func = wrapper


def _invalidating(name: str, when=lambda k: True) -> None:
    """Host-side machine changes make the journal's states a different timeline."""
    entry = ACTIONS[name]
    inner = entry.func

    async def wrapper(d, *a, **k):
        result = await inner(d, *a, **k)
        if when(k):
            clear_journal(d)
        return result
    wrapper.__name__, wrapper.__doc__ = inner.__name__, inner.__doc__
    entry.func = wrapper


@action('rewind_enable', locked=False, stopped=False)
async def _rewind_enable(d: WinuaeDebugger, enabled: Any = True, ring: Any = RING) -> dict:
    """Turn the snapshot journal on or off. While on, every host-driven step,
    step over, step out, step line, run-to and resume first saves a state."""
    on = boolean(enabled, 'enabled')
    size = integer(ring, 'ring', 64, 1)
    if on and (not d.connected or 'checkpoint' not in d.commands()):
        raise DebugError('This WinUAE build has no checkpoint support; rewind needs it')
    j = _journal(d)
    if on and not j['enabled']:
        for stale in winuae_state.SNAPSHOT_DIR.glob('rewind-*.uss') if winuae_state.SNAPSHOT_DIR.is_dir() else []:
            _discard(stale)
    if not on:
        clear_journal(d)
    j.update(enabled=on, ring=size)
    return _rewind_status(d)


@action('rewind_status', locked=False, stopped=False)
async def _rewind_status_action(d: WinuaeDebugger) -> dict:
    return _rewind_status(d)


@action('rewind', locked=False, stopped=False)
async def _rewind(d: WinuaeDebugger, steps: Any = 1) -> dict:
    """Restore the newest journal state: the machine as it was before the
    last host-driven run-control operation. steps goes further back."""
    count = integer(steps, 'steps', RING, 1)
    async with d._lock:
        d._paused()
        j = d.state.get('rewind') or dict(entries=[])
        if not j['entries']:
            raise DebugError('Nothing to rewind: turn Record on and step; the journal is empty')
        if count > len(j['entries']):
            raise DebugError(f'Only {len(j["entries"])} state(s) are recorded')
        for _ in range(count - 1):
            _discard(j['entries'].pop()['path'])
        entry = j['entries'][-1]
        if not entry['path'].is_file():
            j['entries'].pop()
            raise DebugError('The snapshot file is gone')
        d.require('checkpoint')
        await _restore(d, entry['path'])
        j['entries'].pop()
        _discard(entry['path'])
        regs = await d.registers()
    return dict(d.snapshot(), pc=regs['PC'], registers=regs, rewind=_rewind_status(d))


for _name, _locked in (('step', False), ('step_over', True), ('step_out', False), ('resume', True),
                       ('step_line', False), ('run_to', False)):
    _recording(_name, _locked)
for _name in ('write_memory', 'input_sequence', 'key_tap', 'type_text', 'reset', 'hunk_load'):
    if _name in ACTIONS:
        _invalidating(_name)
if 'registers' in ACTIONS:
    _invalidating('registers', lambda k: k.get('register') is not None)
