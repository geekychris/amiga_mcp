# SPDX-License-Identifier: MIT
"""Game walkthroughs: a replayable, captioned input script per game.

A game's directory holds WALKTHROUGH.md (the written guide) and
walkthrough.inputs (this format). The player turns the script into WinUAE
`input_sequence` batches, shows each caption, takes screenshots and checks the
`expect` lines. Design follows c64_dev's walkthroughs; the input is a text
script (not recorded frame numbers) because WinUAE sequences are timed in
emulated frames and an Amiga game's state is not a single frame counter.

walkthrough.inputs, one directive per line (`#` starts a comment):

    version 1
    game nova_defense                 the example directory (required, first)
    wait 150                          frames (50 per second); `wait 3s` for seconds
    caption "Title screen"            shown until the next caption
    screenshot title                  saves screenshots/wt_title.png when recording
    key space [down|up|tap] [hold N] tap is the default; hold is in frames (default 3)
    joy left|right|up|down [down|up|tap] [hold N]    joystick in port 1
    fire [down|up|tap] [hold N]       joystick fire (port 1 button 1)
    lmb | rmb [down|up|tap] [hold N]  mouse buttons (port 0)
    mouse x|y DELTA                   relative mouse motion, -127..127
    type "text"                       US keymap, up to 60 characters
    expect log "text" [within N]      guest debug output contains text (default 120 frames)
    expect mem ADDR SIZE OP VALUE     SIZE 1|2|4, OP one of == != < <= > >=
    end                               stop here (optional; the file end also stops)
"""
from __future__ import annotations

import asyncio
import configparser
import urllib.error
import json
import os
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from .winuae_guest import KEY_SHIFT, SEQUENCE_FRAMES, SEQUENCE_STEPS, TEXT_KEYS

FRAME_RATE = 50
VERSION = 1
DEFAULT_HOLD = 3
MAX_WAIT = 60 * 60 * FRAME_RATE


class WalkthroughError(ValueError):
    """A script problem; the message carries the line number."""


KEYS: dict[str, int] = {
    'space': 0x40, 'return': 0x44, 'enter': 0x43, 'esc': 0x45, 'escape': 0x45, 'tab': 0x42, 'backspace': 0x41,
    'del': 0x46, 'delete': 0x46, 'up': 0x4C, 'down': 0x4D, 'right': 0x4E, 'left': 0x4F, 'help': 0x5F,
    'lshift': 0x60, 'rshift': 0x61, 'ctrl': 0x63, 'lalt': 0x64, 'ralt': 0x65,
}
KEYS.update({f'f{n}': 0x50 + n - 1 for n in range(1, 11)})
for _c in 'abcdefghijklmnopqrstuvwxyz0123456789':
    KEYS[_c] = TEXT_KEYS[_c][0]

DIRECTIONS = ('left', 'right', 'up', 'down')
COMPARE = {'==': lambda a, b: a == b, '!=': lambda a, b: a != b, '<': lambda a, b: a < b,
           '<=': lambda a, b: a <= b, '>': lambda a, b: a > b, '>=': lambda a, b: a >= b}


@dataclass
class Op:
    kind: str                      # wait key joy fire lmb rmb mouse type caption screenshot expect end
    line: int
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class Walkthrough:
    game: str
    ops: list[Op]
    version: int = VERSION

    @property
    def captions(self) -> list[str]:
        return [op.args['text'] for op in self.ops if op.kind == 'caption']

    @property
    def expectations(self) -> list[Op]:
        return [op for op in self.ops if op.kind == 'expect']

    @property
    def frames(self) -> int:
        total = 0
        for op in self.ops:
            if op.kind == 'wait':
                total += op.args['frames']
            elif op.kind in ('key', 'joy', 'fire', 'lmb', 'rmb') and op.args['mode'] == 'tap':
                total += op.args['hold']
        return total


def _frames(token: str, line: int) -> int:
    m = re.fullmatch(r'(\d+)(s?)', token)
    if not m:
        raise WalkthroughError(f'line {line}: expected a frame count or seconds (3s), got {token!r}')
    value = int(m.group(1)) * (FRAME_RATE if m.group(2) else 1)
    if value > MAX_WAIT:
        raise WalkthroughError(f'line {line}: a wait of {value} frames is longer than 60 minutes')
    return value


def _press(tokens: list[str], line: int, what: str) -> dict[str, Any]:
    """[down|up|tap] [hold N] after the subject of a key-like directive."""
    mode, hold, rest = 'tap', DEFAULT_HOLD, list(tokens)
    if rest and rest[0] in ('down', 'up', 'tap'):
        mode = rest.pop(0)
    if rest and rest[0] == 'hold':
        if len(rest) < 2:
            raise WalkthroughError(f'line {line}: hold needs a frame count')
        hold = _frames(rest[1], line)
        rest = rest[2:]
        if mode != 'tap':
            raise WalkthroughError(f'line {line}: hold only goes with tap')
        if hold < 1:
            raise WalkthroughError(f'line {line}: hold must be at least 1 frame')
    if rest:
        raise WalkthroughError(f'line {line}: unexpected {" ".join(rest)!r} after {what}')
    return dict(mode=mode, hold=hold)


def parse(text: str) -> Walkthrough:
    game: str | None = None
    version: int | None = None
    ops: list[Op] = []
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith('#'):
            continue
        try:
            tokens = shlex.split(stripped, comments=True)
        except ValueError as e:
            raise WalkthroughError(f'line {number}: {e}') from None
        if not tokens:
            continue
        word, rest = tokens[0].lower(), tokens[1:]
        if word == 'version':
            if len(rest) != 1 or rest[0] != str(VERSION):
                raise WalkthroughError(f'line {number}: unsupported version (this player reads {VERSION})')
            version = VERSION
        elif word == 'game':
            if len(rest) != 1 or not re.fullmatch(r'[A-Za-z0-9_]+', rest[0]):
                raise WalkthroughError(f'line {number}: game needs one directory name')
            game = rest[0]
        elif version is None or game is None:
            raise WalkthroughError(f'line {number}: version and game must come first')
        elif word == 'wait':
            if len(rest) != 1:
                raise WalkthroughError(f'line {number}: wait needs a frame count')
            ops.append(Op('wait', number, dict(frames=_frames(rest[0], number))))
        elif word == 'caption':
            if len(rest) != 1 or not rest[0].strip():
                raise WalkthroughError(f'line {number}: caption needs one quoted text')
            ops.append(Op('caption', number, dict(text=rest[0])))
        elif word == 'screenshot':
            if len(rest) != 1 or not re.fullmatch(r'[A-Za-z0-9_-]+', rest[0]):
                raise WalkthroughError(f'line {number}: screenshot needs a name of letters, digits, _ and -')
            ops.append(Op('screenshot', number, dict(name=rest[0])))
        elif word == 'key':
            if not rest:
                raise WalkthroughError(f'line {number}: key needs a key name')
            name = rest[0].lower()
            if name not in KEYS:
                raise WalkthroughError(f'line {number}: unknown key {rest[0]!r}')
            ops.append(Op('key', number, dict(name=name, code=KEYS[name], **_press(rest[1:], number, 'the key'))))
        elif word == 'joy':
            if not rest or rest[0].lower() not in DIRECTIONS:
                raise WalkthroughError(f'line {number}: joy needs left, right, up or down')
            ops.append(Op('joy', number, dict(direction=rest[0].lower(), **_press(rest[1:], number, 'the direction'))))
        elif word in ('fire', 'lmb', 'rmb'):
            ops.append(Op(word, number, _press(rest, number, word)))
        elif word == 'mouse':
            if len(rest) != 2 or rest[0].lower() not in ('x', 'y') or not re.fullmatch(r'-?\d+', rest[1]) \
                    or abs(int(rest[1])) > 127:
                raise WalkthroughError(f'line {number}: mouse needs x or y and a delta of -127..127')
            ops.append(Op('mouse', number, dict(axis=rest[0].lower(), delta=int(rest[1]))))
        elif word == 'type':
            if len(rest) != 1 or not 1 <= len(rest[0]) <= 60:
                raise WalkthroughError(f'line {number}: type needs one quoted text of 1..60 characters')
            bad = [c for c in rest[0] if c not in TEXT_KEYS]
            if bad:
                raise WalkthroughError(f'line {number}: {bad[0]!r} is not on the US keymap')
            ops.append(Op('type', number, dict(text=rest[0])))
        elif word == 'expect':
            ops.append(_expect(rest, number))
        elif word == 'end':
            if rest:
                raise WalkthroughError(f'line {number}: end takes no arguments')
            ops.append(Op('end', number))
            break
        else:
            raise WalkthroughError(f'line {number}: unknown directive {tokens[0]!r}')
    if game is None or version is None:
        raise WalkthroughError('line 1: the script needs "version 1" and "game <name>"')
    return Walkthrough(game, ops)


def _expect(rest: list[str], number: int) -> Op:
    if rest and rest[0] == 'log':
        if len(rest) not in (2, 4) or (len(rest) == 4 and rest[2] != 'within'):
            raise WalkthroughError(f'line {number}: expect log "text" [within N]')
        within = _frames(rest[3], number) if len(rest) == 4 else 120
        return Op('expect', number, dict(what='log', text=rest[1], within=within))
    if rest and rest[0] == 'mem':
        if len(rest) != 5:
            raise WalkthroughError(f'line {number}: expect mem ADDR SIZE OP VALUE')
        try:
            address, size, value = int(rest[1], 0), int(rest[2]), int(rest[4], 0)
        except ValueError:
            raise WalkthroughError(f'line {number}: expect mem needs numeric ADDR, SIZE and VALUE') from None
        if size not in (1, 2, 4) or rest[3] not in COMPARE or not 0 <= address < 1 << 32:
            raise WalkthroughError(f'line {number}: expect mem needs SIZE 1, 2 or 4 and OP {" ".join(COMPARE)}')
        return Op('expect', number, dict(what='mem', address=address, size=size, op=rest[3], value=value))
    raise WalkthroughError(f'line {number}: expect log ... or expect mem ...')


def load(path: Path | str) -> Walkthrough:
    return parse(Path(path).read_text())


# ─── Compiling to input_sequence payloads ───

def _event(op: Op, pressed: bool) -> dict[str, Any]:
    a = op.args
    if op.kind == 'key':
        return dict(action='key', code=a['code'], pressed=pressed)
    if op.kind == 'joy':
        return dict(action='joystick', port=1, direction=a['direction'], pressed=pressed)
    if op.kind == 'fire':
        return dict(action='button', port=1, button=0, pressed=pressed)
    return dict(action='button', port=0, button=0 if op.kind == 'lmb' else 1, pressed=pressed)


class Batcher:
    """Collects timed events and cuts them into input_sequence payloads that
    respect the 256-step and 3600-frame limits."""

    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.frames = 0
        self.delay = 0
        self.batches: list[tuple[list[dict], int]] = []

    def _room(self, delay: int, n: int) -> bool:
        return len(self.steps) + n <= SEQUENCE_STEPS and self.frames + delay <= SEQUENCE_FRAMES

    def add(self, event: dict | None, after: int = 0) -> None:
        delay = self.delay + after
        self.delay = 0
        while delay > SEQUENCE_FRAMES:                       # a long wait becomes several waits
            self.add(None, SEQUENCE_FRAMES)
            delay -= SEQUENCE_FRAMES
        if not self._room(delay, 1):
            self.cut()
        step = dict(event) if event else dict(action='wait')
        step['after_frames'] = delay
        self.steps.append(step)
        self.frames += delay

    def wait(self, frames: int) -> None:
        self.delay += frames

    def cut(self) -> None:
        if self.delay:
            tail, self.delay = self.delay, 0
            while tail > 0:
                chunk = min(tail, SEQUENCE_FRAMES - self.frames) if self.frames < SEQUENCE_FRAMES else 0
                if chunk <= 0 or len(self.steps) >= SEQUENCE_STEPS:
                    self._close()
                    continue
                self.steps.append(dict(action='wait', after_frames=chunk))
                self.frames += chunk
                tail -= chunk
        self._close()

    def _close(self) -> None:
        if self.steps:
            self.batches.append((self.steps, self.frames))
        self.steps, self.frames = [], 0

    def press(self, op: Op) -> None:
        mode, hold = op.args['mode'], op.args['hold']
        if mode in ('down', 'tap'):
            self.add(_event(op, True))
        if mode == 'up':
            self.add(_event(op, False))
        elif mode == 'tap':
            self.add(_event(op, False), hold)


def compile_batches(ops: list[Op]) -> list[tuple[list[dict], int]]:
    """The input_sequence payloads (steps, frames) for a run of timed ops;
    callers cut at sync points (caption, screenshot, expect)."""
    b = Batcher()
    for op in ops:
        if op.kind == 'wait':
            b.wait(op.args['frames'])
        elif op.kind in ('key', 'joy', 'fire', 'lmb', 'rmb'):
            b.press(op)
        elif op.kind == 'mouse':
            b.add(dict(action='mouse', port=0, axis=op.args['axis'], delta=op.args['delta']))
        elif op.kind == 'type':
            for ch in op.args['text']:
                code, shifted = TEXT_KEYS[ch]
                if shifted:
                    b.add(dict(action='key', code=KEY_SHIFT, pressed=True))
                b.add(dict(action='key', code=code, pressed=True))
                b.add(dict(action='key', code=code, pressed=False), DEFAULT_HOLD)
                if shifted:
                    b.add(dict(action='key', code=KEY_SHIFT, pressed=False))
                b.wait(DEFAULT_HOLD)
        else:
            raise ValueError(f'{op.kind} is not a timed operation')
    b.cut()
    return b.batches


# ─── Playing ───

Call = Callable[..., Awaitable[Any]]
TIMED = {'wait', 'key', 'joy', 'fire', 'lmb', 'rmb', 'mouse', 'type'}


@dataclass
class Result:
    game: str
    ok: bool = True
    frames: int = 0
    captions: list[str] = field(default_factory=list)
    screenshots: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    expectations: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


class Player:
    """Plays a Walkthrough through the debugger's actions.

    `call(action, **args)` is WinuaeDebugger.call (or an HTTP client with the
    same shape). `sleep(seconds)` waits for emulated time: the sequence is
    queued in the emulator and runs while the CPU does, so the player waits
    frames / 50 seconds (divided by `speed`) before the next sync point.
    """

    def __init__(self, call: Call, *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep, speed: float = 1.0,
                 on_caption: Callable[[str], Any] | None = None, screenshot_dir: Path | None = None,
                 record: bool = False) -> None:
        self.call, self.sleep, self.speed = call, sleep, max(speed, 0.01)
        self.on_caption = on_caption
        self.screenshot_dir = screenshot_dir
        self.record = record
        self.stopped = False
        self.output = ''
        self.status: dict[str, Any] = dict(state='idle')

    async def play(self, w: Walkthrough) -> Result:
        res = Result(w.game)
        self.output = ''
        self.status = dict(state='playing', game=w.game, caption='', frames=0, total_frames=w.frames)
        pending: list[Op] = []
        try:
            for op in w.ops:
                if self.stopped:
                    res.failures.append('stopped')
                    break
                if op.kind in TIMED:
                    pending.append(op)
                    continue
                await self._flush(pending, res)
                pending = []
                if op.kind == 'caption':
                    res.captions.append(op.args['text'])
                    self.status['caption'] = op.args['text']
                    if self.on_caption:
                        self.on_caption(op.args['text'])
                elif op.kind == 'screenshot':
                    res.screenshots.append(await self._screenshot(op, w.game))
                elif op.kind == 'expect':
                    res.expectations += 1
                    problem = await self._expect(op)
                    if problem:
                        res.failures.append(f'line {op.line}: {problem}')
                elif op.kind == 'end':
                    break
            else:
                await self._flush(pending, res)
        finally:
            res.ok = not res.failures
            self.status.update(state='done' if res.ok else 'failed', failures=res.failures)
        return res

    async def _flush(self, ops: list[Op], res: Result) -> None:
        if not ops:
            return
        for steps, frames in compile_batches(ops):
            await self.call('input_sequence', steps=steps, resume=False)
            await self.sleep(frames / FRAME_RATE / self.speed)
            res.frames += frames
            self.status['frames'] = res.frames

    async def _screenshot(self, op: Op, game: str) -> str:
        directory = self.screenshot_dir or Path('.')
        name = f'wt_{op.args["name"]}.png'
        path = (directory / name) if self.record or self.screenshot_dir else None
        if path is None:
            await self.call('screenshot', include_image=False)
            return name
        out = await self.call('screenshot', path=str(path), include_image=False)
        return out.get('path', str(path)) if isinstance(out, dict) else str(path)

    async def _expect(self, op: Op) -> str | None:
        a = op.args
        if a['what'] == 'mem':
            data = await self.call('read_memory', address=a['address'], size=a['size'])
            value = int.from_bytes(bytes.fromhex(data['hex']), 'big')
            if COMPARE[a['op']](value, a['value']):
                return None
            return f'memory {a["address"]:#x} is {value:#x}, expected {a["op"]} {a["value"]:#x}'
        waited = 0
        while True:
            # kept across expect lines: a read may drain the guest's buffer, so text read for an earlier
            # line must still count for a later one
            self.output += _output_text(await self.call('guest_output', operation='read')) + '\n'
            if a['text'] in self.output:
                return None
            if waited >= a['within']:
                return f'guest output never contained {a["text"]!r} within {a["within"]} frames'
            step = min(10, a['within'] - waited)
            await self.sleep(step / FRAME_RATE / self.speed)
            waited += step


def _output_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ('text', 'output', 'messages', 'lines'):
            if key in value:
                return _output_text(value[key])
        return ''
    if isinstance(value, list):
        return '\n'.join(_output_text(v) for v in value)
    return ''


# ─── Games, the index and the player used by the server ───

@dataclass
class Game:
    id: str
    title: str
    dir: str
    program: str
    path: Path
    base: str = 'examples'         # the project root's directory holding it: examples or samples

    @property
    def project(self) -> str:
        """The project path the builder and debug_run take (relative to the project root)."""
        return self.dir if self.base == 'examples' else f'{self.base}/{self.dir}'

    @property
    def walkthrough(self) -> Path:
        return self.path / 'WALKTHROUGH.md'

    @property
    def inputs(self) -> Path:
        return self.path / 'walkthrough.inputs'


def games_in(examples: Path) -> list[Game]:
    """The games of examples/games.ini, in the file's order."""
    ini = examples / 'games.ini'
    if not ini.is_file():
        return []
    cp = configparser.ConfigParser(interpolation=None, comment_prefixes=(';',), inline_comment_prefixes=None)
    cp.read(ini)
    out = []
    for section in cp.sections():
        s = cp[section]
        d = s.get('dir', section)
        out.append(Game(section, s.get('title', section), d, s.get('program', d), examples / d))
    return out


def samples_in(samples: Path | None) -> list[Game]:
    """Projects of the in-repo samples directory that carry a walkthrough.inputs."""
    if samples is None or not samples.is_dir():
        return []
    return [Game(d.name, d.name.replace('_', ' ').title(), d.name, d.name, d, 'samples')
            for d in sorted(samples.iterdir()) if (d / 'walkthrough.inputs').is_file()]


def exempt_in(examples: Path) -> dict[str, str]:
    """walkthrough-exempt.txt: `<id> <reason>` per line."""
    f = examples / 'walkthrough-exempt.txt'
    out: dict[str, str] = {}
    if f.is_file():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                name, _, reason = line.partition(' ')
                out[name] = reason.strip()
    return out


def find_game(examples: Path, name: str, samples: Path | None = None) -> Game:
    if (not isinstance(name, str) or not name or name.startswith('.') or '..' in name
            or any(c in name for c in '/\\\0') or Path(name).is_absolute()):
        raise WalkthroughError(f'Bad game name {name!r}')
    for g in games_in(examples):
        if name in (g.id, g.dir):
            return g
    for g in samples_in(samples):
        if name in (g.id, g.dir):
            return g
    d = examples / name
    if d.is_dir() and (d / 'walkthrough.inputs').is_file():          # a project that is not in games.ini
        return Game(name, name, name, name, d)
    raise WalkthroughError(f'No game {name!r} in {examples}')


FOOTER = '''
The player queues the script as `input_sequence` batches (at most 256 events and 3600 frames each), waits the
emulated time (50 frames per second, divided by `--speed`) and shows each caption. `screenshot` steps save PNGs
only when recording (`--record`, which writes `screenshots/wt_<name>.png` into the game directory).
`expect log` reads the guest debug output (uaelib function 86, as `amiga_winuae_guest_output`); `expect mem`
reads guest memory. A script with no `expect` line only proves the replay runs to its end.

![The Watch walkthrough button and caption](images/devbench-watch-walkthrough.png)

## Replay tests

`tests/test_walkthrough_format.py` (parser), `tests/test_walkthrough_index.py` (this file is current) and
`tests/test_walkthrough_static.py` (the sample is complete; games present in `examples/` are checked too, none is
required), `tests/test_walkthrough_sample.py` (the script's `expect` lines match the sample's source) and
`tests/test_walkthrough_replay_fake.py` (the player against a fake guest) run without an emulator.
`tests/test_walkthrough_replay.py` replays the sample in its own subprocess
(`python -m amiga_devbench walkthrough walkthrough_demo --headless --start`) and is skipped without `WINUAE_PATH`
(and `WINUAE_CONFIG` for the configuration file).
'''


def index_markdown(examples: Path, prefix: str = '../examples', samples: Path | None = None,
                   sample_prefix: str = '../amiga-devbench/samples') -> str:
    rows = []
    for g, pre in [(g, prefix) for g in games_in(examples)] + [(g, sample_prefix) for g in samples_in(samples)]:
        if g.walkthrough.is_file() and g.inputs.is_file():
            rows.append(f'| {g.title} (`{g.id}`) | [{g.dir}/WALKTHROUGH.md]({pre}/{g.dir}/WALKTHROUGH.md) '
                        f'| `python -m amiga_devbench walkthrough {g.id}` |')
    exempt = exempt_in(examples)
    lines = ['<!-- SPDX-License-Identifier: MIT -->', '# Game walkthroughs', '',
             '<!-- generated by `python -m amiga_devbench walkthrough --index`; do not edit -->', '',
             'A project with a `WALKTHROUGH.md` (goal, controls, how it plays, tips) and a `walkthrough.inputs`',
             'is a captioned input script the DevBench replays on WinUAE. The tooling is proven on the sample',
             '`amiga-devbench/samples/walkthrough_demo`; per-game walkthroughs for `examples/` are tracked in AM-7',
             '(a game directory with a `walkthrough.inputs` is picked up automatically). Open the DevBench',
             'header\'s **Watch walkthrough** button (or the one on `/debug`), run',
             '`python -m amiga_devbench walkthrough <game>`, or call `amiga_walkthrough_play`.', '',
             '| Game | Walkthrough | Replay |', '|---|---|---|'] + rows
    if exempt:
        lines += ['', 'Without a walkthrough (`examples/walkthrough-exempt.txt`):', '']
        lines += [f'- `{n}`: {why}' for n, why in sorted(exempt.items())]
    lines += ['', '## The input script', '', 'Each game directory holds `walkthrough.inputs`, parsed by',
              '`amiga_devbench/walkthrough.py`:', '', '```text'] + (__doc__ or '').split('walkthrough.inputs, one', 1)[1] \
        .split('\n', 1)[1].strip('\n').splitlines() + ['```', '', FOOTER.strip('\n')]
    return '\n'.join(lines) + '\n'


class Runner:
    """One background walkthrough at a time, for the web button and MCP tools."""

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.player: Player | None = None
        self.status: dict[str, Any] = dict(state='idle')

    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self, call: Call, game: Game, *, launch: Callable[[], Awaitable[Any]] | None = None,
              speed: float = 1.0, screenshot_dir: Path | None = None) -> dict:
        if self.running():
            raise WalkthroughError('A walkthrough is already playing; stop it first')
        script = load(game.inputs)
        if script.game not in (game.id, game.dir):
            raise WalkthroughError(f'{game.inputs.name} is for {script.game!r}, not {game.id!r}')
        self.player = Player(call, speed=speed, screenshot_dir=screenshot_dir)
        self.status = dict(state='starting', game=game.id, title=game.title, caption='')
        self.task = asyncio.ensure_future(self._run(script, launch))
        return self.snapshot()

    async def _run(self, script: Walkthrough, launch: Callable[[], Awaitable[Any]] | None) -> None:
        assert self.player is not None
        try:
            if launch:
                self.status['state'] = 'launching'
                await launch()
            res = await self.player.play(script)
            self.status = dict(self.player.status, result=res.as_dict(), game=script.game)
        except asyncio.CancelledError:
            self.status = dict(state='stopped', game=script.game)
            raise
        except Exception as e:                      # reported to the page, not raised into the loop
            self.status = dict(state='failed', game=script.game, error=str(e), failures=[str(e)])

    def snapshot(self) -> dict:
        state = dict(self.status)
        if self.running() and self.player is not None and self.player.status.get('state') == 'playing':
            state = dict(self.player.status, title=state.get('title'))
        return state

    def stop(self) -> dict:
        if self.player:
            self.player.stopped = True
        if self.task and not self.task.done():
            self.task.cancel()
        self.status = dict(state='stopped', game=self.status.get('game'))
        return self.status


runner = Runner()


# The server wires these in at start-up (configure) so the REST routes and MCP tools share one code path.
CONTEXT: dict[str, Any] = dict(examples=None, samples=None, call=None, launch=None)


def configure(examples: Path, call: Call, launch: Callable[[str], Awaitable[Any]],
              samples: Path | None = None) -> None:
    CONTEXT.update(examples=Path(examples), samples=Path(samples) if samples else None, call=call, launch=launch)


def _context() -> tuple[Path, Call]:
    if CONTEXT['call'] is None:
        raise WalkthroughError('The DevBench is not set up for walkthroughs')
    return CONTEXT['examples'], CONTEXT['call']


def list_games() -> list[dict]:
    examples, _ = _context()
    exempt = exempt_in(examples)
    out = []
    for g in games_in(examples) + samples_in(CONTEXT['samples']):
        has = g.walkthrough.is_file() and g.inputs.is_file()
        item = dict(id=g.id, title=g.title, dir=g.dir, has_walkthrough=has)
        if has:
            try:
                s = load(g.inputs)
                item.update(captions=s.captions, frames=s.frames, seconds=round(s.frames / FRAME_RATE))
            except WalkthroughError as e:
                item['error'] = str(e)
        elif g.id in exempt:
            item['exempt'] = exempt[g.id]
        out.append(item)
    return out


def play(game: str, speed: float = 1.0, launch: bool = True) -> dict:
    examples, call = _context()
    g = find_game(examples, game, CONTEXT['samples'])
    if not g.inputs.is_file():
        raise WalkthroughError(f'{g.id} has no walkthrough.inputs')
    hook = CONTEXT['launch']
    return runner.start(call, g, launch=(lambda: hook(g.project)) if launch and hook else None, speed=speed)


def status() -> dict:
    return runner.snapshot()


def stop() -> dict:
    return runner.stop()


# ─── Command line ───

def _auth_headers() -> dict[str, str]:
    """The DevBench token header, when $DEVBENCH_TOKEN is set."""
    token = os.environ.get('DEVBENCH_TOKEN')
    return {'X-Devbench-Token': token} if token else {}


def _http_call(url: str) -> Call:
    import urllib.request

    async def call(action: str, **args: Any) -> Any:
        def post() -> Any:
            req = urllib.request.Request(f'{url}/api/winuae/{action}', data=json.dumps(args).encode(),
                                         method='POST',
                                         headers={'Content-Type': 'application/json', **_auth_headers()})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    body = json.loads(r.read())
            except urllib.error.HTTPError as e:
                body = json.loads(e.read() or b'{}')
            if not body.get('ok'):
                raise WalkthroughError(f'{action}: {body.get("error", "failed")}')
            return body.get('result')
        return await asyncio.to_thread(post)
    return call


def main(argv: list[str]) -> int:
    import argparse
    import subprocess
    import sys
    import urllib.request

    p = argparse.ArgumentParser(prog='amiga-devbench walkthrough',
                                description='Replay a game walkthrough on WinUAE through a running DevBench')
    p.add_argument('game', nargs='?', help='game id or example directory')
    p.add_argument('--examples', default=None, help='the examples directory (default: <project root>/examples)')
    p.add_argument('--samples', default=None, help='the samples directory (default: <repo>/amiga-devbench/samples)')
    p.add_argument('--url', default='http://127.0.0.1:3000', help='DevBench base URL')
    p.add_argument('--headless', action='store_true', help='no captions on stdout; exit status is the verdict')
    p.add_argument('--record', action='store_true', help='write screenshots/wt_*.png into the game directory')
    p.add_argument('--no-launch', action='store_true', help='the game is already running in the guest')
    p.add_argument('--start', action='store_true',
                   help='start a DevBench with the WinUAE named by $WINUAE_PATH (and $WINUAE_CONFIG) first')
    p.add_argument('--speed', type=float, default=1.0, help='emulation speed factor (default 1.0)')
    p.add_argument('--index', action='store_true', help='print docs/WALKTHROUGHS.md and exit')
    p.add_argument('--check', action='store_true', help='parse the script and exit')
    args = p.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    examples = Path(args.examples) if args.examples else root / 'examples'
    samples = Path(args.samples) if args.samples else root / 'amiga-devbench' / 'samples'
    if args.index:
        sys.stdout.write(index_markdown(examples, samples=samples))
        return 0
    if not args.game:
        p.error('name a game (or use --index)')
    try:
        game = find_game(examples, args.game, samples)
        script = load(game.inputs)
        if script.game not in (game.id, game.dir):
            raise WalkthroughError(f'{game.inputs} is for {script.game!r}')
    except (WalkthroughError, OSError) as e:
        print(f'walkthrough: {e}', file=sys.stderr)
        return 2
    if args.check:
        print(f'{game.id}: {len(script.ops)} ops, {script.frames} frames, {len(script.captions)} captions')
        return 0

    server = None
    if args.start:
        binary = os.environ.get('WINUAE_PATH')
        if not binary:
            print('walkthrough: --start needs WINUAE_PATH', file=sys.stderr)
            return 2
        port = args.url.rsplit(':', 1)[-1]
        cmd = [sys.executable, '-m', 'amiga_devbench', '--port', port, '--emulator', '--emulator-binary', binary,
               '--winuae-debug-port', '2345', '--no-save-config']
        if os.environ.get('WINUAE_CONFIG'):
            cmd += ['--emulator-config', os.environ['WINUAE_CONFIG']]
        server = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            try:
                health = urllib.request.Request(args.url + '/health', headers=_auth_headers())
                urllib.request.urlopen(health, timeout=2)
                break
            except OSError:
                time.sleep(1)
        else:
            server.terminate()
            print('walkthrough: the DevBench did not start', file=sys.stderr)
            return 2

    async def run() -> Result:
        call = _http_call(args.url)
        if not args.no_launch:
            out = await call('debug_run', project=game.project, stop_at='entry')
            if isinstance(out, dict) and out.get('ok') is False:
                raise WalkthroughError(f'could not launch {game.id}: {out.get("errors") or out}')
            await call('resume')
        player = Player(call, speed=args.speed, record=args.record,
                        screenshot_dir=(game.path / 'screenshots') if args.record else Path(os.environ.get('TMPDIR', '/tmp')),
                        on_caption=None if args.headless else (lambda t: print(f'  {t}', flush=True)))
        return await player.play(script)

    try:
        res = asyncio.run(run())
    except (WalkthroughError, OSError) as e:
        print(f'walkthrough: {e}', file=sys.stderr)
        return 2
    finally:
        if server:
            server.terminate()
    for failure in res.failures:
        print(f'FAIL {game.id}: {failure}', file=sys.stderr)
    print(f'{game.id}: {"ok" if res.ok else "FAILED"} ({res.frames} frames, {res.expectations} expectations checked)')
    return 0 if res.ok else 1
