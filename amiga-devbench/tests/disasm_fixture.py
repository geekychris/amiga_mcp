"""A small hand-built program for the disassembler tests (load address 0x1000).

1000 JSR $1020 / LEA str(PC),A0 / MOVE.W #1,COLOR00 / JSR -198(A6) / BEQ.S end / BSR.S $1024 /
NOP NOP / RTS; 101E: unreachable NOP; 1020 sub: MOVEQ #1,D0 / RTS;
1024: ADD.W D0,D0 / MOVE.W T(PC,D0.W),D0 / JMP T(PC,D0.W); 102E: two-entry
offset table; 1032, 1034: RTS RTS; 1036: "Hello" NUL; 103C: FF bytes."""
import struct

BASE = 0x1000
CODE = bytes.fromhex(
    '4EB900001020'          # 1000 JSR $00001020
    '41FA002E'              # 1006 LEA $00001036(PC),A0
    '33FC000100DFF180'      # 100A MOVE.W #1,$DFF180
    '4EAEFF3A'              # 1012 JSR -198(A6)
    '6704'                  # 1016 BEQ.S $101C
    '610A4E71'              # 1018 BSR.S $1024 ; NOP
    '4E75'                  # 101C RTS
    '4E71'                  # 101E NOP (not reachable)
    '70014E75'              # 1020 MOVEQ #1,D0 ; RTS
    'D040'                  # 1024 ADD.W D0,D0
    '303B0006'              # 1026 MOVE.W 6(PC,D0.W),D0  -> table at 102E
    '4EFB0002'              # 102A JMP 2(PC,D0.W)       -> base 102E
    '00040006'              # 102E table: +4 -> 1032, +6 -> 1034
    '4E754E75'              # 1032, 1034 RTS
    '48656C6C6F00'          # 1036 "Hello"
    'FFFFFFFF'              # 103C
)
assert len(CODE) == 0x40


def hunk_executable(code: bytes = CODE, symbols: dict[str, int] | None = None) -> bytes:
    """A one-hunk AmigaOS executable with optional HUNK_SYMBOL names."""
    longs = len(code) // 4
    out = struct.pack('>6I', 0x3F3, 0, 1, 0, 0, longs)
    out += struct.pack('>2I', 0x3E9, longs) + code
    if symbols:
        out += struct.pack('>I', 0x3F0)
        for name, offset in symbols.items():
            raw = name.encode()
            raw += b'\0' * (-len(raw) % 4)
            out += struct.pack('>I', len(raw) // 4) + raw + struct.pack('>I', offset)
        out += struct.pack('>I', 0)
    return out + struct.pack('>I', 0x3F2)
