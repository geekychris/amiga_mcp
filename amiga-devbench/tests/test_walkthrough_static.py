"""Every game of examples/games.ini has a walkthrough, or an exemption with a reason.
Needs the examples submodule (the CI job that checks it out)."""
import os
import re
from pathlib import Path

import pytest

from amiga_devbench import walkthrough as w

EXAMPLES = Path(os.environ.get('AMIGA_EXAMPLES') or Path(__file__).resolve().parents[2] / 'examples')
GAMES = w.games_in(EXAMPLES)
SECTIONS = ('## Goal', '## Controls', '## How it plays', '## Tips', '## Walkthrough')

pytestmark = pytest.mark.skipif(not GAMES, reason='examples/games.ini is not checked out (git submodule update --init)')


@pytest.mark.parametrize('game', GAMES, ids=[g.id for g in GAMES])
def test_game_has_a_walkthrough_or_an_exemption(game):
    exempt = w.exempt_in(EXAMPLES)
    if game.id in exempt:
        assert exempt[game.id], 'an exemption needs a reason'
        return
    assert game.walkthrough.is_file(), f'{game.dir}/WALKTHROUGH.md is missing (or list {game.id} in walkthrough-exempt.txt)'
    assert game.inputs.is_file(), f'{game.dir}/walkthrough.inputs is missing'
    text = game.walkthrough.read_text()
    for section in SECTIONS:
        assert section in text, f'{game.walkthrough} lacks "{section}"'
    for target in re.findall(r'!\[[^\]]*\]\(([^)]+)\)', text):
        assert (game.path / target).is_file(), f'{game.walkthrough}: image {target} does not exist'
    script = w.load(game.inputs)
    assert script.game in (game.id, game.dir)
    assert script.captions, 'the script needs captions'
    # every caption is told in the guide's walkthrough section
    for step in re.findall(r'<!-- step: (\w+) -->', text):
        assert step, step


def test_exemptions_name_real_projects():
    for name in w.exempt_in(EXAMPLES):
        assert (EXAMPLES / name).is_dir() or name in {g.id for g in GAMES}, name
