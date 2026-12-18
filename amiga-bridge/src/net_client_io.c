// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Chris Collins <chris@hitorro.com>

/*
 * net_client_io.c - Outbound TCP/IP transport ("client mode") for the
 *                   AmigaBridge daemon via bsdsocket.library.
 *
 * The MIRROR IMAGE of net_io.c. There the Amiga is the TCP SERVER: it
 * listens and the host connects in. Here the direction is flipped — the
 * HOST runs the listener (amiga-devbench with [serial] mode = "server")
 * and the Amiga DIALS OUT:
 *
 *     amiga-bridge CLIENT 192.168.23.42:1234
 *
 * That is what PPP/Roadshow setups need (e.g. the NanoMig): the Amiga
 * sits behind a point-to-point link where inbound connections are not
 * reliably available, but outbound TCP works fine.
 *
 * Everything above the byte stream is unchanged — the daemon's main loop
 * drains this backend through the same transport_check_read()/
 * transport_write() dispatch as net_io.c, so the line protocol
 * (CLOG/CVAR/HB/SYSINFO/...) is identical in both directions.
 *
 * Connection handling:
 *   - connect() is NON-BLOCKING: a dead/slow host must not freeze the
 *     daemon's main loop (and therefore its status window) for the ~75s
 *     a blocking SYN-retry sequence can take. EINPROGRESS is polled with
 *     a zero-timeout WaitSelect on each main-loop pass (the loop wakes
 *     at least every 200ms on the daemon's timer tick, same assumption
 *     net_io.c documents).
 *   - On a drop (or a refused/failed connect) the socket is closed and a
 *     reconnect is attempted with exponential backoff: 1s, 2s, 4s, ...
 *     capped at 15s. Backoff is counted in main-loop passes, which the
 *     200ms timer tick paces at ~5 per second — no wall-clock dependency.
 *   - While disconnected the status window, IPC and heartbeat machinery
 *     keep running (netc_is_open() simply reports FALSE); every state
 *     change is logged through ui_add_log() like net_io.c does.
 */
#include <exec/types.h>
#include <proto/exec.h>
#include <proto/dos.h>
/* Same _sfdc_vararg guard as net_io.c — see the comment there. */
#if !defined(__PPC__) && !defined(_SFDC_VARARG_DEFINED)
#define _SFDC_VARARG_DEFINED
typedef ULONG _sfdc_vararg;
#endif
#include <proto/socket.h>

#include <sys/types.h>
#include <sys/socket.h>
#include <sys/filio.h>
#include <sys/time.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <errno.h>
#include <string.h>
#include <stdio.h>               /* snprintf */

#include "bridge_internal.h"

#ifndef __PPC__
extern struct Library *SocketBase;   /* shared with net_io.c; one library handle */
#endif

/* Transport state machine (see header comment). */
#define NC_DOWN       0   /* no socket, or waiting out a backoff period */
#define NC_CONNECTING 1   /* non-blocking connect() in progress */
#define NC_UP         2   /* connected: recv()/send() are live */

/* Backoff pacing. The main loop wakes at least every 200ms on the daemon's
 * timer tick and polls the transport on every wake, so one netc_check_read()
 * call is a good approximation of one 200ms tick. Counting calls keeps the
 * reconnect logic free of wall-clock/timebase dependencies. */
#define NC_TICK_MS        200
#define NC_BACKOFF_MIN    5       /* 1s   — first retry after a drop */
#define NC_BACKOFF_MAX    75      /* 15s  — retry ceiling */

static LONG  sock        = -1;
static BYTE  io_sigbit   = -1;
static ULONG io_sigmask  = 0;
static int   nc_state    = NC_DOWN;

/* Reconnect backoff bookkeeping (see NC_* comments above). */
static int   backoff_ticks = 0;   /* loop passes left before next attempt */
static int   backoff_next  = NC_BACKOFF_MIN;   /* current delay, doubling */

static char  target_ip[64];       /* validated dotted-quad from netaddr_parse */
static ULONG target_port   = 0;

static char  rx_buf[512];
static int   rx_len = 0;
static int   rx_pos = 0;

static void set_nonblocking(LONG s)
{
    LONG one = 1;
    IoctlSocket(s, FIONBIO, (char *)&one);
}

/* Enable async (SIGIO) delivery for this socket so the stack signals our
 * task the instant data arrives — same reasoning as net_io.c's set_async. */
static void set_async(LONG s)
{
    LONG one = 1;
    IoctlSocket(s, FIOASYNC, (char *)&one);
}

/*
 * Convert a validated dotted-quad string ("192.168.23.42") to the
 * network-byte-order ULONG sin_addr wants. netaddr_parse() has already
 * guaranteed four octets of 0..255, so no error path is needed. Both
 * Amiga architectures (68k and PPC) are big-endian, so the first octet is
 * simply the most significant byte — no byte swap required. (We do this
 * by hand rather than via inet_addr() to keep the backend's dependency on
 * stack-specific declarations at zero.)
 */
static ULONG ip4_to_nbo(const char *s)
{
    unsigned long o[4] = { 0, 0, 0, 0 };
    int i = 0;
    const char *p = s;

    while (*p && i < 4) {
        if (*p >= '0' && *p <= '9') {
            o[i] = o[i] * 10UL + (unsigned long)(*p - '0');
        } else if (*p == '.') {
            i++;
        }
        p++;
    }
    return ((ULONG)o[0] << 24) | ((ULONG)o[1] << 16) |
           ((ULONG)o[2] << 8)  |  (ULONG)o[3];
}

/* Shared post-connect tuning — identical to what net_io.c applies to its
 * accepted sockets (Nagle off for streamed responses, bigger send buffer).
 * Best-effort: ignored on stacks that lack the options. */
static void tune_socket(LONG s)
{
    LONG one    = 1;
    LONG sndbuf = 128 * 1024;
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, (char *)&one, sizeof(one));
    setsockopt(s, SOL_SOCKET, SO_SNDBUF, (char *)&sndbuf, sizeof(sndbuf));
}

static void close_sock(void)
{
    if (sock >= 0) { CloseSocket(sock); sock = -1; }
    rx_len = rx_pos = 0;
}

/* Transition to UP: the connect completed (or was already up). Log the
 * local endpoint too so it is obvious which NIC the dial-out went out of
 * — same idea as net_io.c's per-accept log line. */
static void nc_mark_up(void)
{
    static char lline[128];

    nc_state = NC_UP;
    set_async(sock);           /* wake the daemon immediately on incoming data */
    tune_socket(sock);
    rx_len = rx_pos = 0;
    backoff_next = NC_BACKOFF_MIN;   /* fresh start after a successful link */

    {
        struct sockaddr_in la;
        LONG lalen = sizeof(la);
        if (getsockname(sock, (struct sockaddr *)&la, &lalen) == 0) {
            /* Cast: Inet_NtoA returns STRPTR (UBYTE*); net_io.c assigns it
             * to const char* uncast and eats a -Wpointer-sign for it. */
            const char *lstr = (const char *)Inet_NtoA(la.sin_addr.s_addr);
            snprintf(lline, sizeof(lline),
                     "TCP client: connected to %s:%lu via %s",
                     target_ip, (unsigned long)target_port,
                     lstr ? lstr : "?");
        } else {
            snprintf(lline, sizeof(lline),
                     "TCP client: connected to %s:%lu",
                     target_ip, (unsigned long)target_port);
        }
        ui_add_log(lline);
    }
}

/* Transition to DOWN: close the socket, log why, and arm the next retry
 * with exponential backoff (1s, 2s, 4s, ... capped at 15s). */
static void nc_drop(const char *reason)
{
    static char lline[128];

    close_sock();
    nc_state = NC_DOWN;
    backoff_ticks = backoff_next;
    if (backoff_next < NC_BACKOFF_MAX)
        backoff_next *= 2;

    snprintf(lline, sizeof(lline), "TCP client: %s — retrying in %lds",
             reason, (long)((backoff_ticks * NC_TICK_MS) / 1000));
    ui_add_log(lline);
}

/* Start one connection attempt: fresh socket + non-blocking connect().
 * Called from netc_open() for the first attempt and from netc_check_read()
 * once the backoff period has elapsed. */
static void nc_try_connect(void)
{
    struct sockaddr_in sa;
    int r;

    close_sock();
    sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) {
        /* Even socket creation failed (stack not ready?). Treat like a
         * failed attempt and back off — do not kill the daemon. */
        nc_drop("socket() failed");
        return;
    }
    set_nonblocking(sock);

    memset(&sa, 0, sizeof(sa));
    sa.sin_family      = AF_INET;
    sa.sin_addr.s_addr = ip4_to_nbo(target_ip);
    sa.sin_port        = htons((UWORD)target_port);

    r = connect(sock, (struct sockaddr *)&sa, sizeof(sa));
    if (r == 0) {
        nc_mark_up();                     /* connected immediately (local) */
    } else if (Errno() == EINPROGRESS) {
        nc_state = NC_CONNECTING;         /* poll for completion in check_read */
    } else {
        /* Refused / unreachable / no route: back off and retry. The reason
         * string from the stack is not portable, so log the errno number.
         * lline is 128 so gcc's worst-case formatting arithmetic fits. */
        static char lline[128];
        snprintf(lline, sizeof(lline),
                 "TCP client: connect to %s:%lu failed (errno %ld)",
                 target_ip, (unsigned long)target_port, (long)Errno());
        ui_add_log(lline);
        close_sock();
        nc_state = NC_DOWN;
        backoff_ticks = backoff_next;
        if (backoff_next < NC_BACKOFF_MAX)
            backoff_next *= 2;
    }
}

int netc_open(const char *ip, ULONG port)
{
    static char lline[128];

    SocketBase = OpenLibrary((CONST_STRPTR)"bsdsocket.library", 4);
    if (!SocketBase) {
        ui_add_log("ERR: no bsdsocket.library (TCP/IP stack not running?)");
        return -1;
    }

    /* Ask the stack to signal us on socket I/O readiness — same as net_open. */
    io_sigbit = AllocSignal(-1);
    if (io_sigbit == -1) {
        ui_add_log("ERR: AllocSignal failed");
        CloseLibrary(SocketBase);
        SocketBase = NULL;
        return -1;
    }
    io_sigmask = 1UL << io_sigbit;
    SocketBaseTags(SBTM_SETVAL(SBTC_SIGIOMASK),  (ULONG)io_sigmask,
                   SBTM_SETVAL(SBTC_SIGURGMASK), (ULONG)io_sigmask,
                   TAG_END);

    strncpy(target_ip, ip, sizeof(target_ip) - 1);
    target_ip[sizeof(target_ip) - 1] = '\0';
    target_port = port;

    snprintf(lline, sizeof(lline),
             "TCP client: dialing out to %s:%lu (bsdsocket)",
             target_ip, (unsigned long)target_port);
    ui_add_log(lline);

    /* Kick off the first attempt. Failure here is NOT fatal: the daemon
     * keeps running (status window, IPC, timer) and retries with backoff
     * from netc_check_read() — the host may simply not be up yet. */
    nc_try_connect();
    return 0;
}

void netc_close(void)
{
    close_sock();
    nc_state = NC_DOWN;
    backoff_ticks = 0;
    backoff_next = NC_BACKOFF_MIN;
    if (SocketBase) {
        /* Stop the stack signalling us before we free the signal bit */
        SocketBaseTags(SBTM_SETVAL(SBTC_SIGIOMASK),  0UL,
                       SBTM_SETVAL(SBTC_SIGURGMASK), 0UL,
                       TAG_END);
        CloseLibrary(SocketBase);
        SocketBase = NULL;
    }
    if (io_sigbit != -1) { FreeSignal(io_sigbit); io_sigbit = -1; io_sigmask = 0; }
    rx_len = rx_pos = 0;
}

ULONG netc_get_signal(void)
{
    return io_sigmask;
}

BOOL netc_is_open(void)
{
    return (nc_state == NC_UP) ? TRUE : FALSE;
}

int netc_check_read(char *out_byte)
{
    LONG n;

    if (!SocketBase) return 0;

    /* Serve buffered bytes first */
    if (rx_pos < rx_len) {
        *out_byte = rx_buf[rx_pos++];
        return 1;
    }

    switch (nc_state) {

    case NC_DOWN:
        /* Waiting out a backoff period; count main-loop passes (~200ms
         * each, paced by the daemon's timer tick) and retry when due. */
        if (backoff_ticks > 0) {
            backoff_ticks--;
        } else {
            nc_try_connect();
        }
        return 0;

    case NC_CONNECTING:
        /* Poll the non-blocking connect: a completed connect makes the
         * socket writable (success OR failure — the latter is reported
         * through SO_ERROR). Zero timeout = pure poll, never blocks. */
        {
            fd_set wfds;
            struct timeval tv;
            LONG r;
            int  soerr = 0;
            LONG slen = sizeof(soerr);   /* Amiga sockets use int-sized lens */

            FD_ZERO(&wfds);
            FD_SET(sock, &wfds);
            tv.tv_sec  = 0;
            tv.tv_usec = 0;
            r = WaitSelect(sock + 1, NULL, &wfds, NULL, &tv, NULL);
            if (r <= 0)
                return 0;                 /* still connecting (or select error) */

            /* Writable: check whether the connect actually succeeded. If
             * the stack cannot answer SO_ERROR we assume success and let
             * the first recv()/send() sort it out — a wrong guess just
             * costs one drop + backoff cycle, never a wedge. */
            if (getsockopt(sock, SOL_SOCKET, SO_ERROR,
                           (char *)&soerr, &slen) == 0 && soerr != 0) {
                static char lline[128];   /* worst-case fit, see nc_try_connect */
                snprintf(lline, sizeof(lline),
                         "TCP client: connect to %s:%lu failed (errno %ld)",
                         target_ip, (unsigned long)target_port, (long)soerr);
                ui_add_log(lline);
                close_sock();
                nc_state = NC_DOWN;
                backoff_ticks = backoff_next;
                if (backoff_next < NC_BACKOFF_MAX)
                    backoff_next *= 2;
                return 0;
            }
            nc_mark_up();
            return 0;
        }

    case NC_UP:
    default:
        break;
    }

    /* Refill from the peer socket (non-blocking) — same shape as net_io.c */
    n = recv(sock, rx_buf, sizeof(rx_buf), 0);
    if (n > 0) {
        rx_len = (int)n;
        rx_pos = 0;
        *out_byte = rx_buf[rx_pos++];
        return 1;
    } else if (n == 0) {
        nc_drop("peer closed");           /* host went away: back off + retry */
        return 0;
    } else {
        if (Errno() != EWOULDBLOCK && Errno() != EINTR)
            nc_drop("recv error");
        return 0;
    }
}

int netc_write(const char *buf, int len)
{
    int sent = 0;

    if (nc_state != NC_UP || sock < 0) return -1;

    while (sent < len) {
        LONG n = send(sock, (APTR)(buf + sent), len - sent, 0);
        if (n > 0) {
            sent += (int)n;
        } else if (n < 0 && Errno() == EINTR) {
            continue;                /* interrupted: retry, no penalty */
        } else if (n < 0 && Errno() == EWOULDBLOCK) {
            /* Send buffer full — wait for space instead of polling with
             * Delay(); identical strategy and rationale to net_io.c. */
            fd_set wfds;
            struct timeval tv;
            LONG r;

            FD_ZERO(&wfds);
            FD_SET(sock, &wfds);
            tv.tv_sec  = 30;
            tv.tv_usec = 0;
            r = WaitSelect(sock + 1, NULL, &wfds, NULL, &tv, NULL);
            if (r <= 0) {            /* timeout (peer gone) or select error */
                nc_drop("send stalled");
                return sent;
            }
        } else {
            nc_drop("send error");
            return sent;
        }
    }
    return sent;
}