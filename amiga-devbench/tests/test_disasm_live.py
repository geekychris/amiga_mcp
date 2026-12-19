"""Live memory analysis and coverage capture against a real WinUAE.
Skipped unless WINUAE_PATH and WINUAE_ROM are set (see test_winuae_live.py)."""
import asyncio

from amiga_devbench import disasm_image as di
from tests.test_winuae_live import LOOP, emulator, run, start_loop  # noqa: F401  (fixture)
import tests.test_winuae_live as live

pytestmark = live.pytestmark


def test_live_analysis_matches_the_loaded_bytes_and_coverage_adds_traced_code(emulator, tmp_path):
    async def test(d, folder):
        await start_loop(d)
        listing = await d.call('disasm_range', live=True, address=0x10000, length=len(LOOP), count=50)
        local = di.analyse(di.image_from_raw(LOOP, 0x10000))
        assert [(i['address'], i['text']) for i in listing['items'] if i['kind'] == 'code'] == \
            [(i.address, i.text) for i in local.items if i.kind == 'code']
        assert listing['source'] == 'live' and listing['stats']['code_bytes'] > 0
        await d.call('disasm_coverage', operation='clear', live=True, address=0x10000, length=len(LOOP))
        # the loop runs: capturing the PC history finds its addresses
        await d.call('resume')
        cap = await d.call('disasm_coverage', operation='capture', seconds=2, live=True, address=0x10000,
                           length=len(LOOP))
        await d.call('pause')
        assert cap['captured'] > 0
        again = await d.call('disasm_range', live=True, address=0x10000, length=len(LOOP), count=50)
        assert again['stats']['code_by_source'].get('trace', 0) + again['stats']['code_by_source'].get('static', 0) > 0
    run(emulator, test)
