"""The sample walkthrough is complete; games of the examples submodule are checked when it is
checked out, but none is required (per-game walkthroughs are AM-7)."""
import os
import re
from pathlib import Path

import pytest

from amiga_devbench import walkthrough as w

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = Path(os.environ.get('AMIGA_EXAMPLES') or ROOT / 'examples')
SAMPLES = ROOT / 'amiga-devbench' / 'samples'
SECTIONS = ('## Goal', '## Controls', '## How it plays', '## Tips', '## Walkthrough')
PROJECTS = w.samples_in(SAMPLES) + [g for g in w.games_in(EXAMPLES) if g.inputs.is_file()]


def test_the_sample_is_present():
    assert 'walkthrough_demo' in [g.id for g in w.samples_in(SAMPLES)]


@pytest.mark.parametrize('game', PROJECTS, ids=[g.id for g in PROJECTS])
def test_walkthrough_is_complete(game):
    assert game.walkthrough.is_file(), f'{game.dir}/WALKTHROUGH.md is missing'
    text = game.walkthrough.read_text()
    for section in SECTIONS:
        assert section in text, f'{game.walkthrough} lacks "{section}"'
    for target in re.findall(r'!\[[^\]]*\]\(([^)]+)\)', text):
        assert (game.path / target).resolve().is_file(), f'{game.walkthrough}: image {target} does not exist'
    script = w.load(game.inputs)
    assert script.game in (game.id, game.dir)
    assert script.captions, 'the script needs captions'
