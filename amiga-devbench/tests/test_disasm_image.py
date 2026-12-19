"""Whole-memory disassembly: code/data split, xrefs, naming (tests/disasm_fixture.py)."""
import pytest

from amiga_devbench import disasm_image as di
from tests.disasm_fixture import BASE, CODE, hunk_executable


def raw_image(code=CODE):
    return di.image_from_raw(code, BASE)


def kinds(an):
    return {i.address: (i.kind, i.dtype, i.source) for i in an.items}


def test_code_data_split_from_entry():
    an = di.analyse(raw_image())
    k = kinds(an)
    for a in (0x1000, 0x1006, 0x100A, 0x1012, 0x1016, 0x1018, 0x101A, 0x101C, 0x1020, 0x1022):
        assert k[a] == ('code', 'insn', 'static'), hex(a)
    assert k[0x101E][0] == 'data'                    # nothing reaches it
    assert sum(i.size for i in an.items) == len(CODE)  # every byte classified once
    assert all(a.end <= b.address for a, b in zip(an.items, an.items[1:]))


def test_jump_table_is_data_and_entries_are_code():
    an = di.analyse(raw_image())
    k = kinds(an)
    assert k[0x102E] == ('data', 'jumptable', 'static')
    assert an.item_at(0x1030).address == 0x102E
    assert k[0x1032][0] == 'code' and k[0x1034][0] == 'code'
    assert {x['kind'] for x in an.xrefs[0x1032]} == {'table'}


def test_text_run_is_data():
    an = di.analyse(raw_image())
    it = an.item_at(0x1036)
    assert (it.kind, it.dtype, it.size) == ('data', 'text', 6)


def test_xref_kinds():
    an = di.analyse(raw_image())
    assert {'from_': 0x1000, 'kind': 'call'} in an.xrefs[0x1020]
    assert {'from_': 0x1006, 'kind': 'read'} in an.xrefs[0x1036]
    assert {'from_': 0x1016, 'kind': 'branch'} in an.xrefs[0x101C]
    assert an.labels[0x1020].startswith('sub_')
    assert an.labels[0x101C].startswith('loc_')
    assert an.labels[0x1036].startswith('str_')


def test_mid_instruction_target_maps_to_containing_instruction():
    an = di.analyse(raw_image())
    assert an.item_at(0x1003).address == 0x1000
    assert an.item_at(0x1003).kind == 'code'
    assert an.item_at(0x2000) is None


def test_lvo_and_custom_register_names():
    an = di.analyse(raw_image())
    assert an.item_at(0x1012).comment == 'AllocMem'
    row = di.item_json(an, an.item_at(0x100A))
    assert row['custom'] == 'COLOR00'


def test_trace_beats_static_and_claims_unreachable_code():
    an = di.analyse(raw_image(), trace={0x101E})
    assert kinds(an)[0x101E] == ('code', 'insn', 'trace')
    stats = an.stats()
    assert stats['code_by_source']['trace'] == 2


def test_manual_region_beats_trace_and_static(tmp_path):
    ann = di.Annotations(tmp_path / 'disasm.json')
    ann.update(regions=[{'start': 0x1018, 'end': 0x101C, 'type': 'data'}])
    an = di.analyse(raw_image(), ann, trace={0x1018})
    k = kinds(an)
    assert k[0x1018][0] == 'data' and k[0x1018][2] == 'manual'
    assert 0x1018 not in [i.address for i in an.items if i.kind == 'code']


def test_manual_code_region_and_entry(tmp_path):
    ann = di.Annotations(tmp_path / 'disasm.json')
    ann.update(regions=[{'start': 0x101E, 'end': 0x1020, 'type': 'code'}])
    an = di.analyse(raw_image(), ann)
    assert kinds(an)[0x101E] == ('code', 'insn', 'manual')


def test_naming_priority_annotation_over_symbol_over_auto(tmp_path):
    img = di.image_from_hunk(hunk_executable(symbols={'helper': 0x20, 'strtab': 0x36}), base=BASE)
    an = di.analyse(img)
    assert an.labels[0x1020] == 'helper' and an.labels[0x1036] == 'strtab'
    ann = di.Annotations(tmp_path / 'd.json')
    ann.update(labels={'1020': 'my_sub'})
    assert di.analyse(img, ann).labels[0x1020] == 'my_sub'
    assert di.analyse(raw_image()).labels[0x1020] == 'sub_00001020'


def test_hunk_loader_places_and_names():
    img = di.image_from_hunk(hunk_executable(), base=0x20000)
    assert img.segments[0].address == 0x20000 and img.entries == [0x20000]
    assert img.segments[0].data == CODE


def test_live_memory_image():
    img = di.image_from_memory([(BASE, CODE)])
    assert di.analyse(img).labels.keys() == di.analyse(raw_image()).labels.keys()
    assert img.source == 'live' and img.entries == [BASE]


def test_overlapping_segments_rejected():
    with pytest.raises(di.ImageError):
        di.Image([di.Segment(0, b'\0' * 8), di.Segment(4, b'\0' * 8)])


def test_pcs_from_history_accepts_common_shapes():
    assert di.pcs_from_history([0x10, '0x20', {'pc': 0x30}, {'address': '40'}, 'zz']) == {0x10, 0x20, 0x30, 0x40}
