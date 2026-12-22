# Security

## Reporting a vulnerability

Please report suspected vulnerabilities privately to the maintainer (see the
author contact in `LICENSE` / `pyproject.toml`) or via a GitHub private
security advisory on this repository. Do not open a public issue for them.

## Network exposure and endpoint limits

DevBench listens on 127.0.0.1 by default. Listening on the LAN (`--listen` or
`DEVBENCH_HOST`) requires `DEVBENCH_TOKEN`, and every route then needs
`Authorization: Bearer <token>` or `X-Devbench-Token`. API and MCP clients send
one of these; the walkthrough command line sends `DEVBENCH_TOKEN` when it is set.

The browser dashboard (`/`, `/debug`, `/disasm`) cannot send the header, so **it
does not work in token mode** (those pages answer 401). Use it on the loopback
default, or reach a remote DevBench through an SSH tunnel
(`ssh -L 3000:127.0.0.1:3000 host`) with DevBench left on 127.0.0.1.

- `POST /api/hostkey` types only into an emulator: `qemu-system-*`, `fs-uae`,
  `winuae`/`winuae64` or the `emulator_process` of the startup configuration.
  Any other `process` is refused with 400.
- Disassembler `file=` (`/api/disasm/*`, `amiga_disasm_*`) is a relative path
  inside the project root, `examples/` or the upload store
  (`~/.amiga-devbench/disasm/`). Absolute paths, `~`, `..` and symlinks leading
  outside are refused. Everything under the project root stays readable.
- Request bodies are capped at 1 MiB (413), except `POST /api/disasm/upload`,
  which accepts up to 16 MiB.

These limits do not make the API safe to expose to untrusted users: anyone
with access to it still has broad access to the host.

## Dependency policy

- `mcp-server/` (npm): `package-lock.json` is kept at versions with no known
  advisories (`npm audit` reports 0). Refresh with `npm audit fix` (never
  `--force` without review).
- `amiga-devbench/` (Python): there is no lockfile; `pyproject.toml` lower
  bounds are set to versions that carry fixes (`mcp>=1.28.1`,
  `starlette>=1.3.1`).
- `mcp` is pinned `<2`: mcp 2.0 removed `mcp.server.fastmcp`, which
  `amiga_devbench/mcp_tools.py` imports. Migrating is tracked separately.

## Known unfixed advisories

None for critical/high at the time of writing (AM-5).

| Package | Advisory | Why unfixed | Mitigation |
|---------|----------|-------------|------------|
| _none_  |          |             |            |
