import asyncio

import pytest
from amiga_devbench.winuae_expr import Context, ExprError, evaluate, parse, symbols_in

MEM = bytearray(0x200)
MEM[0x100:0x104] = bytes.fromhex('12345678')


async def _read(address, size):
    if address + size > len(MEM):
        raise OSError('unmapped')
    return bytes(MEM[address:address + size])


async def _symbol(name):
    return {'_counter': 0x100, 'main': 0x40}.get(name)


REGS = dict(D0=5, D1=0xffffffff, A0=0x100, A7=0x1f0, PC=0x40, SR=0x2004)


def ev(text):
    return asyncio.run(evaluate(text, Context(REGS, _read, _symbol)))


@pytest.mark.parametrize('text, value', [
    ('123', 123), ('$FF', 255), ('0xff', 255), ('0b101', 5),
    ('d0', 5), ('D0 + 1', 6), ('a0', 0x100), ('sp', 0x1f0), ('pc', 0x40), ('sr', 0x2004),
    ('fz', 1), ('fc', 0), ('fn', 0), ('fx', 0), ('fv', 0),
    ('_counter', 0x100), ('main + 2', 0x42),
    ('byte(a0)', 0x12), ('word(a0)', 0x1234), ('long(a0)', 0x12345678), ('*a0', 0x12345678),
    ('word(a0 + 2)', 0x5678), ('*(a0)', 0x12345678),
    ('1 + 2 * 3', 7), ('(1 + 2) * 3', 9), ('10 - 4 - 3', 3), ('7 / 2', 3), ('7 % 4', 3),
    ('1 << 4', 16), ('256 >> 4', 16), ('1 << 40', 0),
    ('6 & 3', 2), ('6 | 1', 7), ('6 ^ 3', 5), ('~0', 0xffffffff), ('-1', 0xffffffff), ('!0', 1), ('!5', 0),
    ('d1 + 1', 0), ('1 < 2', 1), ('2 <= 1', 0), ('3 > 2', 1), ('2 >= 3', 0), ('1 == 1', 1), ('1 != 1', 0),
    ('1 || 0 && 0', 1), ('(1 || 0) && 0', 0), ('1 | 2 == 2', 1), ('d0 == 5 && fz', 1),
    ('1 + 2 << 1', 6), ('1 < 2 == 1', 1),
])
def test_evaluates(text, value):
    assert ev(text) == value


def test_short_circuit_skips_unreadable_memory():
    assert ev('0 && byte($ffff0000)') == 0
    assert ev('1 || byte($ffff0000)') == 1


@pytest.mark.parametrize('text, message', [
    ('', 'empty'), ('   ', 'empty'), ('1 +', 'end of expression'), ('(1', 'end of expression'), ('1 2', 'Unexpected'),
    ('__import__("os")', 'Unexpected'), ('open(1)', 'Calls are not allowed'), ('d0.real', 'member'),
    ('[1]', 'Unexpected'), ('1 if 1 else 2', 'Unexpected'), ('lambda: 1', 'Unexpected'),
    ('f"x"', 'Unexpected'), ('1;2', 'Unexpected'), ('a' * 600, 'longer'), ('$', 'Unexpected'),
    ('(' * 100 + '1' + ')' * 100, 'deeply'), ('-' * 100 + '1', 'deeply'),
    ('nosuchsymbol', 'Unknown symbol'), ('1 / 0', 'Division by zero'), ('5 % 0', 'Division by zero'),
    ('byte($ffff0000)', 'Cannot read'), ('usp', 'not available'),
])
def test_rejects(text, message):
    with pytest.raises(ExprError, match=message):
        ev(text)


def test_symbols_in_and_parse_have_no_side_effects():
    assert symbols_in('_counter + main * d0') == {'_counter', 'main'}
    assert parse('1+1') == ('bin', '+', ('num', 1), ('num', 1))
    with pytest.raises(ExprError):
        symbols_in('x(')


def test_names_never_reach_python_evaluation():
    with pytest.raises(ExprError):
        ev('__class__')  # an unknown symbol, never an attribute lookup
