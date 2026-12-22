# SPDX-License-Identifier: MIT
"""Source-level debugging against the fake RSP target and the DWARF fixture
(tests/fixtures/winuae_program: a Hunk executable built with -g)."""
import asyncio
import json

import pytest

from amiga_devbench import winuae_session
from amiga_devbench.winuae_debug import DebugError
from amiga_devbench.winuae_session import decode_hardware
from tests.test_winuae_debug import packet, session
from tests.test_winuae_program import FIXTURE, Loaded, symbol

pytest.importorskip('elftools')
SRC = 'winuae_program.c'
PROG = dict(file=str(FIXTURE))
CALL_AT, AFTER_CALL = 0x2128, 0x212c    # a JSR in line 23 of the fixture


class Prog(Loaded):
    """The fixture running; successive 'c' commands stop at queued PCs, and
    a called subroutine returns at once."""

    def __init__(self):
        super().__init__()
        self.stops = []           # (pc, d0) per 'c'
        self.caps['commands'] += ['memory-map']
        self.regions = [dict(type='ram', address=0, size=0x4000)]

    def handle(self, cmd, writer):
        if cmd == 'c' and self.stops:
            self.regs[17], self.regs[0] = self.stops.pop(0)
            writer.write(packet('S05'))
            return ''
        if cmd.startswith('qRcmd,'):
            monitor = bytes.fromhex(cmd[6:]).decode()
            if monitor == 'step-over':
                self.regs[17] = AFTER_CALL
            elif monitor.startswith('disasm ') and int(monitor.split()[1], 16) == CALL_AT:
                return f'{CALL_AT:08X} 4eba  JSR\n{AFTER_CALL:08X} 4e71  NOP'.encode().hex()
            elif monitor == 'memory-map':
                return json.dumps(self.regions).encode().hex()
        return super().handle(cmd, writer)


def run(test, target=None):
    async def body():
        async with session(target or Prog(), timeout=5) as (c, t):
            await c.call('connect')
            await c.call('pause')
            await test(c, t)
    asyncio.run(body())


def test_step_line_and_run_to():
    async def test(c, t):
        # line 22 -> line 23 (into) and line 23 -> line 24 (over the JSR)
        t.regs[17] = 0x2116
        moved = await c.call('step_line', mode='into', **PROG)
        assert (moved['line'], t.regs[17]) == (23, 0x211c)
        moved = await c.call('step_line', mode='over', **PROG)
        assert (moved['line'], t.regs[17]) == (24, 0x2142)
        assert 'step-over' in ' '.join(bytes.fromhex(x[6:]).decode() for x in t.commands if x.startswith('qRcmd,'))

        t.stops.append((0x2142, 0))
        t.regs[17] = 0x2116
        reached = await c.call('run_to', line=24, source=SRC, **PROG)
        assert reached['reached'] and reached['pc'] == 0x2142 and reached['target'] == 0x2142
        assert not t.points and not [p for p in (await c.call('breakpoint'))]

        t.stops.append((0x2176, 0))          # another stop comes first
        other = await c.call('run_to', address='0x215e', **PROG)
        assert not other['reached'] and other['pc'] == 0x2176
        assert not t.points                   # the one-shot is gone
        with pytest.raises(DebugError, match='No code for line'):
            await c.call('run_to', line=1, source=SRC, **PROG)
        with pytest.raises(DebugError, match='even'):
            await c.call('run_to', address=0x2117, **PROG)
    run(test)


def test_step_line_without_debug_info_steps_an_instruction():
    async def test(c, t):
        t.regs[17] = 0x2116
        moved = await c.call('step_line', file='/nonexistent/prog')
        assert moved['steps'] == 1 and moved['source'] == 'instruction'
        assert t.regs[17] == 0x2118
    run(test)


def test_source_line_maps_both_ways_and_falls_back_to_disassembly():
    async def test(c, t):
        t.regs[17] = 0x2142
        here = await c.call('source_line', **PROG)
        assert (here['source'], here['file'], here['line']) == ('dwarf', SRC, 24)
        assert await c.call('source_line', line=24, source=SRC, **PROG) == dict(line=24, addresses=[0x2142])
        assert (await c.call('source_line', line=22, source=SRC, **PROG))['addresses'] == [0x2116, 0x2150]
        none = await c.call('source_line', file='/nonexistent/prog')
        assert none['source'] == 'disassembly' and none['reason']
    run(test)


def test_break_if_resumes_on_false():
    async def test(c, t):
        t.stops += [(0x211c, 1), (0x211c, 2), (0x211c, 5), (0x211c, 6)]
        listed = await c.call('break_if', address=0x211c, condition='d0 == 5')
        assert listed['address'] == 0x211c and '$' not in json.dumps(listed['breakpoints'])
        await c.call('resume')
        stopped = await c.call('wait', timeout=2)
        assert not stopped['timed_out'] and t.regs[0] == 5 and t.regs[17] == 0x211c
        assert t.stops == [(0x211c, 6)]         # d0 = 1 and 2 were resumed silently
        state = await c.call('debug_state', **PROG)
        assert state['condition']['condition'] == 'd0 == 5' and state['condition']['value'] == 1
        assert state['break_if'][0]['evaluated'] == 3 and state['break_if'][0]['stops'] == 1
        # a condition that cannot be evaluated stops, and says why
        await c.call('break_if', address=0x2116, condition='byte(0x7fff0000) == 1')
        t.stops.append((0x2116, 0))
        await c.call('resume')
        await c.call('wait', timeout=2)
        state = await c.call('debug_state', **PROG)
        assert 'Cannot read' in state['condition']['error']
        with pytest.raises(DebugError, match='Bad expression'):
            await c.call('break_if', address=0x2118, condition='1 +')
        with pytest.raises(DebugError, match='unknown symbol'):
            await c.call('break_if', address=0x2118, condition='nosuch == 1', **PROG)
        removed = await c.call('break_if', operation='remove', address=0x211c)
        assert all(b['address'] != 0x211c for b in removed)
        assert [x['address'] for x in (await c.call('break_if', operation='list'))['conditions']] == [0x2116]
    run(test)


def test_break_if_resolves_symbols_when_set():
    async def test(c, t):
        await c.call('break_if', address=0x211c, condition='long(counter) >= 2', **PROG)
        t.memory[symbol('_counter'):symbol('_counter') + 4] = (1).to_bytes(4, 'big')
        t.stops += [(0x211c, 0), (0x2116, 0)]
        await c.call('resume')
        await c.call('wait', timeout=2)
        assert t.regs[17] == 0x2116             # counter == 1: resumed to the next stop
        t.memory[symbol('_counter'):symbol('_counter') + 4] = (3).to_bytes(4, 'big')
        t.stops += [(0x211c, 0)]
        await c.call('resume')
        await c.call('wait', timeout=2)
        assert t.regs[17] == 0x211c
    run(test)


def test_break_line_sets_a_conditional_breakpoint():
    async def test(c, t):
        await c.call('break_line', line=24, source=SRC, condition='d0 > 1', **PROG)
        assert (await c.call('break_if', operation='list'))['conditions'][0]['address'] == 0x2142
        plain = await c.call('break_line', line=26, source=SRC, **PROG)
        assert {b['address'] for b in plain} == {0x2142, 0x215e}
    run(test)


def test_call_stack_dwarf_then_heuristic():
    async def dwarf(c, t):
        t.stop_at(symbol('_walk'), return_to=symbol('_main') + 0x20)
        await c.call('pause')
        stack = await c.call('call_stack', max_frames=2, **PROG)
        assert stack['method'] == 'dwarf'
        assert [f['function'] for f in stack['frames']] == ['walk', 'main']
        assert stack['frames'][0]['source'] == 'dwarf-cfi' and stack['frames'][0]['line'] == 19
    run(dwarf)

    async def heuristic(c, t):
        # 0x2800 follows a JSR abs.l, so it is a return address; 0x2900 is not
        t.memory[0x27fa:0x2800] = bytes.fromhex('4eb9') + (0x2176).to_bytes(4, 'big')
        t.memory[0x3000:0x3008] = (0x2800).to_bytes(4, 'big') + (0x2900).to_bytes(4, 'big')
        t.regs[15], t.regs[17] = 0x3000, 0x2142
        stack = await c.call('call_stack')
        assert stack['method'] == 'heuristic' and stack['reason']
        assert [f['source'] for f in stack['frames']] == ['pc', 'stack-heuristic']
        assert stack['frames'][1]['pc'] == 0x2800
    run(heuristic)


def test_watch_expr():
    async def test(c, t):
        t.regs[0], t.regs[8] = 7, 0x200
        t.memory[0x200:0x204] = bytes.fromhex('0000002a')
        for text in ('d0 + 1', 'long(a0)', 'nosuch + 1', 'byte(0x7fff0000)'):
            await c.call('watch_expr', operation='add', expression=text)
        with pytest.raises(DebugError, match='Bad expression'):
            await c.call('watch_expr', operation='add', expression='d0 +')
        listed = (await c.call('watch_expr'))['watches']
        assert [w['expression'] for w in listed] == ['d0 + 1', 'long(a0)', 'nosuch + 1', 'byte(0x7fff0000)']
        found = (await c.call('watch_expr', operation='evaluate'))['watches']
        assert [w.get('value') for w in found] == [8, 42, None, None]
        assert 'Unknown symbol' in found[2]['error'] and 'Cannot read' in found[3]['error']
        t.regs[0] = 9
        assert (await c.call('debug_state'))['watches'][0]['value'] == 10
        await c.call('watch_expr', operation='remove', id=1)
        assert len((await c.call('watch_expr'))['watches']) == 3
        with pytest.raises(DebugError):
            await c.call('watch_expr', operation='remove', id=99)
        assert (await c.call('watch_expr', operation='clear'))['watches'] == []
        for n in range(winuae_session.MAX_WATCHES):
            await c.call('watch_expr', operation='add', expression=str(n))
        with pytest.raises(DebugError, match='At most'):
            await c.call('watch_expr', operation='add', expression='1')
    run(test)


def test_debug_state_collects_the_stop():
    async def test(c, t):
        t.stop_at(symbol('_walk'), return_to=symbol('_main') + 0x20)
        t.regs[16] = 0x2704        # Z set
        state = await c.call('debug_state', **PROG)
        assert state['location'] == dict(address=0x210e, file=SRC, line=19, source='dwarf')
        assert state['flags']['Z'] and not state['flags']['C']
        assert state['registers']['PC'] == 0x210e and state['call_stack']['method'] == 'dwarf'
        assert state['rewind']['enabled'] is False
        quick = await c.call('debug_state', call_stack=False)
        assert quick['location']['source'] == 'none' and 'call_stack' not in quick
    run(test)


def custom_block(**words):
    block = bytearray(0x200)
    for offset, value in words.items():
        block[int(offset[1:], 16):int(offset[1:], 16) + 2] = value.to_bytes(2, 'big')
    return block


CANNED = {'o002': 0x43e1, 'o01c': 0x4020, 'o01e': 0x0020, 'o100': 0x4200, 'o0e0': 1, 'o0e2': 0x2000,
          'o0e4': 0, 'o0e6': 0x3000, 'o080': 0, 'o082': 0x4000, 'o0a0': 0, 'o0a2': 0x5000, 'o0a4': 8,
          'o0a6': 0x1c0, 'o0a8': 0x40, 'o08e': 0x2c81, 'o090': 0x2cc1, 'o092': 0x38, 'o094': 0xd0,
          'o108': 0, 'o120': 0, 'o122': 0x6000, 'o14a': 0x80, 'o058': 0x4401, 'o040': 0x09f0,
          'o180': 0x000, 'o182': 0xfff}


def cia_values():
    return dict(PRA=0, PRB=0, DDRA=3, DDRB=0xff, TALO=0x34, TAHI=0x12, TBLO=1, TBHI=0, TODLO=5, TODMID=0,
                TODHI=0, SDR=0, CRA=1, CRB=0)


def test_hw_inspect_decodes_a_canned_register_block():
    block = custom_block(**CANNED)
    regs = {o: int.from_bytes(block[o:o + 2], 'big') for o in range(0, 0x200, 2)}
    hw = decode_hardware(regs, dict(ciaa=cia_values(), ciab=cia_values()))
    assert 'BLTEN' in hw['paula']['dmacon'] and 'BPLEN' in hw['paula']['dmacon']
    assert hw['paula']['intena'] == ['VERTB', 'INTEN']
    assert hw['paula']['audio'][0] == dict(channel=0, enabled=True, pointer=0x5000, length_words=8, period=0x1c0, volume=0x40)
    assert hw['paula']['audio'][1]['enabled'] is False
    assert hw['denise']['planes'] == 4 and hw['denise']['mode'] == 'lores'
    assert hw['denise']['bitplane_pointers'] == [0x12000, 0x3000, 0, 0]
    assert hw['denise']['window'] == dict(diwstrt=0x2c81, diwstop=0x2cc1, ddfstrt=0x38, ddfstop=0xd0)
    assert hw['denise']['colors'][1] == 0xfff
    assert hw['sprites'][0]['pointer'] == 0x6000 and hw['sprites'][1]['attached'] is True
    assert hw['copper'] == dict(cop1lc=0x4000, cop2lc=0, copcon=0, enabled=True)
    assert hw['blitter']['busy'] and hw['blitter']['bltcon0'] == 0x09f0 and hw['blitter']['size'] == 0x4401
    assert hw['agnus']['dma_enabled']
    ta = hw['cia']['ciaa']['timer_a']
    assert ta == dict(counter=0x1234, running=True, one_shot=False, spmode_output=False)
    assert hw['cia']['ciab']['tod'] == 5


def test_hw_inspect_reads_the_custom_block_and_cia_without_touching_icr():
    block = custom_block(**CANNED)

    class Chips(Prog):
        reads = []

        def handle(self, cmd, writer):
            if cmd.startswith('m') and not cmd.startswith('monitor'):
                address, size = (int(x, 16) for x in cmd[1:].split(','))
                if 0xdff000 <= address < 0xdff200:
                    return block[address - 0xdff000:address - 0xdff000 + size].hex()
                if 0xbfd000 <= address < 0xbff000:
                    self.reads.append(address)
                    return {4: '34', 5: '12', 14: '01'}.get((address >> 8) & 0xf, '00')
            return super().handle(cmd, writer)

    async def test(c, t):
        everything = await c.call('hw_inspect')
        assert set(everything) == {'paula', 'denise', 'agnus', 'sprites', 'copper', 'blitter', 'cia'}
        assert 0xbfed01 not in t.reads and 0xbfdd00 not in t.reads          # ICR is never read
        assert len(t.reads) == 2 * 14
        only = await c.call('hw_inspect', chip='copper')
        assert list(only) == ['copper'] and only['copper']['cop1lc'] == 0x4000
        with pytest.raises(DebugError, match='chip must be'):
            await c.call('hw_inspect', chip='bogus')
    run(test, Chips())


def test_source_file_and_eval_expr(tmp_path):
    async def test(c, t):
        src = tmp_path / SRC
        src.write_text('line1\nline2\n')
        # the compiler's recorded directory does not exist here; the file is found beside the program
        import shutil
        prog = tmp_path / 'winuae_program'
        shutil.copy(FIXTURE, prog)
        found = await c.call('source_file', name=SRC, file=str(prog))
        assert found['lines'] == ['line1', 'line2'] and 24 in found['code_lines'] and 2 not in found['code_lines']
        with pytest.raises(DebugError, match='not in the program'):
            await c.call('source_file', name='other.c', file=str(prog))
        beside = await c.call('source_file', name=SRC, file=str(FIXTURE))     # tests/fixtures/winuae_program.c
        assert any('long walk' in line for line in beside['lines'])
        (tmp_path / SRC).unlink()
        with pytest.raises(DebugError, match='not found on this host'):
            await c.call('source_file', name=SRC, file=str(prog))
        t.regs[0] = 6
        assert (await c.call('eval_expr', expression='d0 * 7'))['value'] == 42
        assert (await c.call('eval_expr', expression='walk', **PROG))['value'] == 0x210e
        with pytest.raises(DebugError, match='Unknown symbol'):
            await c.call('eval_expr', expression='nope')
    run(test)
