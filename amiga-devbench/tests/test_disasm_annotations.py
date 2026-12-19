"""disasm.json: round trip, unknown keys, concurrent writers, versions."""
import json
import threading

from amiga_devbench import disasm_image as di
from tests.disasm_fixture import BASE, CODE


def test_roundtrip_sorted_keys(tmp_path):
    p = tmp_path / 'disasm.json'
    ann = di.Annotations(p)
    ann.update(labels={'2000': 'b', '1000': 'a'}, comments={'1000': 'entry'},
               regions=[{'start': '1018', 'end': '101c', 'type': 'data'}], entries=['0x1000'])
    text = p.read_text()
    assert list(json.loads(text)['labels']) == ['00001000', '00002000']     # sorted, normalised
    back = di.Annotations(p)
    assert back.labels() == {0x1000: 'a', 0x2000: 'b'}
    assert back.comments() == {0x1000: 'entry'}
    assert back.regions() == [dict(start=0x1018, end=0x101c, type='data')]
    assert back.entries() == [0x1000]
    assert text == p.read_text() and text.endswith('\n')


def test_empty_name_removes_label_and_auto_region_clears(tmp_path):
    ann = di.Annotations(tmp_path / 'd.json')
    ann.update(labels={'1000': 'a'}, regions=[{'start': 0x10, 'end': 0x20, 'type': 'data'}])
    ann.update(labels={'1000': ''}, regions=[{'start': 0x18, 'end': 0x1c, 'type': 'auto'}])
    assert ann.labels() == {} and ann.regions() == []


def test_unknown_keys_survive(tmp_path):
    p = tmp_path / 'd.json'
    p.write_text(json.dumps({'version': 1, 'future_feature': {'x': [1, 2]}, 'labels': {'00001000': 'a'}}))
    ann = di.Annotations(p)
    ann.update(labels={'2000': 'b'})
    data = json.loads(p.read_text())
    assert data['future_feature'] == {'x': [1, 2]}
    assert data['labels'] == {'00001000': 'a', '00002000': 'b'}


def test_concurrent_writers_lose_nothing(tmp_path):
    p = tmp_path / 'd.json'
    errors = []

    def writer(n):
        try:
            for i in range(10):
                di.Annotations(p).update(labels={n * 100 + i: f'l{n}_{i}'})
        except Exception as e:           # pragma: no cover
            errors.append(e)
    threads = [threading.Thread(target=writer, args=(n,)) for n in range(1, 5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert len(di.Annotations(p).labels()) == 40


def test_newer_version_is_read_only_with_warning(tmp_path):
    p = tmp_path / 'd.json'
    p.write_text(json.dumps({'version': 99, 'labels': {'00001000': 'a'}}))
    ann = di.Annotations(p)
    assert ann.read_only and ann.warnings and ann.labels() == {0x1000: 'a'}
    try:
        ann.update(labels={'2000': 'b'})
    except di.ImageError as e:
        assert 'read-only' in str(e)
    else:
        raise AssertionError('wrote a newer file')
    assert json.loads(p.read_text())['labels'] == {'00001000': 'a'}


def test_changed_image_sha1_only_warns(tmp_path):
    p = tmp_path / 'd.json'
    img = di.image_from_raw(CODE, BASE)
    ann = di.Annotations(p)
    ann.update(image=img, labels={'1000': 'a'})
    other = di.image_from_raw(CODE[:-4] + b'\0\0\0\0', BASE)
    again = di.Annotations(p)
    again.check_image(other)
    assert again.warnings and 'SHA-1' in again.warnings[0] and not again.read_only
    quiet = di.Annotations(p)
    quiet.check_image(img)
    assert not quiet.warnings
    assert again.labels() == {0x1000: 'a'}          # still usable


def test_analysis_carries_annotation_warnings(tmp_path):
    p = tmp_path / 'd.json'
    p.write_text(json.dumps({'version': 99}))
    assert di.analyse(di.image_from_raw(CODE, BASE), di.Annotations(p)).warnings
