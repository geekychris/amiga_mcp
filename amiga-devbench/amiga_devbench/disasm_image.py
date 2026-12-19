# SPDX-License-Identifier: MIT
"""Whole-memory 68k disassembly: code discovery, data classification, xrefs,
saved annotations (disasm.json) and an assembler-source export.

An Image is a set of byte segments at fixed addresses (a Hunk executable laid
out at a chosen base, a raw dump, or memory read from a live WinUAE). analyse()
classifies every byte as code or data:

    manual regions (annotations)  >  execution trace  >  static descent

Static descent follows branches, calls and jumps from the entry points and
from every target found on the way; a decoded jump table is data and its
entries are code. Whatever no source claims is data (text, words, longs or
pointers). The result carries labels and cross-references, and export_vasm()
turns it into vasm Motorola-syntax source that assembles back to the same
bytes: every instruction is verified by re-assembly and replaced by dc.w data
where the assembler would not reproduce it.

This module never touches a connection: live memory arrives as segments.
"""
from __future__ import annotations

import bisect
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import disasm
from .winuae_debug import DebugError  # noqa: F401  (imported first: breaks a circular import)
from .winuae_chipset import CUSTOM
from .winuae_files import parse_hunk_file

ANNOTATION_VERSION = 1
DEFAULT_HUNK_BASE = 0x10000
MAX_INSN = 24
MAX_IMAGE = 16 * 1024 * 1024
SOURCE_RANK = {'manual': 3, 'trace': 2, 'static': 1, 'none': 0}


class ImageError(ValueError):
    pass


# ─── Images ───

@dataclass
class Segment:
    address: int
    data: bytes
    name: str = ''
    kind: str = 'code'         # code, data or bss (bss reads as zeros)

    @property
    def end(self) -> int:
        return self.address + len(self.data)


@dataclass
class Image:
    segments: list[Segment]
    source: str = 'raw'                       # hunk, raw or live
    entries: list[int] = field(default_factory=list)
    symbols: dict[int, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.segments = sorted(self.segments, key=lambda s: s.address)
        for a, b in zip(self.segments, self.segments[1:]):
            if a.end > b.address:
                raise ImageError(f'Segments {a.name or hex(a.address)} and {b.name or hex(b.address)} overlap')
        if sum(len(s.data) for s in self.segments) > MAX_IMAGE:
            raise ImageError('The image exceeds 16 MiB')
        self._starts = [s.address for s in self.segments]

    def segment_at(self, addr: int) -> Segment | None:
        i = bisect.bisect_right(self._starts, addr) - 1
        if i >= 0 and addr < self.segments[i].end:
            return self.segments[i]
        return None

    def contains(self, addr: int) -> bool:
        return self.segment_at(addr) is not None

    def read(self, addr: int, size: int) -> bytes:
        """Bytes at addr, cut at the end of its segment."""
        seg = self.segment_at(addr)
        if seg is None:
            return b''
        off = addr - seg.address
        return seg.data[off:off + size]

    @property
    def sha1(self) -> str:
        h = hashlib.sha1()
        for s in self.segments:
            h.update(s.address.to_bytes(4, 'big') + len(s.data).to_bytes(4, 'big') + s.data)
        return h.hexdigest()


def image_from_hunk(data: bytes, base: int = DEFAULT_HUNK_BASE) -> Image:
    """Lay the hunks of an executable out back to back (longword aligned)
    from base and apply their relocations. Hunk symbols become names."""
    parsed = parse_hunk_file(data)
    addrs, cursor = [], base
    for h in parsed.hunks:
        addrs.append(cursor)
        cursor += (h.size + 3) & ~3
    images = []
    for h in parsed.hunks:
        buf = bytearray(h.size)
        buf[:len(h.data)] = h.data
        images.append(buf)
    for h, buf in zip(parsed.hunks, images):
        for offset, target in h.relocations:
            value = (int.from_bytes(buf[offset:offset + 4], 'big') + addrs[target]) & 0xffffffff
            buf[offset:offset + 4] = value.to_bytes(4, 'big')
    segments, symbols, entries = [], {}, []
    for h, addr, buf in zip(parsed.hunks, addrs, images):
        if not h.size:
            continue
        segments.append(Segment(addr, bytes(buf), f'hunk{h.index}', h.kind))
        for name, offset in h.symbols:
            if 0 <= offset < h.size and not name.startswith('__debug_'):
                symbols.setdefault(addr + offset, name)
        if h.kind == 'code' and not entries:
            entries.append(addr)
    return Image(segments, 'hunk', entries, symbols)


def image_from_raw(data: bytes, load_address: int, entries: list[int] | None = None) -> Image:
    if load_address < 0 or load_address + len(data) > 0x100000000:
        raise ImageError('The load address puts the image outside the address space')
    return Image([Segment(load_address, bytes(data), 'raw', 'code')], 'raw',
                 list(entries) if entries else [load_address])


def image_from_memory(blocks: list[tuple[int, bytes]], entries: list[int] | None = None) -> Image:
    """Live memory: (address, bytes) blocks read from the emulator."""
    segs = [Segment(a, bytes(b), f'mem{a:08X}', 'code') for a, b in blocks if b]
    first = segs[0].address if segs else 0
    return Image(segs, 'live', list(entries) if entries else [first])


# ─── Decoding helpers ───

_PC_REL = re.compile(r'\$([0-9A-Fa-f]{8})\(PC(?:,[^)]*)?\)')
_ABS = re.compile(r'(?<![#\w$])\$([0-9A-Fa-f]{8})(?![0-9A-Fa-f(])')
_IMM_L = re.compile(r'#\$([0-9A-Fa-f]{8})')
_BRANCH_TARGET = re.compile(r'^(?:B[A-Z]{1,2}|DB[A-Z]{1,2})(?:\.[SWLB])?\s+(?:D\d,)?\$([0-9A-Fa-f]{8})$')
TERMINAL = {'RTS', 'RTE', 'RTR', 'JMP', 'BRA', 'ILLEGAL'}
CALLS = {'BSR', 'JSR'}


def split_comment(text: str) -> tuple[str, str]:
    body, _, comment = text.partition('  ; ')
    return body.rstrip(), comment.strip()


def mnemonic_of(text: str) -> tuple[str, str]:
    """(base mnemonic, size suffix) of an instruction text."""
    head = text.split(None, 1)[0]
    base, _, size = head.partition('.')
    return base.upper(), size.upper()


def decode(image: Image, addr: int) -> tuple[int, str] | None:
    """(length, text) of the instruction at addr, or None if it does not decode."""
    raw = image.read(addr, MAX_INSN)
    if len(raw) < 2:
        return None
    rows = disasm.disassemble(raw, addr, 1)
    if not rows:
        return None
    _, hexbytes, text = rows[0]
    if text.startswith('DC.W') or text.startswith('???'):
        return None
    return len(hexbytes) // 2, text


@dataclass
class Flow:
    mnemonic: str
    terminal: bool
    branch: int | None = None      # branch/jump/call target
    call: bool = False
    conditional: bool = False
    data_refs: list[tuple[int, str]] = field(default_factory=list)   # (address, kind)


def flow_of(text: str) -> Flow:
    body, _ = split_comment(text)
    mn, size = mnemonic_of(body)
    flow = Flow(mn, mn in TERMINAL)
    m = _BRANCH_TARGET.match(body)
    if m and mn not in ('BCHG', 'BCLR', 'BSET', 'BTST') and (mn in ('BRA', 'BSR') or re.match(r'^(B|DB)(CC|CS|EQ|GE|GT|HI|LE|LS|LT|MI|NE|PL|VC|VS|F|T|RA)$', mn)):
        flow.branch = int(m.group(1), 16)
        flow.call = mn == 'BSR'
        flow.conditional = mn not in ('BRA', 'BSR')
        return flow
    if mn in ('JMP', 'JSR'):
        pm, am = _PC_REL.search(body), _ABS.search(body)
        if pm and ',' not in pm.group(0):
            flow.branch = int(pm.group(1), 16)
        elif am and body.split(None, 1)[1].strip() == '$' + am.group(1):
            flow.branch = int(am.group(1), 16)
        flow.call = mn == 'JSR'
        return flow
    for pm in _PC_REL.finditer(body):
        flow.data_refs.append((int(pm.group(1), 16), 'pcrel'))
    for am in _ABS.finditer(body):
        flow.data_refs.append((int(am.group(1), 16), 'abs'))
    if size == 'L':
        for im in _IMM_L.finditer(body):
            flow.data_refs.append((int(im.group(1), 16), 'imm'))
    return flow


def custom_name(addr: int) -> str | None:
    if 0xDFF000 <= addr < 0xDFF200:
        return CUSTOM.get(addr - 0xDFF000)
    return None


# ─── Annotations (disasm.json) ───

EMPTY_ANNOTATIONS: dict[str, Any] = {'version': ANNOTATION_VERSION, 'labels': {}, 'comments': {}, 'regions': [],
                                     'entries': [], 'image_sha1': ''}


class Annotations:
    """disasm.json: labels, comments, manual regions and entry points, keyed
    by hex address. Writes are locked, atomic and keep keys this version does
    not know. A file written by a newer version is read-only."""

    def __init__(self, path: Path | str | None):
        self.path = Path(path) if path else None
        self.data: dict[str, Any] = json.loads(json.dumps(EMPTY_ANNOTATIONS))
        self.read_only = False
        self.warnings: list[str] = []
        if self.path and self.path.exists():
            self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text())
        except (OSError, ValueError) as e:
            raise ImageError(f'Cannot read {self.path}: {e}') from None
        if not isinstance(raw, dict):
            raise ImageError(f'{self.path} is not a JSON object')
        version = raw.get('version', 1)
        if not isinstance(version, int) or version > ANNOTATION_VERSION:
            self.read_only = True
            self.warnings.append(f'{self.path.name} is version {version}; this DevBench reads version '
                                 f'{ANNOTATION_VERSION}. It is read-only until you upgrade.')
        for key, default in EMPTY_ANNOTATIONS.items():
            raw.setdefault(key, json.loads(json.dumps(default)))
        self.data = raw

    def check_image(self, image: Image) -> None:
        recorded = self.data.get('image_sha1')
        if recorded and recorded != image.sha1:
            self.warnings.append('The image changed since these annotations were saved (SHA-1 differs); '
                                 'addresses may no longer match.')

    # accessors by integer address
    def labels(self) -> dict[int, str]:
        return {int(k, 16): v for k, v in self.data['labels'].items() if _hex_ok(k) and isinstance(v, str)}

    def comments(self) -> dict[int, str]:
        return {int(k, 16): v for k, v in self.data['comments'].items() if _hex_ok(k) and isinstance(v, str)}

    def regions(self) -> list[dict]:
        out = []
        for r in self.data['regions']:
            if isinstance(r, dict) and _hex_ok(str(r.get('start', ''))) and _hex_ok(str(r.get('end', ''))):
                out.append(dict(start=int(r['start'], 16), end=int(r['end'], 16), type=r.get('type', 'data')))
        return out

    def entries(self) -> list[int]:
        return [int(e, 16) for e in self.data['entries'] if _hex_ok(str(e))]

    def update(self, image: Image | None = None, **changes: Any) -> dict:
        """Apply label/comment/region/entry changes and write the file.
        labels={'1000': 'main'} sets one (an empty name removes it);
        regions=[{'start','end','type'}] adds a manual region (type 'auto' removes
        those it covers); entries=['1000'] adds an entry point."""
        if self.read_only:
            raise ImageError('disasm.json was written by a newer version and is read-only')
        if self.path is None:
            raise ImageError('There is no annotation file for this image')

        def mutate(d: dict) -> None:
            for key in ('labels', 'comments'):
                for k, v in (changes.get(key) or {}).items():
                    k = _norm(k)
                    if v:
                        d[key][k] = str(v)
                    else:
                        d[key].pop(k, None)
            for r in changes.get('regions') or []:
                start, end, kind = _norm(r['start']), _norm(r['end']), r.get('type', 'data')
                s, e = int(start, 16), int(end, 16)
                if e <= s:
                    raise ImageError('A region needs end after start')
                if kind not in ('code', 'data', 'text', 'word', 'long', 'pointer', 'auto'):
                    raise ImageError(f'Unknown region type {kind!r}')
                d['regions'] = [x for x in d['regions'] if not (int(x['start'], 16) < e and s < int(x['end'], 16))]
                if kind != 'auto':
                    d['regions'].append(dict(start=start, end=end, type=kind))
                d['regions'].sort(key=lambda x: int(x['start'], 16))
            for ent in changes.get('entries') or []:
                ent = _norm(ent)
                if ent not in d['entries']:
                    d['entries'].append(ent)
                    d['entries'].sort(key=lambda x: int(x, 16))
            if image is not None:
                d['image_sha1'] = image.sha1

        self.data = locked_update(self.path, mutate)
        return self.data


def _hex_ok(s: str) -> bool:
    try:
        int(s, 16)
        return True
    except ValueError:
        return False


def _norm(value: Any) -> str:
    if isinstance(value, int):
        return f'{value:08x}'
    s = str(value).strip().lower()
    s = s[2:] if s.startswith('0x') else s.lstrip('$')
    try:
        return f'{int(s, 16):08x}'
    except ValueError:
        raise ImageError(f'Not an address: {value!r}') from None


def locked_update(path: Path, mutate: Callable[[dict], None]) -> dict:
    """Read-modify-write a JSON file under an exclusive lock, atomically
    (temp file and rename), so concurrent writers do not lose updates."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + '.lock')
    with open(lock, 'w') as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            if path.exists():
                data = json.loads(path.read_text())
                if not isinstance(data, dict):
                    raise ImageError(f'{path} is not a JSON object')
                if data.get('version', 1) > ANNOTATION_VERSION:
                    raise ImageError(f'{path.name} was written by a newer version and is read-only')
            else:
                data = {}
            for key, default in EMPTY_ANNOTATIONS.items():
                data.setdefault(key, json.loads(json.dumps(default)))
            mutate(data)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
            try:
                with os.fdopen(fd, 'w') as f:
                    json.dump(data, f, indent=2, sort_keys=True)
                    f.write('\n')
                os.replace(tmp, path)
            except BaseException:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
            return data
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


# ─── Analysis ───

@dataclass
class Item:
    address: int
    size: int
    kind: str                  # code or data
    dtype: str                 # insn, text, byte, word, long, pointers, jumptable, bss
    source: str                # manual, trace, static, none
    text: str = ''             # instruction text (code) ; empty for data
    comment: str = ''

    @property
    def end(self) -> int:
        return self.address + self.size


@dataclass
class Analysis:
    image: Image
    items: list[Item]
    labels: dict[int, str]
    xrefs: dict[int, list[dict]]
    auto_labels: dict[int, str]
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._starts = [i.address for i in self.items]

    def item_at(self, addr: int) -> Item | None:
        """The item that contains addr (a mid-instruction address maps to its instruction)."""
        i = bisect.bisect_right(self._starts, addr) - 1
        if i >= 0 and addr < self.items[i].end:
            return self.items[i]
        return None

    def range(self, start: int, count: int) -> list[Item]:
        i = bisect.bisect_left(self._starts, start)
        if i > 0 and self.items[i - 1].end > start:
            i -= 1
        return self.items[i:i + count]

    def stats(self) -> dict:
        code = sum(i.size for i in self.items if i.kind == 'code')
        total = sum(i.size for i in self.items)
        by_source: dict[str, int] = {}
        for i in self.items:
            if i.kind == 'code':
                by_source[i.source] = by_source.get(i.source, 0) + i.size
        return dict(bytes=total, code_bytes=code, data_bytes=total - code, items=len(self.items),
                    code_by_source=by_source, labels=len(self.labels))


def analyse(image: Image, annotations: Annotations | None = None, trace: set[int] | None = None,
            symbols: dict[int, str] | None = None, entries: list[int] | None = None) -> Analysis:
    ann = annotations
    trace = {pc for pc in (trace or ()) if pc % 2 == 0 and image.contains(pc)}
    claimed: dict[int, Item] = {}      # item start -> Item
    owner: dict[int, int] = {}         # byte address -> item start (only for claimed bytes)
    warnings: list[str] = list(ann.warnings) if ann else []
    xrefs: list[tuple[int, int, str]] = []        # (from, to, kind)
    queue: list[int] = []

    def free(addr: int, size: int) -> bool:
        return all(a not in owner for a in range(addr, addr + size))

    def claim(item: Item) -> None:
        claimed[item.address] = item
        for a in range(item.address, item.end):
            owner[a] = item.address

    def add_code(addr: int, source: str) -> int | None:
        """Decode one instruction and claim it; returns its end or None."""
        if addr % 2 or not image.contains(addr):
            return None
        if addr in claimed:
            return claimed[addr].end if claimed[addr].kind == 'code' else None
        got = decode(image, addr)
        if got is None:
            return None
        size, text = got
        if not free(addr, size):
            return None
        body, comment = split_comment(text)
        item = Item(addr, size, 'code', 'insn', source, body, comment)
        claim(item)
        note_flow(item)
        return item.end

    def note_flow(item: Item) -> None:
        fl = flow_of(item.text)
        if fl.branch is not None:
            kind = 'call' if fl.call else ('branch' if fl.conditional else 'jump')
            xrefs.append((item.address, fl.branch, kind))
            queue.append(fl.branch)
        for target, kind in fl.data_refs:
            xrefs.append((item.address, target, 'read' if kind == 'pcrel' else ('imm' if kind == 'imm' else 'abs')))
            # a longword immediate / LEA that points at an image address may be code
            if kind in ('pcrel', 'imm') and image.contains(target):
                recent_pointers.add(target)

    recent_pointers: set[int] = set()

    # 1. manual regions beat everything
    manual_regions = ann.regions() if ann else []
    for r in manual_regions:
        start, end, kind = r['start'], r['end'], r['type']
        if kind == 'code':
            a = start
            while a < end:
                nxt = add_code(a, 'manual')
                if nxt is None:
                    break
                a = nxt
        else:
            a = start
            while a < end:
                chunk = min(end, _chunk_end(a, end, kind))
                seg = image.segment_at(a)
                if seg is None:
                    break
                chunk = min(chunk, seg.end)
                if free(a, chunk - a):
                    claim(Item(a, chunk - a, 'data', _dtype_for(kind, a, chunk), 'manual'))
                a = chunk

    # 2. the trace: executed addresses are instruction starts
    for pc in sorted(trace):
        add_code(pc, 'trace')

    # 3. static descent from entries and from every target found so far
    seeds = list(entries or []) + list(image.entries) + (ann.entries() if ann else [])
    queue.extend(seeds)
    queue.extend(pc for pc in sorted(trace))
    recent: list[tuple[int, str]] = []
    visited: set[int] = set()
    while queue:
        a = queue.pop()
        if a in visited:
            continue
        visited.add(a)
        recent = []
        while True:
            if a in claimed:
                break
            nxt = add_code(a, 'static')
            if nxt is None:
                break
            item = claimed[a]
            recent.append((a, item.text))
            fl = flow_of(item.text)
            table = _jump_table(image, item, recent)
            if table:
                _claim_table(image, table, claim, free, xrefs, queue)
            if fl.terminal:
                break
            a = nxt

    # 4. everything left is data
    items = _fill_data(image, claimed, owner, manual_regions, recent_pointers, xrefs, claim)
    items.sort(key=lambda i: i.address)

    # labels: annotation > project symbol / hunk symbol > automatic
    starts = [i.address for i in items]

    def owner_start(addr: int) -> int | None:
        j = bisect.bisect_right(starts, addr) - 1
        return items[j].address if j >= 0 and addr < items[j].end else None

    kinds_at: dict[int, set[str]] = {}
    for _, to, kind in xrefs:
        base = owner_start(to) if image.contains(to) else None
        if base is not None:
            kinds_at.setdefault(base, set()).add(kind)
    by_start = {i.address: i for i in items}
    auto: dict[int, str] = {}
    for base, kinds in kinds_at.items():
        it = by_start[base]
        if it.kind == 'code':
            prefix = 'sub' if 'call' in kinds else 'loc'
        else:
            prefix = {'text': 'str', 'jumptable': 'tbl', 'pointers': 'tbl'}.get(it.dtype, 'data')
        auto[base] = f'{prefix}_{base:08X}'
    for e in list(image.entries) + (ann.entries() if ann else []) + (entries or []):
        base = owner_start(e) if image.contains(e) else None
        if base is not None:
            auto.setdefault(base, f'entry_{base:08X}' if base == e else f'loc_{base:08X}')
    named: dict[int, str] = {}
    for src in (dict(image.symbols), dict(symbols or {}), ann.labels() if ann else {}):
        for a, n in src.items():
            base = owner_start(a)
            if base == a:                      # a name only labels an item start
                named[a] = _clean_name(n)
    labels = _dedupe({**auto, **named})

    refs: dict[int, list[dict]] = {}
    for frm, to, kind in xrefs:
        refs.setdefault(to, []).append(dict(from_=frm, kind=kind))
    for to in refs:
        refs[to].sort(key=lambda r: (r['from_'], r['kind']))
    return Analysis(image, items, labels, refs, auto, warnings)


def _clean_name(name: str) -> str:
    n = re.sub(r'[^A-Za-z0-9_.$]', '_', name)
    return n if n and not n[0].isdigit() else '_' + n


def _dedupe(labels: dict[int, str]) -> dict[int, str]:
    seen: dict[str, int] = {}
    out: dict[int, str] = {}
    for a in sorted(labels):
        n = labels[a]
        if n in seen:
            n = f'{n}_{a:08X}'
        seen[n] = a
        out[a] = n
    return out


def _chunk_end(a: int, end: int, kind: str) -> int:
    width = {'word': 16, 'long': 16, 'pointer': 16, 'text': 64}.get(kind, 16)
    return min(end, a + width)


def _dtype_for(kind: str, a: int, end: int) -> str:
    return {'text': 'text', 'word': 'word', 'long': 'long', 'pointer': 'pointers'}.get(kind, 'byte')


def _jump_table(image: Image, item: Item, recent: list[tuple[int, str]]) -> dict | None:
    """MOVE.W T(PC,Dn.W),Dm ... JMP/JSR B(PC,Dm.W): a word-offset table at T
    whose entries are relative to B."""
    body = item.text
    mn, _ = mnemonic_of(body)
    if mn not in ('JMP', 'JSR'):
        return None
    m = re.search(r'\$([0-9A-Fa-f]{8})\(PC,(D\d)\.W\)', body)
    if not m:
        return None
    base, reg = int(m.group(1), 16), m.group(2)
    for _, text in reversed(recent[:-1][-4:]):
        mm = re.match(r'^MOVE\.W\s+\$([0-9A-Fa-f]{8})\(PC,D\d\.W\),(D\d)$', text)
        if mm and mm.group(2) == reg:
            return dict(table=int(mm.group(1), 16), base=base)
    return None


def _claim_table(image: Image, table: dict, claim: Callable, free: Callable, xrefs: list,
                 queue: list) -> None:
    """Claim the offset table as data and queue its entries as code. The
    table runs until the lowest entry that lies after it (tables are followed
    by their targets)."""
    t, base = table['table'], table['base']
    targets: list[int] = []
    a, limit = t, None
    while len(targets) < 256 and (limit is None or a < limit):
        raw = image.read(a, 2)
        if len(raw) < 2 or not free(a, 2):
            break
        w = int.from_bytes(raw, 'big')
        target = (base + (w - 0x10000 if w & 0x8000 else w)) & 0xffffffff
        if target % 2 or not image.contains(target):
            break
        targets.append(target)
        if target > a and (limit is None or target < limit):
            limit = target
        a += 2
    if len(targets) >= 2:
        claim(Item(t, len(targets) * 2, 'data', 'jumptable', 'static'))
        for i, target in enumerate(targets):
            xrefs.append((t + 2 * i, target, 'table'))
            queue.append(target)


def _fill_data(image: Image, claimed: dict[int, Item], owner: dict[int, int], manual: list[dict],
               pointers: set[int], xrefs: list, claim: Callable) -> list[Item]:
    items = list(claimed.values())
    for seg in image.segments:
        a = seg.address
        while a < seg.end:
            if a in owner:
                a = claimed[owner[a]].end
                continue
            end = a
            while end < seg.end and end not in owner:
                end += 1
            for it in _classify_gap(image, seg, a, end, xrefs):
                items.append(it)
            a = end
    return items


_PRINTABLE = set(range(0x20, 0x7f)) | {0x09, 0x0a}


def _classify_gap(image: Image, seg: Segment, start: int, end: int, xrefs: list) -> list[Item]:
    out: list[Item] = []
    a = start
    data = seg.data
    while a < end:
        off = a - seg.address
        if seg.kind == 'bss':
            out.append(Item(a, end - a, 'data', 'bss', 'none'))
            return out
        # text run: 4+ printable bytes, NUL terminated or not
        n = 0
        while a + n < end and data[off + n] in _PRINTABLE:
            n += 1
        if n >= 4:
            if a + n < end and data[off + n] == 0:
                n += 1
            n = min(n, 64)
            out.append(Item(a, n, 'data', 'text', 'none'))
            a += n
            continue
        # pointer table: aligned longs that point into the image
        if a % 2 == 0 and a + 8 <= end:
            k = 0
            while a + k * 4 + 4 <= end and k < 16:
                v = int.from_bytes(data[off + k * 4:off + k * 4 + 4], 'big')
                if v and v % 2 == 0 and image.contains(v):
                    k += 1
                else:
                    break
            if k >= 2:
                for i in range(k):
                    xrefs.append((a + i * 4, int.from_bytes(data[off + i * 4:off + i * 4 + 4], 'big'), 'pointer'))
                out.append(Item(a, k * 4, 'data', 'pointers', 'none'))
                a += k * 4
                continue
        # up to the next text run / end, as words when aligned
        stop = min(end, a + 16)
        j = a
        while j < stop:
            k = 0
            while j + k < end and data[j - seg.address + k] in _PRINTABLE:
                k += 1
            if k >= 4 and j > a:
                stop = j
                break
            j += 1
        size = stop - a
        if a % 2 == 0 and size >= 2:
            size -= size % 2
            out.append(Item(a, size, 'data', 'word', 'none'))
        else:
            size = 1
            out.append(Item(a, 1, 'data', 'byte', 'none'))
        a += size
    return out


# ─── Export (vasm, Motorola syntax) ───

Assembler = Callable[[str, int], bytes]    # (source, origin) -> assembled bytes


def find_assembler() -> Assembler | None:
    """A function that assembles with vasmm68k_mot (-Fbin -no-opt): a local
    binary, else the amigadev/crosstools image this kit builds with. None
    when neither is available."""
    local = shutil.which('vasmm68k_mot')
    if local:
        def run_local(source: str, origin: int) -> bytes:
            return _run_vasm([local], source)
        return run_local
    if shutil.which('docker'):
        try:
            probe = subprocess.run(['docker', 'run', '--rm', 'amigadev/crosstools:m68k-amigaos', 'which', 'vasmm68k_mot'],
                                   capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        if probe.returncode == 0:
            def run_docker(source: str, origin: int) -> bytes:
                return _run_vasm(None, source, docker=True)
            return run_docker
    return None


def _run_vasm(cmd: list[str] | None, source: str, docker: bool = False) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / 'x.s', Path(tmp) / 'x.bin'
        src.write_text(source)
        args = ['vasmm68k_mot', '-Fbin', '-no-opt', '-quiet', '-o', 'x.bin', 'x.s']
        if docker:
            os.chmod(tmp, 0o777)
            full = ['docker', 'run', '--rm', '-v', f'{tmp}:/w', '-w', '/w', 'amigadev/crosstools:m68k-amigaos'] + args
        else:
            full = (cmd or []) + args[1:]
        r = subprocess.run(full, capture_output=True, text=True, cwd=tmp, timeout=120)
        if r.returncode != 0 or not out.exists():
            raise ImageError('vasm failed: ' + (r.stderr or r.stdout).strip()[:400])
        return out.read_bytes()


@dataclass
class ExportReport:
    instructions: int = 0
    fallbacks: int = 0                  # instructions replaced by dc.w
    fallback_addresses: list[int] = field(default_factory=list)
    verified: bool = False              # re-assembled and compared byte for byte
    segments: int = 0
    bytes: int = 0

    def as_dict(self) -> dict:
        return dict(instructions=self.instructions, fallbacks=self.fallbacks,
                    fallback_addresses=[f'{a:08X}' for a in self.fallback_addresses],
                    verified=self.verified, segments=self.segments, bytes=self.bytes)


def _quote_text(raw: bytes) -> list[str]:
    parts, cur = [], ''
    for b in raw:
        if 0x20 <= b < 0x7f and chr(b) not in '"\\':
            cur += chr(b)
        else:
            if cur:
                parts.append(f'"{cur}"')
                cur = ''
            parts.append(f'${b:02X}')
    if cur:
        parts.append(f'"{cur}"')
    return parts


def _data_lines(item: Item, raw: bytes, labels: dict[int, str]) -> list[str]:
    if item.dtype == 'bss':
        return [f'\tds.b\t{item.size}']
    if item.dtype == 'text':
        return ['\tdc.b\t' + ','.join(_quote_text(raw))]
    if item.dtype in ('pointers', 'long') and item.size % 4 == 0:
        vals = [int.from_bytes(raw[i:i + 4], 'big') for i in range(0, item.size, 4)]
        return ['\tdc.l\t' + ','.join(labels.get(v, f'${v:08X}') if item.dtype == 'pointers' else f'${v:08X}' for v in vals)]
    if item.dtype in ('word', 'jumptable') and item.size % 2 == 0:
        return ['\tdc.w\t' + ','.join(f'${int.from_bytes(raw[i:i + 2], "big"):04X}' for i in range(0, item.size, 2))]
    return ['\tdc.b\t' + ','.join(f'${b:02X}' for b in raw)]


def _symbolise(text: str, labels: dict[int, str], an: Analysis) -> str:
    """Replace in-image addresses in an instruction by label names."""
    def pc_rel(m: re.Match) -> str:
        t = int(m.group(1), 16)
        name = _label_expr(t, labels, an)
        return m.group(0) if name is None else name + m.group(0)[m.group(0).index('('):]
    def absolute(m: re.Match) -> str:
        t = int(m.group(1), 16)
        name = _label_expr(t, labels, an)
        return m.group(0) if name is None else name
    text = _PC_REL.sub(pc_rel, text)
    text = re.sub(r'(?<![#\w$])\$([0-9A-Fa-f]{8})(?![0-9A-Fa-f(])', absolute, text)
    return text


def _label_expr(addr: int, labels: dict[int, str], an: Analysis) -> str | None:
    if not an.image.contains(addr):
        return None
    if addr in labels:
        return labels[addr]
    it = an.item_at(addr)
    if it is not None and it.address in labels:
        return f'{labels[it.address]}+{addr - it.address}'
    return None


def export_vasm(an: Analysis, assembler: Assembler | None = None, annotations: Annotations | None = None,
                max_rounds: int = 4000) -> tuple[str, ExportReport]:
    """Assembler source for the image. With an assembler, the source is
    assembled per segment and compared with the original bytes; any
    instruction whose bytes differ becomes dc.w until the output is identical.
    Without one the source is unverified (report.verified is False)."""
    image = an.image
    comments = annotations.comments() if annotations else {}
    report = ExportReport(segments=len(image.segments), bytes=sum(len(s.data) for s in image.segments))
    fallback: set[int] = set()
    labels = dict(an.labels)

    def seg_lines(seg: Segment) -> list[tuple[int, list[str]]]:
        out: list[tuple[int, list[str]]] = []
        for it in an.items:
            if not (seg.address <= it.address < seg.end):
                continue
            lines: list[str] = []
            if it.address in labels:
                lines.append(f'{labels[it.address]}:')
            raw = image.read(it.address, it.size)
            note = comments.get(it.address, '')
            if it.kind == 'code' and it.address not in fallback:
                body = _symbolise(it.text, labels, an)
                mn, args = (body.split(None, 1) + [''])[:2]
                cm = it.comment or ''
                if not cm:
                    for t in re.findall(r'\$([0-9A-Fa-f]{8})', it.text):
                        n = custom_name(int(t, 16))
                        if n:
                            cm = n
                            break
                lines.append(f'\t{mn}\t{args}'.rstrip() + (f'\t; {cm}' if cm else '') + (f' {note}' if note else ''))
            elif it.kind == 'code':
                lines.append('\tdc.w\t' + ','.join(f'${int.from_bytes(raw[i:i + 2], "big"):04X}'
                                                 for i in range(0, len(raw), 2)) + f'\t; was {it.text}')
            else:
                lines.extend(_data_lines(it, raw, labels))
                if note:
                    lines[-1] += f'\t; {note}'
            out.append((it.address, lines))
        return out

    def segment_source(seg: Segment, body: list[tuple[int, list[str]]], externals: bool) -> str:
        head = [f'\torg\t${seg.address:08X}']
        if externals:
            for a, n in sorted(labels.items()):
                if not (seg.address <= a < seg.end):
                    head.append(f'{n}\tequ\t${a:08X}')
        return '\n'.join(head + [l for _, ls in body for l in ls]) + '\n'

    if assembler is not None:
        for seg in image.segments:
            for _ in range(max_rounds):
                body = seg_lines(seg)
                try:
                    out = assembler(segment_source(seg, body, True), seg.address)
                except ImageError as e:
                    # an instruction vasm rejects: find it from the error's line, else give up on it
                    bad = _bad_instruction(str(e), body, segment_source(seg, [], True).count('\n'))
                    if bad is None or bad in fallback:
                        raise
                    fallback.add(bad)
                    continue
                if out == seg.data:
                    break
                n = min(len(out), len(seg.data))
                first = next((i for i in range(n) if out[i] != seg.data[i]), n)
                at = seg.address + min(first, len(seg.data) - 1)
                it = an.item_at(at)
                if it is None or it.kind != 'code' or it.address in fallback:
                    # data that does not reproduce: cannot be fixed by dc.w of code
                    raise ImageError(f'Export does not reproduce the bytes at ${at:08X}')
                fallback.add(it.address)
            else:
                raise ImageError('Export did not converge')
        report.verified = True
    report.instructions = sum(1 for i in an.items if i.kind == 'code')
    report.fallbacks = len(fallback)
    report.fallback_addresses = sorted(fallback)

    out = [f'; Exported by Amiga DevBench from image {image.sha1[:12]} ({image.source})',
           f'; {report.instructions} instructions, {report.fallbacks} written as dc.w, '
           + ('verified byte-identical' if report.verified else 'NOT verified (no assembler available)')]
    for seg in image.segments:
        out.append('')
        out.append(f'\torg\t${seg.address:08X}\t; {seg.name or seg.kind}')
        out.extend(l for _, ls in seg_lines(seg) for l in ls)
    return '\n'.join(out) + '\n', report


def _bad_instruction(message: str, body: list[tuple[int, list[str]]], head_lines: int) -> int | None:
    """The address of the item that produced the source line a vasm error names."""
    m = re.search(r'line (\d+)', message)
    if not m:
        return None
    index = int(m.group(1)) - 1 - head_lines
    return None if index < 0 else _line_owner(body, index)


def _line_owner(body: list[tuple[int, list[str]]], line: int) -> int | None:
    n = 0
    for addr, lines in body:
        n += len(lines)
        if n > line:
            return addr
    return None


# ─── Trace coverage ───

def merge_coverage(path: Path, pcs: set[int]) -> set[int]:
    """Add executed addresses to the coverage file and return the union."""
    def mutate(d: dict) -> None:
        have = {int(x, 16) for x in d.get('pcs', [])}
        have |= {p for p in pcs if p % 2 == 0}
        d['pcs'] = [f'{p:08x}' for p in sorted(have)]
        d['version'] = 1
    data = locked_update_free(path, mutate)
    return {int(x, 16) for x in data['pcs']}


def load_coverage(path: Path) -> set[int]:
    try:
        return {int(x, 16) for x in json.loads(path.read_text()).get('pcs', [])}
    except (OSError, ValueError):
        return set()


def locked_update_free(path: Path, mutate: Callable[[dict], None]) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'w') as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text()) if path.exists() else {}
            mutate(data)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
            with os.fdopen(fd, 'w') as f:
                json.dump(data, f, sort_keys=True)
            os.replace(tmp, path)
            return data
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def pcs_from_history(entries: Any) -> set[int]:
    """PCs from a WinUAE history read (ints, hex strings or objects with pc/address)."""
    out: set[int] = set()
    if isinstance(entries, dict):
        entries = entries.get('entries') or entries.get('history') or entries.get('pcs') or []
    for e in entries or []:
        v = e.get('pc', e.get('address')) if isinstance(e, dict) else e
        try:
            out.add(int(v, 16) if isinstance(v, str) else int(v))
        except (TypeError, ValueError):
            continue
    return out


# ─── Listing (for the REST/MCP/web views) ───

def item_json(an: Analysis, it: Item, comments: dict[int, str] | None = None) -> dict:
    raw = an.image.read(it.address, it.size)
    out = dict(address=it.address, size=it.size, kind=it.kind, dtype=it.dtype, source=it.source,
               bytes=raw.hex().upper(), text=it.text, comment=it.comment)
    if it.address in an.labels:
        out['label'] = an.labels[it.address]
    if it.address in an.xrefs:
        out['xref_count'] = len(an.xrefs[it.address])
    if comments and it.address in comments:
        out['note'] = comments[it.address]
    if it.kind == 'code':
        fl = flow_of(it.text)
        if fl.branch is not None:
            out['target'] = fl.branch
            if fl.branch in an.labels:
                out['target_label'] = an.labels[fl.branch]
        for a, _ in fl.data_refs:
            n = custom_name(a)
            if n:
                out['custom'] = n
    elif it.dtype == 'text':
        out['text'] = raw.decode('latin-1').rstrip('\0')
    return out
