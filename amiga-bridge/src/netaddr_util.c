// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Chris Collins <chris@hitorro.com>

/*
 * netaddr_util.c - Pure-C parser for the CLIENT transport's "ip:port"
 * argument. See netaddr_util.h for the grammar; this file is the same
 * code that ships in the Amiga binary and that `make host-tests` runs on
 * the host (amiga-bridge/host/Makefile imports it from here).
 */
#include "netaddr_util.h"

#include <string.h>

int netaddr_parse(const char *arg, char *host, size_t host_cap,
                  unsigned long *port)
{
    const char *colon = NULL;
    const char *p;
    size_t hlen;
    unsigned long val;

    if (!arg || !host || host_cap == 0 || !port)
        return -1;

    /* Exactly one colon — the IP:port separator. A second colon would be
     * an IPv6-literal shape, which we do not accept (see header). */
    for (p = arg; *p; p++) {
        if (*p == ':') {
            if (colon)
                return -1;
            colon = p;
        }
    }
    if (!colon)
        return -1;

    hlen = (size_t)(colon - arg);
    if (hlen == 0)
        return -1;                        /* ":1234" — empty host */
    if (hlen + 1 > host_cap)
        return -1;                        /* no room for host + NUL */

    /* Host: four dot-separated groups of 1-3 digits, each 0..255.
     * netaddr_parse() is the only validator the daemon uses (the string
     * goes straight into sin_addr), so the checks here are the contract. */
    {
        const char *q  = arg;
        const char *end = colon;
        int groups = 0;

        while (q < end) {
            unsigned long v = 0;
            int digits = 0;

            if (groups == 4)
                return -1;                /* "1.2.3.4.5" — too many groups */
            while (q < end && *q >= '0' && *q <= '9') {
                v = v * 10UL + (unsigned long)(*q - '0');
                if (v > 255UL)
                    return -1;            /* "256.1.1.1" — octet out of range */
                digits++;
                q++;
                if (digits > 3)
                    return -1;            /* "1.2222.3.4" — group too long */
            }
            if (digits == 0)
                return -1;                /* "" / "1..2.3" / trailing dot */
            groups++;
            if (q < end) {
                if (*q != '.')
                    return -1;            /* non-digit, non-dot inside host */
                q++;
            }
        }
        if (groups != 4)
            return -1;                    /* "1.2.3" or "1.2.3." */
    }

    /* Port: decimal digits only, 1..65535. */
    p = colon + 1;
    if (*p == '\0')
        return -1;                        /* "1.2.3.4:" — empty port */
    val = 0;
    for (; *p; p++) {
        if (*p < '0' || *p > '9')
            return -1;                    /* "1.2.3.4:12x4", spaces, etc. */
        val = val * 10UL + (unsigned long)(*p - '0');
        if (val > 65535UL)
            return -1;                    /* out of range (also catches huge
                                             strings long before wraparound:
                                             val is capped at one digit past
                                             65535 before the next multiply) */
    }
    if (val < 1UL)
        return -1;                        /* "1.2.3.4:0" — refused, see header */

    memcpy(host, arg, hlen);
    host[hlen] = '\0';
    *port = val;
    return 0;
}