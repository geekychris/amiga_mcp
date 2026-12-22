# SPDX-License-Identifier: MIT
"""WinUAE actions for the whole-memory disassembler (disasm_image).

They are ordinary debugger actions, so /api/winuae/disasm_*, the /api/disasm/*
aliases and the amiga_disasm_* MCP tools share one implementation.

An image comes from one of
    file=<hunk executable>                     (or a raw dump with load_address)
    upload=<id from /api/disasm/upload>        (a raw dump or hunk, with load_address for raw)
    live=true, address=, length=               (memory read from the running WinUAE)

file= is a path relative to the project root, its examples directory or the upload
store (searched in that order). Absolute paths, '~', '..' and symlinks leading
outside those directories are refused: the listing returns the file's bytes.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import time
from pathlib import Path
from typing import Any

from . import disasm_image as di
from .winuae_debug import DebugError, WinuaeDebugger, action, boolean, integer
from .winuae_files import read_file_async

STORE = Path.home() / '.amiga-devbench' / 'disasm'
HUNK_MAGIC = b'\x00\x00\x03\xf3'
LIVE_MAX = 2 * 1024 * 1024
_cache: dict[tuple, di.Analysis] = {}
# Where file= may read from, besides STORE; the server calls configure().
ROOTS: list[Path] = [Path(__file__).resolve().parents[2]]


def configure(project_root: Path) -> None:
    ROOTS[:] = [project_root, project_root / 'examples']


def _confined(value: Any) -> tuple[Path, Path]:
    """(path as named, resolved path) of file= inside ROOTS or STORE, or DebugError."""
    text = str(value)
    rule = 'file must be a relative path inside the project root, examples or uploads'
    if text.startswith('~') or Path(text).anchor or '..' in Path(text).parts:
        raise DebugError(rule)
    bases = [*ROOTS, STORE]
    try:
        allowed = [b.resolve() for b in bases]
        for base in bases:
            joined = base / text
            resolved = joined.resolve()
            if not any(resolved.is_relative_to(a) for a in allowed):
                raise DebugError(rule)          # a symlink leading out
            if resolved.is_file():
                return joined, resolved
    except (OSError, ValueError, RuntimeError):     # RuntimeError: symlink loop
        raise DebugError(rule) from None
    raise DebugError('No such file under the project root, examples or uploads (file is a relative path)')


def store_upload(data: bytes, store: Path | None = None) -> str:
    """Keep an uploaded image under its SHA-1 and return that id."""
    if not data or len(data) > 16 * 1024 * 1024:
        raise DebugError('Upload 1 byte to 16 MiB')
    sha = hashlib.sha1(data).hexdigest()
    root = store or STORE
    root.mkdir(parents=True, exist_ok=True)
    path = root / f'{sha}.bin'
    if not path.exists():
        path.write_bytes(data)
    return sha


def _store_name(name: Any) -> str:
    """A bare file name (no directory, no '..', no dot-leading name) or DebugError."""
    text = name if isinstance(name, str) else ''
    if (not text or len(text) > 100 or text in ('.', '..') or text.startswith('.')
            or any(c in text for c in '/\\\0') or any(ord(c) < 32 for c in text)
            or Path(text).name != text or Path(text).is_absolute()):
        raise DebugError('write_to must be a plain file name; it is written inside ' + str(STORE))
    return text


def _write_in_store(name: Any, text: str) -> Path:
    """Write text to STORE/name atomically; a symlink is replaced, never followed."""
    target = STORE / _store_name(name)
    STORE.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        target.unlink()
    tmp = STORE / f'.{target.name}.{os.getpid()}.tmp'
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o644)
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _note_path(path: Path) -> Path:
    """Annotation file for a caller-given image: always inside STORE."""
    key = hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:12]
    return STORE / f'{key}-{path.name[:80]}.disasm.json'


def _upload_path(upload: Any) -> Path:
    if not isinstance(upload, str) or not upload.isalnum() or len(upload) != 40:
        raise DebugError('upload must be the id returned by /api/disasm/upload')
    path = STORE / f'{upload}.bin'
    if not path.is_file():
        raise DebugError('Unknown upload; upload the image again')
    return path


def _address(value: Any, name: str) -> int:
    if isinstance(value, str):
        text = value.strip().lower()
        text = text[2:] if text.startswith('0x') else text.lstrip('$')
        try:
            return int(text, 16)
        except ValueError:
            raise DebugError(f'{name} must be an address') from None
    return integer(value, name)


async def load_image(d: WinuaeDebugger, args: dict) -> tuple[di.Image, Path | None]:
    """The image and where its annotation file lives (None: not saved)."""
    live = boolean(args.get('live', False), 'live')
    base = _address(args['base'], 'base') if args.get('base') is not None else di.DEFAULT_HUNK_BASE
    load = _address(args['load_address'], 'load_address') if args.get('load_address') is not None else None
    entry = [_address(args['entry'], 'entry')] if args.get('entry') is not None else None
    if live:
        if not d.connected:
            raise DebugError('Connect to the WinUAE debugger first')
        address = _address(args.get('address', 0), 'address')
        length = integer(args.get('length', 0x10000), 'length', LIVE_MAX, 2)
        async with d._lock:
            d._paused()
            data = await d.read_bytes(address, length)
        return di.image_from_memory([(address, data)], entry), STORE / 'live.disasm.json'
    if args.get('upload') is not None:
        path = _upload_path(args['upload'])
        note = STORE / f'{args["upload"]}.disasm.json'
    elif args.get('file'):
        joined, path = _confined(args['file'])
        note = _note_path(joined)
    else:
        raise DebugError('Supply file, upload, or live=true with address and length')
    data = await read_file_async(path)
    if data[:4] == HUNK_MAGIC and load is None:
        try:
            return di.image_from_hunk(data, base), note
        except DebugError:
            raise
        except ValueError as e:
            raise DebugError(str(e)) from None
    if load is None:
        raise DebugError('A raw image needs load_address')
    try:
        return di.image_from_raw(data, load, entry), note
    except di.ImageError as e:
        raise DebugError(str(e)) from None


def _coverage_path(note: Path | None) -> Path | None:
    return note.with_name(note.name.replace('.disasm.json', '.disasm.cov.json')) if note else None


async def analysis_for(d: WinuaeDebugger, args: dict) -> tuple[di.Analysis, di.Annotations, Path | None]:
    image, note = await load_image(d, args)
    try:
        ann = di.Annotations(note)
        ann.check_image(image)
    except di.ImageError as e:
        raise DebugError(str(e)) from None
    cov = _coverage_path(note)
    trace = di.load_coverage(cov) if cov and boolean(args.get('trace', True), 'trace') else set()
    symbols: dict[int, str] = {}
    key = (image.sha1, str(note), note.stat().st_mtime_ns if note and note.exists() else 0,
           len(trace), tuple(sorted(symbols.items())), tuple(image.entries))
    an = _cache.get(key)
    if an is None:
        try:
            an = di.analyse(image, ann, trace, symbols)
        except di.ImageError as e:
            raise DebugError(str(e)) from None
        if len(_cache) > 8:
            _cache.pop(next(iter(_cache)))
        _cache[key] = an
    return an, ann, cov


def _summary(an: di.Analysis, ann: di.Annotations) -> dict:
    return dict(source=an.image.source, sha1=an.image.sha1,
                segments=[dict(name=s.name, address=s.address, size=len(s.data), kind=s.kind) for s in an.image.segments],
                stats=an.stats(), warnings=an.warnings, read_only=ann.read_only)


@action('disasm_range', locked=False, stopped=False)
async def _range(d: WinuaeDebugger, start: Any = None, count: Any = 200, **args: Any) -> dict:
    """List classified items (instructions and data) from start; the first
    item at or before start that contains it is included."""
    an, ann, _ = await analysis_for(d, args)
    first = an.image.segments[0].address if an.image.segments else 0
    begin = _address(start, 'start') if start is not None else first
    n = integer(count, 'count', 2000, 1)
    items = an.range(begin, n)
    comments = ann.comments()
    return dict(_summary(an, ann), start=begin, items=[di.item_json(an, i, comments) for i in items],
                next=items[-1].end if items else None)


@action('disasm_xrefs', locked=False, stopped=False)
async def _xrefs(d: WinuaeDebugger, address: Any = None, **args: Any) -> dict:
    """Who refers to an address (a mid-instruction address refers to its instruction)."""
    an, ann, _ = await analysis_for(d, args)
    at = _address(address, 'address')
    it = an.item_at(at)
    base = it.address if it else at
    refs = [dict(address=r['from_'], kind=r['kind'], label=an.labels.get(r['from_'])) for r in an.xrefs.get(base, [])]
    return dict(address=at, item=base, label=an.labels.get(base), xrefs=refs)


@action('disasm_annotate', locked=False, stopped=False)
async def _annotate(d: WinuaeDebugger, labels: Any = None, comments: Any = None, regions: Any = None,
                    entries: Any = None, **args: Any) -> dict:
    """Save labels (name '' removes), comments, manual code/data regions
    (type auto removes) and entry points to the image's disasm.json."""
    image, note = await load_image(d, args)
    if note is None:
        raise DebugError('This image has no annotation file')
    ann = di.Annotations(note)
    changes: dict[str, Any] = {}
    for key, value in (('labels', labels), ('comments', comments)):
        if value is not None:
            if not isinstance(value, dict):
                raise DebugError(f'{key} must be an object of address to text')
            changes[key] = value
    if regions is not None:
        if not isinstance(regions, list) or not all(isinstance(r, dict) and {'start', 'end'} <= r.keys() for r in regions):
            raise DebugError('regions must be a list of {start, end, type}')
        changes['regions'] = regions
    if entries is not None:
        if not isinstance(entries, list):
            raise DebugError('entries must be a list of addresses')
        changes['entries'] = entries
    try:
        ann.update(image, **changes)
    except (di.ImageError, KeyError) as e:
        raise DebugError(str(e)) from None
    _cache.clear()
    return dict(saved=str(note), labels=len(ann.labels()), comments=len(ann.comments()),
                regions=len(ann.regions()), entries=len(ann.entries()))


@action('disasm_export', locked=False, stopped=False)
async def _export(d: WinuaeDebugger, write_to: Any = None, verify: Any = True, **args: Any) -> dict:
    """Export vasm (Motorola) source. With vasm available the source is
    re-assembled and compared byte for byte; instructions it changes become dc.w.
    write_to is a bare file name, written inside STORE (never elsewhere)."""
    if write_to:
        _store_name(write_to)           # refuse before doing the work
    an, ann, _ = await analysis_for(d, args)
    assembler = di.find_assembler() if boolean(verify, 'verify') else None
    try:
        source, report = await asyncio.to_thread(di.export_vasm, an, assembler, ann)
    except di.ImageError as e:
        raise DebugError(str(e)) from None
    out = dict(report=report.as_dict(), lines=source.count('\n'))
    if write_to:
        path = _write_in_store(write_to, source)
        out['written'] = str(path)
    else:
        out['source'] = source
    return out


@action('disasm_coverage', locked=False, stopped=False)
async def _coverage(d: WinuaeDebugger, operation: Any = 'status', seconds: Any = 10, **args: Any) -> dict:
    """capture: poll the PC history ring while the program runs and merge it
    into the coverage file (sampled, so best effort); status; clear."""
    if operation not in ('capture', 'status', 'clear'):
        raise DebugError('operation must be capture, status or clear')
    if boolean(args.get('live', False), 'live'):        # the program is running: do not read its memory, only bound it
        start = _address(args.get('address', 0), 'address')
        size = integer(args.get('length', 0x10000), 'length', LIVE_MAX, 2)
        image, note = di.Image([di.Segment(start, bytes(size))], 'live'), STORE / 'live.disasm.json'
    else:
        image, note = await load_image(d, args)
    cov = _coverage_path(note)
    if cov is None:
        raise DebugError('This image has no coverage file')
    if operation == 'clear':
        cov.unlink(missing_ok=True)
        return dict(covered=0)
    if operation == 'capture':
        window = integer(seconds, 'seconds', 120, 1)
        await d.call('history', operation='on')
        seen: set[int] = set()
        stop = time.monotonic() + window
        while time.monotonic() < stop:
            seen |= di.pcs_from_history(await d.call('history', count=128))
            await asyncio.sleep(0.05)
        inside = {pc for pc in seen if image.contains(pc)}
        merged = await asyncio.to_thread(di.merge_coverage, cov, inside)
        _cache.clear()
        return dict(captured=len(inside), sampled=len(seen), covered=len(merged), file=str(cov))
    return dict(covered=len(di.load_coverage(cov)), file=str(cov))
