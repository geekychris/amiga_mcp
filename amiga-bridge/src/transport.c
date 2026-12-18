// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Chris Collins <chris@hitorro.com>

/*
 * transport.c - Transport dispatch for AmigaBridge daemon.
 *
 * Routes the daemon's I/O to one of three backends, chosen at startup:
 *   - the serial backend (serial_io.c),
 *   - the TCP server backend (net_io.c)   — Amiga listens, host connects in,
 *   - the TCP client backend (net_client_io.c) — host listens (devbench
 *     [serial] mode = "server"), Amiga dials out via `CLIENT <ip:port>`.
 *
 * The dispatch key is g_transport_mode; main.c and the rest of the daemon
 * only ever call the transport_*() wrappers below, never the backends.
 */
#include <exec/types.h>

#include "bridge_internal.h"

int g_transport_mode = TRANSPORT_SERIAL;

int transport_open(int mode, ULONG param)
{
    g_transport_mode = mode;
    if (mode == TRANSPORT_TCP)
        return net_open(param);
    if (mode == TRANSPORT_TCP_CLIENT)
        return -1;      /* needs an IP string — use transport_open_client() */
    return serial_open(param);
}

int transport_open_client(const char *ip, ULONG port)
{
    g_transport_mode = TRANSPORT_TCP_CLIENT;
    return netc_open(ip, port);
}

void transport_close(void)
{
    if (g_transport_mode == TRANSPORT_TCP)
        net_close();
    else if (g_transport_mode == TRANSPORT_TCP_CLIENT)
        netc_close();
    else
        serial_close();
}

int transport_write(const char *buf, int len)
{
    if (g_transport_mode == TRANSPORT_TCP)
        return net_write(buf, len);
    if (g_transport_mode == TRANSPORT_TCP_CLIENT)
        return netc_write(buf, len);
    return serial_write(buf, len);
}

void transport_start_read(void)
{
    if (g_transport_mode == TRANSPORT_TCP ||
        g_transport_mode == TRANSPORT_TCP_CLIENT)
        return;                 /* no-op: TCP sockets are always drainable */
    serial_start_read();
}

int transport_check_read(char *out_byte)
{
    if (g_transport_mode == TRANSPORT_TCP)
        return net_check_read(out_byte);
    if (g_transport_mode == TRANSPORT_TCP_CLIENT)
        return netc_check_read(out_byte);
    return serial_check_read(out_byte);
}

ULONG transport_get_signal(void)
{
    if (g_transport_mode == TRANSPORT_TCP)
        return net_get_signal();
    if (g_transport_mode == TRANSPORT_TCP_CLIENT)
        return netc_get_signal();
    return serial_get_signal();
}

BOOL transport_is_open(void)
{
    if (g_transport_mode == TRANSPORT_TCP)
        return net_is_open();
    if (g_transport_mode == TRANSPORT_TCP_CLIENT)
        return netc_is_open();
    return serial_is_open();
}