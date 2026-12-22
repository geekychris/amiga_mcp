# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Chris Collins <chris@hitorro.com>

# Host-buildable unit tests for pure-C code extracted from the bridge daemon.
# Runs on macOS / Linux with plain clang or gcc — no Amiga cross-compiler.
#
# Usage:
#   make          # build the test binary
#   make test     # build and run
#   make clean

CC      ?= clang
CFLAGS  ?= -std=c99 -Wall -Wextra -Wpedantic -O2 -g \
           -I../include
LDFLAGS ?=

# Extracted pure-C sources under test.
# Host objects stay in this directory: ../src/*.o belong to the Amiga
# (m68k or PPC) build, and sharing them breaks whichever build runs second.
vpath %.c ../src
SRCS = script_util.c caps_util.c netaddr_util.c test_bridge.c
OBJS = $(SRCS:.c=.o)

TEST_BIN = test_bridge

.PHONY: all test clean

all: $(TEST_BIN)

test: $(TEST_BIN)
	./$(TEST_BIN)

$(TEST_BIN): $(OBJS)
	$(CC) $(CFLAGS) -o $@ $^ $(LDFLAGS)

%.o: %.c
	$(CC) $(CFLAGS) -c -o $@ $<

clean:
	rm -f $(OBJS) $(TEST_BIN)
