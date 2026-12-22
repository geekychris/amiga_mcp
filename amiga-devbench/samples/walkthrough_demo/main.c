/* SPDX-License-Identifier: MIT */
/* Walkthrough demo: counts joystick fire presses (port 1, CIA-A PRA bit 7,
 * active low) and reports each one through the guest debug output (uaelib
 * function 86), which `expect log` in walkthrough.inputs reads. It exists to
 * exercise the walkthrough recorder/replayer; it is not a game. */
#include <exec/types.h>
#include <proto/exec.h>
#include <stdio.h>

#define CIAA_PRA ((volatile UBYTE *)0xBFE001)
#define FIRE1    0x80
#define PRESSES_TO_WIN 3

volatile ULONG g_presses;

/* WinUAE uaelib trap: function 86 prints a string to the host-side monitor.
 * NOTE: not yet run against a real WinUAE (see WALKTHROUGH.md). */
static void say(const char *s)
{
    register const char *a0 __asm("a0") = s;
    register ULONG d0 __asm("d0") = 86;
    __asm volatile("jsr 0xF0FF60" : "+r"(d0) : "r"(a0) : "d1", "a1", "cc", "memory");
}

int main(void)
{
    char line[40];
    int was_down = 0;

    say("demo: ready");
    while (g_presses < PRESSES_TO_WIN) {
        int down = !(*CIAA_PRA & FIRE1);
        if (down && !was_down) {
            g_presses++;
            sprintf(line, "demo: press %lu", (unsigned long)g_presses);
            say(line);
        }
        was_down = down;
        WaitTOF();
    }
    say("demo: done");
    return 0;
}
