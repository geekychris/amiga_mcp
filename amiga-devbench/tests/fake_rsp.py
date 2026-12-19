"""A fake WinUAE RSP target shared by the debugger tests."""
import asyncio
import json
from contextlib import asynccontextmanager

from amiga_devbench.winuae_debug import WinuaeDebugger, DebugError, decode_packet


def packet(text):
    data = text.encode()
    return b'$' + data + f'#{sum(data) % 256:02x}'.encode()


class Target:
    def __init__(self):
        self.commands = []
        self.running = True
        self.regs = [0] * 17 + [0x10000]
        self.memory = bytearray(0x1000)
        self.connections = []
        self.points = set()
        self.interleave = False
        self.delay = False
        self.bad_checksum = False
        self.readonly = False
        self.mask = '0000000000000000'
        self.caps = dict(protocol=1, commands=['execution-status', 'disasm', 'memory-check', 'exception-mask', 'exception', 'step-over', 'tasks', 'segments', 'process-break'])

    async def serve(self, reader, writer):
        self.connections.append(writer)
        last = b''
        try:
            while True:
                ch = await reader.readexactly(1)
                if ch == b'+':
                    continue
                if ch == b'-':
                    writer.write(last)
                    continue
                if ch == b'\x03':
                    self.commands.append('INTERRUPT')
                    self.running = False
                    writer.write(packet('T02thread:1;'))
                    continue
                assert ch == b'$'
                raw = (await reader.readuntil(b'#'))[:-1]
                assert int(await reader.readexactly(2), 16) == sum(raw) % 256
                cmd = raw.decode()
                self.commands.append(cmd)
                reply = 'OK'
                if cmd == 'qSupported':
                    reply = 'PacketSize=100;QStartNoAckMode+'
                elif cmd == 'D':
                    self.points.clear()
                    self.running = True
                elif cmd.startswith('qRcmd,'):
                    monitor = bytes.fromhex(cmd[6:]).decode()
                    if monitor == 'capabilities': value = self.caps
                    elif monitor == 'execution-status':
                        if self.delay:
                            await asyncio.sleep(.3)
                        value = dict(execution='running' if self.running else 'stopped', debugger_stopped=not self.running)
                    elif monitor.startswith('memory-check '): value = {'writable_ram': not self.readonly}
                    elif monitor == 'exception': value = {'mask': self.mask, 'last': None}
                    elif monitor.startswith('exception-mask '):
                        self.mask = monitor.split()[1]; value = None
                    elif monitor.startswith('disasm '): value = '00010000  4e71  NOP'
                    elif monitor == 'step-over':
                        self.running = False
                        writer.write(packet('T05thread:1;'))
                        value = None
                    elif monitor == 'tasks': value = [{'address': 0x100, 'name': 'CLI'}]
                    else: value = None
                    reply = 'OK' if value is None else (value if isinstance(value, str) else json.dumps(value)).encode().hex()
                elif cmd == 'g':
                    reply = ''.join(f'{x:08x}' for x in self.regs)
                    if self.interleave:
                        writer.write(packet('T05watch:100;'))
                elif cmd.startswith('p'): reply = f'{self.regs[int(cmd[1:],16)]:08x}'
                elif cmd.startswith('P'):
                    r, v = cmd[1:].split('='); self.regs[int(r,16)] = int(v,16)
                elif cmd.startswith('m'):
                    a,n = [int(x,16) for x in cmd[1:].split(',')];reply = self.memory[a:a+n].hex()
                elif cmd.startswith('M'):
                    location, data = cmd[1:].split(':');a,n = [int(x,16) for x in location.split(',')]
                    self.memory[a:a+n] = bytes.fromhex(data)
                elif cmd.startswith('Z'): self.points.add(cmd[1:])
                elif cmd.startswith('z'): self.points.remove(cmd[1:])
                elif cmd == 'c':
                    self.running = True
                    continue
                elif cmd == 's':
                    self.regs[-1] += 2
                    reply = 'T05thread:1;'
                last = packet(reply)
                if self.bad_checksum:
                    self.bad_checksum = False
                    writer.write(last[:-2] + b'ff')
                else:
                    # TCP fragmentation at arbitrary framing boundaries.
                    writer.write(last[:2]); await writer.drain(); await asyncio.sleep(0)
                    writer.write(last[2:])
                if cmd == 'D': break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


@asynccontextmanager
async def session(target=None, timeout=.2):
    target = target or Target()
    server = await asyncio.start_server(target.serve, '127.0.0.1', 0)
    client = WinuaeDebugger(port=server.sockets[0].getsockname()[1], enabled=True, timeout=timeout)
    try:
        yield client, target
    finally:
        await client.aclose()
        server.close(); await server.wait_closed()
        for writer in target.connections: writer.close()
