"""Assembler export: structure without vasm, fallback logic with a fake
assembler, and the byte-identical round trip when vasm is available."""
import re

import pytest

from amiga_devbench import disasm, disasm_image as di
from tests.disasm_fixture import BASE, CODE
from tests.require import unavailable


def export(an, assembler=None, **kw):
    return di.export_vasm(an, assembler, **kw)


def test_export_structure_and_report():
    an = di.analyse(di.image_from_raw(CODE, BASE))
    src, rep = export(an)
    assert 'sub_00001020:' in src and 'str_00001036:' in src
    assert '\tjsr\t' not in src and 'JSR\tsub_00001020' in src          # branch targets are labels
    assert 'LEA\tstr_00001036(PC),A0' in src
    assert '; COLOR00' in src and '; AllocMem' in src
    assert 'dc.b\t"Hello",$00' in src
    assert re.search(r'dc\.w\t\$0004,\$0006', src)                      # the jump table
    assert 'dc.b\t$FF,$FF,$FF,$FF' in src or 'dc.w\t$FFFF,$FFFF' in src
    assert rep.verified is False and rep.fallbacks == 0
    assert 'NOT verified' in src
    assert export(di.analyse(di.image_from_raw(CODE, BASE)))[0] == src   # deterministic


def test_comments_from_annotations(tmp_path):
    ann = di.Annotations(tmp_path / 'd.json')
    ann.update(comments={'1000': 'start here'})
    an = di.analyse(di.image_from_raw(CODE, BASE), ann)
    assert 'start here' in export(an, annotations=ann)[0]


class FakeVasm:
    """Assembles the export for the fixture from a text -> bytes table; the
    instructions in `broken` come out as a NOP (wrong bytes)."""
    def __init__(self, an, broken=()):
        self.table = {}
        for it in an.items:
            if it.kind == 'code':
                body = di._symbolise(it.text, an.labels, an)
                mn, args = (body.split(None, 1) + [''])[:2]
                self.table[(mn + ' ' + args).strip()] = (it.address, an.image.read(it.address, it.size))
        self.broken = set(broken)
        self.calls = 0

    def __call__(self, source, origin):
        self.calls += 1
        out = bytearray()
        for line in source.splitlines():
            line = line.split(';')[0].strip()
            if not line or line.endswith(':') or line.startswith('org') or '\tequ\t' in line.replace(' ', '\t'):
                continue
            mn, _, args = line.partition('\t') if '\t' in line else line.partition(' ')
            args = args.strip()
            if mn == 'dc.w':
                for w in args.split(','):
                    out += int(w.strip('$'), 16).to_bytes(2, 'big')
            elif mn in ('dc.b', 'dc.l'):
                if mn == 'dc.b' and args.startswith('"'):
                    out += b'Hello\0'
                elif mn == 'dc.b':
                    out += bytes(int(b.strip('$'), 16) for b in args.split(','))
                else:
                    raise AssertionError('unexpected dc.l')
            else:
                addr, raw = self.table[(mn + ' ' + args).strip()]
                out += b'\x4e\x71' if addr in self.broken else raw
        return bytes(out)


def test_fallback_to_dc_w_for_instructions_the_assembler_changes():
    an = di.analyse(di.image_from_raw(CODE, BASE))
    fake = FakeVasm(an, broken={0x1006, 0x100A})
    # a NOP replaces a 4/8 byte instruction, so the first mismatch is found and fixed in turn
    src, rep = export(an, fake)
    assert rep.verified and rep.fallbacks == 2
    assert rep.fallback_addresses == [0x1006, 0x100A]
    assert 'dc.w\t$41FA,$002E' in src and 'was LEA' in src
    assert fake(src.split('\n', 3)[3].replace('\torg\t$00001000\t; raw\n', ''), BASE) is not None


def test_clean_export_verifies_without_fallbacks():
    an = di.analyse(di.image_from_raw(CODE, BASE))
    src, rep = export(an, FakeVasm(an))
    assert rep.verified and rep.fallbacks == 0
    assert 'verified byte-identical' in src


def _instruction_corpus():
    """Valid instructions of every opcode group the decoder knows, as bytes."""
    out = bytearray()
    for op in range(0, 0x10000, 7):
        raw = op.to_bytes(2, 'big') + b'\x00\x08\x00\x10\x00\x20\x00\x30'
        rows = disasm.disassemble(raw, 0x1000 + len(out), 1)
        if not rows or rows[0][2].startswith('DC.W'):
            continue
        size = len(rows[0][1]) // 2
        out += raw[:size]
    return bytes(out)


def test_roundtrip_byte_identical():
    assembler = di.find_assembler()
    if assembler is None:
        unavailable('REQUIRE_VASM', 'needs vasmm68k_mot (or the crosstools Docker image)')
    corpus = _instruction_corpus()
    assert len(corpus) > 4000
    images = [di.image_from_raw(CODE, BASE)]
    wide = di.image_from_raw(corpus, BASE)
    ann = di.Annotations(None)
    ann.data['regions'] = [dict(start=f'{BASE:x}', end=f'{BASE + len(corpus):x}', type='code')]
    for img, a in ((images[0], None), (wide, ann)):
        an = di.analyse(img, a)
        src, rep = di.export_vasm(an, assembler)
        assert rep.verified
        # assemble the finished file once more, outside the repair loop
        assert assembler(src, BASE) == img.segments[0].data
        if a is None:
            assert rep.fallbacks == 0
