"""Replay the sample walkthrough on a real WinUAE, in its own subprocess.

Needs WINUAE_PATH (and WINUAE_CONFIG for its configuration) and a working m68k build toolchain;
otherwise skipped. The script has not been run on a real emulator by the author."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from amiga_devbench import walkthrough as w

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / 'amiga-devbench' / 'samples'
EXAMPLES = Path(os.environ.get('AMIGA_EXAMPLES') or ROOT / 'examples')
GAMES = w.samples_in(SAMPLES) + [g for g in w.games_in(EXAMPLES) if g.inputs.is_file()]
reason = None if os.environ.get('WINUAE_PATH') else 'WINUAE_PATH is not set'


@pytest.mark.needs('REQUIRE_WINUAE', reason is None, reason or '')
@pytest.mark.parametrize('game', GAMES, ids=[g.id for g in GAMES])
def test_walkthrough_replays_to_its_end(game):
    done = subprocess.run([sys.executable, '-m', 'amiga_devbench', 'walkthrough', game.id, '--headless', '--start',
                           '--examples', str(EXAMPLES), '--samples', str(SAMPLES)], cwd=ROOT / 'amiga-devbench',
                          capture_output=True, text=True, timeout=900)
    assert done.returncode == 0, done.stdout + done.stderr
