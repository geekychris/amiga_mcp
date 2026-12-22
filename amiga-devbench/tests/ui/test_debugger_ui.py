# SPDX-License-Identifier: MIT
"""Drive the /debug page in Chromium against the fake RSP target and the DWARF
fixture. Skipped without Playwright and a Chromium (pip install -e '.[ui]' and
playwright install chromium)."""
import asyncio
import os
import threading

import pytest

from tests.require import import_or_skip, unavailable

pytest.importorskip('elftools')
sync_api = import_or_skip('playwright.sync_api', 'REQUIRE_UI')

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.routing import Route  # noqa: E402

from amiga_devbench import winuae_session, winuae_state  # noqa: E402
from amiga_devbench.server import serve_debug, serve_static  # noqa: E402
from amiga_devbench.winuae_api import make_winuae_endpoint  # noqa: E402
from amiga_devbench.winuae_debug import WinuaeDebugger  # noqa: E402
from tests.test_winuae_debug import session  # noqa: E402
from tests.test_winuae_session import CANNED, FIXTURE, Prog, cia_values, custom_block  # noqa: E402

BLOCK = custom_block(**CANNED)


class UiTarget(Prog):
    def __init__(self):
        super().__init__()
        self.caps['commands'].append('checkpoint')

    def handle(self, cmd, writer):
        if cmd.startswith('m') and not cmd.startswith('mon'):
            address, size = (int(x, 16) for x in cmd[1:].split(','))
            if 0xdff000 <= address < 0xdff200:
                return BLOCK[address - 0xdff000:address - 0xdff000 + size].hex()
            if 0xbfd000 <= address < 0xbff000:
                return {4: '34', 5: '12', 14: '01'}.get((address >> 8) & 0xf, '00')
        return super().handle(cmd, writer)


class Server:
    """The app and the fake target on one event loop in a thread."""

    def __init__(self):
        self.target = UiTarget()
        self.ready = threading.Event()
        self.port = None
        self.thread = threading.Thread(target=lambda: asyncio.run(self.main()), daemon=True)

    async def main(self):
        async with session(self.target, timeout=5) as (debugger, _):
            app = Starlette(routes=[
                Route('/debug', serve_debug, methods=['GET']),
                Route('/static/{filename}', serve_static, methods=['GET']),
                Route('/api/winuae/{action}', make_winuae_endpoint(debugger), methods=['GET', 'POST']),
            ])
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='error'))
            self.stop = lambda: setattr(server, 'should_exit', True)
            task = asyncio.create_task(server.serve())
            while not server.started:
                await asyncio.sleep(.02)
            self.port = server.servers[0].sockets[0].getsockname()[1]
            self.ready.set()
            await task


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setattr(winuae_state, 'SNAPSHOT_DIR', tmp_path_factory.mktemp('snap'))

    async def save(d, path):
        path.write_bytes(b's')
        return dict(registers=await d.registers())

    async def restore(d, path):
        d._ui_restore = path
        return {}
    mp.setattr(winuae_session, '_save', save)
    mp.setattr(winuae_session, '_restore', restore)
    s = Server()
    s.thread.start()
    assert s.ready.wait(20)
    yield s
    s.stop()
    s.thread.join(10)
    mp.undo()


@pytest.fixture(scope='module')
def page(server):
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            unavailable('REQUIRE_UI', f'Chromium is not installed: {exc}')
        page = browser.new_page(viewport={'width': 1500, 'height': 950})
        page.goto(f'http://127.0.0.1:{server.port}/debug')
        yield page
        browser.close()


def tid(page, name):
    return page.get_by_test_id(name)


def wait_status(page, text):
    sync_api.expect(tid(page, 'status')).to_have_text(text, timeout=10000)


def current_line(page):
    return int(page.locator('#source .line.current').get_attribute('data-line'))


def test_debugger_page(server, page, tmp_path):
    t = server.target
    t.regs[17] = 0x2116
    expect = sync_api.expect

    # attach and pause
    tid(page, 'program').fill(str(FIXTURE))
    tid(page, 'connect').click()
    expect(tid(page, 'status')).to_have_text('running')
    tid(page, 'pause').click()
    wait_status(page, 'stopped')
    expect(page.locator('#source .line.current')).to_have_attribute('data-line', '22')
    expect(page.locator('#src-title')).to_have_text('winuae_program.c')
    expect(page.locator('[data-reg=PC]')).to_contain_text('00002116')

    # line stepping
    tid(page, 'line-into').click()
    expect(page.locator('#source .line.current')).to_have_attribute('data-line', '23')
    tid(page, 'line-over').click()
    expect(page.locator('#source .line.current')).to_have_attribute('data-line', '24')
    expect(page.locator('[data-reg=PC]')).to_contain_text('00002142')
    tid(page, 'step').click()
    expect(page.locator('[data-reg=PC]')).to_contain_text('00002144')
    tid(page, 'over').click()           # the fake runs the called subroutine at once
    expect(page.locator('[data-reg=PC]')).to_contain_text('0000212c')
    t.regs[17] = 0x2150
    tid(page, 'step').click()
    expect(page.locator('#source .line.current')).to_have_attribute('data-line', '22')
    expect(page.locator('[data-reg=PC]')).to_contain_text('00002152')

    # gutter breakpoints
    page.locator('[data-gutter="26"]').click()
    expect(page.locator('[data-bp="8542"]')).to_have_count(1)           # 0x215e
    expect(page.locator('[data-gutter="26"]')).to_have_class('gutter bp')
    page.locator('[data-gutter="26"]').click()
    expect(page.locator('[data-bp="8542"]')).to_have_count(0)

    # conditional breakpoint
    page.once('dialog', lambda d: d.accept('d0 == 5'))
    page.locator('[data-gutter="24"]').click(modifiers=['Shift'])
    expect(page.locator('[data-bp="8514"]')).to_contain_text('if d0 == 5')
    expect(page.locator('[data-gutter="24"]')).to_have_class('gutter cbp')
    page.locator('[data-bp="8514"] button').click()
    expect(page.locator('[data-bp="8514"]')).to_have_count(0)

    # run to cursor
    page.locator('#source .line[data-line="26"] .text').click()
    t.stops.append((0x215e, 0))
    tid(page, 'run-to').click()
    expect(page.locator('#source .line.current')).to_have_attribute('data-line', '26', timeout=10000)
    assert not t.points

    # watch expressions
    t.regs[0] = 6
    tid(page, 'watch-input').fill('d0 + 1')
    page.get_by_role('button', name='Add').first.click()
    expect(page.locator('[data-watch="1"]')).to_contain_text('7 ($00000007)')
    tid(page, 'watch-input').fill('nosuchsymbol')
    page.get_by_role('button', name='Add').first.click()
    expect(page.locator('[data-watch="2"] .err')).to_contain_text('Unknown symbol')
    expect(page.locator('[data-watch="1"]')).to_contain_text('7')

    # registers, call stack, stack words, memory by symbol
    expect(tid(page, 'flags')).to_contain_text('Z=')
    expect(tid(page, 'callstack')).to_contain_text('#0')
    expect(page.locator('#stack tr').first).to_be_visible()
    tid(page, 'mem-address').fill('walk')
    page.get_by_role('button', name='Show').click()
    expect(tid(page, 'memory')).to_contain_text('0000210e')
    tid(page, 'mem-address').fill('nonsense(')
    page.get_by_role('button', name='Show').click()
    expect(tid(page, 'error')).not_to_be_empty()

    # hardware inspectors
    expectations = {'paula': 'master_interrupt', 'denise': 'bitplane_pointers', 'agnus': 'dma_enabled',
                    'sprites': 'pointer', 'copper': 'cop1lc', 'blitter': 'bltcon0', 'cia': 'timer_a'}
    for chip, text in expectations.items():
        page.locator(f'[data-hw="{chip}"]').click()
        expect(page.locator(f'[data-hw-panel="{chip}"]')).to_contain_text(text)
    page.screenshot(path=str(tmp_path / 'debugger.png'))
    if os.environ.get('DEBUGGER_SCREENSHOT'):
        page.screenshot(path=os.environ['DEBUGGER_SCREENSHOT'])

    # Record and rewind
    tid(page, 'record').check()
    expect(tid(page, 'rewind-depth')).to_have_text('0')
    tid(page, 'step').click()
    expect(tid(page, 'rewind-depth')).to_have_text('1')
    tid(page, 'line-over').click()
    expect(tid(page, 'rewind-depth')).to_have_text('2')
    tid(page, 'rewind').click()
    expect(tid(page, 'rewind-depth')).to_have_text('1')
    tid(page, 'rewind').click()
    expect(tid(page, 'rewind-depth')).to_have_text('0')
    tid(page, 'rewind').click()
    expect(tid(page, 'error')).to_contain_text('journal is empty')
    tid(page, 'record').uncheck()

    # run and detach
    t.stops.append((0x2176, 0))
    tid(page, 'run').click()
    wait_status(page, 'stopped')
    expect(page.locator('#source .line.current')).to_have_attribute('data-line', '30')
    tid(page, 'connect').click()
    wait_status(page, 'disconnected')
