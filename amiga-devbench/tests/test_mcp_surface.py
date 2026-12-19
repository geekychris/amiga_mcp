"""The AM-4 tools are registered, documented and described."""
import asyncio
from pathlib import Path

import pytest

from amiga_devbench.mcp_tools import mcp

DOCS = Path(__file__).resolve().parents[2] / 'docs'
NEW = ['amiga_winuae_step_line', 'amiga_winuae_run_to', 'amiga_winuae_break_line', 'amiga_winuae_break_if',
       'amiga_winuae_watch_expr', 'amiga_winuae_call_stack', 'amiga_winuae_hw_inspect',
       'amiga_winuae_debug_state', 'amiga_winuae_rewind_enable', 'amiga_winuae_rewind',
       'amiga_winuae_rewind_status',
       'amiga_disasm_range', 'amiga_disasm_xrefs', 'amiga_disasm_annotate', 'amiga_disasm_export',
       'amiga_disasm_coverage', 'amiga_walkthrough_list', 'amiga_walkthrough_play', 'amiga_walkthrough_status',
       'amiga_walkthrough_stop']


@pytest.fixture(scope='module')
def tools():
    return {t.name: t for t in asyncio.run(mcp.list_tools())}


@pytest.mark.parametrize('name', NEW)
def test_new_tool_is_registered_documented_and_described(name, tools):
    assert name in tools
    assert len(tools[name].description or '') > 40
    assert f'`{name}`' in (DOCS / 'mcp-tools.md').read_text()


def test_every_new_tool_maps_to_an_action(tools):
    from amiga_devbench.winuae_debug import ACTIONS
    for name in NEW:
        if 'walkthrough' not in name:                    # the walkthrough tools are not debugger actions
            assert name.removeprefix('amiga_winuae_').removeprefix('amiga_') in ACTIONS
