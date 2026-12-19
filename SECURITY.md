# Security

## Reporting a vulnerability

Please report suspected vulnerabilities privately to the maintainer (see the
author contact in `LICENSE` / `pyproject.toml`) or via a GitHub private
security advisory on this repository. Do not open a public issue for them.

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
