# SPDX-License-Identifier: MIT
"""Expression language for conditional breakpoints and watch expressions.

A small recursive-descent parser and evaluator; nothing is passed to eval().
Values are unsigned 32-bit integers (arithmetic wraps). Supported:

  numbers      123  $FF  0xFF  0b101
  registers    d0-d7 a0-a7 pc sp (=a7) sr usp
  flags        fx fn fz fv fc (SR bits 4..0)
  symbols      any other identifier, resolved by the caller
  memory       byte(e) word(e) long(e)   and unary *e (a longword)
  operators    unary - ~ !   * / %   + -   << >>   < > <= >=   == !=
               &   ^   |   &&   ||   and parentheses, in C precedence
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

MASK = 0xffffffff
FLAGS = {'fx': 4, 'fn': 3, 'fz': 2, 'fv': 1, 'fc': 0}
REGISTER_NAMES = {f'd{i}' for i in range(8)} | {f'a{i}' for i in range(8)} | {'pc', 'sp', 'sr', 'usp'}
FUNCTIONS = {'byte': 1, 'word': 2, 'long': 4}
MAX_LENGTH = 512
MAX_DEPTH = 64

TOKEN = re.compile(r'''\s*(?:
    (?P<num>\$[0-9A-Fa-f]+|0[xX][0-9A-Fa-f]+|0[bB][01]+|[0-9]+)(?![A-Za-z0-9_])
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^~!<>()])
)''', re.X)


class ExprError(Exception):
    """A bad expression or a failed evaluation."""


@dataclass
class Context:
    registers: dict[str, int]
    read: Callable[[int, int], Awaitable[bytes]]
    symbol: Callable[[str], Awaitable[int | None]] | None = None


def tokenize(text: str) -> list[tuple[str, str]]:
    if not isinstance(text, str) or not text.strip():
        raise ExprError('Expression is empty')
    if len(text) > MAX_LENGTH:
        raise ExprError(f'Expression is longer than {MAX_LENGTH} characters')
    tokens, pos = [], 0
    while text[pos:].strip():
        m = TOKEN.match(text, pos)
        if not m:
            bad = text[pos:].lstrip()[0]
            hint = ' (member access is not supported)' if bad == '.' else ''
            raise ExprError(f'Unexpected character {bad!r}{hint}')
        kind = m.lastgroup
        tokens.append((kind, m.group(kind)))
        pos = m.end()
    return tokens


BINARY = [  # lowest precedence first
    ('||',), ('&&',), ('|',), ('^',), ('&',), ('==', '!='), ('<', '>', '<=', '>='),
    ('<<', '>>'), ('+', '-'), ('*', '/', '%'),
]


class Parser:
    def __init__(self, tokens: list[tuple[str, str]]):
        self.tokens, self.pos, self.depth = tokens, 0, 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        tok = self.peek()
        if tok is None:
            raise ExprError('Unexpected end of expression')
        self.pos += 1
        return tok

    def expect(self, op: str) -> None:
        tok = self.take()
        if tok != ('op', op):
            raise ExprError(f'Expected {op!r}, found {tok[1]!r}')

    def parse(self):
        node = self.binary(0)
        if self.peek() is not None:
            raise ExprError(f'Unexpected {self.peek()[1]!r}')
        return node

    def binary(self, level: int):
        if level == len(BINARY):
            return self.unary()
        node = self.binary(level + 1)
        while (tok := self.peek()) and tok[0] == 'op' and tok[1] in BINARY[level]:
            self.pos += 1
            node = ('bin', tok[1], node, self.binary(level + 1))
        return node

    def unary(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExprError('Expression is nested too deeply')
        try:
            tok = self.peek()
            if tok and tok[0] == 'op' and tok[1] in ('-', '~', '!', '*'):
                self.pos += 1
                return ('un', tok[1], self.unary())
            return self.primary()
        finally:
            self.depth -= 1

    def primary(self):
        kind, text = self.take()
        if kind == 'num':
            if text[0] == '$':
                return ('num', int(text[1:], 16))
            return ('num', int(text, 0) if text[:2].lower() in ('0x', '0b') else int(text, 10))
        if kind == 'name':
            nxt = self.peek()
            low = text.lower()
            if nxt == ('op', '('):
                if low not in FUNCTIONS:
                    raise ExprError(f'Calls are not allowed: {text}()')
                self.pos += 1
                arg = self.binary(0)
                self.expect(')')
                return ('mem', FUNCTIONS[low], arg)
            if low in REGISTER_NAMES or low in FLAGS:
                return ('reg', low)
            return ('sym', text)
        if (kind, text) == ('op', '('):
            self.depth += 1
            if self.depth > MAX_DEPTH:
                raise ExprError('Expression is nested too deeply')
            node = self.binary(0)
            self.depth -= 1
            self.expect(')')
            return node
        raise ExprError(f'Unexpected {text!r}')


def parse(text: str):
    return Parser(tokenize(text)).parse()


def symbols_in(text: str) -> set[str]:
    out: set[str] = set()

    def walk(node):
        if node[0] == 'sym':
            out.add(node[1])
        elif node[0] in ('un', 'mem'):
            walk(node[2])
        elif node[0] == 'bin':
            walk(node[2]); walk(node[3])
    walk(parse(text))
    return out


async def _eval(node, ctx: Context) -> int:
    kind = node[0]
    if kind == 'num':
        return node[1] & MASK
    if kind == 'reg':
        name = node[1]
        regs = ctx.registers
        if name in FLAGS:
            return (regs.get('SR', 0) >> FLAGS[name]) & 1
        key = 'A7' if name == 'sp' else name.upper()
        if key not in regs:
            raise ExprError(f'Register {name} is not available')
        return regs[key] & MASK
    if kind == 'sym':
        value = await ctx.symbol(node[1]) if ctx.symbol else None
        if value is None:
            raise ExprError(f'Unknown symbol {node[1]}')
        return value & MASK
    if kind == 'mem':
        address = await _eval(node[2], ctx)
        return await _load(ctx, address, node[1])
    if kind == 'un':
        value = await _eval(node[2], ctx)
        op = node[1]
        if op == '*':
            return await _load(ctx, value, 4)
        return {'-': -value, '~': ~value, '!': int(not value)}[op] & MASK
    _, op, left, right = node
    a = await _eval(left, ctx)
    if op == '&&':
        return int(bool(a) and bool(await _eval(right, ctx)))
    if op == '||':
        return int(bool(a) or bool(await _eval(right, ctx)))
    b = await _eval(right, ctx)
    if op in ('/', '%'):
        if b == 0:
            raise ExprError('Division by zero')
        return (a // b if op == '/' else a % b) & MASK
    if op in ('<<', '>>'):
        if b > 31:
            return 0
        return ((a << b) if op == '<<' else (a >> b)) & MASK
    table: dict[str, Any] = {
        '+': a + b, '-': a - b, '*': a * b, '&': a & b, '|': a | b, '^': a ^ b,
        '==': int(a == b), '!=': int(a != b), '<': int(a < b), '>': int(a > b),
        '<=': int(a <= b), '>=': int(a >= b),
    }
    return table[op] & MASK


async def _load(ctx: Context, address: int, size: int) -> int:
    try:
        data = await ctx.read(address, size)
    except ExprError:
        raise
    except Exception as exc:  # noqa: BLE001  (any backend failure is an unreadable address)
        raise ExprError(f'Cannot read {size} byte(s) at ${address:08x}: {exc}') from None
    if len(data) != size:
        raise ExprError(f'Cannot read {size} byte(s) at ${address:08x}')
    return int.from_bytes(data, 'big')


async def evaluate(text: str, ctx: Context) -> int:
    """Evaluate text; raises ExprError for any problem."""
    return await _eval(parse(text), ctx)
