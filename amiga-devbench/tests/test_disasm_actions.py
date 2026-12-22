"""The disasm_* actions: file, upload and live images, annotations, export, coverage."""
import asyncio

import pytest

from amiga_devbench import disasm_actions as da
from amiga_devbench.winuae_debug import ACTIONS, DebugError
from tests.disasm_fixture import BASE, CODE, hunk_executable


class FakeDebugger:
    connected = True

    def __init__(self, memory=CODE, history=()):
        self.memory, self.history_rows = memory, list(history)
        self._lock = asyncio.Lock()

    def _paused(self):
        pass

    async def read_bytes(self, address, size):
        return self.memory[address - BASE:address - BASE + size]

    async def call(self, name, **kw):
        if name == 'history':
            return self.history_rows if kw.get('operation') != 'on' else {}
        raise AssertionError(name)


def run(name, d=None, **kw):
    return asyncio.run(ACTIONS[name].func(d or FakeDebugger(), **kw))


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(da, 'STORE', tmp_path / 'store')
    return tmp_path / 'store'


@pytest.fixture(autouse=True)
def roots(tmp_path, monkeypatch):
    monkeypatch.setattr(da, 'ROOTS', [tmp_path])


@pytest.fixture
def hunk(tmp_path):
    p = tmp_path / 'prog'
    p.write_bytes(hunk_executable(symbols={'helper': 0x20}))
    return p


def test_range_from_hunk_file(hunk):
    out = run('disasm_range', file=hunk.name, base=BASE, count=5)
    assert out['source'] == 'hunk' and out['stats']['code_bytes'] > 0
    first = out['items'][0]
    assert first['address'] == BASE and first['kind'] == 'code' and first['label'].startswith('entry_')
    assert out['next'] == out['items'][-1]['address'] + out['items'][-1]['size']
    later = run('disasm_range', file=hunk.name, base=BASE, start='0x1021', count=1)
    assert later['items'][0]['address'] == 0x1020 and later['items'][0]['label'] == 'helper'


def test_xrefs_and_mid_instruction(hunk):
    out = run('disasm_xrefs', file=hunk.name, base=BASE, address=0x1021)
    assert out['label'] == 'helper'
    assert [(r['address'], r['kind']) for r in out['xrefs']] == [(0x1000, 'call')]


def test_annotate_persists_and_changes_listing(hunk, store):
    saved = run('disasm_annotate', file=hunk.name, base=BASE, labels={'1000': 'main'}, comments={'1000': 'start'},
                regions=[{'start': '101e', 'end': '1020', 'type': 'code'}], entries=['1020'])
    assert saved['labels'] == 1 and saved['regions'] == 1
    assert list(store.glob('*-prog.disasm.json')) and not (hunk.parent / 'prog.disasm.json').exists()
    out = run('disasm_range', file=hunk.name, base=BASE, count=3)
    assert out['items'][0]['label'] == 'main' and out['items'][0]['note'] == 'start'
    with pytest.raises(DebugError):
        run('disasm_annotate', file=hunk.name, base=BASE, regions=[{'start': '10', 'end': '8'}])


def test_raw_needs_load_address_and_live_matches_file(tmp_path):
    raw = tmp_path / 'dump.bin'
    raw.write_bytes(CODE)
    with pytest.raises(DebugError, match='load_address'):
        run('disasm_range', file=raw.name)
    f = run('disasm_range', file=raw.name, load_address=BASE, count=500)
    live = run('disasm_range', live=True, address=BASE, length=len(CODE), count=500)
    strip = lambda o: [{k: v for k, v in i.items() if k != 'label'} for i in o['items']]
    assert live['source'] == 'live' and strip(live) == strip(f)


def test_upload_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(da, 'STORE', tmp_path / 'store')
    sha = da.store_upload(CODE)
    assert da.store_upload(CODE) == sha
    out = run('disasm_range', upload=sha, load_address=BASE, count=1)
    assert out['items'][0]['address'] == BASE
    with pytest.raises(DebugError):
        run('disasm_range', upload='../../etc/passwd')


def test_coverage_capture_adds_traced_code(tmp_path):
    raw = tmp_path / 'dump.bin'
    raw.write_bytes(CODE)
    d = FakeDebugger(history=[{'pc': 0x101e}, {'pc': 0x5000000}])
    cap = run('disasm_coverage', d, operation='capture', seconds=1, file=raw.name, load_address=BASE)
    assert cap['captured'] == 1 and cap['covered'] == 1
    out = run('disasm_range', file=raw.name, load_address=BASE, start=0x101e, count=1)
    assert out['items'][0]['kind'] == 'code' and out['items'][0]['source'] == 'trace'
    plain = run('disasm_range', file=raw.name, load_address=BASE, start=0x101e, count=1, trace=False)
    assert plain['items'][0]['kind'] == 'data'
    assert run('disasm_coverage', operation='clear', file=raw.name, load_address=BASE)['covered'] == 0


def test_export_action(hunk, tmp_path):
    out = run('disasm_export', file=hunk.name, base=BASE, verify=False)
    assert 'helper:' in out['source'] and out['report']['verified'] is False
    wrote = run('disasm_export', file=hunk.name, base=BASE, verify=False, write_to='out.s')
    assert (da.STORE / 'out.s').read_text().startswith('; Exported') and 'source' not in wrote


def _export(hunk, name):
    return run('disasm_export', file=hunk.name, base=BASE, verify=False, write_to=name)


def test_export_bare_name_writes_in_store(hunk):
    _export(hunk, 'x.s')
    assert (da.STORE / 'x.s').read_text().startswith('; Exported')


def test_export_refuses_traversal(hunk, tmp_path):
    with pytest.raises(DebugError):
        _export(hunk, '../../x')
    assert not (tmp_path.parent / 'x').exists() and not (tmp_path / 'x').exists()


def test_export_refuses_absolute(hunk, tmp_path):
    target = tmp_path / 'abs.s'
    with pytest.raises(DebugError):
        _export(hunk, str(target))
    assert not target.exists()


@pytest.mark.parametrize('name', ['.', '..', 'a/b', 'a\\b', 'a\0b', 'x' * 200, '.hidden', '', 5])
def test_export_refuses_odd_names(hunk, name):
    if name == '':
        assert 'source' in _export(hunk, name)      # empty: no write, returns the source
        return
    with pytest.raises(DebugError):
        _export(hunk, name)


def test_export_refuses_symlink(hunk, tmp_path):
    outside = tmp_path / 'outside'
    outside.write_text('keep')
    da.STORE.mkdir(parents=True)
    (da.STORE / 'l.s').symlink_to(outside)
    _export(hunk, 'l.s')
    assert outside.read_text() == 'keep' and not (da.STORE / 'l.s').is_symlink()


def test_sidecar_in_store(hunk, store):
    run('disasm_annotate', file=hunk.name, base=BASE, labels={'1000': 'main'})
    assert list(store.glob('*.disasm.json'))
    assert not list(hunk.parent.glob('*.disasm*'))


def test_rest_routes(tmp_path, monkeypatch):
    """/api/disasm/* forwards to the actions; upload stores the bytes."""
    pytest.importorskip('httpx')
    from starlette.testclient import TestClient
    from amiga_devbench.config import load_config
    from amiga_devbench.server import create_app
    from tests.test_config_save import arguments
    monkeypatch.setattr(da, 'STORE', tmp_path / 'store')
    c = TestClient(create_app(arguments(tmp_path), load_config(project_root=str(tmp_path))), base_url="http://127.0.0.1:3000")
    up = c.post('/api/disasm/upload', content=CODE).json()['result']
    r = c.post('/api/disasm/range', json={'upload': up['id'], 'load_address': BASE, 'count': 2}).json()
    assert r['ok'] and r['result']['items'][0]['address'] == BASE
    assert c.post('/api/disasm/nope', json={}).status_code == 404
    assert c.post('/api/disasm/range', json={}, headers={'origin': 'http://evil.example'}).status_code == 403
    assert c.get('/disasm').status_code == 200


@pytest.fixture
def split(tmp_path, monkeypatch):
    """A project root with an 'outside' file next to it."""
    root = tmp_path / 'root'
    (root / 'sub').mkdir(parents=True)
    (root / 'prog').write_bytes(CODE)
    (tmp_path / 'secret').write_bytes(CODE)
    monkeypatch.setattr(da, 'ROOTS', [root])
    return root


def _no_read(monkeypatch):
    async def fail(*args, **kw):
        pytest.fail('the file was read')
    monkeypatch.setattr(da, 'read_file_async', fail)


@pytest.mark.parametrize('name', ['../secret', 'sub/../../secret', '{outside}', '{inside}', '~/x', 'a\0b',
                                  'missing'])
def test_file_refuses_outside(split, monkeypatch, name):
    name = name.format(outside=split.parent / 'secret', inside=split / 'prog')
    _no_read(monkeypatch)
    with pytest.raises(DebugError):
        run('disasm_range', file=name, load_address=BASE)


def _link(link, target):
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip('symlinks are not available')


def test_file_symlink_escape(split, monkeypatch):
    _link(split / 'good', split / 'prog')
    assert run('disasm_range', file='good', load_address=BASE, count=1)['items']
    _link(split / 'bad', split.parent / 'secret')
    _link(split / 'linkdir', split.parent)
    _link(split / 'loop', split / 'loop')
    _no_read(monkeypatch)
    for name in ('bad', 'linkdir/secret', 'loop'):
        with pytest.raises(DebugError):
            run('disasm_range', file=name, load_address=BASE)


def test_file_allowed_roots(split, store, monkeypatch):
    games = split.parent / 'games'
    games.mkdir()
    (games / 'game').write_bytes(CODE)
    _link(split / 'examples', games)        # an examples checkout elsewhere
    store.mkdir()
    (store / 'kept').write_bytes(CODE)
    monkeypatch.setattr(da, 'ROOTS', [split, split / 'examples'])
    for name in ('prog', 'game', 'kept'):
        assert run('disasm_range', file=name, load_address=BASE, count=1)['items'], name
    with pytest.raises(DebugError):
        run('disasm_coverage', operation='status', file='../secret', load_address=BASE)
