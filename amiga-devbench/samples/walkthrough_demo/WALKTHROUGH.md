<!-- SPDX-License-Identifier: MIT -->
# Walkthrough demo

A small sample project that exists to exercise the DevBench walkthrough tooling. It is not a game.

## Goal

Press the joystick fire button three times.

## Controls

| Input | Action |
|---|---|
| Joystick fire (port 1) | Counts one press |

## How it plays

The program waits for fire presses on port 1 and reports each one through the guest debug output
(`demo: press N`). After the third press it prints `demo: done` and exits.

## Tips

Build and replay it with `python -m amiga_devbench walkthrough walkthrough_demo` (needs WinUAE).

## Walkthrough

1. The demo starts and reports that it is ready (`demo: ready`).
2. Press fire once (`demo: press 1`).
3. Press fire twice more (`demo: press 3`).
4. The demo prints `demo: done`.

![The DevBench with the Watch walkthrough button](../../../docs/images/devbench-watch-walkthrough.png)

> Status: the script is hand-written and has **not** been recorded or replayed on a real WinUAE yet; the
> `expect` lines are checked against the source and a fake guest only. There are no demo-specific
> screenshots; the `screenshot` steps save `wt_ready.png` and `wt_done.png` when run with `--record`.
