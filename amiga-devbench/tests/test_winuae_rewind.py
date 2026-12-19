# SPDX-License-Identifier: MIT
"""The snapshot journal behind reverse-step, with checkpoint save/restore
replaced by files the test controls."""
import asyncio

import pytest

from amiga_devbench import winuae_session, winuae_state
from amiga_devbench.winuae_debug import DebugError
from tests.test_winuae_features import Machine
from tests.test_winuae_debug import session


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setattr(winuae_state, 'SNAPSHOT_DIR', tmp_path)
    saved, restored = [], []

    async def save(d, path):
        regs = await d.registers()
        path.write_bytes(b'state')
        saved.append(path)
        return dict(registers=regs)

    async def restore(d, path):
        restored.append(path)
        return {}
    monkeypatch.setattr(winuae_session, '_save', save)
    monkeypatch.setattr(winuae_session, '_restore', restore)
    return tmp_path, saved, restored


def run(test):
    async def body():
        target = Machine()
        target.caps['commands'].append('checkpoint')
        async with session(target, timeout=.5) as (c, t):
            await c.call('connect')
            await c.call('pause')
            await test(c, t)
    asyncio.run(body())


def test_each_host_driven_step_takes_a_savestate_and_rewind_restores_the_newest(journal):
    tmp, saved, restored = journal

    async def test(c, t):
        assert (await c.call('rewind_status'))['enabled'] is False
        await c.call('step', wait=True)
        assert saved == []                                       # Record is off
        assert (await c.call('rewind_enable'))['enabled']
        for _ in range(3):
            await c.call('step', wait=True)
        status = await c.call('rewind_status')
        assert status['depth'] == 3 and [e['pc'] for e in status['entries']] == [0x10002, 0x10004, 0x10006]
        t.regs[17] = 0x10008
        result = await c.call('rewind')
        assert restored == [saved[2]] and not saved[2].exists()
        assert result['rewind']['depth'] == 2
        two = await c.call('rewind', steps=2)
        assert restored[-1] == saved[0] and two['rewind']['depth'] == 0
        with pytest.raises(DebugError, match='journal is empty'):
            await c.call('rewind')
    run(test)


def test_step_over_step_out_and_resume_record_too(journal):
    _, saved, _ = journal

    async def test(c, t):
        await c.call('rewind_enable')
        await c.call('step_over')
        await c.call('wait', timeout=.2)
        assert len(saved) == 1
        await c.call('resume')
        assert len(saved) == 2
    run(test)


def test_the_ring_drops_the_oldest_state(journal):
    _, saved, _ = journal

    async def test(c, t):
        await c.call('rewind_enable', ring=2)
        for _ in range(4):
            await c.call('step', wait=True)
        status = await c.call('rewind_status')
        assert status['depth'] == 2 and status['ring'] == 2
        assert [e['pc'] for e in status['entries']] == [0x10004, 0x10006]
        assert [p.exists() for p in saved] == [False, False, True, True]
        with pytest.raises(DebugError, match='Only 2'):
            await c.call('rewind', steps=3)
    run(test)


def test_machine_changes_clear_the_journal(journal):
    _, saved, _ = journal

    async def test(c, t):
        await c.call('rewind_enable')
        await c.call('step', wait=True)
        await c.call('write_memory', address=0x100, hex_data='00')
        assert (await c.call('rewind_status'))['depth'] == 0 and not saved[0].exists()
        await c.call('step', wait=True)
        await c.call('registers')                               # a read keeps it
        assert (await c.call('rewind_status'))['depth'] == 1
        await c.call('registers', register='D0', value=1)
        assert (await c.call('rewind_status'))['depth'] == 0
    run(test)


def test_disconnect_clears_the_journal_and_enable_removes_stale_files(journal):
    tmp, saved, _ = journal

    async def test(c, t):
        await c.call('rewind_enable')
        await c.call('step', wait=True)
        await c.call('disconnect')
        assert (await c.call('rewind_status')) == dict(enabled=False, depth=0, ring=32, entries=[])
        await c.call('connect')
        await c.call('pause')
        (tmp / 'rewind-99.uss').write_bytes(b'stale')
        await c.call('rewind_enable')
        assert not (tmp / 'rewind-99.uss').exists()
        await c.call('rewind_enable', enabled=False)
        assert (await c.call('rewind_status'))['enabled'] is False
    run(test)


def test_a_failed_save_does_not_stop_stepping(journal, monkeypatch):
    async def broken(d, path):
        raise DebugError('disk full')
    monkeypatch.setattr(winuae_session, '_save', broken)

    async def test(c, t):
        await c.call('rewind_enable')
        await c.call('step', wait=True)
        assert t.regs[17] == 0x10002
        assert (await c.call('rewind_status'))['depth'] == 0
    run(test)


def test_enable_needs_checkpoint_support():
    async def test():
        async with session(Machine(), timeout=.5) as (c, t):
            await c.call('connect')
            with pytest.raises(DebugError, match='checkpoint'):
                await c.call('rewind_enable')
    asyncio.run(test())
