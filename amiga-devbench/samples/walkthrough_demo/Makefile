# SPDX-License-Identifier: MIT
CC = m68k-amigaos-gcc
CFLAGS = -noixemul -O2 -m68000 -Wall

walkthrough_demo: main.c
	$(CC) $(CFLAGS) -o $@ $<

clean:
	rm -f walkthrough_demo
