<!-- SPDX-License-Identifier: MIT -->
# Whole-memory 68k disassembler

The DevBench disassembler (`/disasm`, `amiga_disasm_*` MCP tools, `/api/disasm/*`)
lists a whole program or memory image as code and data, with labels, cross-references,
saved annotations, and an export to vasm source that assembles back to the same bytes.
It adapts the design of the c64_dev disassembler to the 68k and to this kit's tooling;
the instruction decoder is the existing `amiga_devbench/disasm.py` (68000/68020).

Code: `amiga_devbench/disasm_image.py` (analysis, annotations, export) and
`amiga_devbench/disasm_actions.py` (the operations). Tests: `tests/test_disasm_*.py`.

## Images

| Source | How | Notes |
|--------|-----|-------|
| Hunk executable | `file=<path>`, `base=` (default `0x10000`) | Hunks are laid out back to back at `base`, longword aligned, and relocated. `HUNK_SYMBOL` names become labels. The first code hunk is the entry point. BSS is listed as `ds.b`. |
| Raw dump | `file=<path>` or `upload=<id>` with `load_address=` | One segment; the entry point is the load address unless `entry=` is given. |
| Live memory | `live=true`, `address=`, `length=` (up to 2 MiB) | Read from the connected WinUAE (the CPU must be stopped). Use it for code that is built or decrypted at run time. |

`file=` is a path relative to the project root; the `examples/` directory and the upload store are
searched next. Absolute paths, `~`, `..` and symlinks leading outside those three are refused, so
copy a file into the project or upload it.

`POST /api/disasm/upload` takes the raw bytes (up to 16 MiB) and returns an id; images are
stored by SHA-1 under `~/.amiga-devbench/disasm/`.

## Code and data

Every byte is classified once. Sources are ranked **manual regions > execution trace > static descent**:

1. **Manual regions** (from `disasm.json`): `code` is decoded linearly; `data`, `text`, `word`, `long`, `pointer` are data.
2. **Trace**: every executed address is an instruction start (see *Coverage*).
3. **Static descent** from the entry points and every target found: it follows `BRA`/`Bcc`/`DBcc`, `BSR`/`JSR` and
   `JMP`/`JSR` with an absolute or PC-relative target, and stops at `RTS`, `RTE`, `RTR`, `JMP`, `BRA` and `ILLEGAL` or
   where the bytes do not decode. A `MOVE.W T(PC,Dn.W),Dm` followed by `JMP`/`JSR B(PC,Dm.W)` is read as a word-offset
   jump table: the table is data and its entries (relative to `B`) are code.
4. What is left is data: NUL-terminated or printable runs of 4+ characters are `text`, aligned longs that point into
   the image are `pointers`, the rest is `word`/`byte`.

Indirect jumps (`JMP (A0)`) are not followed; run the program with coverage, or mark the target as code or an entry point.

## Names, cross-references

A label is, in order of priority: your annotation, a hunk or project symbol, an automatic name (`sub_` for call targets,
`loc_` for jump and branch targets, `str_`, `tbl_`, `data_`, `entry_`). Library calls show their LVO name
(`JSR -198(A6) ; AllocMem`) and custom-chip accesses show the register (`; COLOR00`).

Cross-reference kinds: `call`, `jump`, `branch`, `read` (PC-relative operand), `abs` (absolute operand), `imm`
(`#$address` long immediate), `pointer` (in a pointer table), `table` (jump-table entry). A mid-instruction address
resolves to the instruction that contains it.

## Annotations (`disasm.json`)

Saved under `~/.amiga-devbench/disasm/` as `<hash of the resolved path>-<file name>.disasm.json` (never beside the file; uploads and live memory use the same folder).

```json
{"version": 1, "image_sha1": "...", "labels": {"00001000": "main"}, "comments": {"00001000": "start"},
 "regions": [{"start": "00001018", "end": "0000101c", "type": "data"}], "entries": ["00001020"]}
```

Keys are sorted; writes are locked (`flock`) and atomic (temp file and rename), so concurrent writers do not lose
updates; keys this version does not know are preserved. A file with a newer `version` is read-only (with a warning).
If the image's SHA-1 differs from the recorded one the page only warns.

## Coverage

`amiga_disasm_coverage operation=capture seconds=N` polls WinUAE's PC history ring while the program runs and merges
the addresses inside the image into `<file>.disasm.cov.json`. WinUAE has no profile counters, so this is **sampled
and best effort**; a longer capture while you play finds more code. Addresses you step through in the debugger also
appear in the history. `trace=false` ignores the file.

## Export and the round trip

`amiga_disasm_export` (`write_to` is a bare file name, written inside `~/.amiga-devbench/disasm/`; paths, `..` and symlinks are refused) writes vasm Motorola-syntax source (`org`, labels, instructions with label operands,
`dc.b`/`dc.w`/`dc.l`/`ds.b` for data, comments). With `vasmm68k_mot` on the PATH, or the
`amigadev/crosstools:m68k-amigaos` Docker image the kit builds with, each segment is assembled with
`vasmm68k_mot -Fbin -no-opt` and compared with the original bytes. The first instruction whose bytes differ (for
example an addressing-mode size the assembler picks differently) is rewritten as `dc.w` with its text in a comment,
and the loop repeats until the output is byte-identical. The report lists the number of `dc.w` fallbacks and their
addresses. Without an assembler the source is produced but marked **NOT verified**.

`tests/test_disasm_export.py::test_roundtrip_byte_identical` runs this on the fixture program and on a corpus covering
every opcode group the decoder knows; it is skipped without vasm and runs in CI (the `disasm-roundtrip` job, which uses
Docker).

## Page

![The disassembler page](images/devbench-disasm.png)

`/disasm` lists the image, follows xrefs, marks regions, labels and comments, exports, and captures coverage. It
uses only `/api/disasm/*`.
