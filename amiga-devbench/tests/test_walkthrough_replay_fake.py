"""The player against a fake guest that models samples/walkthrough_demo (no emulator)."""
import asyncio
from pathlib import Path

import pytest

from amiga_devbench import walkthrough as w

SAMPLE = Path(__file__).resolve().parents[1] / 'samples' / 'walkthrough_demo'


class FakeGuest:
    """Counts port-1 fire presses like main.c and logs what main.c says."""

    def __init__(self, presses_address=0x1000):
        self.presses, self.log, self.address, self.calls = 0, ['demo: ready'], presses_address, []

    async def __call__(self, action, **args):
        self.calls.append(action)
        if action == 'input_sequence':
            for step in args['steps']:
                if step.get('action') == 'button' and step['port'] == 1 and step['pressed'] and self.presses < 3:
                    self.presses += 1
                    self.log.append(f'demo: press {self.presses}')
                    if self.presses == 3:
                        self.log.append('demo: done')
            return {'queued': len(args['steps'])}
        if action == 'guest_output':
            out, self.log = '\n'.join(self.log), []        # read drains, like the monitor command
            return {'text': out}
        if action == 'read_memory':
            return {'hex': self.presses.to_bytes(4, 'big')[4 - args['size']:].hex()}
        if action == 'screenshot':
            return {'path': str(args.get('path', 'x.png'))}
        raise AssertionError(action)


async def _nosleep(_):
    return None


def play(script_text, guest=None):
    guest = guest or FakeGuest()
    player = w.Player(guest, sleep=_nosleep)
    return asyncio.run(player.play(w.parse(script_text))), guest


def test_sample_script_passes_against_the_model():
    res, guest = play(SAMPLE.joinpath('walkthrough.inputs').read_text())
    assert res.ok, res.failures
    assert res.expectations >= 4 and guest.presses == 3
    assert len(res.captions) == len(w.load(SAMPLE / 'walkthrough.inputs').captions)


def test_altered_expect_log_fails():
    text = SAMPLE.joinpath('walkthrough.inputs').read_text().replace('demo: press 3', 'demo: press 4')
    res, _ = play(text)
    assert not res.ok and any('press 4' in f for f in res.failures)


def test_expect_mem_is_evaluated_and_wrong_value_fails():
    head = 'version 1\ngame walkthrough_demo\nfire\nwait 5\nfire\nwait 5\n'
    ok, _ = play(head + 'expect mem 0x1000 4 == 2\nexpect mem 0x1000 1 >= 1\n')
    assert ok.ok and ok.expectations == 2
    bad, _ = play(head + 'expect mem 0x1000 4 == 3\n')
    assert not bad.ok and 'expected == 0x3' in bad.failures[0]


def test_no_fire_means_the_expectations_fail():
    res, _ = play('version 1\ngame walkthrough_demo\nwait 5\nexpect log "demo: press 1" within 20\n')
    assert not res.ok
