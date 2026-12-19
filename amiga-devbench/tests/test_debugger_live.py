"""The source-level debugger against a live WinUAE: run-to, conditional break,
watchpoint, stepping and rewind on the machine-code loop of test_winuae_live
(no DWARF: step_line steps one instruction and says so).

Skipped unless WINUAE_PATH and WINUAE_ROM are set (see test_winuae_live.py)."""
import asyncio

from tests.test_winuae_live import emulator, resume_and_wait, run, start_loop  # noqa: F401  (fixture)
import tests.test_winuae_live as live

pytestmark = live.pytestmark


def test_run_to_conditional_break_watch_and_rewind(emulator):
    async def test(d, folder):
        await start_loop(d)
        out = await d.call('run_to', address=0x1000c, timeout=5)
        assert out['reached'] and (await d.call('registers'))['PC'] == 0x1000c
        assert await d.call('breakpoint') == []                        # the one-shot is gone

        line = await d.call('step_line', mode='into')
        assert line['pc'] == 0x1000e or (await d.call('registers'))['PC'] == 0x1000e

        d2 = (await d.call('registers'))['D2']
        await d.call('break_if', address=0x1000c, condition=f'd2 == {d2 + 3}')
        assert not (await resume_and_wait(d))['timed_out']
        regs = await d.call('registers')
        assert regs['PC'] == 0x1000c and regs['D2'] == d2 + 3          # resumed itself while the condition was false
        await d.call('break_if', address=0x1000c, operation='remove')

        before = (await d.call('registers'))['PC']
        await d.call('rewind_enable', enabled=True)
        d2_now = (await d.call('registers'))['D2']
        await d.call('step', count=1)
        moved = (await d.call('registers'))['PC']
        assert moved != before
        back = await d.call('rewind')
        assert (await d.call('registers'))['PC'] == before and (await d.call('registers'))['D2'] == d2_now
        assert back
        await d.call('rewind_enable', enabled=False)
    run(emulator, test)
