// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Chris Collins <chris@hitorro.com>

/*
 * netaddr_util.h - Parses the "IP:port" argument of the bridge daemon's
 * CLIENT transport (the Amiga dials out to a host-side listener, the
 * mirror image of the TCP server mode). Kept free of AmigaOS headers so
 * it can be unit-tested on a host — see amiga-bridge/host/README.md.
 *
 * Rule for anything living here: <stddef.h> / <string.h> only,
 * no Amiga headers, no static state.
 */
#ifndef NETADDR_UTIL_H
#define NETADDR_UTIL_H

#include <stddef.h>

/*
 * Parse "<dotted-quad IPv4>:<port>" into `host` (NUL-terminated, written
 * only on success) and `*port` (1..65535). Returns 0 on success, -1 on
 * malformed input.
 *
 * Strictness: exactly one colon; the host must be four dot-separated
 * decimal octets of 1-3 digits each, every octet 0..255; the port must be
 * decimal digits only and lie in 1..65535 (0 is refused — it is the
 * "ephemeral port" request in POSIX connect() semantics and never what a
 * user means here). Hostnames and IPv6 literals are deliberately NOT
 * accepted: the CLIENT argument exists for PPP/Roadshow setups where the
 * user has a literal address, and resolving names would tie transport
 * startup to DNS behaviour of whatever stack is loaded.
 */
int netaddr_parse(const char *arg, char *host, size_t host_cap,
                  unsigned long *port);

#endif /* NETADDR_UTIL_H */