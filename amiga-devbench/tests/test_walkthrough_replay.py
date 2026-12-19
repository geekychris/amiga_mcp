"""Replay each game's walkthrough on a real WinUAE, one subprocess per game.

Needs WINUAE_PATH (and WINUAE_CONFIG for its configuration), the examples
submodule and a working build toolchain; otherwise skipped."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from amiga_devbench import walkthrough as w

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = Path(os.environ.get('AMIGA_EXAMPLES') or ROOT / 'examples')
GAMES = [g for g in w.games_in(EXAMPLES) if g.inputs.is_file()]
reason = None
if not os.environ.get('WINUAE_PATH'):
    reason = 'WINUAE_PATH is not set'
elif not GAMES:
    reason = 'examples/ is not checked out'


@pytest.mark.skipif(reason is not None, reason=reason or '')
@pytest.mark.parametrize('game', GAMES, ids=[g.id for g in GAMES])
def test_walkthrough_replays_to_its_end(game):
    done = subprocess.run([sys.executable, '-m', 'amiga_devbench', 'walkthrough', game.id, '--headless', '--start',
                           '--examples', str(EXAMPLES)], cwd=ROOT / 'amiga-devbench', capture_output=True, text=True,
                          timeout=900)
    assert done.returncode == 0, done.stdout + done.stderr
