"""walkthrough.inputs: parser, input_sequence payloads, the player."""
import asyncio

import pytest

from amiga_devbench import walkthrough as w
from amiga_devbench.winuae_guest import build_sequence

SCRIPT = '''# a comment
version 1
game nova_defense
wait 150
caption "Title screen"
screenshot title
key space
key left down
wait 30
key left up
joy right hold 10
fire
lmb tap hold 5
mouse x -20
type "Hi"
expect log "ready" within 60
expect mem 0x100 2 >= 5
end
key a
'''


def test_parser_accepts_every_directive():
    s = w.parse(SCRIPT)
    assert s.game == 'nova_defense'
    assert [o.kind for o in s.ops] == ['wait', 'caption', 'screenshot', 'key', 'key', 'wait', 'key', 'joy', 'fire',
                                        'lmb', 'mouse', 'type', 'expect', 'expect', 'end']      # nothing after end
    assert s.captions == ['Title screen']
    assert s.ops[3].args == dict(name='space', code=0x40, mode='tap', hold=3)
    assert s.ops[7].args['hold'] == 10 and s.ops[7].args['direction'] == 'right'
    assert s.ops[12].args == dict(what='log', text='ready', within=60)
    assert s.ops[13].args == dict(what='mem', address=0x100, size=2, op='>=', value=5)
    assert w.parse('version 1\ngame g\nwait 2s').ops[0].args['frames'] == 100


@pytest.mark.parametrize('text,line,fragment', [
    ('game g\nwait 1', 2, 'version'),
    ('version 1\ngame g\nbogus', 3, 'unknown directive'),
    ('version 1\ngame g\nkey nonesuch', 3, 'unknown key'),
    ('version 1\ngame g\nwait x', 3, 'frame count'),
    ('version 1\ngame g\njoy sideways', 3, 'left, right, up or down'),
    ('version 1\ngame g\nmouse x 500', 3, 'delta'),
    ('version 1\ngame g\nkey a down hold 3', 3, 'hold only goes with tap'),
    ('version 1\ngame g\ncaption', 3, 'caption needs'),
    ('version 1\ngame g\nscreenshot ../x', 3, 'name'),
    ('version 1\ngame g\nexpect nothing', 3, 'expect'),
    ('version 1\ngame g\nexpect mem 1 3 == 1', 3, 'SIZE'),
    ('version 1\ngame g\ntype "é"', 3, 'US keymap'),
    ('version 2\ngame g', 1, 'unsupported version'),
    ('version 1\ngame g\ncaption "unterminated', 3, 'quotation'),
    ('version 1\ngame g\nwait 999999999', 3, '60 minutes'),
])
def test_parser_rejects_with_line_numbers(text, line, fragment):
    with pytest.raises(w.WalkthroughError) as e:
        w.parse(text)
    assert f'line {line}:' in str(e.value) and fragment in str(e.value)


def test_missing_header():
    with pytest.raises(w.WalkthroughError, match='version 1'):
        w.parse('# nothing\n')


def timed(text):
    return [o for o in w.parse('version 1\ngame g\n' + text).ops]


def test_steps_map_onto_input_sequence_payloads():
    [(steps, frames)] = w.compile_batches(timed('wait 10\nkey left down\nwait 20\nkey left up\njoy up hold 5\nlmb\nmouse y 4\nwait 7'))
    assert steps[0] == dict(action='key', code=0x4F, pressed=True, after_frames=10)
    assert steps[1] == dict(action='key', code=0x4F, pressed=False, after_frames=20)
    assert steps[2] == dict(action='joystick', port=1, direction='up', pressed=True, after_frames=0)
    assert steps[3] == dict(action='joystick', port=1, direction='up', pressed=False, after_frames=5)
    assert steps[4]['action'] == 'button' and steps[4]['port'] == 0
    assert steps[6] == dict(action='mouse', port=0, axis='y', delta=4, after_frames=0)
    assert steps[-1] == dict(action='wait', after_frames=7)                     # trailing wait is kept
    assert frames == 10 + 20 + 5 + 3 + 7
    assert frames == sum(s['after_frames'] for s in steps)
    build_sequence('input_sequence', dict(steps=steps))                          # the debugger accepts them


def test_batches_respect_the_sequence_limits():
    batches = w.compile_batches(timed('key a\n' * 400 + 'wait 9000'))
    assert len(batches) >= 3
    for steps, frames in batches:
        build_sequence('input_sequence', dict(steps=steps))                      # 256 steps, 3600 frames
        assert frames == sum(s['after_frames'] for s in steps)
    assert sum(f for _, f in batches) == 400 * 3 + 9000


def test_type_uses_shift_for_capitals():
    [(steps, _)] = w.compile_batches(timed('type "A"'))
    assert [(s['code'], s['pressed']) for s in steps[:4]] == [(0x60, True), (0x20, True), (0x20, False), (0x60, False)]


class FakeEmu:
    def __init__(self, output=(), memory=0):
        self.calls, self.output, self.memory, self.slept = [], list(output), memory, []

    async def call(self, action, **args):
        self.calls.append((action, args))
        if action == 'guest_output':
            return dict(text=self.output.pop(0) if self.output else '')
        if action == 'read_memory':
            return dict(hex=self.memory.to_bytes(args['size'], 'big').hex())
        if action == 'screenshot':
            return dict(path=args.get('path', '/tmp/x.png'))
        return {}

    async def sleep(self, seconds):
        self.slept.append(seconds)


def play(text, emu, **kw):
    player = w.Player(emu.call, sleep=emu.sleep, **kw)
    return asyncio.run(player.play(w.parse('version 1\ngame g\n' + text))), player


def test_player_sends_batches_shows_captions_and_screenshots(tmp_path):
    emu, shown = FakeEmu(), []
    res, _ = play('wait 100\ncaption "Hello"\nkey space\nscreenshot a\nwait 50\nkey space\nend', emu,
                  on_caption=shown.append, screenshot_dir=tmp_path)
    assert res.ok and shown == ['Hello'] and res.captions == ['Hello']
    kinds = [c[0] for c in emu.calls]
    assert kinds == ['input_sequence', 'input_sequence', 'screenshot', 'input_sequence']
    assert emu.calls[2][1]['path'] == str(tmp_path / 'wt_a.png')
    assert emu.slept[0] == pytest.approx(100 / 50)                              # the wait before the caption
    assert res.frames == 100 + 3 + 50 + 3


def test_player_expectations():
    ok, _ = play('expect mem 0x10 1 == 7\nexpect log "ready" within 30', FakeEmu(output=['', 'now ready'], memory=7))
    assert ok[0] if isinstance(ok, tuple) else ok.ok
    emu = FakeEmu(output=['nothing'] * 5, memory=3)
    res, player = play('expect mem 0x10 1 == 7\nexpect log "ready" within 20', emu)
    assert not res.ok and len(res.failures) == 2
    assert 'line 3' in res.failures[0] and '0x3' in res.failures[0]
    assert 'never contained' in res.failures[1]
    assert player.status['state'] == 'failed'


def test_games_index_and_exempt(tmp_path):
    ex = tmp_path
    (ex / 'games.ini').write_text('[alpha]\ntitle = Alpha\ndir = alpha_dir\nprogram = alpha\n\n[beta]\ntitle = Beta\n')
    (ex / 'alpha_dir').mkdir()
    (ex / 'alpha_dir' / 'WALKTHROUGH.md').write_text('# a\n')
    (ex / 'alpha_dir' / 'walkthrough.inputs').write_text('version 1\ngame alpha\nwait 5\n')
    (ex / 'walkthrough-exempt.txt').write_text('# why\nbeta no 68k build\n')
    games = w.games_in(ex)
    assert [(g.id, g.dir, g.program) for g in games] == [('alpha', 'alpha_dir', 'alpha'), ('beta', 'beta', 'beta')]
    assert w.exempt_in(ex) == {'beta': 'no 68k build'}
    md = w.index_markdown(ex)
    assert '| Alpha (`alpha`) | [alpha_dir/WALKTHROUGH.md](../examples/alpha_dir/WALKTHROUGH.md)' in md
    assert '- `beta`: no 68k build' in md and w.index_markdown(ex) == md        # deterministic
    with pytest.raises(w.WalkthroughError):
        w.find_game(ex, 'gamma')


def test_cli_check_and_errors(tmp_path, capsys):
    (tmp_path / 'games.ini').write_text('[alpha]\ntitle = Alpha\n')
    (tmp_path / 'alpha').mkdir()
    (tmp_path / 'alpha' / 'walkthrough.inputs').write_text('version 1\ngame alpha\ncaption "x"\nwait 5\n')
    assert w.main(['alpha', '--examples', str(tmp_path), '--check']) == 0
    assert '1 captions' in capsys.readouterr().out
    assert w.main(['nope', '--examples', str(tmp_path), '--check']) == 2
    (tmp_path / 'alpha' / 'walkthrough.inputs').write_text('version 1\ngame alpha\nbad\n')
    assert w.main(['alpha', '--examples', str(tmp_path), '--check']) == 2
    assert 'line 3' in capsys.readouterr().err


def test_runner_plays_in_the_background(tmp_path):
    (tmp_path / 'g').mkdir()
    (tmp_path / 'g' / 'walkthrough.inputs').write_text('version 1\ngame g\ncaption "one"\nwait 5\n')
    emu, launched = FakeEmu(), []

    async def go():
        async def launch(project):
            launched.append(project)
        w.configure(tmp_path, emu.call, launch)
        (tmp_path / 'games.ini').write_text('[g]\ntitle = G\n')
        w.runner.status = dict(state='idle')
        started = w.play('g', speed=1000)
        await w.runner.task
        return started, w.status()
    started, final = asyncio.run(go())
    assert started['state'] in ('starting', 'launching', 'playing') and launched == ['g']
    assert final['state'] == 'done' and final['result']['captions'] == ['one']


def test_rest_routes(tmp_path):
    pytest.importorskip('httpx')
    from starlette.testclient import TestClient
    from amiga_devbench.config import load_config
    from amiga_devbench.server import create_app
    from tests.test_config_save import arguments
    (tmp_path / 'examples' / 'g').mkdir(parents=True)
    (tmp_path / 'examples' / 'games.ini').write_text('[g]\ntitle = Game G\n[h]\ntitle = H\n')
    (tmp_path / 'examples' / 'g' / 'WALKTHROUGH.md').write_text('# g\n')
    (tmp_path / 'examples' / 'g' / 'walkthrough.inputs').write_text('version 1\ngame g\ncaption "hi"\nwait 50\n')
    (tmp_path / 'examples' / 'walkthrough-exempt.txt').write_text('h a demo\n')
    cfg = load_config(project_root=str(tmp_path))
    c = TestClient(create_app(arguments(tmp_path), cfg), base_url="http://127.0.0.1:3000")
    listed = c.get('/api/walkthrough/list').json()['result']
    assert [(g['id'], g['has_walkthrough']) for g in listed] == [('g', True), ('h', False)]
    assert listed[0]['captions'] == ['hi'] and listed[1]['exempt'] == 'a demo'
    assert c.get('/api/walkthrough/status').json()['result']['state'] in ('idle', 'done', 'failed', 'stopped')
    assert c.post('/api/walkthrough/play', json={}).status_code == 400
    assert c.post('/api/walkthrough/play', json={'game': 'g', 'speed': 'fast'}).status_code == 400
    assert c.post('/api/walkthrough/play', json={'game': 'nope'}).status_code == 400
    assert c.post('/api/walkthrough/play', json={'game': 'g'}, headers={'origin': 'http://evil.example'}).status_code == 403
    assert c.get('/api/walkthrough/play').status_code == 405
    assert c.post('/api/walkthrough/stop', json={}).json()['ok']
