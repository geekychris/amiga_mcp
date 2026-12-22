# SPDX-License-Identifier: MIT
"""Drive /disasm and the Watch walkthrough button in Chromium. Skipped without
Playwright and a Chromium (pip install -e '.[ui]' and playwright install chromium)."""
import asyncio
import os
import threading
from pathlib import Path

import pytest

from tests.require import import_or_skip, unavailable

sync_api = import_or_skip('playwright.sync_api', 'REQUIRE_UI')

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.routing import Route  # noqa: E402

from amiga_devbench import disasm_actions, walkthrough  # noqa: E402
from amiga_devbench import server as app_server  # noqa: E402
from amiga_devbench.winuae_api import make_winuae_endpoint  # noqa: E402
from amiga_devbench.winuae_debug import WinuaeDebugger  # noqa: E402
from tests.disasm_fixture import BASE, hunk_executable  # noqa: E402


class Calls:
    def __init__(self):
        self.calls = []

    async def call(self, action, **args):
        self.calls.append((action, args))
        return {}

    async def launch(self, project):
        self.calls.append(('launch', project))


@pytest.fixture(scope='module')
def site(tmp_path_factory):
    tmp = tmp_path_factory.mktemp('site')
    program = tmp / 'prog'
    program.write_bytes(hunk_executable(symbols={'helper': 0x20}))
    examples = tmp / 'examples'
    (examples / 'g').mkdir(parents=True)
    (examples / 'games.ini').write_text('[g]\ntitle = Game G\n')
    (examples / 'g' / 'WALKTHROUGH.md').write_text('# g\n')
    (examples / 'g' / 'walkthrough.inputs').write_text('version 1\ngame g\ncaption "Hello from the script"\nwait 100\nkey space\n')
    emu = Calls()
    walkthrough.configure(examples, emu.call, emu.launch)
    debugger = WinuaeDebugger()
    endpoint = make_winuae_endpoint(debugger)

    async def disasm_api(request):
        request.path_params['action'] = 'disasm_' + request.path_params['op']
        return await endpoint(request)

    app = Starlette(routes=[
        Route('/disasm', app_server.serve_disasm, methods=['GET']),
        Route('/debug', app_server.serve_debug, methods=['GET']),
        Route('/static/{filename}', app_server.serve_static, methods=['GET']),
        Route('/api/disasm/{op}', disasm_api, methods=['POST']),
        Route('/api/walkthrough/{op}', app_server.api_walkthrough, methods=['GET', 'POST']),
    ])
    ready, info = threading.Event(), {}

    async def main():
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='error'))
        info['stop'] = lambda: setattr(server, 'should_exit', True)
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(.02)
        info['port'] = server.servers[0].sockets[0].getsockname()[1]
        ready.set()
        await task
    thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
    thread.start()
    assert ready.wait(10)
    roots, disasm_actions.ROOTS[:] = list(disasm_actions.ROOTS), [tmp]
    yield dict(url=f'http://127.0.0.1:{info["port"]}', program=program, emu=emu)
    disasm_actions.ROOTS[:] = roots
    info['stop']()
    thread.join(5)


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:                          # no browser installed
            unavailable('REQUIRE_UI', f'Chromium is not available: {e}')
        yield b
        b.close()


@pytest.fixture
def page(browser):
    p = browser.new_page(viewport={'width': 1400, 'height': 900})
    yield p
    p.close()


def test_disassembler_page(site, page, tmp_path):
    page.goto(f'{site["url"]}/disasm')
    page.fill('[data-testid=file]', site['program'].name)
    page.fill('#base', hex(BASE))
    page.click('[data-testid=load]')
    rows = page.locator('[data-testid=listing] tr.item')
    rows.first.wait_for()
    assert rows.count() > 10
    assert page.locator('[data-testid=error]').inner_text() == ''
    assert 'hunk' in page.locator('[data-testid=info]').inner_text()
    text = page.locator('[data-testid=listing]').inner_text()
    assert 'JSR' in text and 'helper:' in text and 'AllocMem' in text and 'COLOR00' in text
    assert 'dc.b    "Hello' in text
    # xrefs of the called subroutine
    page.locator('[data-testid=listing] tr.item', has_text='helper:').click()
    page.locator('[data-testid=xrefs] a').first.wait_for()
    assert 'call' in page.locator('[data-testid=xrefs]').inner_text()
    # export
    page.click('[data-testid=export]')
    page.wait_for_function("document.querySelector('[data-testid=export-out]').textContent.length > 20")
    out = page.locator('[data-testid=export-out]').inner_text()
    assert 'helper:' in out and ('verified' in out)
    shots = Path(os.environ.get('UI_SCREENSHOT_DIR') or tmp_path)
    shots.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(shots / 'disasm.png'))


def test_watch_walkthrough_button(site, page):
    page.goto(f'{site["url"]}/debug')
    button = page.locator('[data-testid=watch-walkthrough]')
    button.wait_for(state='visible')
    assert page.locator('[data-testid=walkthrough-game] option').all_inner_texts() == ['Game G']
    button.click()
    caption = page.locator('[data-testid=walkthrough-caption]')
    caption.wait_for(state='visible')
    page.wait_for_function("document.querySelector('[data-testid=walkthrough-caption]').textContent.includes('Hello from the script')"
                           " || document.querySelector('[data-testid=walkthrough-caption]').textContent.includes('finished')", timeout=8000)
    page.wait_for_function("document.querySelector('[data-testid=walkthrough-caption]').textContent.includes('finished')", timeout=8000)
    shots = Path(os.environ.get('UI_SCREENSHOT_DIR') or '/tmp')
    if os.environ.get('UI_SCREENSHOT_DIR'):
        page.screenshot(path=str(shots / 'watch-walkthrough.png'))
    actions = [c[0] for c in site['emu'].calls]
    assert actions[0] == 'launch' and 'input_sequence' in actions
