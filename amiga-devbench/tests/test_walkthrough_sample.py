"""samples/walkthrough_demo: the script, the guide and the source agree (no emulator)."""
import re
from pathlib import Path

from amiga_devbench import walkthrough as w

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / 'amiga-devbench' / 'samples' / 'walkthrough_demo'
SECTIONS = ('## Goal', '## Controls', '## How it plays', '## Tips', '## Walkthrough')


def _script():
    return w.load(SAMPLE / 'walkthrough.inputs')


def test_script_parses_with_captions_and_expectations():
    s = _script()
    assert s.game == 'walkthrough_demo'
    assert s.captions and s.expectations


def test_expect_log_strings_are_literals_in_main_c():
    src = (SAMPLE / 'main.c').read_text()
    for op in _script().expectations:
        if op.args['what'] == 'log':
            text = op.args['text']
            # "demo: press 1" is produced by the "demo: press %lu" format
            literal = re.sub(r'\d+$', '%lu', text) if re.search(r'\d$', text) else text
            assert f'"{literal}"' in src, f'line {op.line}: {text!r} is not printed by main.c'


def test_expect_mem_addresses_are_defined_by_the_source():
    src = (SAMPLE / 'main.c').read_text().lower()
    for op in _script().expectations:
        if op.args['what'] == 'mem':
            assert f'0x{op.args["address"]:x}' in src, f'line {op.line}: address is not defined in main.c'


def test_guide_has_sections_and_existing_images():
    text = (SAMPLE / 'WALKTHROUGH.md').read_text()
    for section in SECTIONS:
        assert section in text
    for target in re.findall(r'!\[[^\]]*\]\(([^)]+)\)', text):
        assert (SAMPLE / target).resolve().is_file(), target


def test_game_is_found_with_a_buildable_project_path():
    g = w.find_game(ROOT / 'nonexistent', 'walkthrough_demo', SAMPLE.parent)
    assert g.project == 'samples/walkthrough_demo' and g.inputs.is_file()


def test_find_game_rejects_traversal(tmp_path):
    import pytest
    for bad in ('../x', 'a/b', '/etc', '..', '.hid', 'a\\b'):
        with pytest.raises(w.WalkthroughError):
            w.find_game(tmp_path, bad, SAMPLE.parent)
    assert w.find_game(tmp_path / 'nonexistent', 'walkthrough_demo', SAMPLE.parent)
